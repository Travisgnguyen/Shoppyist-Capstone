#!/usr/bin/env python3
"""Import local FEC bulk files into Postgres raw tables.

This script uses the `psql` command-line client and client-side `\\copy`, so the
Postgres server does not need filesystem access to the raw files.

Examples:
    createdb shoppyist
    python3 scripts/import_fec_to_postgres.py --dbname shoppyist --cycles 2018 --types itcont cn ccl cm pas2 oth
    python3 scripts/import_fec_to_postgres.py --dbname "$DATABASE_URL" --cycles 2018 2020 2022 2024

Then build clean tables:
    psql -d shoppyist -v ON_ERROR_STOP=1 -f sql/postgres/002_fec_clean_tables.sql
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path


BASE = Path(__file__).resolve().parent.parent
RAW_FEC = BASE / "data" / "raw" / "fec"
SQL_DIR = BASE / "sql" / "postgres"
EXTRACT_DIR = BASE / "data" / "cache" / "postgres_extract"
LOAD_SQL_DIR = BASE / "data" / "cache" / "postgres_import_sql"
NORMALIZED_DIR = BASE / "data" / "cache" / "postgres_normalized"


@dataclass(frozen=True)
class FecFileSpec:
    file_type: str
    raw_table: str
    stage_table: str
    stems: tuple[str, ...]
    columns: tuple[str, ...]


SPECS: dict[str, FecFileSpec] = {
    "itcont": FecFileSpec(
        file_type="itcont",
        raw_table="shoppyist.fec_itcont_raw",
        stage_table="shoppyist.fec_itcont_stage",
        stems=("itcont", "indiv"),
        columns=(
            "cmte_id", "amndt_ind", "rpt_tp", "transaction_pgi", "image_num",
            "transaction_tp", "entity_tp", "name", "city", "state", "zip_code",
            "employer", "occupation", "transaction_dt", "transaction_amt",
            "other_id", "tran_id", "file_num", "memo_cd", "memo_text", "sub_id",
        ),
    ),
    "pas2": FecFileSpec(
        file_type="pas2",
        raw_table="shoppyist.fec_pas2_raw",
        stage_table="shoppyist.fec_pas2_stage",
        stems=("itpas2", "pas2"),
        columns=(
            "cmte_id", "amndt_ind", "rpt_tp", "transaction_pgi", "image_num",
            "transaction_tp", "entity_tp", "name", "city", "state", "zip_code",
            "employer", "occupation", "transaction_dt", "transaction_amt",
            "other_id", "cand_id", "tran_id", "file_num", "memo_cd", "memo_text",
            "sub_id",
        ),
    ),
    "oth": FecFileSpec(
        file_type="oth",
        raw_table="shoppyist.fec_oth_raw",
        stage_table="shoppyist.fec_oth_stage",
        stems=("itoth", "oth"),
        columns=(
            "cmte_id", "amndt_ind", "rpt_tp", "transaction_pgi", "image_num",
            "transaction_tp", "entity_tp", "name", "city", "state", "zip_code",
            "employer", "occupation", "transaction_dt", "transaction_amt",
            "other_id", "tran_id", "file_num", "memo_cd", "memo_text", "sub_id",
        ),
    ),
    "cn": FecFileSpec(
        file_type="cn",
        raw_table="shoppyist.fec_candidate_raw",
        stage_table="shoppyist.fec_candidate_stage",
        stems=("cn",),
        columns=(
            "cand_id", "cand_name", "cand_pty_affiliation", "cand_election_yr",
            "cand_office_st", "cand_office", "cand_office_district", "cand_ici",
            "cand_status", "cand_pcc", "cand_st1", "cand_st2", "cand_city",
            "cand_st", "cand_zip",
        ),
    ),
    "ccl": FecFileSpec(
        file_type="ccl",
        raw_table="shoppyist.fec_candidate_committee_linkage_raw",
        stage_table="shoppyist.fec_candidate_committee_linkage_stage",
        stems=("ccl",),
        columns=(
            "cand_id", "cand_election_yr", "fec_election_yr", "cmte_id",
            "cmte_tp", "cmte_dsgn", "linkage_id",
        ),
    ),
    "cm": FecFileSpec(
        file_type="cm",
        raw_table="shoppyist.fec_committee_raw",
        stage_table="shoppyist.fec_committee_stage",
        stems=("cm",),
        columns=(
            "cmte_id", "cmte_nm", "tres_nm", "cmte_st1", "cmte_st2", "cmte_city",
            "cmte_st", "cmte_zip", "cmte_dsgn", "cmte_tp", "cmte_pty_affiliation",
            "cmte_filing_freq", "org_tp", "connected_org_nm", "cand_id",
        ),
    ),
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dbname",
        default=os.environ.get("DATABASE_URL", "shoppyist"),
        help="psql database name or connection string. Defaults to DATABASE_URL or shoppyist.",
    )
    parser.add_argument(
        "--cycles",
        nargs="+",
        type=int,
        default=[2018, 2020, 2022, 2024],
        help="FEC cycles to import.",
    )
    parser.add_argument(
        "--types",
        nargs="+",
        choices=sorted(SPECS),
        default=["itcont", "pas2", "oth", "cn", "ccl", "cm"],
        help="FEC file types to import.",
    )
    parser.add_argument(
        "--skip-schema",
        action="store_true",
        help="Do not run sql/postgres/001_fec_raw_schema.sql before importing.",
    )
    parser.add_argument(
        "--append",
        action="store_true",
        help="Append rows instead of deleting existing rows for each cycle/type first.",
    )
    parser.add_argument(
        "--keep-extracted",
        action="store_true",
        help="Keep extracted .txt files under data/cache/postgres_extract.",
    )
    return parser.parse_args()


def run_psql(dbname: str, *args: str) -> None:
    cmd = ["psql", "-d", dbname, "-v", "ON_ERROR_STOP=1", *args]
    subprocess.run(cmd, cwd=BASE, check=True)


def sql_literal(value: str | Path | int) -> str:
    text = str(value)
    return "'" + text.replace("'", "''") + "'"


def find_source_file(cycle: int, spec: FecFileSpec) -> Path | None:
    yy = str(cycle)[-2:]
    cycle_dir = RAW_FEC / str(cycle)
    candidates: list[Path] = []
    for stem in spec.stems:
        candidates.extend([
            cycle_dir / f"{stem}.txt",
            cycle_dir / f"{stem}{yy}.txt",
            cycle_dir / f"{stem}.zip",
            cycle_dir / f"{stem}{yy}.zip",
        ])
    return next((path for path in candidates if path.exists()), None)


def extract_zip_member(zip_path: Path, cycle: int, file_type: str) -> Path:
    out_dir = EXTRACT_DIR / str(cycle)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{file_type}.txt"
    if out_path.exists() and out_path.stat().st_mtime >= zip_path.stat().st_mtime:
        return out_path

    with zipfile.ZipFile(zip_path) as zf:
        members = [m for m in zf.infolist() if m.filename.lower().endswith(".txt")]
        if not members:
            raise FileNotFoundError(f"No .txt member found in {zip_path}")
        member = max(members, key=lambda item: item.file_size)
        with zf.open(member) as src, open(out_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
    return out_path


def materialize_source(path: Path, cycle: int, file_type: str) -> Path:
    if path.suffix.lower() == ".zip":
        print(f"[{cycle} {file_type}] extracting {path}")
        return extract_zip_member(path, cycle, file_type)
    return path


def normalize_column_count(source_path: Path, cycle: int, spec: FecFileSpec) -> Path:
    """Pad/truncate small FEC metadata files to the expected column count.

    Some historical FEC bulk rows omit trailing empty fields. Postgres COPY
    expects every row to have the declared column count, so normalize metadata
    files before loading. Large transaction files are left untouched.
    """
    if spec.file_type not in {"cn", "ccl", "cm"}:
        return source_path

    out_dir = NORMALIZED_DIR / str(cycle)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{spec.file_type}.txt"
    expected = len(spec.columns)

    if out_path.exists() and out_path.stat().st_mtime >= source_path.stat().st_mtime:
        return out_path

    with open(source_path, "r", encoding="latin-1", newline="") as src, open(
        out_path, "w", encoding="latin-1", newline=""
    ) as dst:
        for line in src:
            line = line.rstrip("\r\n")
            fields = line.split("|")
            if len(fields) < expected:
                fields.extend([""] * (expected - len(fields)))
            elif len(fields) > expected:
                fields = fields[: expected - 1] + [" ".join(fields[expected - 1 :])]
            dst.write("|".join(fields) + "\n")
    return out_path


def write_load_sql(path: Path, cycle: int, spec: FecFileSpec, source_path: Path, append: bool) -> None:
    LOAD_SQL_DIR.mkdir(parents=True, exist_ok=True)
    cols = ", ".join(spec.columns)
    raw_cols = ", ".join(("cycle", *spec.columns))
    select_cols = ", ".join((str(cycle), *spec.columns))
    delete_sql = "" if append else f"DELETE FROM {spec.raw_table} WHERE cycle = {cycle};\n"
    copy_path = source_path.resolve()
    if spec.file_type in {"cn", "ccl", "cm"}:
        copy_options = "WITH (FORMAT csv, DELIMITER '|', HEADER false, QUOTE E'\\x01', NULL '')"
    else:
        copy_options = "WITH (FORMAT text, DELIMITER '|', NULL '')"
    path.write_text(
        "\n".join([
            "BEGIN;",
            "SET LOCAL client_encoding TO 'LATIN1';",
            f"TRUNCATE {spec.stage_table};",
            delete_sql.rstrip(),
            f"\\copy {spec.stage_table} ({cols}) FROM {sql_literal(copy_path)} {copy_options}",
            f"INSERT INTO {spec.raw_table} ({raw_cols}) SELECT {select_cols} FROM {spec.stage_table};",
            "COMMIT;",
            "",
        ])
    )


def count_rows(dbname: str, table: str, cycle: int) -> None:
    run_psql(
        dbname,
        "-c",
        f"SELECT {sql_literal(table)} AS table_name, {cycle} AS cycle, count(*) AS rows FROM {table} WHERE cycle = {cycle};",
    )


def main() -> int:
    args = parse_args()
    if shutil.which("psql") is None:
        print("ERROR: psql is not on PATH. Install PostgreSQL client tools first.", file=sys.stderr)
        return 2

    if not args.skip_schema:
        run_psql(args.dbname, "-f", str(SQL_DIR / "001_fec_raw_schema.sql"))

    for cycle in args.cycles:
        for file_type in args.types:
            spec = SPECS[file_type]
            source = find_source_file(cycle, spec)
            if source is None:
                print(f"[{cycle} {file_type}] missing under {RAW_FEC / str(cycle)}; skipping")
                continue
            source_txt = materialize_source(source, cycle, file_type)
            source_txt = normalize_column_count(source_txt, cycle, spec)
            load_sql = LOAD_SQL_DIR / f"load_{cycle}_{file_type}.sql"
            write_load_sql(load_sql, cycle, spec, source_txt, append=args.append)
            print(f"[{cycle} {file_type}] importing {source_txt}")
            run_psql(args.dbname, "-f", str(load_sql))
            count_rows(args.dbname, spec.raw_table, cycle)

    if not args.keep_extracted:
        # Keep this conservative: only remove files this script extracts, not source data.
        for path in EXTRACT_DIR.glob("*/*.txt"):
            path.unlink(missing_ok=True)

    print("\nRaw import complete. Build clean tables with:")
    print(f"  psql -d {args.dbname} -v ON_ERROR_STOP=1 -f sql/postgres/002_fec_clean_tables.sql")
    print("Optional CSV exports:")
    print(f"  psql -d {args.dbname} -f sql/postgres/003_export_pipeline_csvs.sql")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
