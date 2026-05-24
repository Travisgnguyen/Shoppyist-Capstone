"""
Derive company PAC committee IDs from the FEC committee master file.

Reads data/clean/committees.csv and fuzzy-matches committee names and connected
organization names against data/companies.txt. Writes a reviewable lookup used
by fetch_pac_spending.py.
"""

import argparse
import os

import pandas as pd

from clean_utils import (
    build_company_alias_lookup,
    build_company_lookup,
    fuzzy_match_company_result,
    is_short_company_key,
)

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
CLEAN = os.path.join(DATA_DIR, "clean")
COMPANIES_FILE = os.path.join(DATA_DIR, "companies.txt")
COMMITTEES_CSV = os.path.join(CLEAN, "committees.csv")
OUT_CSV = os.path.join(CLEAN, "company_pac_committees.csv")

PAC_COMMITTEE_TYPES = {"N", "Q"}
DEFAULT_THRESHOLD = 85


def load_companies(path: str) -> tuple[list[str], dict[str, str]]:
    with open(path) as f:
        companies = [line.strip() for line in f if line.strip()]
    lookup = build_company_lookup(companies)
    return list(lookup.keys()), lookup


def best_company_match(
    text: str,
    choices: list[str],
    lookup: dict[str, str],
    threshold: int = DEFAULT_THRESHOLD,
    exact_set: set[str] | None = None,
    fuzzy_choices: list[str] | None = None,
    alias_lookup: dict[str, str] | None = None,
) -> tuple[str | None, int | None, str | None]:
    result = fuzzy_match_company_result(
        text,
        choices,
        lookup,
        threshold=threshold,
        exact_set=exact_set,
        fuzzy_choices=fuzzy_choices,
        alias_lookup=alias_lookup,
    )
    return result.matched_company, result.score, result.method


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--companies", default=COMPANIES_FILE)
    parser.add_argument("--committees", default=COMMITTEES_CSV)
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    args = parser.parse_args()

    if not os.path.exists(args.committees):
        print(f"WARNING: {args.committees} not found — writing empty PAC lookup")
        df = pd.DataFrame(columns=[
            "matched_company", "committee_id", "committee_name",
            "connected_org_name", "committee_type", "match_source",
            "match_confidence",
        ])
        os.makedirs(CLEAN, exist_ok=True)
        df.to_csv(OUT_CSV, index=False)
        return

    choices, company_lookup = load_companies(args.companies)
    exact_set = set(choices)
    fuzzy_choices = [choice for choice in choices if not is_short_company_key(choice)]
    alias_lookup = build_company_alias_lookup(company_lookup)
    committees = pd.read_csv(args.committees, dtype=str)
    committees = committees[committees["committee_type"].isin(PAC_COMMITTEE_TYPES)].copy()

    rows = []
    for _, row in committees.iterrows():
        candidates = []
        for source_col in ("connected_org_name", "committee_name"):
            company, score, method = best_company_match(
                row.get(source_col), choices, company_lookup,
                threshold=args.threshold, exact_set=exact_set,
                fuzzy_choices=fuzzy_choices, alias_lookup=alias_lookup,
            )
            if company is not None and score is not None:
                candidates.append((score, source_col, company, method))
        if not candidates:
            continue
        score, source_col, company, method = max(candidates, key=lambda item: item[0])
        if score < args.threshold:
            continue
        rows.append({
            "matched_company": company,
            "committee_id": row.get("committee_id"),
            "committee_name": row.get("committee_name"),
            "connected_org_name": row.get("connected_org_name"),
            "committee_type": row.get("committee_type"),
            "match_source": source_col,
            "match_method": method,
            "match_confidence": score,
        })

    out_columns = [
        "matched_company", "committee_id", "committee_name",
        "connected_org_name", "committee_type", "match_source",
        "match_method", "match_confidence",
    ]
    if rows:
        out = (
            pd.DataFrame(rows, columns=out_columns)
            .sort_values(["matched_company", "match_confidence"], ascending=[True, False])
            .drop_duplicates(subset=["matched_company", "committee_id"])
        )
    else:
        out = pd.DataFrame(columns=out_columns)
    os.makedirs(CLEAN, exist_ok=True)
    out.to_csv(OUT_CSV, index=False)
    print(f"Wrote {len(out):,} derived company PAC committees → {OUT_CSV}")
    if not out.empty:
        print(f"  Companies matched: {out['matched_company'].nunique():,}")
        print(f"  Median match confidence: {out['match_confidence'].median():.0f}")


if __name__ == "__main__":
    main()
