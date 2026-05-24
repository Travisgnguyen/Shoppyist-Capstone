"""Shared cleaning utilities for the Shoppyist Political Grader pipeline."""

import csv
from dataclasses import dataclass
from pathlib import Path
import re
import pandas as pd
from rapidfuzz import process, fuzz


# Suffixes to strip when normalizing candidate names
_NAME_SUFFIXES = re.compile(
    r"\b(jr\.?|sr\.?|ii|iii|iv|phd|md|esq\.?)\b", re.IGNORECASE
)
_MIDDLE_INITIALS = re.compile(r"\b[a-z]\.\s*")  # strip "B. " style middle initials
_NICKNAMES = re.compile(r'"[^"]*"')              # strip quoted nicknames like "Rick"
_WHITESPACE = re.compile(r"\s{2,}")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class CompanyMatch:
    """Reviewable result from matching a raw employer/org string to a company."""

    matched_norm: str | None
    matched_company: str | None
    score: int | None
    method: str | None


COMPANY_MATCH_COLUMNS = [
    "normalized_employer",
    "company_match_method",
    "company_match_score",
]


def normalize_name(name: str) -> str:
    """Lowercase, strip titles/suffixes/middle-initials/nicknames, collapse whitespace."""
    if pd.isna(name):
        return ""
    name = str(name).strip().lower()
    name = _NICKNAMES.sub("", name)
    name = _NAME_SUFFIXES.sub("", name)
    name = _MIDDLE_INITIALS.sub("", name)
    name = _WHITESPACE.sub(" ", name).strip(" ,.")
    return name


def normalize_name_fec(name: str) -> str:
    """Normalize a FEC-format name (LAST, FIRST MIDDLE) to 'first last'.

    FEC stores names as 'LAST, FIRST [MIDDLE]'. This converts to the same
    'first last' order produced by normalize_name() for non-FEC sources so
    the two can be joined.
    """
    if pd.isna(name):
        return ""
    name = str(name).strip()
    if "," in name:
        last, _, rest = name.partition(",")
        name = f"{rest.strip()} {last.strip()}"
    return normalize_name(name)


def normalize_company(name: str) -> str:
    """Lowercase, strip common legal suffixes, collapse whitespace."""
    if pd.isna(name):
        return ""
    name = str(name).strip().lower()
    name = name.replace("’", "'")
    name = re.sub(r"\.com\b", "", name)
    name = name.replace(".", "")
    name = name.replace("'", "")
    name = re.sub(
        r"\b(inc|corp|llc|ltd|co|company|incorporated|corporation|group|holdings)\b",
        "",
        name,
    )
    name = _WHITESPACE.sub(" ", name).strip(" ,.")
    return name


def compact_company_key(name: str) -> str:
    """Return an alphanumeric key used for short-name safety checks."""
    return _NON_ALNUM.sub("", name or "")


def is_short_company_key(name: str, max_len: int = 3) -> bool:
    """True for company keys that should never receive fuzzy-only matches."""
    key = compact_company_key(name)
    return bool(key) and len(key) <= max_len


def should_fuzzy_match_company_query(query: str) -> bool:
    """
    Only fuzzy-match employer strings with enough signal.

    Four-character employer keys are especially risky against acronym companies:
    BCBS -> CBS, ABCO -> ABC/WABCO, KOFC -> KFC. Exact and alias matches still
    work for short strings; this only blocks fuzzy fallbacks.
    """
    return len(compact_company_key(query)) > 4


def build_company_lookup(companies: list[str]) -> dict[str, str]:
    """Map normalized company names to canonical display names."""
    lookup: dict[str, str] = {}
    for company in companies:
        normed = normalize_company(company)
        if normed and normed not in lookup:
            lookup[normed] = company
    return lookup


_ALIAS_TARGETS = {
    "walmart": ["walmart stores", "wal mart", "wal-mart"],
    "alphabet": ["google"],
    "amazon": ["amazoncom"],
    "cvs health": ["cvs"],
    "walgreens boots alliance": ["walgreens"],
    "the home depot": ["home depot"],
    "jpmorgan chase": ["jp morgan chase", "jpmorgan", "jp morgan"],
    "bank of america": ["bofa"],
    "mcdonalds": ["mcdonalds", "mcdonald"],
    "lowes": ["lowes"],
    "lowe’s": ["lowes"],
    "meta": ["facebook", "instagram"],
    "walt disney": ["disney"],
    "disney": ["walt disney"],
}


def build_company_alias_lookup(company_lookup: dict[str, str]) -> dict[str, str]:
    """
    Build alias_norm -> canonical_norm mappings for known high-value aliases.

    Aliases are only activated when their canonical target is present in the
    current company universe, so the same code works for the 60-company sandbox
    and future Fortune 1000 runs.
    """
    aliases: dict[str, str] = {}
    for target, target_aliases in _ALIAS_TARGETS.items():
        target_norm = normalize_company(target)
        if target_norm not in company_lookup:
            continue
        for alias in target_aliases:
            alias_norm = normalize_company(alias)
            if alias_norm and alias_norm not in company_lookup:
                aliases[alias_norm] = target_norm
    return aliases


def fuzzy_match_company_result(
    query: str,
    choices: list[str],
    company_lookup: dict[str, str],
    threshold: int = 85,
    exact_set: set[str] | None = None,
    fuzzy_choices: list[str] | None = None,
    alias_lookup: dict[str, str] | None = None,
) -> CompanyMatch:
    """Return a reviewable company match result above threshold, else no match."""
    normed = normalize_company(query)
    if not normed or not choices:
        return CompanyMatch(None, None, None, None)

    if exact_set and normed in exact_set:
        return CompanyMatch(normed, company_lookup[normed], 100, "exact")

    if alias_lookup and normed in alias_lookup:
        matched_norm = alias_lookup[normed]
        return CompanyMatch(matched_norm, company_lookup[matched_norm], 100, "alias")

    if not should_fuzzy_match_company_query(normed):
        return CompanyMatch(None, None, None, None)

    search_choices = fuzzy_choices if fuzzy_choices is not None else [
        choice for choice in choices if not is_short_company_key(choice)
    ]
    if not search_choices:
        return CompanyMatch(None, None, None, None)

    result = process.extractOne(
        normed,
        search_choices,
        scorer=fuzz.token_sort_ratio,
        score_cutoff=threshold,
        score_hint=threshold,
    )
    if not result:
        return CompanyMatch(None, None, None, None)
    matched_norm, score, _ = result
    return CompanyMatch(matched_norm, company_lookup[matched_norm], int(score), "fuzzy")


def fuzzy_match_company(
    query: str,
    choices: list[str],
    threshold: int = 85,
    exact_set: set[str] | None = None,
    company_lookup: dict[str, str] | None = None,
    fuzzy_choices: list[str] | None = None,
    alias_lookup: dict[str, str] | None = None,
) -> str | None:
    """Return the best matching company name above threshold, else None."""
    lookup = company_lookup or {choice: choice for choice in choices}
    result = fuzzy_match_company_result(
        query,
        choices,
        lookup,
        threshold=threshold,
        exact_set=exact_set,
        fuzzy_choices=fuzzy_choices,
        alias_lookup=alias_lookup,
    )
    return result.matched_norm


def dedup_contributions(df: pd.DataFrame) -> pd.DataFrame:
    """Drop duplicate FEC contributions (same donor/recipient/date/amount)."""
    subset = ["donor", "employer", "amount", "recipient_cmte_id", "date"]
    before = len(df)
    df = df.drop_duplicates(subset=[c for c in subset if c in df.columns])
    dropped = before - len(df)
    if dropped:
        print(f"  dedup_contributions: dropped {dropped} duplicate rows")
    return df


def validate_dates(df: pd.DataFrame, date_col: str = "date", min_year: int = 2000) -> pd.DataFrame:
    """Drop rows with missing dates or dates before min_year."""
    df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
    before = len(df)
    df = df[df[date_col].notna() & (df[date_col].dt.year >= min_year)]
    dropped = before - len(df)
    if dropped:
        print(f"  validate_dates: dropped {dropped} rows with bad/missing dates")
    return df


_CSUITE_PATTERN = re.compile(
    r"\b("
    r"chief\s+\w+\s+officer"       # Chief * Officer (CEO, CFO, COO, CTO, CIO, CMO…)
    r"|c[efot]o"                   # CEO, CFO, CTO, COO shorthand
    r"|cio|cmo|cso|cco|cpo|cro"   # other common C-suite abbreviations
    r"|president"
    r"|chairman|chairwoman|chairperson"
    r"|managing\s+director"
    r"|managing\s+partner"
    r"|general\s+partner"
    r"|founder|co-founder|cofounder"
    r"|owner|proprietor"
    r"|principal"
    r"|executive\s+director"
    r"|executive\s+vice\s+president"
    r"|partner"
    r")\b",
    re.IGNORECASE,
)


def flag_csuite(occupation: str | None) -> bool:
    """Return True if the occupation string matches a C-suite / executive title."""
    if not occupation or pd.isna(occupation):
        return False
    return bool(_CSUITE_PATTERN.search(str(occupation)))


def add_csuite_flag(df: pd.DataFrame, occupation_col: str = "occupation") -> pd.DataFrame:
    """Add an `is_csuite` boolean column based on the occupation field."""
    if occupation_col not in df.columns:
        return df
    df["is_csuite"] = df[occupation_col].map(flag_csuite)
    return df


def flag_null_issue_scores(df: pd.DataFrame, issue_cols: list[str]) -> pd.DataFrame:
    """Ensure missing issue scores stay NULL (NaN), not 0."""
    for col in issue_cols:
        if col in df.columns:
            # Re-cast so empty strings also become NaN
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


# ── New utilities for the v2 match pipeline ────────────────────────────────────

FTS_STOPWORDS: frozenset[str] = frozenset([
    "inc", "corp", "corporation", "co", "the", "llc", "ltd",
    "company", "holdings", "group",
])


def get_fuzzy_threshold(compact_len: int) -> int | None:
    """Return the WRatio threshold for a query with the given compact key length.

    Returns None when fuzzy matching should be disabled entirely (short / acronym risk).
    Thresholds tighten for shorter names to suppress substring-style false positives.
    """
    if compact_len <= 4:
        return None  # fuzzy disabled; only exact or alias
    if compact_len <= 6:
        return 92
    if compact_len <= 9:
        return 90
    return 85


def is_short_protected_canonical(normed: str, display: str = "") -> bool:
    """True if a canonical target should never be matched via fuzzy (only exact/alias).

    Covers two cases defined in the plan:
    - Normalized form has ≤4 alphanumeric characters (e.g. IBM→ibm, CBS→cbs, KFC→kfc, 3M→3m)
    - Display name is an all-caps letters-only acronym with no spaces and length ≤6
      (catches 5-6 char acronyms not caught by the 4-char compact key rule)
    """
    key = compact_company_key(normed)
    if len(key) <= 4:
        return True
    if display:
        clean = display.replace(".", "").replace(" ", "")
        if clean.isalpha() and clean == clean.upper() and len(clean) <= 6:
            return True
    return False


def load_alias_csv(
    path: Path,
    company_lookup: dict[str, str] | None = None,
) -> tuple[dict[str, str], set[tuple[str, str]]]:
    """Load company_aliases.csv.

    Returns:
        positive_aliases: normalized_employer → normalized_canonical
        negative_aliases: set of (normalized_employer, normalized_canonical) pairs
    """
    positive: dict[str, str] = {}
    negative: set[tuple[str, str]] = set()
    active_company_norms = set(company_lookup or {})
    if not path.exists():
        return positive, negative
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("active", "true").strip().lower() != "true":
                continue
            polarity = row.get("polarity", "positive").strip().lower()
            canonical_norm = normalize_company(row["canonical_company"])
            alias_norm = normalize_company(row["alias"])
            if not canonical_norm or not alias_norm:
                continue
            if active_company_norms and canonical_norm not in active_company_norms:
                continue
            if polarity == "positive":
                if alias_norm in positive and positive[alias_norm] != canonical_norm:
                    print(
                        "WARNING: duplicate active alias "
                        f"{alias_norm!r}; keeping {positive[alias_norm]!r}, "
                        f"ignoring {canonical_norm!r}"
                    )
                    continue
                positive[alias_norm] = canonical_norm
            elif polarity == "negative":
                negative.add((alias_norm, canonical_norm))
    return positive, negative


def load_override_csv(path: Path) -> dict[str, str | None]:
    """Load company_match_overrides.csv.

    Returns normalized_employer → canonical company name (or None for forced no-match).
    The returned canonical is the raw display name, not normalized.
    """
    overrides: dict[str, str | None] = {}
    if not path.exists():
        return overrides
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            emp = normalize_company(row.get("normalized_employer", ""))
            if not emp:
                continue
            company = row.get("matched_company", "").strip()
            overrides[emp] = company if company else None
    return overrides
