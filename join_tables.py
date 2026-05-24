"""
Join all cleaned data tables into the two final wide tables for scoring:
  - joined_donation_inputs.csv  (contributions → candidates → issue scores)
  - joined_lobbying_inputs.csv  (lobbying → company fuzzy-matched to contributions)

Also runs the full cleaning checklist from the plan:
  - Fuzzy-match company names across FEC and SOPR
  - Normalize candidate names
  - Flag NULL issue scores
  - Deduplicate contributions
  - Validate date ranges

Usage:
    python join_tables.py
"""

import os

import pandas as pd
from clean_utils import (
    add_csuite_flag,
    build_company_alias_lookup,
    build_company_lookup,
    dedup_contributions,
    flag_null_issue_scores,
    fuzzy_match_company,
    fuzzy_match_company_result,
    is_short_company_key,
    normalize_company,
    normalize_name,
    validate_dates,
)

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
CLEAN = os.path.join(DATA_DIR, "clean")
COMPANIES_FILE = os.path.join(DATA_DIR, "companies.txt")

ISSUE_COLS = ["abortion", "environment", "gun_control", "labor", "palestine"]
PAC_SCORING_CYCLES = {2018, 2020, 2022, 2024}


def log_filter(step: str, n_before: int, n_after: int) -> None:
    dropped = n_before - n_after
    pct = dropped / n_before * 100 if n_before else 0.0
    print(f"[{step}] {n_before} rows -> {n_after} rows (dropped {dropped}, {pct:.1f}%)")


def load(filename: str) -> pd.DataFrame:
    path = os.path.join(CLEAN, filename)
    if not os.path.exists(path):
        print(f"  WARNING: {path} not found — skipping")
        return pd.DataFrame()
    df = pd.read_csv(path, dtype=str, low_memory=False)
    print(f"  Loaded {len(df):,} rows ← {filename}")
    return df


def load_company_choices() -> tuple[list[str], dict[str, str]]:
    if not os.path.exists(COMPANIES_FILE):
        return [], {}
    with open(COMPANIES_FILE) as f:
        companies = [line.strip() for line in f if line.strip()]
    lookup = build_company_lookup(companies)
    return list(lookup.keys()), lookup


def add_matched_company_if_missing(contributions: pd.DataFrame) -> pd.DataFrame:
    """Backfill canonical company names for older contribution outputs."""
    has_complete_matches = (
        "matched_company" in contributions.columns
        and contributions["matched_company"].notna().all()
        and {"normalized_employer", "company_match_method", "company_match_score"}.issubset(
            contributions.columns
        )
    )
    if has_complete_matches:
        return contributions

    choices, lookup = load_company_choices()
    if not choices or "employer" not in contributions.columns:
        if "matched_company" not in contributions.columns:
            contributions["matched_company"] = pd.NA
        return contributions

    exact_set = set(choices)
    fuzzy_choices = [choice for choice in choices if not is_short_company_key(choice)]
    alias_lookup = build_company_alias_lookup(lookup)
    cache = {}

    def match_employer(employer: str):
        normed = normalize_company(employer)
        if normed not in cache:
            cache[normed] = fuzzy_match_company_result(
                normed,
                choices,
                lookup,
                threshold=85,
                exact_set=exact_set,
                fuzzy_choices=fuzzy_choices,
                alias_lookup=alias_lookup,
            )
        return cache[normed]

    if "matched_company" not in contributions.columns:
        contributions["matched_company"] = pd.NA
    if "normalized_employer" not in contributions.columns:
        contributions["normalized_employer"] = pd.NA
    if "company_match_method" not in contributions.columns:
        contributions["company_match_method"] = pd.NA
    if "company_match_score" not in contributions.columns:
        contributions["company_match_score"] = pd.NA

    needs_match = (
        contributions["matched_company"].isna()
        | contributions["company_match_method"].isna()
        | ~contributions["matched_company"].isin(set(lookup.values()))
    )
    results = contributions.loc[needs_match, "employer"].map(match_employer)
    contributions.loc[needs_match, "normalized_employer"] = (
        contributions.loc[needs_match, "employer"].map(normalize_company)
    )
    contributions.loc[needs_match, "matched_company"] = results.map(lambda result: result.matched_company)
    contributions.loc[needs_match, "company_match_method"] = results.map(lambda result: result.method)
    contributions.loc[needs_match, "company_match_score"] = results.map(lambda result: result.score)

    matched_pct = contributions["matched_company"].notna().mean() * 100
    print(f"  Canonical company coverage: {matched_pct:.1f}%")
    return contributions


# ---------------------------------------------------------------------------
# Donation inputs join
# ---------------------------------------------------------------------------

def build_candidate_mapping(
    candidates: pd.DataFrame,
    linkages: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build candidate details and committee→candidate mapping tables."""
    if candidates.empty:
        return (
            pd.DataFrame(columns=["cand_id"]),
            pd.DataFrame(columns=["recipient_cmte_id", "cand_id"]),
        )

    cand_cols = [
        "cand_id", "cand_name", "cand_office", "cand_party", "cand_pcc",
        "cand_election_year", "cand_office_state", "cand_office_district",
        "cand_ici", "cand_status",
    ]
    cand_cols = [c for c in cand_cols if c in candidates.columns]
    cand_info = candidates[cand_cols].drop_duplicates(subset=["cand_id"])

    mapping_frames = []
    if not linkages.empty and {"cand_id", "committee_id"}.issubset(linkages.columns):
        linkage_cols = [
            "cand_id", "committee_id", "committee_type",
            "committee_designation", "cand_election_year",
        ]
        linkage_cols = [c for c in linkage_cols if c in linkages.columns]
        linkage_map = linkages[linkage_cols].dropna(
            subset=["committee_id", "cand_id"]
        ).drop_duplicates()
        if "cand_election_year" in linkage_map.columns:
            linkage_map = linkage_map.rename(columns={
                "cand_election_year": "link_cand_election_year"
            })
        linkage_map["candidate_link_source"] = "candidate_committee_linkage"
        mapping_frames.append(linkage_map)

    if "cand_pcc" in candidates.columns:
        pcc_cols = ["cand_id", "cand_pcc"]
        if "cand_election_year" in candidates.columns:
            pcc_cols.append("cand_election_year")
        pcc_map = (
            candidates[pcc_cols]
            .dropna(subset=["cand_pcc", "cand_id"])
            .rename(columns={"cand_pcc": "committee_id"})
            .drop_duplicates()
        )
        if "cand_election_year" in pcc_map.columns:
            pcc_map = pcc_map.rename(columns={
                "cand_election_year": "link_cand_election_year"
            })
        pcc_map["committee_type"] = pd.NA
        pcc_map["committee_designation"] = pd.NA
        pcc_map["candidate_link_source"] = "candidate_master_pcc"
        mapping_frames.append(pcc_map)

    if not mapping_frames:
        return cand_info, pd.DataFrame(columns=["recipient_cmte_id", "cand_id"])

    cand_map = pd.concat(mapping_frames, ignore_index=True)
    cand_map["link_priority"] = cand_map["candidate_link_source"].map({
        "candidate_committee_linkage": 0,
        "candidate_master_pcc": 1,
    }).fillna(9)
    cand_map = (
        cand_map.sort_values("link_priority")
        .drop_duplicates(subset=["committee_id", "cand_id"])
        .drop(columns=["link_priority"])
        .rename(columns={"committee_id": "recipient_cmte_id"})
    )
    return cand_info, cand_map


def attach_issue_scores(rows: pd.DataFrame, issue_scores: pd.DataFrame) -> pd.DataFrame:
    if issue_scores.empty or "cand_id" not in issue_scores.columns:
        return rows

    issue_scores = flag_null_issue_scores(issue_scores, ISSUE_COLS)
    merge_cols = ["cand_id"] + [c for c in ISSUE_COLS if c in issue_scores.columns]
    if "imputed" in issue_scores.columns:
        merge_cols.append("imputed")
    return rows.merge(issue_scores[merge_cols], on="cand_id", how="left")


def ensure_columns(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    for col in columns:
        if col not in df.columns:
            df[col] = pd.NA
    return df

def build_donation_inputs() -> pd.DataFrame:
    contributions = load("fec_contributions.csv")
    candidates = load("candidates.csv")
    linkages = load("candidate_committee_linkages.csv")
    committee_master = load("committees.csv")
    issue_scores = load("candidate_issue_scores.csv")

    if contributions.empty:
        print("No contributions — cannot build donation inputs")
        return pd.DataFrame()

    # Clean contributions
    n_raw = len(contributions)
    contributions["amount"] = pd.to_numeric(contributions["amount"], errors="coerce")
    contributions = add_matched_company_if_missing(contributions)
    contributions = validate_dates(contributions, "date")
    contributions = dedup_contributions(contributions)
    if "is_csuite" not in contributions.columns:
        contributions = add_csuite_flag(contributions)
    contributions = contributions.reset_index(drop=True)
    contributions["_contribution_row_id"] = contributions.index
    contributions["contribution_source"] = "individual"
    log_filter("contributions_after_dedup", n_raw, len(contributions))

    # Join contributions → candidates through the FEC candidate-committee linkage
    # file first. Fall back to cand_pcc for projects that only have candidate
    # master data.
    if not candidates.empty:
        cand_info, cand_map = build_candidate_mapping(candidates, linkages)

        n_before = len(contributions)
        donations = contributions.merge(
            cand_map,
            on="recipient_cmte_id",
            how="left",
        )

        # Some committees are linked to multiple candidates/cycles. Keep one
        # candidate per original contribution to avoid double-counting money in
        # company scores. Prefer an exact contribution cycle match, then the
        # closest candidate election year, then the FEC linkage over cand_pcc.
        if "link_cand_election_year" in donations.columns:
            donations["_contribution_cycle"] = pd.to_numeric(donations["cycle"], errors="coerce")
            donations["_link_cycle"] = pd.to_numeric(
                donations["link_cand_election_year"], errors="coerce"
            )
            donations["_cycle_diff"] = (
                donations["_contribution_cycle"] - donations["_link_cycle"]
            ).abs()
        else:
            donations["_cycle_diff"] = pd.NA

        donations["_unmatched_candidate"] = donations["cand_id"].isna().astype(int)
        donations["_source_priority"] = donations["candidate_link_source"].map({
            "candidate_committee_linkage": 0,
            "candidate_master_pcc": 1,
        }).fillna(9)
        donations = (
            donations.sort_values(
                [
                    "_contribution_row_id", "_unmatched_candidate",
                    "_cycle_diff", "_source_priority",
                ],
                na_position="last",
            )
            .drop_duplicates(subset=["_contribution_row_id"], keep="first")
            .drop(columns=[
                "_unmatched_candidate", "_source_priority", "_cycle_diff",
                "_contribution_cycle", "_link_cycle",
            ], errors="ignore")
        )
        log_filter("dedup_by_contribution_row", len(contributions), len(donations))

        donations = donations.merge(cand_info, on="cand_id", how="left")

        if not committee_master.empty and "committee_id" in committee_master.columns:
            cmte_cols = [
                "committee_id", "committee_name", "committee_designation",
                "committee_type", "committee_party", "organization_type",
                "connected_org_name",
            ]
            cmte_cols = [c for c in cmte_cols if c in committee_master.columns]
            cmte_info = (
                committee_master[cmte_cols]
                .drop_duplicates(subset=["committee_id"])
                .rename(columns={
                    "committee_id": "recipient_cmte_id",
                    "committee_designation": "recipient_committee_designation",
                    "committee_type": "recipient_committee_type",
                    "committee_party": "recipient_committee_party",
                })
            )
            donations = donations.merge(cmte_info, on="recipient_cmte_id", how="left")
    else:
        donations = contributions.copy()
        donations["cand_id"] = pd.NA

    # Join → issue scores
    donations = attach_issue_scores(donations, issue_scores)

    matched_pct = donations["cand_id"].notna().mean() * 100 if len(donations) else 0
    issue_pct = donations[ISSUE_COLS[0]].notna().mean() * 100 if ISSUE_COLS[0] in donations else 0
    print(f"  Candidate match rate: {matched_pct:.1f}%")
    print(f"  Issue-score coverage: {issue_pct:.1f}%")

    print(f"  Donation inputs: {len(donations):,} rows")
    return donations.drop(columns=["_contribution_row_id"], errors="ignore")


# ---------------------------------------------------------------------------
# PAC inputs join
# ---------------------------------------------------------------------------

def build_pac_inputs() -> pd.DataFrame:
    pac = load("pac_spending.csv")
    candidates = load("candidates.csv")
    linkages = load("candidate_committee_linkages.csv")
    committee_master = load("committees.csv")
    issue_scores = load("candidate_issue_scores.csv")

    pac_columns = [
        "matched_company", "committee_id", "source_committee_id",
        "recipient_name", "recipient_cmte_id", "recipient_committee_id",
        "amount", "date", "cycle", "disbursement_description",
        "contribution_source", "cand_id",
    ]
    if pac.empty:
        print("No PAC spending — cannot build PAC inputs")
        return pd.DataFrame(columns=pac_columns)

    n_raw = len(pac)
    print(f"[pac load] {n_raw} rows from pac_spending.csv")

    pac["amount"] = pd.to_numeric(pac["amount"], errors="coerce")
    pac["cycle"] = pd.to_numeric(pac["cycle"], errors="coerce")
    pac = validate_dates(pac, "date")

    n_before = len(pac)
    pac = pac[
        pac["matched_company"].notna()
        & pac["amount"].notna()
        & pac["amount"].gt(0)
    ].copy()
    log_filter("pac positive matched dollars", n_before, len(pac))

    n_before = len(pac)
    pac = pac[pac["cycle"].isin(PAC_SCORING_CYCLES)].copy()
    cycle_label = "/".join(str(cycle) for cycle in sorted(PAC_SCORING_CYCLES))
    log_filter(f"pac cycle in {cycle_label}", n_before, len(pac))

    if "recipient_committee_id" not in pac.columns:
        pac["recipient_committee_id"] = pd.NA

    if "candidate_id" not in pac.columns:
        pac["candidate_id"] = pd.NA
    pac["_direct_cand_id"] = pac["candidate_id"].fillna("").replace("", pd.NA)

    n_before = len(pac)
    has_recipient_committee = pac["recipient_committee_id"].notna() & ~pac["recipient_committee_id"].fillna("").eq("")
    has_candidate = pac["_direct_cand_id"].notna()
    pac = pac[has_recipient_committee | has_candidate].copy()
    log_filter("pac has candidate_id or recipient_committee_id", n_before, len(pac))
    if pac.empty:
        pac["contribution_source"] = "pac"
        pac["recipient_cmte_id"] = pd.NA
        pac = ensure_columns(pac, pac_columns)
        print("  PAC inputs: 0 rows")
        return pac[pac_columns]

    pac = pac.reset_index(drop=True)
    pac["_pac_row_id"] = pac.index
    pac["contribution_source"] = "pac"
    pac["source_committee_id"] = pac.get("source_committee_id", pac.get("committee_id"))
    pac["recipient_cmte_id"] = pac["recipient_committee_id"]

    if not candidates.empty:
        cand_info, cand_map = build_candidate_mapping(candidates, linkages)
        n_before = len(pac)
        pac = pac.merge(cand_map, on="recipient_cmte_id", how="left")
        pac["cand_id"] = pac["cand_id"].fillna(pac["_direct_cand_id"])

        if "link_cand_election_year" in pac.columns:
            pac["_pac_cycle"] = pd.to_numeric(pac["cycle"], errors="coerce")
            pac["_link_cycle"] = pd.to_numeric(
                pac["link_cand_election_year"], errors="coerce"
            )
            pac["_cycle_diff"] = (pac["_pac_cycle"] - pac["_link_cycle"]).abs()
        else:
            pac["_cycle_diff"] = pd.NA

        pac["_unmatched_candidate"] = pac["cand_id"].isna().astype(int)
        pac["_source_priority"] = pac["candidate_link_source"].map({
            "candidate_committee_linkage": 0,
            "candidate_master_pcc": 1,
        }).fillna(9)
        pac = (
            pac.sort_values(
                [
                    "_pac_row_id", "_unmatched_candidate",
                    "_cycle_diff", "_source_priority",
                ],
                na_position="last",
            )
            .drop_duplicates(subset=["_pac_row_id"], keep="first")
            .drop(columns=[
                "_unmatched_candidate", "_source_priority", "_cycle_diff",
                "_pac_cycle", "_link_cycle",
            ], errors="ignore")
        )
        log_filter("pac dedup_by_disbursement_row", n_before, len(pac))

        n_before = len(pac)
        pac = pac[pac["cand_id"].notna()].copy()
        log_filter("pac candidate-linked", n_before, len(pac))
        pac = pac.merge(cand_info, on="cand_id", how="left")

        if not committee_master.empty and "committee_id" in committee_master.columns:
            cmte_cols = [
                "committee_id", "committee_name", "committee_designation",
                "committee_type", "committee_party", "organization_type",
                "connected_org_name",
            ]
            cmte_cols = [c for c in cmte_cols if c in committee_master.columns]
            cmte_info = (
                committee_master[cmte_cols]
                .drop_duplicates(subset=["committee_id"])
                .rename(columns={
                    "committee_id": "recipient_cmte_id",
                    "committee_designation": "recipient_committee_designation",
                    "committee_type": "recipient_committee_type",
                    "committee_party": "recipient_committee_party",
                })
            )
            pac = pac.merge(cmte_info, on="recipient_cmte_id", how="left")
    else:
        pac["cand_id"] = pd.NA
        pac = pac.iloc[0:0].copy()

    pac = attach_issue_scores(pac, issue_scores)

    if not pac.empty:
        scored_any = pac[[c for c in ISSUE_COLS if c in pac.columns]].notna().any(axis=1)
        print(
            f"  PAC issue-scored rows: {int(scored_any.sum()):,} / {len(pac):,}; "
            f"scored dollars: ${pac.loc[scored_any, 'amount'].sum():,.0f}"
        )
    print(f"  PAC inputs: {len(pac):,} rows")
    pac = ensure_columns(
        pac.drop(columns=["_pac_row_id", "_direct_cand_id"], errors="ignore"),
        pac_columns,
    )
    return pac


# ---------------------------------------------------------------------------
# Lobbying inputs join
# ---------------------------------------------------------------------------

def build_lobbying_inputs() -> pd.DataFrame:
    lobbying = load("lobbying_ld2.csv")
    contributions = load("fec_contributions.csv")

    if lobbying.empty:
        print("No lobbying data — cannot build lobbying inputs")
        return pd.DataFrame()

    lobbying["amount"] = pd.to_numeric(lobbying["amount"], errors="coerce")

    if not contributions.empty:
        contributions = add_matched_company_if_missing(contributions)
        company_col = "matched_company" if "matched_company" in contributions.columns else "employer"
        employers = contributions[company_col].dropna().unique().tolist()
        normalized_employers = build_company_lookup(employers)
        choices = list(normalized_employers.keys())
        exact_set_lobby = set(choices)
        fuzzy_choices = [choice for choice in choices if not is_short_company_key(choice)]
        alias_lookup = build_company_alias_lookup(normalized_employers)

        def match_registrant(name: str) -> str | None:
            normed = normalize_company(name)
            matched = fuzzy_match_company(
                normed,
                choices,
                threshold=85,
                exact_set=exact_set_lobby,
                company_lookup=normalized_employers,
                fuzzy_choices=fuzzy_choices,
                alias_lookup=alias_lookup,
            )
            if matched:
                return normalized_employers[matched]
            return None

        print("  Fuzzy-matching lobbying clients to canonical companies…")
        unique_clients = lobbying["client"].dropna().unique()
        match_cache = {c: match_registrant(c) for c in unique_clients}
        lobbying["matched_employer"] = lobbying["client"].map(match_cache)
        lobbying["matched_company_from_contributions"] = lobbying["matched_employer"]

        matched_pct = lobbying["matched_employer"].notna().mean() * 100
        print(f"  Matched {matched_pct:.1f}% of client names to canonical companies")
    else:
        lobbying["matched_employer"] = pd.NA

    print(f"  Lobbying inputs: {len(lobbying):,} rows")
    return lobbying


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    os.makedirs(CLEAN, exist_ok=True)

    print("Building donation inputs…")
    donations = build_donation_inputs()
    if not donations.empty:
        out = os.path.join(CLEAN, "joined_donation_inputs.csv")
        donations.to_csv(out, index=False)
        print(f"Wrote joined_donation_inputs.csv ({len(donations):,} rows)")

    print("\nBuilding PAC inputs…")
    pac = build_pac_inputs()
    out = os.path.join(CLEAN, "joined_pac_inputs.csv")
    pac.to_csv(out, index=False)
    print(f"Wrote joined_pac_inputs.csv ({len(pac):,} rows)")

    print("\nBuilding lobbying inputs…")
    lobbying = build_lobbying_inputs()
    if not lobbying.empty:
        out = os.path.join(CLEAN, "joined_lobbying_inputs.csv")
        lobbying.to_csv(out, index=False)
        print(f"Wrote joined_lobbying_inputs.csv ({len(lobbying):,} rows)")

    # Summary
    print("\n--- Final table summary ---")
    for fname in [
        "fec_contributions.csv", "candidates.csv", "candidate_committee_linkages.csv",
        "committees.csv", "company_pac_committees.csv", "pac_spending.csv",
        "lobbying_ld2.csv", "candidate_issue_scores.csv",
        "joined_donation_inputs.csv", "joined_pac_inputs.csv",
        "joined_lobbying_inputs.csv",
    ]:
        path = os.path.join(CLEAN, fname)
        if os.path.exists(path):
            df = pd.read_csv(path, nrows=0)
            n = sum(1 for _ in open(path)) - 1
            print(f"  ✓ {fname}: {n:,} rows, {len(df.columns)} cols")
        else:
            print(f"  ✗ {fname}: NOT FOUND")


if __name__ == "__main__":
    main()
