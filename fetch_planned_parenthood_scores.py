"""
Fetch Planned Parenthood Action Fund congressional scorecard scores.

Output:
    data/raw/planned_parenthood_scores.csv

The output preserves raw source fields and adds a matched FEC cand_id when the
scorecard row can be matched to data/clean/candidates.csv.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
import requests

from scorecard_utils import (
    DATA_DIR,
    SCORECARD_COLUMNS,
    attach_candidate_matches,
    read_source_html,
    records_from_html,
    standardize_scorecard_frames,
    write_scorecard_outputs,
)


DEFAULT_URL = "https://www.plannedparenthoodaction.org/congressional-scorecard"
RAW_OUT = DATA_DIR / "raw" / "planned_parenthood_scores.csv"
REVIEW_OUT = DATA_DIR / "clean" / "planned_parenthood_score_matches_review.csv"
CANDIDATES = DATA_DIR / "clean" / "candidates.csv"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-url", default=DEFAULT_URL)
    parser.add_argument("--input-html", help="Optional local HTML file for repeatable/offline parsing.")
    parser.add_argument("--out", default=str(RAW_OUT))
    parser.add_argument("--review-out", default=str(REVIEW_OUT))
    parser.add_argument("--candidates", default=str(CANDIDATES))
    parser.add_argument("--year", type=int, help="Default scorecard year when the source does not expose one.")
    parser.add_argument("--fuzzy-threshold", type=int, default=92)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        html = read_source_html(args.source_url, input_html=args.input_html)
        frames = records_from_html(html)
        scores = standardize_scorecard_frames(
            frames,
            source="planned_parenthood_action_fund",
            source_url=args.source_url,
            issue="abortion",
            default_year=args.year,
        )
    except requests.RequestException as exc:
        print(f"WARNING: could not fetch Planned Parenthood scorecard: {exc}")
        scores = pd.DataFrame(columns=SCORECARD_COLUMNS)

    if scores.empty:
        print("WARNING: no Planned Parenthood scorecard rows were parsed.")
        print("The page may be JavaScript-rendered or its structure may have changed.")
        scores = pd.DataFrame(columns=SCORECARD_COLUMNS)
    else:
        scores = attach_candidate_matches(scores, args.candidates, threshold=args.fuzzy_threshold)

    write_scorecard_outputs(scores, args.out, args.review_out)
    matched = int(scores["cand_id"].notna().sum()) if "cand_id" in scores else 0
    print(f"Wrote {len(scores):,} Planned Parenthood rows -> {Path(args.out)}")
    print(f"  matched candidates: {matched:,} / {len(scores):,}")
    print(f"  review rows: {len(scores) - matched:,} -> {Path(args.review_out)}")


if __name__ == "__main__":
    main()
