"""Load FEC candidate, candidate-committee linkage, and committee master files.

Preferred raw inputs live in cycle folders under data/raw/fec:
  - data/raw/fec/<cycle>/cnYY.zip or cn.txt
  - data/raw/fec/<cycle>/cclYY.zip or ccl.txt
  - data/raw/fec/<cycle>/cmYY.zip or cm.txt

The script still falls back to the older root-level raw files and sandbox CSV if
the organized layout is not present.
"""

import argparse
import os
import zipfile
from pathlib import Path

import pandas as pd

BASE = Path(__file__).parent.parent
DATA_DIR = BASE / "data"
RAW = DATA_DIR / "raw"
FEC_RAW = RAW / "fec"
CLEAN = DATA_DIR / "clean"

LEGACY_CANDIDATE_MASTER = RAW / "candidate_master.txt"
LEGACY_CAN_COM_LINK = RAW / "can_com_link.txt"
LEGACY_COMMITTEE_MASTER = RAW / "committee_master.txt"
LOCAL_CSV = RAW / "SANDBOX Shoppyist Union Scores - FEC Candidate Master List.csv"

CANDIDATES_OUT = CLEAN / "candidates.csv"
LINKAGES_OUT = CLEAN / "candidate_committee_linkages.csv"
COMMITTEES_OUT = CLEAN / "committees.csv"
DEFAULT_CYCLES = [2020, 2022, 2024, 2026]

CANDIDATE_COLS = [
    "CAND_ID", "CAND_NAME", "CAND_PTY_AFFILIATION", "CAND_ELECTION_YR",
    "CAND_OFFICE_ST", "CAND_OFFICE", "CAND_OFFICE_DISTRICT", "CAND_ICI",
    "CAND_STATUS", "CAND_PCC", "CAND_ST1", "CAND_ST2", "CAND_CITY",
    "CAND_ST", "CAND_ZIP",
]

LINKAGE_COLS = [
    "CAND_ID", "CAND_ELECTION_YR", "FEC_ELECTION_YR", "CMTE_ID",
    "CMTE_TP", "CMTE_DSGN", "LINKAGE_ID",
]

COMMITTEE_COLS = [
    "CMTE_ID", "CMTE_NM", "TRES_NM", "CMTE_ST1", "CMTE_ST2", "CMTE_CITY",
    "CMTE_ST", "CMTE_ZIP", "CMTE_DSGN", "CMTE_TP", "CMTE_PTY_AFFILIATION",
    "CMTE_FILING_FREQ", "ORG_TP", "CONNECTED_ORG_NM", "CAND_ID",
]

# Map from the CSV's column names to the names the rest of the pipeline expects
COLUMN_MAP = {
    "CAND_ID": "cand_id",
    "CAND_NAME": "cand_name",
    "CAND_PTY_AFFILIATION": "cand_party",
    "CAND_ELECTION_YR": "cand_election_year",
    "CAND_OFFICE_ST": "cand_office_state",
    "CAND_OFFICE": "cand_office",
    "CAND_OFFICE_DISTRICT": "cand_office_district",
    "CAND_ICI": "cand_ici",
    "CAND_STATUS": "cand_status",
    "CAND_PCC": "cand_pcc",
}


def _find_raw_file(cycle: int, stem: str) -> Path | None:
    yy = str(cycle)[-2:]
    cycle_dir = FEC_RAW / str(cycle)
    candidates = [
        cycle_dir / f"{stem}{yy}.zip",
        cycle_dir / f"{stem}.zip",
        cycle_dir / f"{stem}{yy}.txt",
        cycle_dir / f"{stem}.txt",
    ]
    return next((path for path in candidates if path.exists()), None)


def _read_bulk(path: Path, cols: list[str]) -> pd.DataFrame:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            members = [m for m in zf.infolist() if m.filename.lower().endswith(".txt")]
            if not members:
                raise FileNotFoundError(f"No .txt member in ZIP: {path}")
            member = max(members, key=lambda m: m.file_size)
            with zf.open(member) as fh:
                df = pd.read_csv(
                    fh,
                    sep="|",
                    header=None,
                    names=cols,
                    dtype=str,
                    encoding="latin-1",
                )
    else:
        df = pd.read_csv(
            path,
            sep="|",
            header=None,
            names=cols,
            dtype=str,
            encoding="latin-1",
        )
    return df


def _read_cycles(cycles: list[int], stem: str, cols: list[str], label: str) -> pd.DataFrame:
    frames = []
    for cycle in cycles:
        path = _find_raw_file(cycle, stem)
        if not path:
            print(f"WARNING: no {label} file found for {cycle} under {FEC_RAW / str(cycle)}")
            continue
        df = _read_bulk(path, cols)
        df["source_cycle"] = str(cycle)
        frames.append(df)
        print(f"Read {len(df):,} {label} rows ← {path}")
    if frames:
        return pd.concat(frames, ignore_index=True)
    return pd.DataFrame(columns=cols + ["source_cycle"])


def read_candidates(cycles: list[int]) -> pd.DataFrame:
    df = _read_cycles(cycles, "cn", CANDIDATE_COLS, "candidate")
    if not df.empty:
        return df

    candidate_path = LEGACY_CANDIDATE_MASTER
    if candidate_path.exists():
        df = _read_bulk(candidate_path, CANDIDATE_COLS)
        print(f"Read {len(df):,} candidates ← {candidate_path}")
        return df

    if not LOCAL_CSV.exists():
        raise FileNotFoundError(
            f"No candidate master found under {FEC_RAW}, {LEGACY_CANDIDATE_MASTER}, or {LOCAL_CSV}"
        )

    df = pd.read_csv(LOCAL_CSV, dtype=str, skiprows=1)
    df.columns = [c.strip() for c in df.columns]
    print(f"Read {len(df):,} candidates ← {LOCAL_CSV}")
    return df


def write_candidates(df: pd.DataFrame) -> None:
    missing = [c for c in COLUMN_MAP if c not in df.columns]
    if missing:
        raise ValueError(f"Candidate master missing expected columns: {missing}")

    df = df.rename(columns=COLUMN_MAP)

    # Normalize the office field to single-letter codes the pipeline expects (H/S/P)
    office_map = {"house": "H", "senate": "S", "president": "P"}
    df["cand_office"] = df["cand_office"].str.strip().str.lower().map(office_map).fillna(df["cand_office"])

    keep = [
        "cand_id", "cand_name", "cand_office", "cand_party", "cand_pcc",
        "cand_election_year", "cand_office_state", "cand_office_district",
        "cand_ici", "cand_status", "source_cycle",
    ]
    if "source_cycle" in df.columns:
        df["source_cycle_sort"] = pd.to_numeric(df["source_cycle"], errors="coerce")
        df = df.sort_values("source_cycle_sort", ascending=False)
    out = df[[c for c in keep if c in df.columns]].drop_duplicates(subset=["cand_id"])

    CLEAN.mkdir(parents=True, exist_ok=True)
    out.to_csv(CANDIDATES_OUT, index=False)
    print(f"Wrote {len(out):,} candidates → {CANDIDATES_OUT}")


def write_linkages(cycles: list[int]) -> None:
    df = _read_cycles(cycles, "ccl", LINKAGE_COLS, "candidate-committee linkage")
    if df.empty and LEGACY_CAN_COM_LINK.exists():
        df = _read_bulk(LEGACY_CAN_COM_LINK, LINKAGE_COLS)
        print(f"Read {len(df):,} candidate-committee linkage rows ← {LEGACY_CAN_COM_LINK}")
    if df.empty:
        print(f"WARNING: no candidate-committee linkage files found — skipping {LINKAGES_OUT.name}")
        return

    out = df.rename(columns={
        "CAND_ID": "cand_id",
        "CAND_ELECTION_YR": "cand_election_year",
        "FEC_ELECTION_YR": "fec_election_year",
        "CMTE_ID": "committee_id",
        "CMTE_TP": "committee_type",
        "CMTE_DSGN": "committee_designation",
        "LINKAGE_ID": "linkage_id",
    }).drop_duplicates()

    CLEAN.mkdir(parents=True, exist_ok=True)
    out.to_csv(LINKAGES_OUT, index=False)
    print(f"Wrote {len(out):,} candidate-committee linkages → {LINKAGES_OUT}")


def write_committees(cycles: list[int]) -> None:
    df = _read_cycles(cycles, "cm", COMMITTEE_COLS, "committee")
    if df.empty and LEGACY_COMMITTEE_MASTER.exists():
        df = _read_bulk(LEGACY_COMMITTEE_MASTER, COMMITTEE_COLS)
        print(f"Read {len(df):,} committee rows ← {LEGACY_COMMITTEE_MASTER}")
    if df.empty:
        print(f"WARNING: no committee master files found — skipping {COMMITTEES_OUT.name}")
        return

    if "source_cycle" in df.columns:
        df["source_cycle_sort"] = pd.to_numeric(df["source_cycle"], errors="coerce")
        df = df.sort_values("source_cycle_sort", ascending=False)
    out = df.rename(columns={
        "CMTE_ID": "committee_id",
        "CMTE_NM": "committee_name",
        "CMTE_DSGN": "committee_designation",
        "CMTE_TP": "committee_type",
        "CMTE_PTY_AFFILIATION": "committee_party",
        "ORG_TP": "organization_type",
        "CONNECTED_ORG_NM": "connected_org_name",
        "CAND_ID": "cand_id",
    })[
        [
            "committee_id", "committee_name", "committee_designation",
            "committee_type", "committee_party", "organization_type",
            "connected_org_name", "cand_id",
        ]
    ].drop_duplicates(subset=["committee_id"])

    CLEAN.mkdir(parents=True, exist_ok=True)
    out.to_csv(COMMITTEES_OUT, index=False)
    print(f"Wrote {len(out):,} committees → {COMMITTEES_OUT}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--cycles",
        nargs="+",
        type=int,
        default=DEFAULT_CYCLES,
        help="FEC cycles to load from data/raw/fec/<cycle>",
    )
    args = parser.parse_args()

    candidates = read_candidates(args.cycles)
    write_candidates(candidates)
    write_linkages(args.cycles)
    write_committees(args.cycles)


if __name__ == "__main__":
    main()
