"""
Build company issue scores for one election cycle only.

Unlike build_company_scores.py, this script does not apply cycle decay or blend
multiple cycles. A dollar in the selected year is weighted only by candidate
power:

    weighted_amount = amount * candidate_power

Usage:
    python3 scripts/build_company_scores_by_year.py --year 2018
    python3 scripts/build_company_scores_by_year.py --year 2020 --out data/clean/company_scores_2020.csv
"""

from __future__ import annotations

import argparse
import os

import pandas as pd


DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
CLEAN = os.path.join(DATA_DIR, "clean")
COMPANIES_FILE = os.path.join(DATA_DIR, "companies.txt")
JOINED_DONATIONS = os.path.join(CLEAN, "joined_donation_inputs.csv")
JOINED_PAC = os.path.join(CLEAN, "joined_pac_inputs.csv")
ISSUE_SCORES_CSV = os.path.join(CLEAN, "candidate_issue_scores.csv")

ISSUES = {
    "labor": "Pro-Union Score",
    "environment": "Pro-Env Score",
    "abortion": "Pro-Choice Score",
    "gun_control": "Pro-Gun Control Score",
}

COMPOSITE_SCORE_COL = "Political Axis Score"
COMPOSITE_LABEL_COL = "Political Axis Label"


def log_filter(step: str, n_before: int, n_after: int) -> None:
    dropped = n_before - n_after
    pct = dropped / n_before * 100 if n_before else 0.0
    print(f"[{step}] {n_before} rows -> {n_after} rows (dropped {dropped}, {pct:.1f}%)")


def load_companies(path: str) -> list[str]:
    with open(path) as f:
        return [line.strip() for line in f if line.strip()]


def safe_divide(numerator: float, denominator: float):
    if denominator == 0 or pd.isna(denominator):
        return pd.NA
    return numerator / denominator


def axis_label(score):
    if pd.isna(score):
        return pd.NA
    if score < 35:
        return "Right"
    if score < 45:
        return "Center-right"
    if score <= 55:
        return "Center"
    if score <= 65:
        return "Center-left"
    return "Left"


def score_confidence(coverage: float, total_rows: int) -> str:
    if pd.isna(coverage):
        return "low"
    if coverage >= 0.50 and total_rows >= 20:
        return "high"
    if coverage >= 0.20 and total_rows >= 10:
        return "medium"
    return "low"


def load_score_inputs(donation_path: str, pac_path: str | None) -> pd.DataFrame:
    donations = pd.read_csv(donation_path, dtype=str, low_memory=False)
    if "contribution_source" not in donations.columns:
        donations["contribution_source"] = "individual"
    donations["contribution_source"] = donations["contribution_source"].fillna("individual")
    print(f"[load] {len(donations):,} rows from {os.path.basename(donation_path)}")

    frames = [donations]
    if pac_path and os.path.exists(pac_path):
        pac = pd.read_csv(pac_path, dtype=str, low_memory=False)
        if not pac.empty:
            if "contribution_source" not in pac.columns:
                pac["contribution_source"] = "pac"
            pac["contribution_source"] = pac["contribution_source"].fillna("pac")
            frames.append(pac)
        print(f"[load] {len(pac):,} rows from {os.path.basename(pac_path)}")
    else:
        print("[load] PAC input not found; scoring individual donations only")

    combined = pd.concat(frames, ignore_index=True, sort=False)
    print(f"[load] {len(combined):,} combined scoring rows")
    return combined


def attach_fresh_issue_scores(rows: pd.DataFrame, issue_scores_path: str) -> pd.DataFrame:
    issue_cols = list(ISSUES.keys())
    if not os.path.exists(issue_scores_path) or "cand_id" not in rows.columns:
        return rows

    fresh = pd.read_csv(issue_scores_path, dtype=str)
    fresh_issue_cols = [c for c in issue_cols if c in fresh.columns]
    if not fresh_issue_cols:
        return rows

    for col in fresh_issue_cols:
        fresh[col] = pd.to_numeric(fresh[col], errors="coerce")
    rows = rows.drop(columns=[c for c in fresh_issue_cols if c in rows.columns])

    merge_cols = ["cand_id"] + fresh_issue_cols
    if "imputed" in fresh.columns:
        merge_cols.append("imputed")
    rows = rows.merge(fresh[merge_cols], on="cand_id", how="left")
    for col in fresh_issue_cols:
        rows[col] = pd.to_numeric(rows[col], errors="coerce")
    return rows


def build_year_scores(
    year: int,
    companies_path: str,
    donation_path: str,
    pac_path: str | None,
    issue_scores_path: str,
) -> pd.DataFrame:
    companies = load_companies(companies_path)
    donations = load_score_inputs(donation_path, pac_path)

    numeric_cols = ["amount", "cycle", "candidate_power", *ISSUES.keys()]
    for col in numeric_cols:
        if col in donations.columns:
            donations[col] = pd.to_numeric(donations[col], errors="coerce")

    n_before = len(donations)
    donations = donations[donations["cycle"].eq(year)].copy()
    log_filter(f"cycle == {year}", n_before, len(donations))

    n_before = len(donations)
    donations = donations[
        donations["matched_company"].notna()
        & donations["matched_company"].isin(companies)
    ].copy()
    log_filter("company_in_scope", n_before, len(donations))

    n_before = len(donations)
    donations = donations[
        donations["amount"].notna() & donations["amount"].gt(0)
    ].copy()
    log_filter("amount>0", n_before, len(donations))

    source_counts = donations["contribution_source"].value_counts(dropna=False)
    for source in ["individual", "pac"]:
        print(f"  {source} positive rows: {source_counts.get(source, 0):,}")

    if "candidate_power" not in donations.columns:
        donations["candidate_power"] = 1.0
    donations["candidate_power"] = donations["candidate_power"].fillna(1.0)
    donations["weighted_amount"] = donations["amount"] * donations["candidate_power"]

    donations = attach_fresh_issue_scores(donations, issue_scores_path)
    has_imputed_col = "imputed" in donations.columns

    rows = []
    for company in companies:
        company_rows = donations[donations["matched_company"].eq(company)]
        total_rows = len(company_rows)
        total_dollars = company_rows["amount"].sum() if total_rows else 0.0
        individual_rows = company_rows[company_rows["contribution_source"].eq("individual")]
        pac_rows = company_rows[company_rows["contribution_source"].eq("pac")]
        candidate_match_rate = (
            company_rows["cand_id"].notna().mean() if total_rows and "cand_id" in company_rows else pd.NA
        )

        out = {
            "Company": company,
            "score_year": year,
            "total_positive_donation_rows": total_rows,
            "total_positive_donation_dollars": total_dollars,
            "total_positive_individual_rows": len(individual_rows),
            "total_positive_individual_dollars": individual_rows["amount"].sum() if len(individual_rows) else 0.0,
            "total_positive_pac_rows": len(pac_rows),
            "total_positive_pac_dollars": pac_rows["amount"].sum() if len(pac_rows) else 0.0,
            "candidate_match_rate": candidate_match_rate,
        }

        for issue, score_col in ISSUES.items():
            scored = company_rows[
                company_rows[issue].notna() & company_rows["weighted_amount"].gt(0)
            ]
            dollars = scored["weighted_amount"].sum() if len(scored) else 0.0
            raw_score = safe_divide((scored["weighted_amount"] * scored[issue]).sum(), dollars)
            out[score_col] = float(raw_score) * 100 if pd.notna(raw_score) else pd.NA
            out[f"{issue}_scored_rows"] = len(scored)
            out[f"{issue}_scored_dollars"] = dollars
            out[f"{issue}_scored_coverage_rate"] = safe_divide(len(scored), total_rows)

            if has_imputed_col and len(scored) > 0:
                imputed_dollars = scored.loc[
                    scored["imputed"].astype(str).str.lower().eq("true"),
                    "weighted_amount",
                ].sum()
                out[f"{issue}_imputed_rate"] = safe_divide(imputed_dollars, dollars)
            else:
                out[f"{issue}_imputed_rate"] = pd.NA

        scored_any = company_rows[[*ISSUES.keys()]].notna().any(axis=1) if total_rows else pd.Series(dtype=bool)
        scored_dollars = company_rows.loc[scored_any, "amount"].sum() if total_rows else 0.0
        weighted_scored_dollars = company_rows.loc[scored_any, "weighted_amount"].sum() if total_rows else 0.0
        individual_scored = scored_any & company_rows["contribution_source"].eq("individual") if total_rows else pd.Series(dtype=bool)
        pac_scored = scored_any & company_rows["contribution_source"].eq("pac") if total_rows else pd.Series(dtype=bool)
        individual_scored_weighted = company_rows.loc[individual_scored, "weighted_amount"].sum() if total_rows else 0.0
        pac_scored_weighted = company_rows.loc[pac_scored, "weighted_amount"].sum() if total_rows else 0.0
        coverage = safe_divide(scored_dollars, total_dollars)

        out["scored_dollar_coverage"] = coverage
        out["individual_scored_rows"] = int(individual_scored.sum()) if total_rows else 0
        out["individual_scored_dollars"] = company_rows.loc[individual_scored, "amount"].sum() if total_rows else 0.0
        out["individual_weighted_scored_dollars"] = individual_scored_weighted
        out["pac_scored_rows"] = int(pac_scored.sum()) if total_rows else 0
        out["pac_scored_dollars"] = company_rows.loc[pac_scored, "amount"].sum() if total_rows else 0.0
        out["pac_weighted_scored_dollars"] = pac_scored_weighted
        out["pac_share_of_scored_dollars"] = safe_divide(pac_scored_weighted, weighted_scored_dollars)

        confidence = score_confidence(
            float(coverage) if pd.notna(coverage) else float("nan"),
            total_rows,
        )
        out["score_confidence"] = confidence
        out["score_is_reliable"] = confidence == "high"

        out["Pro-Life Score"] = (
            100 - out["Pro-Choice Score"] if pd.notna(out["Pro-Choice Score"]) else pd.NA
        )
        out["Pro-Gun Score"] = (
            100 - out["Pro-Gun Control Score"] if pd.notna(out["Pro-Gun Control Score"]) else pd.NA
        )

        issue_scores_and_weights = [
            (out["Pro-Union Score"], out["labor_scored_dollars"]),
            (out["Pro-Env Score"], out["environment_scored_dollars"]),
            (out["Pro-Choice Score"], out["abortion_scored_dollars"]),
            (out["Pro-Gun Control Score"], out["gun_control_scored_dollars"]),
        ]
        valid = [(s, w) for s, w in issue_scores_and_weights if pd.notna(s) and w > 0]
        medium_issues = sum(
            1 for issue in ISSUES
            if (
                pd.notna(out.get(f"{issue}_scored_dollars"))
                and out[f"{issue}_scored_dollars"] > 0
                and pd.notna(out.get(f"{issue}_scored_coverage_rate"))
                and float(out[f"{issue}_scored_coverage_rate"]) >= 0.20
                and out.get(f"{issue}_scored_rows", 0) >= 10
            )
        )
        if valid and medium_issues >= 2:
            total_w = sum(w for _, w in valid)
            composite = sum(s * w for s, w in valid) / total_w
        else:
            composite = pd.NA

        out[COMPOSITE_SCORE_COL] = composite
        out[COMPOSITE_LABEL_COL] = axis_label(composite)
        rows.append(out)

    score_cols = [
        "Pro-Union Score", "Pro-Env Score", "Pro-Choice Score",
        "Pro-Life Score", "Pro-Gun Score", "Pro-Gun Control Score",
        COMPOSITE_SCORE_COL, COMPOSITE_LABEL_COL,
    ]
    diag_cols = []
    for issue in ISSUES:
        diag_cols += [
            f"{issue}_scored_rows", f"{issue}_scored_dollars",
            f"{issue}_scored_coverage_rate", f"{issue}_imputed_rate",
        ]

    out_df = pd.DataFrame(rows)
    keep = [
        "Company", *score_cols, "score_year",
        "total_positive_donation_rows", "total_positive_donation_dollars",
        "total_positive_individual_rows", "total_positive_individual_dollars",
        "total_positive_pac_rows", "total_positive_pac_dollars",
        "candidate_match_rate", "scored_dollar_coverage", "score_confidence",
        "score_is_reliable", "individual_scored_rows", "individual_scored_dollars",
        "individual_weighted_scored_dollars", "pac_scored_rows", "pac_scored_dollars",
        "pac_weighted_scored_dollars", "pac_share_of_scored_dollars",
        *diag_cols,
    ]
    return out_df[[c for c in keep if c in out_df.columns]]


def default_out_path(year: int) -> str:
    return os.path.join(CLEAN, f"company_scores_{year}.csv")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--year", type=int, required=True, help="Single FEC cycle to score, e.g. 2018")
    parser.add_argument("--companies", default=COMPANIES_FILE, help="Path to companies list txt file")
    parser.add_argument("--donations", default=JOINED_DONATIONS, help="Path to joined donations CSV")
    parser.add_argument("--pac-input", default=JOINED_PAC, help="Path to joined PAC inputs CSV")
    parser.add_argument("--issue-scores", default=ISSUE_SCORES_CSV, help="Path to candidate issue scores CSV")
    parser.add_argument("--out", default=None, help="Output CSV path")
    args = parser.parse_args()

    out_path = args.out or default_out_path(args.year)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    scores = build_year_scores(
        year=args.year,
        companies_path=args.companies,
        donation_path=args.donations,
        pac_path=args.pac_input,
        issue_scores_path=args.issue_scores,
    )
    scores.to_csv(out_path, index=False)
    print(f"Wrote {len(scores):,} company score rows -> {out_path}")

    scored_companies = scores["Pro-Union Score"].notna().sum()
    print(f"  Companies with at least one labor score: {scored_companies:,} / {len(scores):,}")
    if "score_confidence" in scores.columns:
        conf = scores["score_confidence"].value_counts()
        for level in ["high", "medium", "low"]:
            print(f"  {level} confidence: {conf.get(level, 0)}")


if __name__ == "__main__":
    main()
