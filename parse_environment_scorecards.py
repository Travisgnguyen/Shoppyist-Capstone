#!/usr/bin/env python3
"""Parse LCV environment scorecard PDFs into candidate-cycle scores.

Input layout:
    data/raw/scorecards/environment/<cycle>/*.pdf

Output:
    data/clean/scorecards/environment_scores_long.csv
    data/clean/scorecards/environment_scorecard_rows_review.csv

The final long output uses the minimum practical scorecard columns:
    cand_id, issue, source, cycle, raw_score, normalized_score,
    score_direction, match_method, match_confidence, source_url, raw_file

Each cycle folder is expected to contain two annual LCV scorecards. Candidate
scores from both PDFs are averaged into one environment score per candidate per
cycle.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

try:
    from rapidfuzz import fuzz, process
except ImportError:  # pragma: no cover - requirements.txt includes rapidfuzz
    fuzz = None
    process = None


BASE = Path(__file__).resolve().parent.parent
DEFAULT_RAW_DIR = BASE / "data" / "raw" / "scorecards" / "environment"
DEFAULT_CANDIDATES = BASE / "data" / "clean" / "candidates.csv"
DEFAULT_OUT = BASE / "data" / "clean" / "scorecards" / "environment_scores_long.csv"
DEFAULT_REVIEW = BASE / "data" / "clean" / "scorecards" / "environment_scorecard_rows_review.csv"

ISSUE = "environment"
SOURCE = "lcv"
SCORE_DIRECTION = "higher_is_more_pro_environment"


@dataclass
class ParsedScore:
    raw_candidate_name: str
    raw_party: str | None
    raw_state: str | None
    raw_district: str | None
    raw_score: float
    raw_file: str
    cycle: int


def normalize_name(value: str | None) -> str:
    if not value:
        return ""
    value = value.lower()
    value = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", " ", value)
    value = re.sub(r"[^a-z0-9, ]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def display_to_last_first(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip()
    if "," in name:
        return name
    parts = name.split()
    if len(parts) < 2:
        return name
    return f"{parts[-1]}, {' '.join(parts[:-1])}"


def normalize_district(value: str | None) -> str:
    if value is None or pd.isna(value):
        return ""
    value = str(value).strip().upper()
    if value in {"", "AL", "00"}:
        return value
    if value.isdigit():
        return str(int(value))
    return value


def extract_text_with_pdftotext(path: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["pdftotext", "-layout", str(path), "-"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None
    return proc.stdout


def extract_text_with_pypdf(path: Path) -> str | None:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except ImportError:
            return None

    reader = PdfReader(str(path))
    parts = []
    for page in reader.pages:
        text = page.extract_text() or ""
        parts.append(text)
    return "\n".join(parts)


def extract_text_with_pdfplumber(path: Path) -> str | None:
    try:
        import pdfplumber  # type: ignore
    except ImportError:
        return None

    parts = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            parts.append(text)
    return "\n".join(parts)


def extract_pdf_text(path: Path) -> str:
    for extractor in (
        extract_text_with_pdftotext,
        extract_text_with_pypdf,
        extract_text_with_pdfplumber,
    ):
        text = extractor(path)
        if text and len(text.strip()) > 100:
            return text

    raise RuntimeError(
        "Could not extract PDF text. Install one extractor, then rerun:\n"
        "  brew install poppler\n"
        "or:\n"
        "  python3 -m pip install pypdf\n"
        "or:\n"
        "  python3 -m pip install pdfplumber"
    )


def clean_candidate_name(raw: str) -> str:
    raw = raw.replace("\u00a0", " ")
    raw = re.sub(r"\s+", " ", raw).strip(" -:\t")
    raw = re.sub(r"^(rep\.?|representative|sen\.?|senator)\s+", "", raw, flags=re.I)
    raw = re.sub(r"[*†‡]+", "", raw)
    raw = re.sub(r"\s+\b[a-z]\b$", "", raw)
    for _ in range(3):
        raw = re.sub(
            r"\b([A-Za-z])\s+([A-Za-z]{2,})",
            lambda match: match.group(1) + match.group(2),
            raw,
        )
    return raw.strip()


STATE_HEADERS = {
    "ALABAMA": "AL",
    "ALASKA": "AK",
    "AMERICAN SAMOA": "AS",
    "ARIZONA": "AZ",
    "ARKANSAS": "AR",
    "CALIFORNIA": "CA",
    "COLORADO": "CO",
    "CONNECTICUT": "CT",
    "DELAWARE": "DE",
    "DISTRICT OF COLUMBIA": "DC",
    "FLORIDA": "FL",
    "GEORGIA": "GA",
    "GUAM": "GU",
    "HAWAII": "HI",
    "IDAHO": "ID",
    "ILLINOIS": "IL",
    "INDIANA": "IN",
    "IOWA": "IA",
    "KANSAS": "KS",
    "KENTUCKY": "KY",
    "LOUISIANA": "LA",
    "MAINE": "ME",
    "MARYLAND": "MD",
    "MASSACHUSETTS": "MA",
    "MICHIGAN": "MI",
    "MINNESOTA": "MN",
    "MISSISSIPPI": "MS",
    "MISSOURI": "MO",
    "MONTANA": "MT",
    "NEBRASKA": "NE",
    "NEVADA": "NV",
    "NEW HAMPSHIRE": "NH",
    "NEW JERSEY": "NJ",
    "NEW MEXICO": "NM",
    "NEW YORK": "NY",
    "NORTH CAROLINA": "NC",
    "NORTH DAKOTA": "ND",
    "NORTHERN MARIANA ISLANDS": "MP",
    "OHIO": "OH",
    "OKLAHOMA": "OK",
    "OREGON": "OR",
    "PENNSYLVANIA": "PA",
    "PUERTO RICO": "PR",
    "RHODE ISLAND": "RI",
    "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD",
    "TENNESSEE": "TN",
    "TEXAS": "TX",
    "UTAH": "UT",
    "VERMONT": "VT",
    "VIRGIN ISLANDS": "VI",
    "VIRGINIA": "VA",
    "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV",
    "WISCONSIN": "WI",
    "WYOMING": "WY",
}
STATE_HEADERS_NORMALIZED = {
    re.sub(r"[^A-Z]", "", name): abbr for name, abbr in STATE_HEADERS.items()
}


def iter_lcv_table_lines(text: str) -> list[str]:
    """Return normalized lines, joining names split from party/score rows."""
    lines = []
    pending = ""
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        if re.sub(r"[^A-Z]", "", line.upper()) in STATE_HEADERS_NORMALIZED:
            if pending:
                lines.append(pending)
                pending = ""
            lines.append(line)
            continue
        if pending:
            line = f"{pending} {line}"
            pending = ""
        if (
            not re.search(r"\d", line)
            and not line.isupper()
            and re.match(r"^(?:\d{1,2}\s+)?[A-Z][A-Za-zÀ-ÿ.'’,-]+(?:\s+[A-Za-zÀ-ÿ.'’,-]+){0,3}\s*$", line)
        ):
            pending = line
            continue
        lines.append(line)
    return lines


def parse_score_lines(text: str, raw_file: Path, cycle: int) -> list[ParsedScore]:
    """Parse common LCV scorecard text table layouts.

    The LCV PDFs vary by year, so this uses several conservative row patterns
    and keeps only rows with a 0-100 score.
    """
    patterns = [
        # LAST, FIRST D-CA-12 100%
        re.compile(
            r"^(?P<name>[A-Z][A-Za-z.'\- ]+,\s*[A-Z][A-Za-z.'\- ]+)\s+"
            r"(?P<party>[DRI])[-\s]?(?P<state>[A-Z]{2})(?:[-\s]?(?P<district>AL|\d{1,2}))?\s+"
            r"(?P<score>\d{1,3})(?:\s*%)?$"
        ),
        # First Last D-CA-12 100%
        re.compile(
            r"^(?P<name>[A-Z][A-Za-z.'\- ]{3,})\s+"
            r"(?P<party>[DRI])[-\s]?(?P<state>[A-Z]{2})(?:[-\s]?(?P<district>AL|\d{1,2}))?\s+"
            r"(?P<score>\d{1,3})(?:\s*%)?$"
        ),
        # First Last (D-CA-12) 100%
        re.compile(
            r"^(?P<name>[A-Z][A-Za-z.'\- ]{3,})\s+\("
            r"(?P<party>[DRI])[-\s]?(?P<state>[A-Z]{2})(?:[-\s]?(?P<district>AL|\d{1,2}))?\)\s+"
            r"(?P<score>\d{1,3})(?:\s*%)?$"
        ),
        # First Last CA-12 D 100%
        re.compile(
            r"^(?P<name>[A-Z][A-Za-z.'\- ]{3,})\s+"
            r"(?P<state>[A-Z]{2})(?:[-\s]?(?P<district>AL|\d{1,2}))?\s+"
            r"(?P<party>[DRI])\s+(?P<score>\d{1,3})(?:\s*%)?$"
        ),
    ]

    lcv_table_patterns = [
        # House rows: 26 Brownley j D 100 98 97 ...
        re.compile(
            r"^(?P<district>\d{1,2}|AL)\s+"
            r"(?P<name>[A-ZÀ-Ý][A-Za-zÀ-ÿ.'’,-]+(?:\s+[A-Za-zÀ-ÿ.'’,-]+){0,5})\s+"
            r"(?:[a-z]\s+)?(?P<party>[DRI])\s+(?P<score>\d{1,3}|N\s*/?A|N/A)\b"
        ),
        # Older House rows: 1 Bonner (r) 20 8 9 ...
        re.compile(
            r"^(?P<district>\d{1,2}|AL)\s+"
            r"(?P<name>.+?)\s+\((?P<party>[DRI])\s*\)\s+(?P<score>\d{1,3}|N\s*/?\s*A|N/A)\b",
            flags=re.I,
        ),
        # Senate rows: Jones D 79 N/A 79 ...
        re.compile(
            r"^(?P<name>[A-ZÀ-Ý][A-Za-zÀ-ÿ.'’,-]+(?:\s+[A-Za-zÀ-ÿ.'’,-]+){0,5})\s+"
            r"(?:[a-z]\s+|\*\s*)?(?P<party>[DRI])\s+(?P<score>\d{1,3}|N\s*/?A|N/A)\b"
        ),
        # Older Senate rows: Sessions, J. (R) 4 11 7 ...
        re.compile(
            r"^(?P<name>.+?)\s+\((?P<party>[DRI])\s*\)\s+(?P<score>\d{1,3}|N\s*/?\s*A|N/A)\b",
            flags=re.I,
        ),
    ]

    rows: list[ParsedScore] = []
    seen = set()
    current_state: str | None = None
    in_score_table = False
    for line in iter_lcv_table_lines(text):
        if not line:
            continue
        if "LCV SCORES" in line:
            in_score_table = True
            continue
        state_key = line.upper()
        state_key_normalized = re.sub(r"[^A-Z]", "", state_key)
        if in_score_table and state_key_normalized in STATE_HEADERS_NORMALIZED:
            current_state = STATE_HEADERS_NORMALIZED[state_key_normalized]
            continue
        if len(line) < 8:
            continue
        if not in_score_table:
            continue
        if re.search(r"\b(vote|scorecard|league|lcv|lifetime|session|average)\b", line, flags=re.I):
            continue

        lcv_match = None
        for pattern in lcv_table_patterns:
            lcv_match = pattern.match(line)
            if lcv_match:
                break
        if lcv_match and current_state:
            score_text = re.sub(r"\s+", "", lcv_match.group("score")).upper()
            if score_text not in {"N/A", "NA"}:
                score = int(score_text)
                if 0 <= score <= 100:
                    name = clean_candidate_name(lcv_match.group("name"))
                    key = (
                        normalize_name(name),
                        lcv_match.groupdict().get("party"),
                        current_state,
                        normalize_district(lcv_match.groupdict().get("district")),
                        score,
                        str(raw_file),
                    )
                    if key not in seen:
                        seen.add(key)
                        rows.append(
                            ParsedScore(
                                raw_candidate_name=name,
                                raw_party=lcv_match.groupdict().get("party"),
                                raw_state=current_state,
                                raw_district=normalize_district(lcv_match.groupdict().get("district")),
                                raw_score=float(score),
                                raw_file=str(raw_file),
                                cycle=cycle,
                            )
                        )
            continue

        for pattern in patterns:
            match = pattern.match(line)
            if not match:
                continue
            score = int(match.group("score"))
            if not 0 <= score <= 100:
                continue
            name = clean_candidate_name(match.group("name"))
            if len(name.split()) < 2 and "," not in name:
                continue
            key = (
                normalize_name(name),
                match.groupdict().get("party"),
                match.groupdict().get("state"),
                normalize_district(match.groupdict().get("district")),
                score,
                str(raw_file),
            )
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                ParsedScore(
                    raw_candidate_name=name,
                    raw_party=match.groupdict().get("party"),
                    raw_state=match.groupdict().get("state"),
                    raw_district=normalize_district(match.groupdict().get("district")),
                    raw_score=float(score),
                    raw_file=str(raw_file),
                    cycle=cycle,
                )
            )
            break
    return rows


def load_candidate_lookup(path: Path) -> pd.DataFrame:
    candidates = pd.read_csv(path, dtype=str)
    for col in [
        "cand_id",
        "cand_name",
        "cand_party",
        "cand_office_state",
        "cand_office_district",
        "cand_office",
    ]:
        if col not in candidates.columns:
            candidates[col] = ""

    candidates["_norm_fec"] = candidates["cand_name"].map(normalize_name)
    candidates["_norm_display"] = candidates["cand_name"].map(
        lambda value: normalize_name(" ".join(str(value).split(", ")[::-1])) if "," in str(value) else normalize_name(value)
    )
    candidates["_district_norm"] = candidates["cand_office_district"].map(normalize_district)
    candidates["_last_norm"] = candidates["cand_name"].map(
        lambda value: normalize_name(str(value).split(",", 1)[0])
    )
    return candidates


def match_candidate(row: ParsedScore, candidates: pd.DataFrame, fuzzy_threshold: int) -> dict:
    raw_norm = normalize_name(row.raw_candidate_name)
    raw_last_first = normalize_name(display_to_last_first(row.raw_candidate_name))
    raw_last = normalize_name(row.raw_candidate_name.split(",", 1)[0].split()[0])
    pool = candidates.copy()

    office = "H" if row.raw_district else "S"
    office_pool = pool[pool["cand_office"].fillna("").str.upper().eq(office)]
    if not office_pool.empty:
        pool = office_pool
    if row.raw_state:
        state_pool = pool[pool["cand_office_state"].fillna("").str.upper().eq(row.raw_state)]
        if not state_pool.empty:
            pool = state_pool
    if row.raw_district:
        district_pool = pool[pool["_district_norm"].eq(row.raw_district)]
        if not district_pool.empty:
            pool = district_pool
    if row.raw_party:
        party_map = {"D": "DEM", "R": "REP", "I": "IND"}
        party_key = row.raw_party.upper()
        party = party_map.get(party_key, party_key)
        party_pool = pool[pool["cand_party"].fillna("").str.upper().eq(party)]
        if not party_pool.empty:
            pool = party_pool

    exact = pool[
        pool["_norm_fec"].isin({raw_norm, raw_last_first})
        | pool["_norm_display"].eq(raw_norm)
    ]
    if not exact.empty:
        best = exact.iloc[0]
        return {
            "cand_id": best["cand_id"],
            "match_method": "name_state_district_exact",
            "match_confidence": 100,
        }

    last_exact = pool[pool["_last_norm"].eq(raw_last)]
    if len(last_exact) == 1:
        best = last_exact.iloc[0]
        return {
            "cand_id": best["cand_id"],
            "match_method": "office_state_district_party_last_name_unique",
            "match_confidence": 96,
        }

    if process is None:
        return {"cand_id": pd.NA, "match_method": "unmatched", "match_confidence": 0}

    choices = {}
    for idx, cand in pool.iterrows():
        choices[f"{cand['_norm_display']}|{idx}"] = idx
        choices[f"{cand['_norm_fec']}|{idx}"] = idx

    result = process.extractOne(raw_norm, choices.keys(), scorer=fuzz.token_sort_ratio)
    if result and result[1] >= fuzzy_threshold:
        idx = choices[result[0]]
        return {
            "cand_id": pool.loc[idx, "cand_id"],
            "match_method": "name_state_district_fuzzy",
            "match_confidence": int(result[1]),
        }

    return {"cand_id": pd.NA, "match_method": "unmatched", "match_confidence": int(result[1]) if result else 0}


def build_scores(raw_dir: Path, candidates_path: Path, fuzzy_threshold: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    candidates = load_candidate_lookup(candidates_path)
    parsed_rows: list[dict] = []

    for cycle_dir in sorted(path for path in raw_dir.iterdir() if path.is_dir()):
        if not cycle_dir.name.isdigit():
            continue
        cycle = int(cycle_dir.name)
        pdfs = sorted(cycle_dir.glob("*.pdf"))
        if not pdfs:
            print(f"[{cycle}] no PDFs found")
            continue

        for pdf in pdfs:
            print(f"[{cycle}] parsing {pdf.name}")
            text = extract_pdf_text(pdf)
            scores = parse_score_lines(text, pdf, cycle)
            print(f"  parsed {len(scores):,} candidate-score rows")
            for score in scores:
                match = match_candidate(score, candidates, fuzzy_threshold)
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
    if review.empty:
        columns = [
            "cand_id", "issue", "source", "cycle", "raw_score", "normalized_score",
            "score_direction", "match_method", "match_confidence", "source_url",
            "raw_file", "raw_candidate_name", "raw_party", "raw_state", "raw_district",
        ]
        return pd.DataFrame(columns=columns[:11]), pd.DataFrame(columns=columns)

    matched = review[review["cand_id"].notna()].copy()
    if matched.empty:
        output = pd.DataFrame(columns=[
            "cand_id", "issue", "source", "cycle", "raw_score", "normalized_score",
            "score_direction", "match_method", "match_confidence", "source_url", "raw_file",
        ])
        return output, review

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

    output_cols = [
        "cand_id", "issue", "source", "cycle", "raw_score", "normalized_score",
        "score_direction", "match_method", "match_confidence", "source_url", "raw_file",
    ]
    return grouped[output_cols].sort_values(["cycle", "cand_id"]), review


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

    print(f"Wrote {len(scores):,} averaged environment scores -> {args.out}")
    print(f"Wrote {len(review):,} parsed/review rows -> {args.review_out}")
    if not review.empty:
        matched = review["cand_id"].notna().sum()
        print(f"Matched parsed rows: {matched:,} / {len(review):,}")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
