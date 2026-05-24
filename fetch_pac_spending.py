"""
Fetch company PAC contributions from FEC bulk pas2 files.

The pas2 bulk file contains itemized contributions and independent expenditures
made by PACs, party committees, candidate committees, and other federal
committees to candidates during a two-year cycle. For this pipeline, we keep
rows whose source committee is in data/clean/company_pac_committees.csv.

Usage:
    python fetch_pac_spending.py
    python fetch_pac_spending.py --cycles 2020 2022 2024
"""

from __future__ import annotations

import argparse
import tempfile
import zipfile
from pathlib import Path

import pandas as pd
import requests
from tqdm import tqdm

from clean_utils import (
    build_company_alias_lookup,
    build_company_lookup,
    fuzzy_match_company_result,
    is_short_company_key,
)

DATA_DIR = Path(__file__).parent.parent / "data"
RAW_DIR = DATA_DIR / "raw"
CLEAN_DIR = DATA_DIR / "clean"
OUT_CSV = CLEAN_DIR / "pac_spending.csv"
DERIVED_LOOKUP = CLEAN_DIR / "company_pac_committees.csv"
COMPANIES_FILE = DATA_DIR / "companies.txt"

BULK_URL_TMPL = "https://www.fec.gov/files/bulk-downloads/{cycle}/pas2{yy}.zip"
DEFAULT_CYCLES = [2020, 2022, 2024]
CHUNK_SIZE = 100_000

PAS2_COLS = [
    "CMTE_ID", "AMNDT_IND", "RPT_TP", "TRANSACTION_PGI", "IMAGE_NUM",
    "TRANSACTION_TP", "ENTITY_TP", "NAME", "CITY", "STATE", "ZIP_CODE",
    "EMPLOYER", "OCCUPATION", "TRANSACTION_DT", "TRANSACTION_AMT",
    "OTHER_ID", "CAND_ID", "TRAN_ID", "FILE_NUM", "MEMO_CD", "MEMO_TEXT",
    "SUB_ID",
]
KEEP_COLS = [
    "CMTE_ID", "NAME", "TRANSACTION_DT", "TRANSACTION_AMT",
    "OTHER_ID", "CAND_ID", "TRANSACTION_TP", "ENTITY_TP", "MEMO_CD",
    "MEMO_TEXT", "TRAN_ID", "SUB_ID",
]

OUT_COLUMNS = [
    "matched_company", "committee_id", "source_committee_id",
    "recipient_name", "recipient_cmte_id", "recipient_committee_id",
    "candidate_id", "candidate_name", "amount", "date", "cycle",
    "transaction_tp", "entity_tp", "disbursement_description", "memo_code",
    "memo_text", "transaction_id", "sub_id",
]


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


def local_bulk_zip(cycle: int) -> Path | None:
    yy = str(cycle)[-2:]
    candidates = [
        RAW_DIR / "fec" / str(cycle) / f"pas2{yy}.zip",
        RAW_DIR / "fec" / str(cycle) / "pas2.zip",
        RAW_DIR / f"pas2{yy}.zip",
        RAW_DIR / f"pas2{cycle}.zip",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def local_bulk_txt(cycle: int) -> Path | None:
    yy = str(cycle)[-2:]
    candidates = [
        RAW_DIR / "fec" / str(cycle) / "itpas2.txt",
        RAW_DIR / "fec" / str(cycle) / f"itpas2{yy}.txt",
        RAW_DIR / f"itpas2{yy}.txt",
        RAW_DIR / f"itpas2{cycle}.txt",
    ]
    # Common browser download names when the same FEC file is downloaded more
    # than once into data/raw/.
    if cycle == 2020:
        candidates.append(RAW_DIR / "itpas2.txt")
    elif cycle == 2022:
        candidates.append(RAW_DIR / "itpas2 2.txt")
    elif cycle == 2024:
        candidates.append(RAW_DIR / "itpas2 3.txt")

    for path in candidates:
        if path.exists():
            return path
    return None


def open_bulk_zip(cycle: int) -> zipfile.ZipFile:
    local = local_bulk_zip(cycle)
    if local:
        print(f"Using local bulk file for {cycle}: {local}")
        return zipfile.ZipFile(local)

    yy = str(cycle)[-2:]
    url = BULK_URL_TMPL.format(cycle=cycle, yy=yy)
    tmp = tempfile.NamedTemporaryFile(prefix=f"pas2{yy}_", suffix=".zip", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    print(f"Downloading {url}")
    download_to_temp(url, tmp_path)
    return zipfile.ZipFile(tmp_path)


def read_pas2_stream(fh, cycle: int, lookup: pd.DataFrame, label: str) -> pd.DataFrame:
    committee_to_company = dict(zip(lookup["committee_id"], lookup["matched_company"]))
    source_committees = set(committee_to_company)
    chunks = []

    reader = pd.read_csv(
        fh,
        sep="|",
        header=None,
        names=PAS2_COLS,
        usecols=KEEP_COLS,
        dtype=str,
        encoding="latin-1",
        chunksize=CHUNK_SIZE,
        on_bad_lines="skip",
    )
    n_raw = 0
    n_matched = 0
    for chunk in tqdm(reader, desc=label, unit="chunk", leave=False):
        n_raw += len(chunk)
        chunk = chunk[chunk["CMTE_ID"].isin(source_committees)].copy()
        n_matched += len(chunk)
        if chunk.empty:
            continue

        amount = pd.to_numeric(chunk["TRANSACTION_AMT"], errors="coerce")
        date = pd.to_datetime(
            chunk["TRANSACTION_DT"], format="%m%d%Y", errors="coerce"
        )
        out = pd.DataFrame({
            "matched_company": chunk["CMTE_ID"].map(committee_to_company),
            "committee_id": chunk["CMTE_ID"],
            "source_committee_id": chunk["CMTE_ID"],
            "recipient_name": chunk["NAME"].fillna("").str.strip(),
            "recipient_cmte_id": chunk["OTHER_ID"].fillna("").str.strip(),
            "recipient_committee_id": chunk["OTHER_ID"].fillna("").str.strip(),
            "candidate_id": chunk["CAND_ID"].fillna("").str.strip(),
            "candidate_name": pd.NA,
            "amount": amount,
            "date": date,
            "cycle": cycle,
            "transaction_tp": chunk["TRANSACTION_TP"],
            "entity_tp": chunk["ENTITY_TP"],
            "disbursement_description": chunk["TRANSACTION_TP"],
            "memo_code": chunk["MEMO_CD"],
            "memo_text": chunk["MEMO_TEXT"],
            "transaction_id": chunk["TRAN_ID"],
            "sub_id": chunk["SUB_ID"],
        })
        chunks.append(out)

    print(f"  {cycle}: matched {n_matched:,} / {n_raw:,} pas2 rows to company PAC committees")
    if not chunks:
        return empty_output()
    return pd.concat(chunks, ignore_index=True)


def normalize_lookup(df: pd.DataFrame) -> pd.DataFrame:
    """Return a lookup with matched_company and committee_id columns."""
    if df.empty:
        return pd.DataFrame(columns=["matched_company", "committee_id"])
    if "matched_company" not in df.columns and "company" in df.columns:
        df = df.rename(columns={"company": "matched_company"})
    required = {"matched_company", "committee_id"}
    missing = required - set(df.columns)
    if missing:
        print(f"WARNING: PAC lookup missing columns {sorted(missing)} — ignoring lookup")
        return pd.DataFrame(columns=["matched_company", "committee_id"])
    df = df.dropna(subset=["matched_company", "committee_id"]).copy()
    if COMPANIES_FILE.exists():
        companies = [line.strip() for line in COMPANIES_FILE.read_text().splitlines() if line.strip()]
        company_lookup = build_company_lookup(companies)
        choices = list(company_lookup)
        exact_set = set(choices)
        fuzzy_choices = [choice for choice in choices if not is_short_company_key(choice)]
        alias_lookup = build_company_alias_lookup(company_lookup)

        def canonical_company(name: str) -> str:
            result = fuzzy_match_company_result(
                name,
                choices,
                company_lookup,
                threshold=85,
                exact_set=exact_set,
                fuzzy_choices=fuzzy_choices,
                alias_lookup=alias_lookup,
            )
            return result.matched_company or name

        df["matched_company"] = df["matched_company"].map(canonical_company)

    return df.drop_duplicates(
        subset=["matched_company", "committee_id"]
    )


def empty_output() -> pd.DataFrame:
    return pd.DataFrame(columns=OUT_COLUMNS)


def read_cycle(cycle: int, lookup: pd.DataFrame) -> pd.DataFrame:
    local_txt = local_bulk_txt(cycle)
    if local_txt:
        print(f"Using local bulk text file for {cycle}: {local_txt}")
        with local_txt.open("r", encoding="latin-1", errors="replace") as fh:
            return read_pas2_stream(fh, cycle, lookup, f"pas2 {cycle}")

    with open_bulk_zip(cycle) as zf:
        member = find_data_member(zf)
        with zf.open(member) as fh:
            return read_pas2_stream(fh, cycle, lookup, f"pas2 {cycle}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--committees",
        default=DERIVED_LOOKUP,
        help="CSV with columns: matched_company (or company), committee_id",
    )
    parser.add_argument(
        "--cycles",
        nargs="+",
        type=int,
        default=DEFAULT_CYCLES,
        help="Two-year election cycles to load from pas2 bulk files",
    )
    args = parser.parse_args()

    if Path(args.committees).exists():
        lookup = normalize_lookup(pd.read_csv(args.committees, dtype=str))
    else:
        print(
            f"WARNING: {args.committees} not found — writing empty pac_spending.csv.\n"
            "Run derive_company_pac_committees.py first or pass --committees."
        )
        lookup = pd.DataFrame(columns=["matched_company", "committee_id"])

    if lookup.empty:
        print("No PAC committees to fetch — writing empty CSV.")
        CLEAN_DIR.mkdir(parents=True, exist_ok=True)
        empty_output().to_csv(OUT_CSV, index=False)
        return

    frames = [read_cycle(cycle, lookup) for cycle in args.cycles]
    df = pd.concat(frames, ignore_index=True) if frames else empty_output()
    if df.empty:
        df = empty_output()
    else:
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df[df["date"].notna()]

    CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_CSV, index=False)
    print(f"Wrote {len(df):,} company PAC pas2 rows → {OUT_CSV}")


if __name__ == "__main__":
    main()
