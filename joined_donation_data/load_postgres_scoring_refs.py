"""Load current pipeline reference inputs into Postgres for parity builds.

This script intentionally loads the current matched CSV artifacts into Postgres
so SQL scoring-input tables can be validated against the existing CSV pipeline
before the scoring outputs are changed.
"""

from __future__ import annotations

import argparse
import csv
import os
import subprocess
import tempfile
from pathlib import Path


BASE = Path(__file__).parent.parent
DATA = BASE / "data"
CLEAN = DATA / "clean"
DEFAULT_DBNAME = "postgresql://postgres:Hopkinson1@localhost:5432/Shoppyist"
DEFAULT_PSQL = "/opt/homebrew/opt/libpq/bin/psql"

JOINED_DONATIONS = CLEAN / "joined_donation_inputs.csv"
COMPANY_PAC_COMMITTEES = CLEAN / "company_pac_committees.csv"


def run_psql(psql: str, dbname: str, sql: str) -> None:
    subprocess.run(
        [psql, dbname, "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True,
    )


def copy_csv(psql: str, dbname: str, table: str, columns: list[str], path: Path) -> None:
    cols = ", ".join(columns)
    sql = (
        f"\\copy {table} ({cols}) FROM '{path}' "
        "WITH (FORMAT csv, HEADER true, NULL '')"
    )
    subprocess.run(
        [psql, dbname, "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True,
    )


def build_company_match_csv(source: Path) -> Path:
    """Write distinct employer->company matches for documentation and reuse."""
    required = [
        "normalized_employer",
        "matched_company",
        "company_match_method",
        "company_match_score",
    ]
    seen: set[tuple[str, str, str, str]] = set()
    out = Path(tempfile.NamedTemporaryFile(
        prefix="company_employer_matches_pg_",
        suffix=".csv",
        delete=False,
    ).name)

    with source.open(newline="", encoding="utf-8") as src, out.open(
        "w", newline="", encoding="utf-8"
    ) as dst:
        reader = csv.DictReader(src)
        missing = [col for col in required if col not in reader.fieldnames]
        if missing:
            raise ValueError(f"{source} missing columns: {missing}")
        writer = csv.DictWriter(dst, fieldnames=required)
        writer.writeheader()
        for row in reader:
            key = tuple((row.get(col) or "").strip() for col in required)
            if not key[0] or not key[1] or key in seen:
                continue
            seen.add(key)
            writer.writerow(dict(zip(required, key)))
    return out


def project_csv(source: Path, columns: list[str], prefix: str) -> Path:
    out = Path(tempfile.NamedTemporaryFile(
        prefix=prefix,
        suffix=".csv",
        delete=False,
    ).name)
    with source.open(newline="", encoding="utf-8") as src, out.open(
        "w", newline="", encoding="utf-8"
    ) as dst:
        reader = csv.DictReader(src)
        missing = [col for col in columns if col not in reader.fieldnames]
        if missing:
            raise ValueError(f"{source} missing columns: {missing}")
        writer = csv.DictWriter(dst, fieldnames=columns)
        writer.writeheader()
        for row in reader:
            writer.writerow({col: row.get(col, "") for col in columns})
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dbname", default=os.environ.get("DATABASE_URL", DEFAULT_DBNAME))
    parser.add_argument("--psql", default=DEFAULT_PSQL)
    parser.add_argument("--joined-donations", default=JOINED_DONATIONS)
    parser.add_argument("--company-pac-committees", default=COMPANY_PAC_COMMITTEES)
    args = parser.parse_args()

    donation_path = Path(args.joined_donations)
    pac_path = Path(args.company_pac_committees)
    if not donation_path.exists():
        raise FileNotFoundError(donation_path)
    if not pac_path.exists():
        raise FileNotFoundError(pac_path)

    setup_sql = """
CREATE SCHEMA IF NOT EXISTS shoppyist;

DROP TABLE IF EXISTS shoppyist.fec_contributions_pipeline_pg;
CREATE TABLE shoppyist.fec_contributions_pipeline_pg (
  source_row_id bigserial PRIMARY KEY,
  donor text,
  employer text,
  normalized_employer text,
  matched_company text,
  company_match_method text,
  company_match_score numeric,
  occupation text,
  amount numeric,
  recipient_cmte_id text,
  date date,
  cycle integer,
  is_csuite boolean
);

DROP TABLE IF EXISTS shoppyist.company_employer_matches_pg;
CREATE TABLE shoppyist.company_employer_matches_pg (
  normalized_employer text,
  matched_company text,
  company_match_method text,
  company_match_score numeric
);

DROP TABLE IF EXISTS shoppyist.company_pac_committees_pg;
CREATE TABLE shoppyist.company_pac_committees_pg (
  matched_company text,
  committee_id text,
  committee_name text,
  connected_org_name text,
  committee_type text,
  match_source text,
  match_method text,
  match_confidence numeric
);
"""
    run_psql(args.psql, args.dbname, setup_sql)

    donation_columns = [
        "donor",
        "employer",
        "normalized_employer",
        "matched_company",
        "company_match_method",
        "company_match_score",
        "occupation",
        "amount",
        "recipient_cmte_id",
        "date",
        "cycle",
        "is_csuite",
    ]
    projected_donations = project_csv(
        donation_path,
        donation_columns,
        "fec_contributions_pipeline_pg_",
    )
    try:
        copy_csv(
            args.psql,
            args.dbname,
            "shoppyist.fec_contributions_pipeline_pg",
            donation_columns,
            projected_donations,
        )
    finally:
        projected_donations.unlink(missing_ok=True)

    match_csv = build_company_match_csv(donation_path)
    try:
        copy_csv(
            args.psql,
            args.dbname,
            "shoppyist.company_employer_matches_pg",
            [
                "normalized_employer",
                "matched_company",
                "company_match_method",
                "company_match_score",
            ],
            match_csv,
        )
    finally:
        match_csv.unlink(missing_ok=True)

    pac_columns = [
        "matched_company",
        "committee_id",
        "committee_name",
        "connected_org_name",
        "committee_type",
        "match_source",
        "match_method",
        "match_confidence",
    ]
    projected_pac = project_csv(
        pac_path,
        pac_columns,
        "company_pac_committees_pg_",
    )
    try:
        copy_csv(
            args.psql,
            args.dbname,
            "shoppyist.company_pac_committees_pg",
            pac_columns,
            projected_pac,
        )
    finally:
        projected_pac.unlink(missing_ok=True)

    indexes_sql = """
CREATE INDEX fec_contrib_pipeline_cycle_idx ON shoppyist.fec_contributions_pipeline_pg (cycle);
CREATE INDEX fec_contrib_pipeline_cmte_idx ON shoppyist.fec_contributions_pipeline_pg (recipient_cmte_id);
CREATE INDEX fec_contrib_pipeline_company_idx ON shoppyist.fec_contributions_pipeline_pg (matched_company);
CREATE INDEX company_employer_matches_pg_norm_idx ON shoppyist.company_employer_matches_pg (normalized_employer);
CREATE INDEX company_pac_committees_pg_cmte_idx ON shoppyist.company_pac_committees_pg (committee_id);
ANALYZE shoppyist.fec_contributions_pipeline_pg;
ANALYZE shoppyist.company_employer_matches_pg;
ANALYZE shoppyist.company_pac_committees_pg;
"""
    run_psql(args.psql, args.dbname, indexes_sql)


if __name__ == "__main__":
    main()
