#!/usr/bin/env python3
"""Parse AFL-CIO labor scorecard workbooks into candidate-cycle scores.

Input layout:
    data/raw/scorecards/labor/<cycle>/*.xlsx

Output:
    data/clean/scorecards/labor_scores_long.csv
    data/clean/scorecards/labor_scorecard_rows_review.csv

Each cycle folder contains annual House and Senate scorecards. Scores from all
workbooks in a cycle are averaged into one labor score per candidate per cycle.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

try:
    from parse_environment_scorecards import (
        clean_candidate_name,
        display_to_last_first,
        load_candidate_lookup,
        match_candidate,
        normalize_district,
    )
except ImportError:
    sys.path.append(str(Path(__file__).resolve().parent))
    from parse_environment_scorecards import (  # type: ignore
        clean_candidate_name,
        display_to_last_first,
        load_candidate_lookup,
        match_candidate,
        normalize_district,
    )


BASE = Path(__file__).resolve().parent.parent
DEFAULT_RAW_DIR = BASE / "data" / "raw" / "scorecards" / "labor"
DEFAULT_CANDIDATES = BASE / "data" / "clean" / "candidates.csv"
DEFAULT_OUT = BASE / "data" / "clean" / "scorecards" / "labor_scores_long.csv"
DEFAULT_REVIEW = BASE / "data" / "clean" / "scorecards" / "labor_scorecard_rows_review.csv"

ISSUE = "labor"
SOURCE = "afl_cio"
SCORE_DIRECTION = "higher_is_more_pro_union"


@dataclass
class ParsedScore:
    raw_candidate_name: str
    raw_party: str | None
    raw_state: str | None
    raw_district: str | None
    raw_score: float
    raw_file: str
    cycle: int


def parse_percent(value: object) -> float | None:
    if pd.isna(value):
        return None
    text = str(value).strip()
    if not text or text == "%":
        return None
    match = re.search(r"-?(?:\d+(?:\.\d+)?|\.\d+)", text.replace(",", ""))
    if not match:
        return None
    score = float(match.group(0))
    if 0 <= score <= 1 and "%" not in text:
        score *= 100.0
    if 0 <= score <= 100:
        return score
    return None


def normalize_party(value: object) -> str | None:
    if pd.isna(value):
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text.startswith("D"):
        return "D"
    if text.startswith("R"):
        return "R"
    if text.startswith("I"):
        return "I"
    return None


def infer_chamber(path: Path, row: pd.Series) -> str | None:
    name = path.name.lower()
    if "house" in name:
        return "H"
    if "senate" in name:
        return "S"
    district = row.get("District")
    if district is not None and not pd.isna(district):
        return "H"
    return None


def normalize_labor_district(value: object) -> str:
    district = normalize_district(value)
    if district == "0":
        return "00"
    return district


def parse_workbook(path: Path, cycle: int) -> list[ParsedScore]:
    try:
        frame = pd.read_excel(path, sheet_name=0, dtype=object)
    except ImportError as exc:
        raise RuntimeError("Reading .xlsx files requires openpyxl in the active Python environment") from exc

    frame.columns = [str(col).strip() for col in frame.columns]
    required = {"Name", "State", "Party", "Score"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path} is missing required columns: {sorted(missing)}")

    rows: list[ParsedScore] = []
    for _, item in frame.iterrows():
        raw_name = item.get("Name")
        score = parse_percent(item.get("Score"))
        if pd.isna(raw_name) or score is None:
            continue

        chamber = infer_chamber(path, item)
        raw_district = normalize_labor_district(item.get("District")) if chamber == "H" else ""
        rows.append(
            ParsedScore(
                raw_candidate_name=clean_candidate_name(str(raw_name)),
                raw_party=normalize_party(item.get("Party")),
                raw_state=str(item.get("State")).strip().upper() if not pd.isna(item.get("State")) else None,
                raw_district=raw_district,
                raw_score=score,
                raw_file=str(path),
                cycle=cycle,
            )
        )
    return rows


def match_labor_candidate(row: ParsedScore, candidates: pd.DataFrame, fuzzy_threshold: int) -> dict:
    match = match_candidate(row, candidates, fuzzy_threshold)
    if match.get("cand_id") is not pd.NA and pd.notna(match.get("cand_id")):
        return match
    if "," in row.raw_candidate_name:
        return match

    retry = ParsedScore(
        raw_candidate_name=display_to_last_first(row.raw_candidate_name),
        raw_party=row.raw_party,
        raw_state=row.raw_state,
        raw_district=row.raw_district,
        raw_score=row.raw_score,
        raw_file=row.raw_file,
        cycle=row.cycle,
    )
    retry_match = match_candidate(retry, candidates, fuzzy_threshold)
    if retry_match.get("cand_id") is not pd.NA and pd.notna(retry_match.get("cand_id")):
        retry_match["match_method"] = f"last_first_retry_{retry_match['match_method']}"
        return retry_match
    return match


def build_scores(raw_dir: Path, candidates_path: Path, fuzzy_threshold: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    candidates = load_candidate_lookup(candidates_path)
    parsed_rows: list[dict] = []

    for cycle_dir in sorted(path for path in raw_dir.iterdir() if path.is_dir()):
        if not cycle_dir.name.isdigit():
            continue
        cycle = int(cycle_dir.name)
        workbooks = sorted(cycle_dir.glob("*.xlsx"))
        if not workbooks:
            print(f"[{cycle}] no workbooks found")
            continue

        for workbook in workbooks:
            print(f"[{cycle}] parsing {workbook.name}")
            scores = parse_workbook(workbook, cycle)
            print(f"  parsed {len(scores):,} candidate-score rows")
            for score in scores:
                match = match_labor_candidate(score, candidates, fuzzy_threshold)
                parsed_rows.append({
                    **score.__dict__,
                    **match,
                    "issue": ISSUE,
                    "source": SOURCE,
                    "source_url": "",
                    "score_direction": SCORE_DIRECTION,
                    "normalized_score": score.raw_score / 100.0,
                })

    review = pd.DataFrame(parsed_rows)
    columns = [
        "cand_id", "issue", "source", "cycle", "raw_score", "normalized_score",
        "score_direction", "match_method", "match_confidence", "source_url",
        "raw_file", "raw_candidate_name", "raw_party", "raw_state", "raw_district",
    ]
    if review.empty:
        return pd.DataFrame(columns=columns[:11]), pd.DataFrame(columns=columns)

    matched = review[review["cand_id"].notna()].copy()
    if matched.empty:
        return pd.DataFrame(columns=columns[:11]), review

    grouped = matched.groupby(["cand_id", "cycle"], as_index=False).agg(
        raw_score=("raw_score", "mean"),
        normalized_score=("normalized_score", "mean"),
        match_confidence=("match_confidence", "min"),
        raw_file=("raw_file", lambda values: ";".join(sorted(set(values)))),
        source_url=("source_url", lambda values: ";".join(sorted(set(v for v in values if v)))),
        match_method=("match_method", lambda values: ";".join(sorted(set(values)))),
    )
    grouped["issue"] = ISSUE
    grouped["source"] = f"{SOURCE}_average"
    grouped["score_direction"] = SCORE_DIRECTION
    grouped["raw_score"] = grouped["raw_score"].round(2)
    grouped["normalized_score"] = grouped["normalized_score"].round(4)

    output_cols = columns[:11]
    return grouped[output_cols].sort_values(["cycle", "cand_id"]), review[columns]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--review-out", type=Path, default=DEFAULT_REVIEW)
    parser.add_argument("--fuzzy-threshold", type=int, default=92)
    args = parser.parse_args()

    if not args.raw_dir.exists():
        raise FileNotFoundError(args.raw_dir)
    if not args.candidates.exists():
        raise FileNotFoundError(args.candidates)

    scores, review = build_scores(args.raw_dir, args.candidates, args.fuzzy_threshold)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    scores.to_csv(args.out, index=False)
    review.to_csv(args.review_out, index=False)

    print(f"Wrote {len(scores):,} averaged labor scores -> {args.out}")
    print(f"Wrote {len(review):,} parsed/review rows -> {args.review_out}")
    if not review.empty:
        matched = review["cand_id"].notna().sum()
        print(f"Matched parsed rows: {matched:,} / {len(review):,}")


if __name__ == "__main__":
    main()
