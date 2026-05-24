"""Utilities for scraping and matching congressional scorecard rows."""

from __future__ import annotations

from dataclasses import dataclass
from io import StringIO
import json
from pathlib import Path
import re
from typing import Any, Iterable

from bs4 import BeautifulSoup
import pandas as pd
from rapidfuzz import fuzz, process
import requests

try:
    from clean_utils import normalize_name, normalize_name_fec
except ImportError:  # Allows import as scripts.scorecard_utils in tests.
    from .clean_utils import normalize_name, normalize_name_fec


DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_USER_AGENT = "Shoppyist research scraper/1.0"

STATE_ABBRS = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}

STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE",
    "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ",
    "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "district of columbia": "DC",
}

SCORECARD_COLUMNS = [
    "source",
    "source_url",
    "source_year",
    "congress",
    "raw_name",
    "raw_chamber",
    "raw_state",
    "raw_district",
    "raw_party",
    "raw_score",
    "raw_grade",
    "normalized_score_0_1",
    "abortion",
    "gun_control",
    "cand_id",
    "matched_name",
    "match_method",
    "match_confidence",
    "match_notes",
]


@dataclass(frozen=True)
class CandidateMatch:
    cand_id: str | None
    matched_name: str | None
    method: str | None
    confidence: float | None
    notes: str | None


def read_source_html(source_url: str, input_html: str | None = None) -> str:
    """Read scorecard HTML from a local file or fetch it from the web."""
    if input_html:
        return Path(input_html).read_text(encoding="utf-8")
    response = requests.get(
        source_url,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=60,
    )
    response.raise_for_status()
    return response.text


def html_tables(html: str) -> list[pd.DataFrame]:
    """Return all parseable HTML tables."""
    try:
        return pd.read_html(StringIO(html), flavor="lxml")
    except (ValueError, ImportError):
        return []


def embedded_json_objects(html: str) -> Iterable[Any]:
    """Yield JSON objects embedded in script tags."""
    soup = BeautifulSoup(html, "lxml")
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        text = text.strip()
        if not text:
            continue
        candidates = []
        if script.get("type") == "application/ld+json":
            candidates.append(text)
        if text.startswith("{") or text.startswith("["):
            candidates.append(text)
        for candidate in candidates:
            try:
                yield json.loads(candidate)
            except json.JSONDecodeError:
                continue


def flatten_json_records(obj: Any) -> list[dict[str, Any]]:
    """Collect dicts from nested JSON that look like scorecard records."""
    records: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            lowered = {str(k).lower(): v for k, v in value.items()}
            has_name = any(k in lowered for k in ("name", "member", "candidate", "legislator"))
            has_score = any(k in lowered for k in ("score", "rating", "grade", "lifetime_score"))
            if has_name and has_score:
                records.append(value)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(obj)
    return records


def records_from_html(html: str) -> list[pd.DataFrame]:
    """Extract likely scorecard data from tables and embedded JSON."""
    frames = html_tables(html)
    for obj in embedded_json_objects(html):
        records = flatten_json_records(obj)
        if records:
            frames.append(pd.DataFrame(records))
    return frames


def normalize_state(value: Any) -> str | None:
    if pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    upper = text.upper()
    if upper in STATE_ABBRS:
        return upper
    return STATE_NAMES.get(text.lower())


def normalize_chamber(value: Any) -> str | None:
    if pd.isna(value):
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text in {"h", "house", "representative", "representatives", "us house", "u.s. house"}:
        return "H"
    if text in {"s", "senate", "senator", "us senate", "u.s. senate"}:
        return "S"
    if "sen" in text:
        return "S"
    if "house" in text or "rep" in text:
        return "H"
    return None


def normalize_district(value: Any) -> str | None:
    if pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.lower() in {"at-large", "at large", "al"}:
        return "0"
    match = re.search(r"\d+", text)
    if match:
        return str(int(match.group(0)))
    return None


def normalize_scorecard_name(value: Any) -> str:
    if pd.isna(value):
        return ""
    text = str(value)
    text = re.sub(r"\b(rep\.?|representative|sen\.?|senator|hon\.?|the honorable)\b", "", text, flags=re.IGNORECASE)
    return normalize_name(text)


def first_last_initial_key(name_norm: str) -> tuple[str, str] | None:
    parts = [part for part in name_norm.split() if part]
    if len(parts) < 2:
        return None
    return parts[-1], parts[0][0]


def normalize_score(value: Any) -> float | None:
    """Normalize percent, 0-100, or 0-1 scores to a 0-1 float."""
    if pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"-?(?:\d+(?:\.\d+)?|\.\d+)", text.replace(",", ""))
    if not match:
        return None
    score = float(match.group(0))
    if score < 0:
        return None
    if "%" in text or score > 1:
        score /= 100.0
    return min(max(score, 0.0), 1.0)


GOA_GRADE_MAP = {
    "A+": 1.00,
    "A": 0.95,
    "A-": 0.90,
    "B+": 0.87,
    "B": 0.80,
    "B-": 0.73,
    "C+": 0.67,
    "C": 0.60,
    "C-": 0.50,
    "D+": 0.43,
    "D": 0.35,
    "D-": 0.25,
    "F": 0.00,
}


def normalize_goa_grade(value: Any) -> float | None:
    if pd.isna(value):
        return None
    text = str(value).strip().upper()
    text = re.sub(r"\s+", "", text)
    match = re.search(r"\b(A\+?|A-|B\+?|B-|C\+?|C-|D\+?|D-|F)\b", text)
    if not match:
        return None
    return GOA_GRADE_MAP.get(match.group(1))


def first_existing_column(df: pd.DataFrame, names: list[str]) -> str | None:
    norm_to_col = {str(col).strip().lower(): col for col in df.columns}
    for name in names:
        if name.lower() in norm_to_col:
            return norm_to_col[name.lower()]
    for col in df.columns:
        compact = re.sub(r"[^a-z0-9]+", "", str(col).lower())
        for name in names:
            if compact == re.sub(r"[^a-z0-9]+", "", name.lower()):
                return col
    return None


def standardize_scorecard_frames(
    frames: list[pd.DataFrame],
    *,
    source: str,
    source_url: str,
    issue: str,
    default_year: int | None = None,
) -> pd.DataFrame:
    """Convert source-specific frames into the shared scorecard schema."""
    rows: list[dict[str, Any]] = []
    for frame in frames:
        if frame.empty:
            continue
        df = frame.copy()
        df.columns = [str(c).strip() for c in df.columns]
        name_col = first_existing_column(
            df,
            ["name", "member", "member name", "candidate", "candidate name", "legislator"],
        )
        score_col = first_existing_column(df, ["score", "rating", "lifetime score", "current score"])
        grade_col = first_existing_column(df, ["grade", "rating grade"])
        if not name_col or (not score_col and not grade_col):
            continue

        chamber_col = first_existing_column(df, ["chamber", "office", "body"])
        state_col = first_existing_column(df, ["state", "st"])
        district_col = first_existing_column(df, ["district", "congressional district", "cd"])
        party_col = first_existing_column(df, ["party", "party affiliation"])
        year_col = first_existing_column(df, ["year", "scorecard year", "cycle"])
        congress_col = first_existing_column(df, ["congress", "session"])

        for _, item in df.iterrows():
            raw_name = item.get(name_col)
            raw_score = item.get(score_col) if score_col else None
            raw_grade = item.get(grade_col) if grade_col else None
            score = normalize_score(raw_score)
            if score is None and issue == "gun_control":
                score = normalize_goa_grade(raw_grade)
            if not raw_name or score is None:
                continue

            row = {col: pd.NA for col in SCORECARD_COLUMNS}
            row.update({
                "source": source,
                "source_url": source_url,
                "source_year": item.get(year_col) if year_col else default_year,
                "congress": item.get(congress_col) if congress_col else pd.NA,
                "raw_name": raw_name,
                "raw_chamber": item.get(chamber_col) if chamber_col else pd.NA,
                "raw_state": item.get(state_col) if state_col else pd.NA,
                "raw_district": item.get(district_col) if district_col else pd.NA,
                "raw_party": item.get(party_col) if party_col else pd.NA,
                "raw_score": raw_score,
                "raw_grade": raw_grade,
                "normalized_score_0_1": round(score, 4),
            })
            if issue == "abortion":
                row["abortion"] = round(score, 4)
            elif issue == "gun_control":
                row["gun_control"] = round(1.0 - score, 4)
            rows.append(row)

    out = pd.DataFrame(rows, columns=SCORECARD_COLUMNS)
    return out.drop_duplicates() if not out.empty else out


def load_candidates(path: str | Path) -> pd.DataFrame:
    candidates = pd.read_csv(path, dtype=str)
    candidates = candidates.copy()
    candidates["match_name_norm"] = candidates["cand_name"].map(normalize_name_fec)
    candidates["match_office"] = candidates["cand_office"].map(normalize_chamber)
    candidates["match_state"] = candidates["cand_office_state"].map(normalize_state)
    candidates["match_district"] = candidates["cand_office_district"].map(normalize_district)
    return candidates


def match_scorecard_row(row: pd.Series, candidates: pd.DataFrame, threshold: int = 92) -> CandidateMatch:
    raw_name = row.get("raw_name")
    name_norm = normalize_scorecard_name(raw_name)
    if not name_norm:
        return CandidateMatch(None, None, None, None, "missing name")

    chamber = normalize_chamber(row.get("raw_chamber"))
    state = normalize_state(row.get("raw_state"))
    district = normalize_district(row.get("raw_district"))

    pool = candidates
    filters = []
    if chamber:
        pool = pool[pool["match_office"].eq(chamber)]
        filters.append(f"chamber={chamber}")
    if state:
        pool = pool[pool["match_state"].eq(state)]
        filters.append(f"state={state}")
    if chamber == "H" and district is not None:
        pool = pool[pool["match_district"].eq(district)]
        filters.append(f"district={district}")

    if pool.empty:
        return CandidateMatch(None, None, None, None, f"no candidates after filters ({', '.join(filters)})")

    exact = pool[pool["match_name_norm"].eq(name_norm)]
    if len(exact) == 1:
        item = exact.iloc[0]
        return CandidateMatch(item["cand_id"], item["cand_name"], "exact", 100.0, None)
    if len(exact) > 1:
        ids = ", ".join(exact["cand_id"].head(5).tolist())
        return CandidateMatch(None, None, "ambiguous_exact", 100.0, f"multiple exact candidates: {ids}")

    source_key = first_last_initial_key(name_norm)
    if source_key:
        candidate_keys = pool["match_name_norm"].map(first_last_initial_key)
        initial_matches = pool[candidate_keys.map(lambda key: key == source_key)]
        if len(initial_matches) == 1:
            item = initial_matches.iloc[0]
            return CandidateMatch(item["cand_id"], item["cand_name"], "last_first_initial", 96.0, None)
        if len(initial_matches) > 1:
            ids = ", ".join(initial_matches["cand_id"].head(5).tolist())
            return CandidateMatch(None, None, "ambiguous_last_first_initial", 96.0, f"multiple candidates: {ids}")

    choices = pool["match_name_norm"].dropna().unique().tolist()
    if not choices:
        return CandidateMatch(None, None, None, None, "candidate pool has no names")

    result = process.extractOne(name_norm, choices, scorer=fuzz.token_sort_ratio, score_cutoff=threshold)
    if not result:
        return CandidateMatch(None, None, None, None, f"no fuzzy match >= {threshold}")

    matched_norm, score, _ = result
    tied = process.extract(name_norm, choices, scorer=fuzz.token_sort_ratio, score_cutoff=max(threshold, score - 2), limit=5)
    close_names = [name for name, close_score, _ in tied if name != matched_norm and abs(close_score - score) <= 2]
    if close_names:
        return CandidateMatch(None, None, "ambiguous_fuzzy", float(score), f"close fuzzy alternatives: {close_names[:3]}")

    matched = pool[pool["match_name_norm"].eq(matched_norm)]
    if len(matched) != 1:
        ids = ", ".join(matched["cand_id"].head(5).tolist())
        return CandidateMatch(None, None, "ambiguous_fuzzy", float(score), f"multiple candidates for fuzzy name: {ids}")

    item = matched.iloc[0]
    return CandidateMatch(item["cand_id"], item["cand_name"], "fuzzy", float(score), None)


def attach_candidate_matches(
    scores: pd.DataFrame,
    candidates_path: str | Path,
    threshold: int = 92,
) -> pd.DataFrame:
    if scores.empty:
        for col in SCORECARD_COLUMNS:
            if col not in scores.columns:
                scores[col] = pd.Series(dtype="object")
        return scores[SCORECARD_COLUMNS]

    candidates = load_candidates(candidates_path)
    matched_rows = []
    for _, row in scores.iterrows():
        match = match_scorecard_row(row, candidates, threshold=threshold)
        updated = row.to_dict()
        updated.update({
            "cand_id": match.cand_id,
            "matched_name": match.matched_name,
            "match_method": match.method,
            "match_confidence": match.confidence,
            "match_notes": match.notes,
        })
        matched_rows.append(updated)
    return pd.DataFrame(matched_rows, columns=SCORECARD_COLUMNS)


def write_scorecard_outputs(df: pd.DataFrame, raw_out: str | Path, review_out: str | Path) -> None:
    raw_path = Path(raw_out)
    review_path = Path(review_out)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    review_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(raw_path, index=False)
    review = df[df["cand_id"].isna() | df["match_notes"].notna()].copy()
    review.to_csv(review_path, index=False)
