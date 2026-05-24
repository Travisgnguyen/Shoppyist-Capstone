"""
Fetch FEC Schedule A contributions using bulk data downloads from fec.gov.

Three-phase pipeline with persistent match cache:
  Phase 1 (parallelizable): scan raw itcont.txt → Parquet + unique-employer summary
  Phase 2 (serial):         build/update match cache (overrides → exact → alias → FTS+fuzzy)
  Phase 3 (parallelizable): join Parquet with cache → clean Parquet → final CSV

Usage:
    python fetch_fec_contributions.py [OPTIONS]

Options:
    --companies PATH           Company list (default: data/companies.txt)
    --workers N                Parallel workers for Phase 1 and 3 (default: min(2, cycles))
    --cycles YEAR [YEAR ...]   Cycles to process (default: 2020 2022 2024)
    --rebuild-match-cache      Force full cache rebuild (override file untouched)
    --match-cache PATH         Match cache CSV path
    --alias-file PATH          Alias CSV path
    --override-file PATH       Override CSV path
    --output PATH              Output CSV path
    --no-intermediate          Skip Parquet intermediates (two-pass mode)
    --eval-set PATH            Held-out eval CSV for precision/recall reporting
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from rapidfuzz import fuzz
from tqdm import tqdm

from clean_utils import (
    CompanyMatch,
    FTS_STOPWORDS,
    add_csuite_flag,
    build_company_lookup,
    compact_company_key,
    dedup_contributions,
    get_fuzzy_threshold,
    is_short_protected_canonical,
    load_alias_csv,
    load_override_csv,
    normalize_company,
    validate_dates,
)

# ── Paths ──────────────────────────────────────────────────────────────────────

BASE = Path(__file__).parent.parent
DATA = BASE / "data"
RAW_DIR = DATA / "raw"
CACHE_DIR = DATA / "cache"
CLEAN_DIR = DATA / "clean"

COMPANIES_FILE = DATA / "companies.txt"
ALIAS_FILE = DATA / "company_aliases.csv"
OVERRIDE_FILE = DATA / "company_match_overrides.csv"
MATCH_CACHE_FILE = CLEAN_DIR / "company_employer_matches.csv"
MATCH_CACHE_META = CLEAN_DIR / "company_employer_matches.meta.json"
OUT_CSV = CLEAN_DIR / "fec_contributions.csv"

# ── Constants ──────────────────────────────────────────────────────────────────

BULK_URL_TMPL = "https://www.fec.gov/files/bulk-downloads/{cycle}/indiv{yy}.zip"
DEFAULT_CYCLES = [2020, 2022, 2024]
MIN_YEAR = 2020
CHUNK_SIZE = 100_000
FTS_CANDIDATE_LIMIT = 25
DEFAULT_WORKERS = 2

FEC_COLS = [
    "CMTE_ID", "AMNDT_IND", "RPT_TP", "TRANSACTION_PGI", "IMAGE_NUM",
    "TRANSACTION_TP", "ENTITY_TP", "NAME", "CITY", "STATE", "ZIP_CODE",
    "EMPLOYER", "OCCUPATION", "TRANSACTION_DT", "TRANSACTION_AMT",
    "OTHER_ID", "TRAN_ID", "FILE_NUM", "MEMO_CD", "MEMO_TEXT", "SUB_ID",
]
KEEP_COLS = [
    "CMTE_ID", "NAME", "EMPLOYER", "OCCUPATION", "TRANSACTION_DT", "TRANSACTION_AMT",
    "TRANSACTION_TP", "ENTITY_TP", "MEMO_CD", "OTHER_ID", "TRAN_ID",
]

# Individual receipt types to keep (15T excluded — earmark-to-conduit, double-count risk).
INDIVIDUAL_TRANSACTION_TYPES = {"15", "15E", "15J"}
# Refund transaction types (kept separately for reconciliation).
REFUND_TRANSACTION_TYPES = {"22Y", "24A"}
# Minimum contribution amount (FEC itemization threshold).
MIN_CONTRIBUTION_AMT = 200

CACHE_COLS = [
    "normalized_employer", "matched_company", "matched_norm",
    "match_method", "match_score", "candidate_count",
    "cycles_seen", "first_seen_run", "last_seen_run",
]

DEFAULT_COMPANIES = [
    "Walmart", "Amazon", "Apple", "ExxonMobil", "Berkshire Hathaway",
    "UnitedHealth Group", "CVS Health", "McKesson", "AmerisourceBergen",
    "AT&T", "Alphabet", "Microsoft", "JPMorgan Chase", "Bank of America",
    "Wells Fargo", "Citigroup", "Goldman Sachs", "Morgan Stanley",
    "Johnson & Johnson", "Pfizer", "Lockheed Martin", "Boeing",
    "Chevron", "ConocoPhillips", "Comcast", "Walt Disney", "Ford Motor",
    "General Motors", "Home Depot", "Lowe's",
]

# ── Funnel logging ─────────────────────────────────────────────────────────────

def _log_filter(step: str, n_before: int, n_after: int) -> None:
    dropped = n_before - n_after
    pct = dropped / n_before * 100 if n_before else 0.0
    print(f"[{step}] {n_before} rows -> {n_after} rows (dropped {dropped}, {pct:.1f}%)")


# ── Refund reconciliation ──────────────────────────────────────────────────────

def reconcile_refunds(
    contributions: pd.DataFrame,
    refunds: pd.DataFrame,
    cycle: int,
) -> pd.DataFrame:
    """Net refund amounts against matching original contributions.

    Match key: (donor, employer, recipient_cmte_id, abs(amount)).
    Unmatched refunds are logged to data/clean/unmatched_refunds.csv and dropped.
    """
    if refunds.empty:
        return contributions

    match_keys = ["donor", "employer", "recipient_cmte_id"]
    available_keys = [k for k in match_keys if k in contributions.columns and k in refunds.columns]

    unmatched_refund_rows: list[pd.DataFrame] = []
    contributions = contributions.copy()
    contributions["_idx"] = contributions.index

    for _, refund_row in refunds.iterrows():
        ref_amt = abs(refund_row.get("amount", 0) or 0)
        if ref_amt == 0:
            continue

        mask = pd.Series(True, index=contributions.index)
        for key in available_keys:
            rv = refund_row.get(key, "")
            mask &= contributions[key].fillna("").eq(rv or "")
        mask &= contributions["amount"].round(2).eq(round(ref_amt, 2))

        matches = contributions[mask]
        if matches.empty:
            unmatched_refund_rows.append(pd.DataFrame([refund_row]))
            continue

        best_idx = matches.index[0]
        new_amount = contributions.at[best_idx, "amount"] - ref_amt
        if new_amount <= 0:
            contributions = contributions.drop(index=best_idx)
        else:
            contributions.at[best_idx, "amount"] = new_amount

    if unmatched_refund_rows:
        unmatched_df = pd.concat(unmatched_refund_rows, ignore_index=True)
        out_path = CLEAN_DIR / "unmatched_refunds.csv"
        if out_path.exists():
            existing = pd.read_csv(out_path, dtype=str)
            unmatched_df = pd.concat([existing, unmatched_df.astype(str)], ignore_index=True)
        unmatched_df.to_csv(out_path, index=False)
        total_unmatched = abs(unmatched_df["amount"].astype(float, errors="ignore").sum()) if "amount" in unmatched_df else 0
        print(f"  [{cycle}] Unmatched refunds: {len(unmatched_df):,} rows, ${total_unmatched:,.0f} → {out_path.name}")
    else:
        print(f"  [{cycle}] All refunds matched")

    return contributions.drop(columns=["_idx"], errors="ignore")


# ── Download helpers ───────────────────────────────────────────────────────────

def load_companies(path: Path | None) -> list[str]:
    if path and path.exists():
        names = [l.strip() for l in path.read_text().splitlines() if l.strip()]
        print(f"Loaded {len(names)} companies from {path}")
        return names
    print(f"No companies file found — using {len(DEFAULT_COMPANIES)} defaults.")
    return DEFAULT_COMPANIES


def download_to_temp(url: str, dest: Path) -> None:
    resp = requests.get(url, stream=True, timeout=120)
    resp.raise_for_status()
    total = int(resp.headers.get("content-length", 0))
    with open(dest, "wb") as fh, tqdm(
        total=total, unit="B", unit_scale=True, desc=dest.name, leave=False,
    ) as bar:
        for block in resp.iter_content(chunk_size=1 << 20):
            fh.write(block)
            bar.update(len(block))


def find_data_member(zf: zipfile.ZipFile) -> str:
    txt_members = [m for m in zf.infolist() if m.filename.lower().endswith(".txt")]
    if not txt_members:
        raise FileNotFoundError(f"No .txt member in ZIP: {[m.filename for m in zf.infolist()]}")
    return max(txt_members, key=lambda m: m.file_size).filename


# ── FTS5 index ─────────────────────────────────────────────────────────────────

def _fts_query_string(normed: str) -> str | None:
    """Build an FTS5 OR query from content tokens (stopwords stripped)."""
    tokens = [t for t in normed.split() if t not in FTS_STOPWORDS and len(t) > 1]
    if not tokens:
        return None
    return " OR ".join(tokens)


def build_fts_index(company_lookup: dict[str, str]) -> sqlite3.Connection:
    """Build an in-memory SQLite FTS5 index of canonical normalized company names."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE companies USING fts5(normed, display UNINDEXED)")
    conn.executemany(
        "INSERT INTO companies VALUES (?, ?)",
        [(normed, display) for normed, display in company_lookup.items()
         if not is_short_protected_canonical(normed, display)],
    )
    conn.commit()
    return conn


def fts_candidates(conn: sqlite3.Connection, normed_query: str) -> list[str]:
    """Return up to FTS_CANDIDATE_LIMIT canonical norms that share a content token."""
    q = _fts_query_string(normed_query)
    if not q:
        return []
    try:
        rows = conn.execute(
            "SELECT normed FROM companies WHERE companies MATCH ? ORDER BY rank LIMIT ?",
            (q, FTS_CANDIDATE_LIMIT),
        ).fetchall()
        return [r[0] for r in rows]
    except sqlite3.OperationalError:
        return []


# ── Matching logic ─────────────────────────────────────────────────────────────

def _universe_hash(company_lookup: dict[str, str]) -> str:
    key = "|".join(sorted(company_lookup.keys()))
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _alias_hash(alias_path: Path) -> str:
    if not alias_path.exists():
        return ""
    return hashlib.sha256(alias_path.read_bytes()).hexdigest()[:16]


def _file_hash(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def match_employer(
    normed: str,
    company_lookup: dict[str, str],
    exact_set: set[str],
    positive_aliases: dict[str, str],
    negative_aliases: set[tuple[str, str]],
    fts_conn: sqlite3.Connection,
    overrides: dict[str, str | None],
) -> CompanyMatch:
    """Match one normalized employer string through the full priority chain."""
    if not normed:
        return CompanyMatch(None, None, None, None)

    # Override layer (highest priority)
    if normed in overrides:
        ov = overrides[normed]
        if ov is None:
            return CompanyMatch(None, None, None, "no_match")
        ov_norm = normalize_company(ov)
        if ov_norm in company_lookup:
            return CompanyMatch(ov_norm, company_lookup[ov_norm], 100, "override")
        return CompanyMatch(None, None, None, "no_match")

    # Exact match
    if normed in exact_set:
        return CompanyMatch(normed, company_lookup[normed], 100, "exact")

    # Alias match (positive aliases only; negative aliases applied in fuzzy phase)
    if normed in positive_aliases:
        matched_norm = positive_aliases[normed]
        if matched_norm in company_lookup:
            return CompanyMatch(matched_norm, company_lookup[matched_norm], 100, "alias")

    # Fuzzy match via FTS candidates
    compact_len = len(compact_company_key(normed))
    threshold = get_fuzzy_threshold(compact_len)
    if threshold is None:
        return CompanyMatch(None, None, None, None)

    candidates = fts_candidates(fts_conn, normed)
    if not candidates:
        return CompanyMatch(None, None, None, None)

    best_norm: str | None = None
    best_score = -1
    for cand_norm in candidates:
        # If the employer is just "canonical + extra words", require an
        # explicit alias instead of accepting a fuzzy match. This blocks
        # false positives like "apple bank" and "target marketing".
        if normed.startswith(cand_norm + " "):
            continue
        # Skip if blocked by negative alias
        if (normed, cand_norm) in negative_aliases:
            continue
        score = fuzz.WRatio(normed, cand_norm)
        if score >= threshold and score > best_score:
            best_score = score
            best_norm = cand_norm

    if best_norm is not None:
        return CompanyMatch(best_norm, company_lookup[best_norm], int(best_score), "fuzzy")
    return CompanyMatch(None, None, None, None)


# ── Match cache I/O ────────────────────────────────────────────────────────────

def load_match_cache(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=CACHE_COLS)
    df = pd.read_csv(path, dtype=str).fillna("")
    for col in CACHE_COLS:
        if col not in df.columns:
            df[col] = ""
    return df[CACHE_COLS]


def load_cache_meta(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path) as fh:
        return json.load(fh)


def save_match_cache(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df[CACHE_COLS].to_csv(path, index=False)


def save_cache_meta(meta: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        json.dump(meta, fh, indent=2)


# ── Phase 1: raw → Parquet ─────────────────────────────────────────────────────

def _get_txt_path(cycle: int) -> Path:
    yy = str(cycle)[-2:]
    preferred = RAW_DIR / "fec" / str(cycle) / "itcont.txt"
    legacy = RAW_DIR / f"indiv{yy}" / "itcont.txt"
    return preferred if preferred.exists() or not legacy.exists() else legacy


def _ensure_txt(cycle: int) -> Path:
    """Return path to itcont.txt for cycle, downloading if necessary."""
    local = _get_txt_path(cycle)
    if local.exists():
        return local
    yy = str(cycle)[-2:]
    url = BULK_URL_TMPL.format(cycle=cycle, yy=yy)
    local.parent.mkdir(parents=True, exist_ok=True)
    zip_path = local.parent / f"indiv{yy}.zip"
    if zip_path.exists():
        print(f"[{cycle}] Using local bulk file {zip_path} ...")
    else:
        print(f"[{cycle}] Downloading {url} ...")
        download_to_temp(url, zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        member = find_data_member(zf)
        print(f"[{cycle}] Extracting {member} ...")
        zf.extract(member, local.parent)
        extracted = local.parent / member
        if extracted != local:
            extracted.rename(local)
    return local


def phase1_cycle(cycle: int) -> tuple[Path, Path]:
    """Scan raw itcont.txt for one cycle, apply individual-contribution filters, write Parquet."""
    txt_path = _ensure_txt(cycle)
    raw_pq = CACHE_DIR / f"fec_raw_{cycle}.parquet"
    emp_pq = CACHE_DIR / f"unique_employers_{cycle}.parquet"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    contrib_chunks: list[pd.DataFrame] = []
    refund_chunks: list[pd.DataFrame] = []
    n_raw = 0
    n_after_entity = 0
    n_after_txn = 0
    n_after_memo = 0
    n_after_amount = 0

    reader = pd.read_csv(
        txt_path, sep="|", header=None, names=FEC_COLS, usecols=KEEP_COLS,
        dtype=str, encoding="latin-1", chunksize=CHUNK_SIZE, on_bad_lines="skip",
    )
    for chunk in tqdm(reader, desc=f"  Phase1 {cycle}", unit="chunk", leave=False):
        n_raw += len(chunk)
        amount_num = pd.to_numeric(chunk["TRANSACTION_AMT"], errors="coerce")

        # Separate refund rows before applying contribution filters
        refund_mask = (
            chunk["TRANSACTION_TP"].isin(REFUND_TRANSACTION_TYPES)
            | (amount_num < 0)
        )
        if refund_mask.any():
            raw_emp_r = chunk.loc[refund_mask, "EMPLOYER"].fillna("").str.strip()
            date_r = pd.to_datetime(
                chunk.loc[refund_mask, "TRANSACTION_DT"], format="%m%d%Y", errors="coerce"
            )
            refund_chunks.append(pd.DataFrame({
                "donor":             chunk.loc[refund_mask, "NAME"].str.strip(),
                "employer":          raw_emp_r,
                "recipient_cmte_id": chunk.loc[refund_mask, "CMTE_ID"].str.strip(),
                "amount":            amount_num[refund_mask],
                "transaction_tp":    chunk.loc[refund_mask, "TRANSACTION_TP"],
                "date":              date_r,
                "cycle":             cycle,
            }))

        chunk = chunk[~refund_mask].copy()
        amount_num = amount_num[~refund_mask]

        # Filter 1: ENTITY_TP == "IND"
        mask = chunk["ENTITY_TP"].fillna("").eq("IND")
        chunk = chunk[mask]
        amount_num = amount_num[mask]
        n_after_entity += len(chunk)

        # Filter 2: TRANSACTION_TP in {15, 15E, 15J}
        mask = chunk["TRANSACTION_TP"].isin(INDIVIDUAL_TRANSACTION_TYPES)
        chunk = chunk[mask]
        amount_num = amount_num[mask]
        n_after_txn += len(chunk)

        # Filter 3: MEMO_CD != "X"
        mask = ~chunk["MEMO_CD"].fillna("").eq("X")
        chunk = chunk[mask]
        amount_num = amount_num[mask]
        n_after_memo += len(chunk)

        # Filter 4: amount >= MIN_CONTRIBUTION_AMT
        mask = amount_num >= MIN_CONTRIBUTION_AMT
        chunk = chunk[mask]
        amount_num = amount_num[mask]
        n_after_amount += len(chunk)

        if chunk.empty:
            continue

        raw_emp = chunk["EMPLOYER"].fillna("").str.strip()
        norm_emp = raw_emp.map(normalize_company)
        date_parsed = pd.to_datetime(chunk["TRANSACTION_DT"], format="%m%d%Y", errors="coerce")
        contrib_chunks.append(pd.DataFrame({
            "donor":               chunk["NAME"].str.strip(),
            "employer":            raw_emp,
            "normalized_employer": norm_emp,
            "occupation":          chunk["OCCUPATION"].str.strip(),
            "amount":              amount_num.values,
            "recipient_cmte_id":   chunk["CMTE_ID"].str.strip(),
            "tran_id":             chunk["TRAN_ID"].str.strip(),
            "date":                date_parsed,
            "cycle":               cycle,
        }))

    _log_filter(f"[{cycle}] entity_tp==IND", n_raw, n_after_entity)
    _log_filter(f"[{cycle}] transaction_tp_individual", n_after_entity, n_after_txn)
    _log_filter(f"[{cycle}] memo_cd!=X", n_after_txn, n_after_memo)
    _log_filter(f"[{cycle}] amount>={MIN_CONTRIBUTION_AMT}", n_after_memo, n_after_amount)

    if not contrib_chunks:
        print(f"[{cycle}] Phase 1: no rows survived filters")
        pd.DataFrame().to_parquet(raw_pq, index=False)
        pd.DataFrame(columns=["normalized_employer", "count"]).to_parquet(emp_pq, index=False)
        return raw_pq, emp_pq

    df = pd.concat(contrib_chunks, ignore_index=True)

    # Refund reconciliation: subtract matched refunds from originals
    if refund_chunks:
        refunds_df = pd.concat(refund_chunks, ignore_index=True)
        n_before = len(df)
        df = reconcile_refunds(df, refunds_df, cycle)
        _log_filter(f"[{cycle}] after_refund_reconciliation", n_before, len(df))

    df.to_parquet(raw_pq, index=False)

    emp_counts = (
        df["normalized_employer"].value_counts()
        .rename_axis("normalized_employer")
        .reset_index(name="count")
    )
    emp_counts.to_parquet(emp_pq, index=False)
    print(f"[{cycle}] Phase 1 done: {len(df):,} rows, {len(emp_counts):,} unique employers → {raw_pq.name}")
    return raw_pq, emp_pq


# ── Phase 2: build / update match cache ────────────────────────────────────────

def _collect_unique_employers_from_parquet(cycles: list[int]) -> set[str]:
    all_norms: set[str] = set()
    for cycle in cycles:
        pq = CACHE_DIR / f"unique_employers_{cycle}.parquet"
        if pq.exists():
            df = pd.read_parquet(pq, columns=["normalized_employer"])
            all_norms.update(df["normalized_employer"].dropna().unique())
    return all_norms


def _collect_unique_employers_from_txt(cycles: list[int]) -> set[str]:
    """Two-pass fallback: scan raw files to collect unique normalized employers."""
    all_norms: set[str] = set()
    for cycle in cycles:
        txt_path = _ensure_txt(cycle)
        reader = pd.read_csv(
            txt_path, sep="|", header=None, names=FEC_COLS, usecols=["EMPLOYER"],
            dtype=str, encoding="latin-1", chunksize=CHUNK_SIZE, on_bad_lines="skip",
        )
        for chunk in tqdm(reader, desc=f"  Employers {cycle}", unit="chunk", leave=False):
            norms = chunk["EMPLOYER"].fillna("").str.strip().map(normalize_company)
            all_norms.update(norms.unique())
    return all_norms


def phase2_build_cache(
    cycles: list[int],
    company_lookup: dict[str, str],
    positive_aliases: dict[str, str],
    negative_aliases: set[tuple[str, str]],
    overrides: dict[str, str | None],
    alias_path: Path,
    override_path: Path,
    cache_path: Path,
    meta_path: Path,
    rebuild: bool,
    use_parquet: bool,
    threshold_settings: dict,
) -> pd.DataFrame:
    """Build or incrementally update the match cache. Returns the final cache DataFrame."""
    run_ts = datetime.now(timezone.utc).isoformat()
    current_universe_hash = _universe_hash(company_lookup)
    current_alias_hash = _alias_hash(alias_path)
    current_override_hash = _file_hash(override_path)
    exact_set = set(company_lookup.keys())

    # Load existing cache and meta
    old_cache = pd.DataFrame(columns=CACHE_COLS) if rebuild else load_match_cache(cache_path)
    old_meta = {} if rebuild else load_cache_meta(meta_path)
    old_universe_norms: set[str] = set(old_meta.get("universe_norms", []))
    alias_or_threshold_changed = bool(old_meta) and (
        old_meta.get("alias_hash") != current_alias_hash
        or old_meta.get("threshold_settings") != threshold_settings
    )
    override_changed = bool(old_meta) and old_meta.get("override_hash", "") != current_override_hash
    if alias_or_threshold_changed:
        print("  Alias or threshold settings changed; rematching cached alias/fuzzy/no_match rows.")
    if override_changed:
        print("  Override file changed; rematching cached rows.")

    # New companies since last cache build
    added_norms = set(company_lookup.keys()) - old_universe_norms
    if added_norms:
        print(f"  {len(added_norms)} new companies since last cache build.")

    # Build FTS index (excludes short-protected canonicals)
    fts_conn = build_fts_index(company_lookup)

    # Collect employers that need (re-)matching
    print("  Collecting unique employer strings ...")
    if use_parquet:
        all_employers = _collect_unique_employers_from_parquet(cycles)
    else:
        all_employers = _collect_unique_employers_from_txt(cycles)
    all_employers.discard("")

    # Split employers into categories:
    # - cached and still valid positive match → reuse
    # - cached no_match + new companies exist → re-evaluate against new companies only
    # - cached no_match + no new companies → reuse as-is
    # - not in cache → match fresh against full universe

    cached_by_emp: dict[str, dict] = {}
    if not old_cache.empty:
        for _, row in old_cache.iterrows():
            cached_by_emp[row["normalized_employer"]] = row.to_dict()

    new_rows: list[dict] = []
    stats = {"new": 0, "reused_positive": 0, "reused_no_match": 0, "re_evaluated": 0,
             "dropped": 0, "overrides_applied": 0}

    employers_to_match_full: list[str] = []
    employers_to_match_new: list[str] = []   # existing no_match, check vs new companies

    for emp in all_employers:
        if emp in cached_by_emp:
            row = cached_by_emp[emp]
            method = row.get("match_method", "")
            matched_norm = row.get("matched_norm", "")

            if override_changed:
                employers_to_match_full.append(emp)
                stats["dropped"] += 1
            elif alias_or_threshold_changed and method not in ("exact", "override"):
                employers_to_match_full.append(emp)
                stats["dropped"] += 1
            elif method == "prefix":
                employers_to_match_full.append(emp)
                stats["dropped"] += 1
            elif method == "no_match" or not method:
                if added_norms:
                    employers_to_match_new.append(emp)
                else:
                    # Keep existing no_match
                    new_rows.append(row)
                    stats["reused_no_match"] += 1
            elif matched_norm in company_lookup:
                # Positive match still valid
                # Check if override now applies
                if emp in overrides:
                    employers_to_match_full.append(emp)
                    stats["dropped"] += 1
                else:
                    new_rows.append(row)
                    stats["reused_positive"] += 1
            else:
                # Matched company removed from universe — re-match
                employers_to_match_full.append(emp)
                stats["dropped"] += 1
        else:
            employers_to_match_full.append(emp)
            stats["new"] += 1

    # Match employers against full universe
    if employers_to_match_full:
        print(f"  Matching {len(employers_to_match_full):,} employers (full universe) ...")
        for emp in tqdm(employers_to_match_full, desc="  Full match", unit="emp", leave=False):
            result = match_employer(
                emp, company_lookup, exact_set, positive_aliases, negative_aliases,
                fts_conn, overrides,
            )
            cand_count = len(fts_candidates(fts_conn, emp)) if result.method == "fuzzy" else 0
            if result.method == "override":
                stats["overrides_applied"] += 1
            row = _make_cache_row(emp, result, cand_count, run_ts,
                                  cached_by_emp.get(emp, {}).get("first_seen_run", run_ts), "")
            new_rows.append(row)

    # Re-evaluate no_match rows against new companies only
    if employers_to_match_new and added_norms:
        print(f"  Re-evaluating {len(employers_to_match_new):,} no_match employers against {len(added_norms)} new companies ...")
        new_lookup = {n: company_lookup[n] for n in added_norms}
        new_fts = build_fts_index(new_lookup)
        new_exact = set(added_norms)
        for emp in tqdm(employers_to_match_new, desc="  Re-eval", unit="emp", leave=False):
            result = match_employer(
                emp, new_lookup, new_exact, positive_aliases, negative_aliases,
                new_fts, overrides,
            )
            old_row = cached_by_emp[emp]
            if result.matched_company is not None:
                cand_count = len(fts_candidates(new_fts, emp)) if result.method == "fuzzy" else 0
                row = _make_cache_row(emp, result, cand_count, run_ts,
                                      old_row.get("first_seen_run", run_ts), "")
                stats["re_evaluated"] += 1
            else:
                row = old_row
                stats["reused_no_match"] += 1
            new_rows.append(row)

    cache_df = pd.DataFrame(new_rows, columns=CACHE_COLS).drop_duplicates(
        subset=["normalized_employer"], keep="last"
    )
    save_match_cache(cache_df, cache_path)

    # Update metadata sidecar
    meta = {
        "universe_hash": current_universe_hash,
        "universe_norms": sorted(company_lookup.keys()),
        "alias_hash": current_alias_hash,
        "override_hash": current_override_hash,
        "threshold_settings": threshold_settings,
        "run_history": old_meta.get("run_history", []) + [{
            "ts": run_ts,
            "stats": stats,
            "total_cached": len(cache_df),
        }],
    }
    save_cache_meta(meta, meta_path)

    matched_count = (cache_df["match_method"].notna() & (cache_df["match_method"] != "no_match") & (cache_df["match_method"] != "")).sum()
    print(f"  Cache: {len(cache_df):,} entries, {matched_count:,} matched. "
          f"New: {stats['new']}, reused+: {stats['reused_positive']}, "
          f"reused∅: {stats['reused_no_match']}, re-eval: {stats['re_evaluated']}, "
          f"overrides: {stats['overrides_applied']}")
    return cache_df


def _make_cache_row(
    emp: str,
    result: CompanyMatch,
    candidate_count: int,
    last_run: str,
    first_run: str,
    cycles_seen: str,
) -> dict:
    method = result.method if result.method else "no_match"
    return {
        "normalized_employer": emp,
        "matched_company":     result.matched_company or "",
        "matched_norm":        result.matched_norm or "",
        "match_method":        method,
        "match_score":         str(result.score) if result.score is not None else "",
        "candidate_count":     str(candidate_count),
        "cycles_seen":         cycles_seen,
        "first_seen_run":      first_run,
        "last_seen_run":       last_run,
    }


# ── Phase 3: Parquet → clean output ───────────────────────────────────────────

def phase3_cycle(cycle: int, cache_df: pd.DataFrame, company_lookup: dict[str, str]) -> Path:
    """Join one cycle's filtered Parquet with the match cache, write clean Parquet."""
    raw_pq = CACHE_DIR / f"fec_raw_{cycle}.parquet"
    clean_pq = CACHE_DIR / f"fec_clean_{cycle}.parquet"

    df = pd.read_parquet(raw_pq)
    n_before_match = len(df)

    # Build merge table from cache (keep only positive matches)
    merge_cols = ["normalized_employer", "matched_company", "matched_norm",
                  "match_method", "match_score"]
    positive_cache = cache_df[
        cache_df["match_method"].isin(["exact", "alias", "fuzzy", "override"])
    ][merge_cols].copy()

    df = df.merge(positive_cache, on="normalized_employer", how="inner")
    df["company_match_score"] = pd.to_numeric(df["match_score"], errors="coerce")
    df = df.rename(columns={"match_method": "company_match_method"})
    df = df.drop(columns=["match_score", "matched_norm"], errors="ignore")

    df = validate_dates(df, date_col="date", min_year=MIN_YEAR)
    df = dedup_contributions(df)
    df = add_csuite_flag(df, occupation_col="occupation")

    out_cols = [
        "donor", "employer", "normalized_employer", "matched_company",
        "company_match_method", "company_match_score", "occupation",
        "amount", "recipient_cmte_id", "tran_id", "date", "cycle", "is_csuite",
    ]
    df = df[[c for c in out_cols if c in df.columns]]
    df.to_parquet(clean_pq, index=False)
    _log_filter(f"[{cycle}] company_match", n_before_match, len(df))
    print(f"[{cycle}] Phase 3 done: {len(df):,} matched rows → {clean_pq.name}")
    return clean_pq


# ── No-intermediate two-pass mode ─────────────────────────────────────────────

def phase13_fused_cycle(
    cycle: int,
    cache_lookup: dict[str, CompanyMatch],
) -> pd.DataFrame:
    """Single-pass: scan raw → apply individual filters → apply cache → return matched DataFrame."""
    txt_path = _ensure_txt(cycle)
    matched: list[pd.DataFrame] = []
    refund_chunks: list[pd.DataFrame] = []
    n_raw = n_after_entity = n_after_txn = n_after_memo = n_after_amount = 0

    reader = pd.read_csv(
        txt_path, sep="|", header=None, names=FEC_COLS, usecols=KEEP_COLS,
        dtype=str, encoding="latin-1", chunksize=CHUNK_SIZE, on_bad_lines="skip",
    )
    for chunk in tqdm(reader, desc=f"  Phase1+3 {cycle}", unit="chunk", leave=False):
        n_raw += len(chunk)
        amount_num = pd.to_numeric(chunk["TRANSACTION_AMT"], errors="coerce")

        # Collect refunds before filtering
        refund_mask = (
            chunk["TRANSACTION_TP"].isin(REFUND_TRANSACTION_TYPES)
            | (amount_num < 0)
        )
        if refund_mask.any():
            raw_emp_r = chunk.loc[refund_mask, "EMPLOYER"].fillna("").str.strip()
            date_r = pd.to_datetime(
                chunk.loc[refund_mask, "TRANSACTION_DT"], format="%m%d%Y", errors="coerce"
            )
            refund_chunks.append(pd.DataFrame({
                "donor":             chunk.loc[refund_mask, "NAME"].str.strip(),
                "employer":          raw_emp_r,
                "recipient_cmte_id": chunk.loc[refund_mask, "CMTE_ID"].str.strip(),
                "amount":            amount_num[refund_mask],
                "date":              date_r,
                "cycle":             cycle,
            }))
        chunk = chunk[~refund_mask].copy()
        amount_num = amount_num[~refund_mask]

        # Individual-contribution filters
        mask = chunk["ENTITY_TP"].fillna("").eq("IND")
        chunk, amount_num = chunk[mask], amount_num[mask]
        n_after_entity += len(chunk)

        mask = chunk["TRANSACTION_TP"].isin(INDIVIDUAL_TRANSACTION_TYPES)
        chunk, amount_num = chunk[mask], amount_num[mask]
        n_after_txn += len(chunk)

        mask = ~chunk["MEMO_CD"].fillna("").eq("X")
        chunk, amount_num = chunk[mask], amount_num[mask]
        n_after_memo += len(chunk)

        mask = amount_num >= MIN_CONTRIBUTION_AMT
        chunk, amount_num = chunk[mask], amount_num[mask]
        n_after_amount += len(chunk)

        if chunk.empty:
            continue

        raw_emp = chunk["EMPLOYER"].fillna("").str.strip()
        norm_emp = raw_emp.map(normalize_company)
        results = norm_emp.map(lambda n: cache_lookup.get(n))
        matched_mask = results.map(lambda r: r is not None and r.matched_company is not None)
        if not matched_mask.any():
            continue

        rows = chunk.loc[matched_mask].copy()
        res_filtered = results.loc[matched_mask]
        rows["date"] = pd.to_datetime(rows["TRANSACTION_DT"], format="%m%d%Y", errors="coerce")
        matched.append(pd.DataFrame({
            "donor":               rows["NAME"].str.strip(),
            "employer":            raw_emp.loc[matched_mask],
            "normalized_employer": norm_emp.loc[matched_mask],
            "matched_company":     res_filtered.map(lambda r: r.matched_company),
            "company_match_method": res_filtered.map(lambda r: r.method),
            "company_match_score": res_filtered.map(lambda r: r.score),
            "occupation":          rows["OCCUPATION"].str.strip(),
            "amount":              amount_num.loc[matched_mask].values,
            "recipient_cmte_id":   rows["CMTE_ID"].str.strip(),
            "tran_id":             rows["TRAN_ID"].str.strip(),
            "date":                rows["date"],
            "cycle":               cycle,
        }))

    _log_filter(f"[{cycle}] entity_tp==IND", n_raw, n_after_entity)
    _log_filter(f"[{cycle}] transaction_tp_individual", n_after_entity, n_after_txn)
    _log_filter(f"[{cycle}] memo_cd!=X", n_after_txn, n_after_memo)
    _log_filter(f"[{cycle}] amount>={MIN_CONTRIBUTION_AMT}", n_after_memo, n_after_amount)

    if not matched:
        return pd.DataFrame()
    df = pd.concat(matched, ignore_index=True)

    if refund_chunks:
        refunds_df = pd.concat(refund_chunks, ignore_index=True)
        n_before = len(df)
        df = reconcile_refunds(df, refunds_df, cycle)
        _log_filter(f"[{cycle}] after_refund_reconciliation", n_before, len(df))

    df = validate_dates(df, date_col="date", min_year=MIN_YEAR)
    df = dedup_contributions(df)
    df = add_csuite_flag(df, occupation_col="occupation")
    print(f"[{cycle}] Fused pass done: {len(df):,} matched rows")
    return df


# ── Eval set precision/recall ──────────────────────────────────────────────────

def run_eval(
    eval_path: Path,
    cache_df: pd.DataFrame,
    company_lookup: dict[str, str],
) -> dict:
    """Compute precision and recall against the held-out eval set."""
    eval_df = pd.read_csv(eval_path, dtype=str).fillna("")
    cache_lookup: dict[str, str | None] = {}
    for _, row in cache_df.iterrows():
        method = row["match_method"]
        emp = row["normalized_employer"]
        if method in ("exact", "alias", "fuzzy", "override"):
            cache_lookup[emp] = row["matched_company"]
        else:
            cache_lookup[emp] = None

    tp = fp = fn = 0
    details: list[dict] = []
    for _, row in eval_df.iterrows():
        emp = normalize_company(row["normalized_employer"])
        expected = row.get("expected_company", "").strip()
        label = row.get("label", "positive").strip()
        predicted = cache_lookup.get(emp)

        if label == "required_negative":
            # Must be no_match
            if predicted is None:
                tp += 1
                details.append({"emp": emp, "outcome": "TN_required_neg", "predicted": None, "expected": ""})
            else:
                fp += 1
                details.append({"emp": emp, "outcome": "FP_required_neg", "predicted": predicted, "expected": ""})
        elif label in ("positive", "positive_short", "positive_alias"):
            if predicted and normalize_company(predicted) == normalize_company(expected):
                tp += 1
                details.append({"emp": emp, "outcome": "TP", "predicted": predicted, "expected": expected})
            elif predicted:
                fp += 1
                details.append({"emp": emp, "outcome": "FP_wrong_match", "predicted": predicted, "expected": expected})
            else:
                fn += 1
                details.append({"emp": emp, "outcome": "FN", "predicted": None, "expected": expected})

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    print(f"\nEval: precision={precision:.3f}, recall={recall:.3f} (TP={tp}, FP={fp}, FN={fn})")
    for d in details:
        if d["outcome"] not in ("TP", "TN_required_neg"):
            print(f"  {d['outcome']:20s} | {d['emp']:40s} | predicted={d['predicted']} | expected={d['expected']}")
    return {"precision": precision, "recall": recall, "tp": tp, "fp": fp, "fn": fn, "details": details}


# ── Run summary ────────────────────────────────────────────────────────────────

def write_run_summary(
    summary: dict,
    out_dir: Path,
) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"fec_run_summary_{ts}.json"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        json.dump(summary, fh, indent=2, default=str)
    print(f"Run summary → {path}")
    return path


# ── Entry point ────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build fec_contributions.csv from FEC bulk Schedule A downloads."
    )
    parser.add_argument("--companies", metavar="PATH")
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--cycles", type=int, nargs="+", default=DEFAULT_CYCLES)
    parser.add_argument("--rebuild-match-cache", action="store_true")
    parser.add_argument("--match-cache", metavar="PATH", default=None)
    parser.add_argument("--alias-file", metavar="PATH", default=None)
    parser.add_argument("--override-file", metavar="PATH", default=None)
    parser.add_argument("--output", metavar="PATH", default=None)
    parser.add_argument("--no-intermediate", action="store_true")
    parser.add_argument("--eval-set", metavar="PATH", default=None)
    args = parser.parse_args()

    t_start = datetime.now(timezone.utc)

    cache_path = Path(args.match_cache) if args.match_cache else MATCH_CACHE_FILE
    meta_path = (
        cache_path.with_name(f"{cache_path.stem}.meta.json")
        if args.match_cache else MATCH_CACHE_META
    )
    alias_path = Path(args.alias_file) if args.alias_file else ALIAS_FILE
    override_path = Path(args.override_file) if args.override_file else OVERRIDE_FILE
    output_path = Path(args.output) if args.output else OUT_CSV
    workers = args.workers if args.workers is not None else min(DEFAULT_WORKERS, len(args.cycles))

    # Load companies and build lookup structures
    companies = load_companies(Path(args.companies) if args.companies else COMPANIES_FILE)
    company_lookup = build_company_lookup(companies)
    positive_aliases, negative_aliases = load_alias_csv(alias_path, company_lookup)

    # Merge hardcoded aliases with CSV file (CSV wins on conflict)
    from clean_utils import build_company_alias_lookup as _legacy_aliases
    legacy = _legacy_aliases(company_lookup)
    for k, v in legacy.items():
        if k not in positive_aliases and v in company_lookup:
            positive_aliases[k] = v

    overrides = load_override_csv(override_path)

    threshold_settings = {
        "len_lte4": "disabled", "len_5_6": 92, "len_7_9": 90, "len_gte10": 85,
        "scorer": "WRatio",
    }
    use_parquet = not args.no_intermediate

    print(f"\n{'='*60}")
    print(f"Companies: {len(company_lookup)}, aliases: {len(positive_aliases)}, "
          f"neg aliases: {len(negative_aliases)}, overrides: {len(overrides)}")
    print(f"Cycles: {args.cycles}, workers: {workers}, "
          f"parquet: {use_parquet}, rebuild: {args.rebuild_match_cache}")
    print(f"{'='*60}\n")

    cycle_stats: dict[int, dict] = {}

    # ── Phase 1 ───────────────────────────────────────────────────────────────
    if use_parquet:
        print("Phase 1: raw → Parquet")
        if workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(phase1_cycle, c): c for c in args.cycles}
                for fut in concurrent.futures.as_completed(futures):
                    cycle = futures[fut]
                    try:
                        fut.result()
                    except Exception as exc:
                        print(f"WARNING: Phase 1 cycle {cycle} failed: {exc!r}")
        else:
            for cycle in args.cycles:
                try:
                    phase1_cycle(cycle)
                except Exception as exc:
                    print(f"WARNING: Phase 1 cycle {cycle} failed: {exc!r}")

    # ── Phase 2 ───────────────────────────────────────────────────────────────
    print("\nPhase 2: build match cache")
    cache_df = phase2_build_cache(
        cycles=args.cycles,
        company_lookup=company_lookup,
        positive_aliases=positive_aliases,
        negative_aliases=negative_aliases,
        overrides=overrides,
        alias_path=alias_path,
        override_path=override_path,
        cache_path=cache_path,
        meta_path=meta_path,
        rebuild=args.rebuild_match_cache,
        use_parquet=use_parquet,
        threshold_settings=threshold_settings,
    )

    # ── Phase 3 ───────────────────────────────────────────────────────────────
    all_frames: list[pd.DataFrame] = []

    if use_parquet:
        print("\nPhase 3: Parquet → clean output")
        clean_pqs: list[Path] = []
        if workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(phase3_cycle, c, cache_df, company_lookup): c
                           for c in args.cycles}
                for fut in concurrent.futures.as_completed(futures):
                    cycle = futures[fut]
                    try:
                        pq = fut.result()
                        clean_pqs.append(pq)
                    except Exception as exc:
                        print(f"WARNING: Phase 3 cycle {cycle} failed: {exc!r}")
        else:
            for cycle in args.cycles:
                try:
                    pq = phase3_cycle(cycle, cache_df, company_lookup)
                    clean_pqs.append(pq)
                except Exception as exc:
                    print(f"WARNING: Phase 3 cycle {cycle} failed: {exc!r}")

        for pq in sorted(clean_pqs):
            all_frames.append(pd.read_parquet(pq))

    else:
        # No-intermediate: two-pass fused mode
        print("\nPhase 2+3 (no-intermediate): two-pass fused")
        # Build a quick lookup from cache for filter_chunk style usage
        cache_lookup: dict[str, CompanyMatch] = {}
        for _, row in cache_df.iterrows():
            method = row["match_method"]
            if method in ("exact", "alias", "fuzzy", "override"):
                score = int(row["match_score"]) if row["match_score"] else None
                cache_lookup[row["normalized_employer"]] = CompanyMatch(
                    row["matched_norm"], row["matched_company"], score, method
                )
            else:
                cache_lookup[row["normalized_employer"]] = CompanyMatch(None, None, None, None)

        if workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(phase13_fused_cycle, c, cache_lookup): c
                           for c in args.cycles}
                for fut in concurrent.futures.as_completed(futures):
                    cycle = futures[fut]
                    try:
                        df = fut.result()
                        if not df.empty:
                            all_frames.append(df)
                    except Exception as exc:
                        print(f"WARNING: Fused cycle {cycle} failed: {exc!r}")
        else:
            for cycle in args.cycles:
                try:
                    df = phase13_fused_cycle(cycle, cache_lookup)
                    if not df.empty:
                        all_frames.append(df)
                except Exception as exc:
                    print(f"WARNING: Fused cycle {cycle} failed: {exc!r}")

    # ── Final output ──────────────────────────────────────────────────────────
    if not all_frames:
        print("No matching records found — output not written.")
        return

    df_final = pd.concat(all_frames, ignore_index=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df_final.to_csv(output_path, index=False)
    print(f"\nWrote {len(df_final):,} contributions → {output_path}")

    # ── Eval ──────────────────────────────────────────────────────────────────
    eval_results: dict = {}
    if args.eval_set:
        eval_path = Path(args.eval_set)
        if eval_path.exists():
            eval_results = run_eval(eval_path, cache_df, company_lookup)
        else:
            print(f"WARNING: eval set not found: {eval_path}")

    # ── Run summary ───────────────────────────────────────────────────────────
    t_end = datetime.now(timezone.utc)
    match_method_counts = cache_df["match_method"].value_counts().to_dict()
    summary = {
        "run_start": t_start.isoformat(),
        "run_end": t_end.isoformat(),
        "wall_seconds": (t_end - t_start).total_seconds(),
        "cycles": args.cycles,
        "total_output_rows": len(df_final),
        "company_count": len(company_lookup),
        "cache_size": len(cache_df),
        "match_method_counts": match_method_counts,
        "threshold_settings": threshold_settings,
        "eval": eval_results,
        "input_hashes": {
            "companies": _universe_hash(company_lookup),
            "aliases": _alias_hash(alias_path),
        },
    }
    write_run_summary(summary, CLEAN_DIR)


if __name__ == "__main__":
    main()
