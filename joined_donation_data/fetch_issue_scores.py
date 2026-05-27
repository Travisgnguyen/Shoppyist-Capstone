"""
Load per-candidate issue scores from data/raw/.

Starts from the manually curated candidate score CSV, then applies optional
source-specific scorecard files for issues that have stronger source data.
Tries data/raw/candidate_issue_scores.csv first, then falls back to the
original Google Sheets export name.

Source columns:
    CAND_ID, Pro-Union Score, Pro-Env Score, Pro-Choice Score,
    Pro-Life Score, Pro-Gun Score, Pro-Gun Control Score

Output (data/clean/candidate_issue_scores.csv):
    cand_id, abortion, environment, gun_control, labor, palestine

Usage:
    python fetch_issue_scores.py
"""

import os

import pandas as pd

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
OUT_CSV = os.path.join(DATA_DIR, "clean", "candidate_issue_scores.csv")

ISSUE_COLS = ["abortion", "environment", "gun_control", "labor", "palestine"]

COLUMN_MAP = {
    "CAND_ID": "cand_id",
    "CAND_PTY_AFFILIATION": "cand_party",
    "Pro-Choice Score": "abortion",
    "Pro-Env Score": "environment",
    "Pro-Gun Control Score": "gun_control",
    "Pro-Union Score": "labor",
}

# Ordered list of candidate raw-file locations to try
_RAW_CANDIDATES = [
    os.path.join(DATA_DIR, "raw", "candidate_issue_scores.csv"),
    os.path.join(DATA_DIR, "raw", "SANDBOX Shoppyist Union Scores - Shoppyist Scores (1).csv"),
]

# Hand-researched supplement — overrides party defaults for named candidates
SUPPLEMENT = os.path.join(DATA_DIR, "raw", "candidate_issue_scores_supplement.csv")
EXTERNAL = os.path.join(DATA_DIR, "raw", "external_issue_scores.csv")

# Source-specific scorecard scrapes. These update only the issue they measure.
PLANNED_PARENTHOOD = os.path.join(DATA_DIR, "raw", "planned_parenthood_scores.csv")
GOA = os.path.join(DATA_DIR, "raw", "goa_scores.csv")


def find_raw_csv() -> str | None:
    for path in _RAW_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


def apply_source_scorecard(
    df: pd.DataFrame,
    path: str,
    issue_col: str,
    source_label: str,
) -> pd.DataFrame:
    """Merge one source-specific scorecard into the issue-score table."""
    if not os.path.exists(path):
        print(f"Optional scorecard missing: {os.path.basename(path)}")
        return df

    src = pd.read_csv(path, dtype=str)
    required = {"cand_id", issue_col}
    missing = required - set(src.columns)
    if missing:
        print(f"WARNING: {os.path.basename(path)} missing columns {sorted(missing)}; skipping.")
        return df

    src[issue_col] = pd.to_numeric(src[issue_col], errors="coerce")
    src = src[src["cand_id"].notna() & src[issue_col].notna()].copy()
    if src.empty:
        print(f"{source_label}: no matched {issue_col} scores to apply.")
        return df

    src = src.drop_duplicates(subset=["cand_id"], keep="last")[["cand_id", issue_col]]
    if issue_col not in df.columns:
        df[issue_col] = pd.NA

    before_ids = set(df["cand_id"].dropna())
    df = df.merge(src, on="cand_id", how="outer", suffixes=("", "_source"))
    source_col = f"{issue_col}_source"
    appended = int(df["cand_id"].isin(set(src["cand_id"]) - before_ids).sum())
    applied_mask = df[source_col].notna()
    df.loc[applied_mask, issue_col] = df.loc[applied_mask, source_col]
    df.drop(columns=[source_col], inplace=True)

    print(
        f"{source_label}: applied {int(applied_mask.sum()):,} {issue_col} scores "
        f"({appended:,} new candidates) ← {os.path.basename(path)}"
    )
    return df


def main():
    raw = find_raw_csv()
    if raw is None:
        print("ERROR: raw scores file not found. Tried:")
        for p in _RAW_CANDIDATES:
            print(f"  {p}")
        print("Place candidate_issue_scores.csv in data/raw/ and re-run.")
        return

    df = pd.read_csv(raw, dtype=str)
    print(f"Read {len(df):,} rows ← {os.path.basename(raw)}")

    df = df.rename(columns=COLUMN_MAP)

    score_cols = [v for k, v in COLUMN_MAP.items()
                  if k not in ("CAND_ID", "CAND_PTY_AFFILIATION") and v in df.columns]
    for col in score_cols:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # Preserve hand-researched flag and party through dedup groupby
    has_scored = "Scored" in df.columns
    has_party  = "cand_party" in df.columns
    if has_scored:
        scored_flag = df.groupby("cand_id")["Scored"].max().reset_index()
    if has_party:
        party_flag = df.groupby("cand_id")["cand_party"].first().reset_index()

    # Some candidates appear once per office with identical scores — average to deduplicate
    df = df.groupby("cand_id", as_index=False)[score_cols].mean()

    if has_scored:
        df = df.merge(scored_flag, on="cand_id", how="left")
    if has_party:
        df = df.merge(party_flag, on="cand_id", how="left")

    # imputed = True for rows whose scores came from Voteview DW-NOMINATE, not hand
    # research or source-specific scorecards (Planned Parenthood, GOA).
    df["imputed"] = False

    # Apply external Voteview scores to party-default candidates (Scored != 'Y')
    if os.path.exists(EXTERNAL):
        ext = pd.read_csv(EXTERNAL, dtype=str)
        ext_score_cols = [c for c in score_cols if c in ext.columns]
        for col in ext_score_cols:
            ext[col] = pd.to_numeric(ext[col], errors="coerce")
        existing_ids = set(df["cand_id"].dropna())
        df = df.merge(ext[["cand_id"] + ext_score_cols], on="cand_id",
                      how="outer", suffixes=("", "_ext"))
        hand_researched = df.get("Scored", pd.Series("N", index=df.index)).eq("Y")
        voteview_mask = pd.Series(False, index=df.index)
        applied = 0
        for col in ext_score_cols:
            ext_col = f"{col}_ext"
            if ext_col not in df.columns:
                continue
            mask = ~hand_researched & df[ext_col].notna()
            df.loc[mask, col] = df.loc[mask, ext_col]
            voteview_mask |= mask
            applied = max(applied, int(mask.sum()))
            df.drop(columns=[ext_col], inplace=True)
        df.loc[voteview_mask, "imputed"] = True
        new_cands = int((~df["cand_id"].isin(existing_ids) & df["cand_id"].notna()).sum())
        print(f"Applied external Voteview scores: {applied:,} non-researched candidates "
              f"({new_cands:,} new) ← {os.path.basename(EXTERNAL)}")

    df = apply_source_scorecard(
        df,
        PLANNED_PARENTHOOD,
        "abortion",
        "Planned Parenthood scorecard",
    )
    df = apply_source_scorecard(
        df,
        GOA,
        "gun_control",
        "GOA scorecard",
    )

    # Apply supplement — hand-researched scores override party defaults
    if os.path.exists(SUPPLEMENT):
        sup = pd.read_csv(SUPPLEMENT, dtype=str)
        if not sup.empty and "cand_id" in sup.columns:
            sup_score_cols = [c for c in score_cols if c in sup.columns]
            for col in sup_score_cols:
                sup[col] = pd.to_numeric(sup[col], errors="coerce")
            df = df.merge(sup[["cand_id"] + sup_score_cols], on="cand_id", how="left", suffixes=("", "_sup"))
            for col in sup_score_cols:
                sup_col = f"{col}_sup"
                if sup_col in df.columns:
                    df[col] = df[sup_col].combine_first(df[col])
                    df.drop(columns=[sup_col], inplace=True)
            n_applied = sup["cand_id"].nunique()
            print(f"Applied supplement scores for {n_applied:,} candidates ← {os.path.basename(SUPPLEMENT)}")

    # Palestine scores not present in source data
    df["palestine"] = pd.NA

    for col in ISSUE_COLS:
        if col not in df.columns:
            df[col] = pd.NA

    if "imputed" not in df.columns:
        df["imputed"] = False

    out = df[["cand_id"] + ISSUE_COLS + ["imputed"]]
    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    out.to_csv(OUT_CSV, index=False)
    print(f"Wrote {len(out):,} rows → {OUT_CSV}")

    for col in ISSUE_COLS:
        n = out[col].notna().sum()
        print(f"  {col}: {n:,} / {len(out):,} candidates scored")


if __name__ == "__main__":
    main()
