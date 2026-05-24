"""
Fetch SOPR LD-2 lobbying filings from the Senate LDA API, filtered by client name.

Queries the LDA API once per company per year using the client_name parameter,
then fuzzy-matches returned client names to confirm they belong to our target
companies (filtering out false positives like "Apple Bank" when querying "Apple").

Writes lobbying_ld2.csv. Use --append to add rows without overwriting existing data.

Usage:
    python fetch_sopr_lobbying.py [--years 2020,2021,...,2024]
    python fetch_sopr_lobbying.py [--companies PATH]
    python fetch_sopr_lobbying.py --query-names "Meta Platforms,Walt Disney" --append
"""

import argparse
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
from tqdm import tqdm

from clean_utils import fuzzy_match_company, normalize_company

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
OUT_CSV = os.path.join(DATA_DIR, "clean", "lobbying_ld2.csv")
COMPANIES_FILE = os.path.join(DATA_DIR, "companies.txt")

LDA_URL = "https://lda.senate.gov/api/v1/filings/"
PAGE_SIZE = 25
SLEEP_BETWEEN = 1.5   # polite baseline between requests
MAX_RETRIES = 5       # retries on 429
DEFAULT_WORKERS = 5   # concurrent threads for API calls
TARGET_YEARS = list(range(2020, 2025))
FUZZY_THRESHOLD = 85

ALL_ISSUE_CODES = {
    "ACC": None, "ADV": None, "AER": None, "AGR": None, "ALC": None,
    "ANI": None, "APP": None, "ART": None, "AUT": None, "AVI": None,
    "BAN": None, "BNK": None, "BUD": None, "CAW": "environment",
    "CDT": None, "CHM": None, "CIV": None, "CLM": "environment",
    "CMO": None, "COM": None, "CON": None, "CPT": None, "CSP": None,
    "DEF": None, "DIS": None, "DOC": None, "ECN": None, "EDU": None,
    "EMP": "labor", "ENE": "environment", "ENV": "environment",
    "FAM": None, "FIN": None, "FIR": "gun_control", "FOO": None,
    "FOR": None, "FUE": None, "GAM": None, "GOV": None, "HCR": None,
    "HOM": None, "HOU": None, "IMM": None, "IND": None, "INS": None,
    "INT": None, "LAW": None, "LBR": "labor", "LND": None, "MAN": None,
    "MAR": None, "MED": None, "MIA": None, "MON": None, "NAT": None,
    "NRG": "environment", "PHA": None, "POS": None, "POV": None,
    "REL": None, "RES": None, "RET": None, "ROD": None, "SCI": None,
    "SMB": None, "SPO": None, "TAX": None, "TEC": None, "TOB": None,
    "TOR": None, "TRA": None, "TRD": None, "TRS": None, "UNM": "labor",
    "URB": None, "UTI": None, "VET": None, "VOT": None, "WAS": None,
    "WEL": None,
}

AMBIGUOUS_CODES = {code for code, cat in ALL_ISSUE_CODES.items() if cat is None}


def load_companies(path: str) -> tuple[list[str], dict[str, str]]:
    """Load company names and return (names, normalized→canonical mapping)."""
    with open(path) as f:
        names = [line.strip() for line in f if line.strip()]
    normalized = {normalize_company(n): n for n in names}
    print(f"Loaded {len(names)} companies from {os.path.basename(path)}")
    return names, normalized


def load_aliases(path: str) -> dict[str, str]:
    """Load alias file: canonical_name=lda_search_term, one per line.
    Returns {lda_search_term: canonical_name}."""
    aliases = {}
    if not os.path.exists(path):
        return aliases
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                canonical, _, search_term = line.partition("=")
                aliases[search_term.strip()] = canonical.strip()
    print(f"Loaded {len(aliases)} aliases from {os.path.basename(path)}")
    return aliases


def fetch_page(company: str, year: int, page: int) -> dict:
    params = {"client_name": company, "filing_year": year, "page": page, "page_size": PAGE_SIZE}
    for attempt in range(MAX_RETRIES):
        resp = requests.get(LDA_URL, params=params, timeout=60)
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", 10 * (attempt + 1)))
            tqdm.write(f"    Rate limited — waiting {wait}s (attempt {attempt + 1}/{MAX_RETRIES})")
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError(f"Failed after {MAX_RETRIES} retries for {company} {year} page {page}")


def parse_filing(filing: dict, matched_company: str) -> list[dict]:
    """One row per issue code per filing."""
    registrant = (filing.get("registrant") or {}).get("name", "")
    client = (filing.get("client") or {}).get("name", "")
    amount_raw = filing.get("income") or filing.get("expenses")
    try:
        amount = float(amount_raw) if amount_raw else None
    except (ValueError, TypeError):
        amount = None

    period = filing.get("filing_period_display", "")
    year = filing.get("filing_year")

    activities = filing.get("lobbying_activities") or []
    if not activities:
        return [{
            "registrant": registrant,
            "client": client,
            "matched_company": matched_company,
            "amount": amount,
            "lobbying_issue_code": None,
            "policy_category": None,
            "ambiguous_flag": False,
            "period": period,
            "year": year,
        }]

    rows = []
    for issue in activities:
        code = (issue.get("general_issue_code") or "").upper()
        rows.append({
            "registrant": registrant,
            "client": client,
            "matched_company": matched_company,
            "amount": amount,
            "lobbying_issue_code": code,
            "policy_category": ALL_ISSUE_CODES.get(code),
            "ambiguous_flag": code in AMBIGUOUS_CODES,
            "period": period,
            "year": year,
        })
    return rows


def fetch_company_year(company: str, year: int, normalized_lookup: dict[str, str]) -> list[dict]:
    """Fetch all pages for one company+year, fuzzy-filter false positives."""
    all_rows = []
    normalized_choices = list(normalized_lookup.keys())

    try:
        first = fetch_page(company, year, page=1)
    except Exception as e:
        tqdm.write(f"    WARNING: {company} {year} page 1 failed: {e}")
        return []

    count = first.get("count", 0)
    if count == 0:
        return []

    total_pages = (count + PAGE_SIZE - 1) // PAGE_SIZE

    for page in range(1, total_pages + 1):
        try:
            data = first if page == 1 else fetch_page(company, year, page)
        except Exception as e:
            tqdm.write(f"    WARNING: {company} {year} page {page} failed: {e}")
            time.sleep(SLEEP_BETWEEN)
            continue

        for filing in data.get("results", []):
            client_name = (filing.get("client") or {}).get("name", "")
            # Fuzzy-verify this client actually belongs to our target company
            norm_client = normalize_company(client_name)
            matched = fuzzy_match_company(norm_client, normalized_choices, threshold=FUZZY_THRESHOLD)
            if matched is None:
                continue
            canonical = normalized_lookup[matched]
            all_rows.extend(parse_filing(filing, canonical))

        time.sleep(SLEEP_BETWEEN)

    return all_rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", default=",".join(str(y) for y in TARGET_YEARS))
    parser.add_argument("--companies", default=COMPANIES_FILE)
    parser.add_argument(
        "--aliases",
        default=os.path.join(DATA_DIR, "lobbying_aliases.txt"),
        help="File mapping canonical names to LDA search terms (canonical=search_term)",
    )
    parser.add_argument(
        "--append", action="store_true",
        help="Append new rows to existing lobbying_ld2.csv instead of overwriting",
    )
    parser.add_argument(
        "--workers", type=int, default=DEFAULT_WORKERS,
        help=f"Concurrent API request threads (default: {DEFAULT_WORKERS})",
    )
    args = parser.parse_args()

    years = [int(y.strip()) for y in args.years.split(",")]
    companies, normalized_lookup = load_companies(args.companies)

    # Load aliases and add their search terms + canonical mappings
    aliases = load_aliases(args.aliases)
    # Add alias canonical names to the normalized lookup so fuzzy matching works
    for search_term, canonical in aliases.items():
        normalized_lookup[normalize_company(search_term)] = canonical
        normalized_lookup[normalize_company(canonical)] = canonical

    # Build the full list of (search_term, canonical) pairs to query
    # Regular companies use their own name as the search term
    already_aliased = set(aliases.values())
    query_list = [(c, c) for c in companies if c not in already_aliased]
    # Aliases use the LDA search term to query, map back to canonical
    query_list += [(search_term, canonical) for search_term, canonical in aliases.items()]

    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)

    # Build all (search_term, canonical, year) jobs
    jobs = [
        (search_term, canonical, year)
        for search_term, canonical in query_list
        for year in years
    ]

    all_rows = []
    company_row_counts: dict[str, int] = {}

    def _fetch_job(job: tuple[str, str, int]) -> tuple[str, list[dict]]:
        search_term, canonical, year = job
        rows = fetch_company_year(search_term, year, normalized_lookup)
        for row in rows:
            row["matched_company"] = canonical
        return canonical, rows

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_fetch_job, job): job for job in jobs}
        for future in tqdm(as_completed(futures), total=len(futures), desc="Lobbying API"):
            canonical, rows = future.result()
            all_rows.extend(rows)
            company_row_counts[canonical] = company_row_counts.get(canonical, 0) + len(rows)

    for canonical, count in sorted(company_row_counts.items()):
        if count:
            print(f"  {canonical}: {count:,} activity rows")

    df = pd.DataFrame(all_rows)
    if df.empty:
        print("No lobbying data fetched.")
        return

    df["amount_valid"] = df["amount"].notna()

    if args.append and os.path.exists(OUT_CSV):
        existing = pd.read_csv(OUT_CSV)
        df = pd.concat([existing, df], ignore_index=True)
        print(f"Appended to existing {len(existing):,} rows.")

    df.to_csv(OUT_CSV, index=False)
    print(f"\nWrote {len(df):,} lobbying activity rows → {OUT_CSV}")
    print(f"  Companies with data: {df['matched_company'].nunique()}")
    print(f"  Ambiguous issue codes: {df['ambiguous_flag'].sum():,}")


if __name__ == "__main__":
    main()
