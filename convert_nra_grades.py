#!/usr/bin/env python3
"""Convert NRA letter grades to numeric scorecard columns.

The raw NRA grades are pro-gun-rights ratings. This output keeps that direct
score and also includes the inverted project-facing pro-gun-control score.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


BASE = Path(__file__).resolve().parent.parent
DEFAULT_IN = BASE / "data" / "raw" / "scorecards" / "gun_control" / "nra-grades.csv"
DEFAULT_OUT = BASE / "data" / "clean" / "scorecards" / "nra_grades_scored.csv"

GRADE_POINTS_0_4 = {
    "A+": 4.0,
    "A": 4.0,
    "AQ": 4.0,
    "A-": 3.7,
    "B+": 3.3,
    "B": 3.0,
    "B-": 2.7,
    "C+": 2.3,
    "C": 2.0,
    "C-": 1.7,
    "D+": 1.3,
    "D": 1.0,
    "D-": 0.7,
    "F+": 0.0,
    "F": 0.0,
    "F-": 0.0,
}


def normalize_grade(value: object) -> str | None:
    if pd.isna(value):
        return None
    grade = str(value).strip().upper().replace(" ", "")
    if not grade or grade == "?":
        return None
    return grade


def convert_grades(input_path: Path, output_path: Path) -> pd.DataFrame:
    scores = pd.read_csv(input_path, dtype=str, encoding="utf-8-sig")
    scores["grade_normalized"] = scores["grade"].map(normalize_grade)
    scores["grade_points_0_4"] = scores["grade_normalized"].map(GRADE_POINTS_0_4)
    scores["pro_gun_score_0_100"] = (scores["grade_points_0_4"] / 4.0 * 100).round(2)
    scores["gun_control_score_0_100"] = (100 - scores["pro_gun_score_0_100"]).round(2)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    scores.to_csv(output_path, index=False)
    return scores


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_IN)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    scores = convert_grades(args.input, args.out)
    scored = scores["grade_points_0_4"].notna()
    print(f"Wrote {len(scores):,} NRA grade rows -> {args.out}")
    print(f"  scored rows: {int(scored.sum()):,}")
    print(f"  unscored rows: {int((~scored).sum()):,}")
    print("  grade mapping:")
    for grade, points in GRADE_POINTS_0_4.items():
        print(f"    {grade}: {points:.1f} -> {points / 4.0 * 100:.1f}")


if __name__ == "__main__":
    main()
