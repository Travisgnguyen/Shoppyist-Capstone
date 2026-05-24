"""
Fetch Legislative Effectiveness Scores (LES) from the Center for Effective Lawmaking.

CEL currently publishes all-House and all-Senate Stata downloads covering the
93rd-118th Congresses. This script downloads those reduced files, extracts the
LES 2.0 score when present (falling back to classic LES), and joins to FEC
candidates by normalized name + chamber + state/district.
"""

import io
import os

import pandas as pd
import requests

from clean_utils import normalize_name, normalize_name_fec

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
CAND_CSV = os.path.join(DATA_DIR, "clean", "candidates.csv")
OUT_CSV = os.path.join(DATA_DIR, "clean", "les_scores.csv")
OUT_COLS = [
    "cand_id", "raw_name", "les_score", "chamber", "state", "district",
    "congress", "start_year",
]

LES_SOURCES = {
    "house": "https://thelawmakers.org/wp-content/uploads/2025/06/CELHouse93to118Reduced-REVISED-06.26.2025.dta",
    "senate": "https://thelawmakers.org/wp-content/uploads/2025/03/CELSenate93to118Reduced.dta",
}


def fetch_les(chamber: str, url: str) -> pd.DataFrame | None:
    try:
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        df = pd.read_stata(io.BytesIO(resp.content))
    except Exception as e:
        print(f"  WARNING: could not fetch/parse {chamber} LES from {url}: {e}")
        return None

    if chamber == "house":
        name_col = "bioname" if "bioname" in df.columns else "thomas_name"
        state_col = "st_name"
        district_col = "cd"
    else:
        name_col = "bioname" if "bioname" in df.columns else None
        if name_col is None and {"first", "last"}.issubset(df.columns):
            df["raw_name"] = df["first"].fillna("") + " " + df["last"].fillna("")
            name_col = "raw_name"
        state_col = "state"
        district_col = None

    les_col = "les2" if "les2" in df.columns else "lesclassic"
    required_cols = [name_col, "congress", "year", les_col, state_col]
    if district_col:
        required_cols.append(district_col)
    missing = [c for c in required_cols if c not in df.columns]
    if missing:
        print(f"  WARNING: {chamber} LES file missing expected columns: {missing}")
        return None

    out = df.rename(columns={
        name_col: "raw_name",
        les_col: "les_score",
        state_col: "state",
        "year": "start_year",
    }).copy()
    if district_col:
        out = out.rename(columns={district_col: "district"})
    else:
        out["district"] = pd.NA

    out = out[["raw_name", "les_score", "state", "district", "congress", "start_year"]].copy()
    out["raw_name"] = out["raw_name"].astype(str).str.strip()
    out["normalized_name"] = out["raw_name"].apply(normalize_name_fec)
    out["chamber"] = chamber
    out["state"] = out["state"].astype(str).str.strip().str.upper()
    out["district"] = pd.to_numeric(out["district"], errors="coerce").astype("Int64")
    out["les_score"] = pd.to_numeric(out["les_score"], errors="coerce")
    out["congress"] = pd.to_numeric(out["congress"], errors="coerce").astype("Int64")
    out["start_year"] = pd.to_numeric(out["start_year"], errors="coerce").astype("Int64")
    out = out[out["raw_name"].ne("") & out["les_score"].notna()]
    return out[[
        "normalized_name", "raw_name", "les_score", "chamber", "state",
        "district", "congress", "start_year",
    ]]


def join_to_candidates(les_df: pd.DataFrame) -> pd.DataFrame:
    if not os.path.exists(CAND_CSV):
        print(f"WARNING: {CAND_CSV} not found — skipping candidate join")
        les_df["cand_id"] = pd.NA
        return les_df

    cands = pd.read_csv(CAND_CSV, dtype=str)
    cands["normalized_name"] = cands["cand_name"].apply(normalize_name_fec)
    cands["chamber"] = cands["cand_office"].map({"H": "house", "S": "senate"})
    cands["state"] = cands["cand_office_state"].astype(str).str.strip().str.upper()
    cands["district"] = pd.to_numeric(
        cands["cand_office_district"], errors="coerce"
    ).astype("Int64")
    if "cand_election_year" in cands.columns:
        cands = cands.sort_values("cand_election_year", ascending=False)

    house_les = les_df[les_df["chamber"].eq("house")]
    house_cands = cands[cands["chamber"].eq("house")].drop_duplicates(
        subset=["normalized_name", "chamber", "state", "district"]
    )
    house_merged = house_les.merge(
        house_cands[["cand_id", "normalized_name", "chamber", "state", "district"]],
        on=["normalized_name", "chamber", "state", "district"],
        how="left",
    )

    senate_les = les_df[les_df["chamber"].eq("senate")]
    senate_cands = cands[cands["chamber"].eq("senate")].drop_duplicates(
        subset=["normalized_name", "chamber", "state"]
    )
    senate_merged = senate_les.merge(
        senate_cands[["cand_id", "normalized_name", "chamber", "state"]],
        on=["normalized_name", "chamber", "state"],
        how="left",
    )

    merged = pd.concat([house_merged, senate_merged], ignore_index=True)
    unmatched = merged["cand_id"].isna().sum()
    if unmatched:
        print(f"  {unmatched:,} LES rows could not be matched to a cand_id")
    return merged


def main() -> None:
    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    frames = []
    failures = 0

    for chamber, url in LES_SOURCES.items():
        print(f"Fetching {chamber} LES…")
        df = fetch_les(chamber, url)
        if df is None:
            failures += 1
            continue
        frames.append(df)
        print(f"  {chamber}: {len(df):,} LES rows")

    if not frames:
        print("WARNING: no LES data fetched — writing empty les_scores.csv")
        pd.DataFrame(columns=OUT_COLS).to_csv(OUT_CSV, index=False)
        return

    combined = pd.concat(frames, ignore_index=True)
    combined = join_to_candidates(combined)
    combined = combined[[c for c in OUT_COLS if c in combined.columns]]
    combined.to_csv(OUT_CSV, index=False)

    print(f"Wrote {len(combined):,} LES rows → {OUT_CSV}")
    print(f"  Source files fetched: {len(frames):,}; failed/skipped: {failures:,}")
    matched = combined["cand_id"].notna().mean() * 100 if len(combined) else 0
    print(f"  Candidate match rate: {matched:.1f}%")


if __name__ == "__main__":
    main()
