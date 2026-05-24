"""
Fetch external candidate issue scores from Voteview DW-NOMINATE + congress-legislators.

Maps DW-NOMINATE nominate_dim1 (averaged across 115th-119th Congress) to each of the
four issue dimensions using the conversion: score = (1 - dim1) / 2, where
dim1 = -1 is maximally liberal and +1 is maximally conservative.

Outputs data/raw/external_issue_scores.csv:
    cand_id, abortion, environment, gun_control, labor, source, notes

Only covers members of Congress who appear in Voteview. Challengers who never
served receive no entry — their party default remains in the base CSV.

Usage:
    python fetch_issue_scores_external.py
"""

import io

import pandas as pd
import requests
import yaml
from pathlib import Path

DATA = Path(__file__).parent.parent / "data"
OUT  = DATA / "raw" / "external_issue_scores.csv"

VOTEVIEW_URL = "https://voteview.com/static/data/out/members/HSall_members.csv"
LEGIS_URLS = [
    "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/legislators-current.yaml",
    "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/legislators-historical.yaml",
]
CONGRESSES = {115, 116, 117, 118, 119}
ISSUE_COLS = ["abortion", "environment", "gun_control", "labor"]

ISSUE_ENDPOINTS: dict[str, tuple[float, float]] = {
    # (rep_end, dem_end) — empirical party averages from hand-researched scores
    "abortion":    (0.061, 0.949),
    "environment": (0.085, 0.937),
    "gun_control": (0.155, 0.831),
    "labor":       (0.116, 0.972),
}


def dim1_to_issue_score(dim1: float, issue: str) -> float:
    rep_end, dem_end = ISSUE_ENDPOINTS[issue]
    liberal_fraction = (1.0 - float(dim1)) / 2.0
    return round(rep_end + (dem_end - rep_end) * liberal_fraction, 4)


def fetch_legislators() -> dict[str, list[str]]:
    """Return {bioguide_id: [fec_cand_id, ...]} from congress-legislators JSON."""
    bioguide_to_fec: dict[str, list[str]] = {}
    for url in LEGIS_URLS:
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        for leg in yaml.safe_load(resp.text):
            bio = leg.get("id", {}).get("bioguide")
            fec_ids = leg.get("id", {}).get("fec", [])
            if bio and fec_ids:
                # Merge — historical and current JSONs may overlap
                existing = bioguide_to_fec.get(bio, [])
                merged = list(dict.fromkeys(existing + fec_ids))
                bioguide_to_fec[bio] = merged
    return bioguide_to_fec


def fetch_voteview() -> pd.DataFrame:
    """Return DataFrame with bioguide_id + mean dim1 across target congresses."""
    resp = requests.get(VOTEVIEW_URL, timeout=120)
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text), low_memory=False)
    df = df[df["congress"].isin(CONGRESSES) & df["bioguide_id"].notna()].copy()
    df["nominate_dim1"] = pd.to_numeric(df["nominate_dim1"], errors="coerce")
    df = df.dropna(subset=["nominate_dim1"])
    return df.groupby("bioguide_id", as_index=False)["nominate_dim1"].mean()


def main() -> None:
    print("Fetching congress-legislators crosswalk...")
    bioguide_to_fec = fetch_legislators()
    print(f"  {len(bioguide_to_fec):,} legislators with FEC IDs")

    print("Fetching Voteview DW-NOMINATE scores (115th-119th Congress)...")
    voteview = fetch_voteview()
    print(f"  {len(voteview):,} unique members with dim1 scores")

    rows = []
    unmatched = 0
    for _, row in voteview.iterrows():
        bio = row["bioguide_id"]
        fec_ids = bioguide_to_fec.get(bio)
        if not fec_ids:
            unmatched += 1
            continue
        for fec_id in fec_ids:
            rows.append({
                "cand_id": fec_id,
                **{issue: dim1_to_issue_score(row["nominate_dim1"], issue) for issue in ISSUE_COLS},
                "source": "voteview_nominate_dim1",
                "notes": f"dim1={row['nominate_dim1']:.4f}",
            })

    out_df = pd.DataFrame(rows).drop_duplicates(subset=["cand_id"])
    DATA.mkdir(parents=True, exist_ok=True)
    out_df.to_csv(OUT, index=False)

    print(f"Wrote {len(out_df):,} rows → {OUT}")
    print(f"  Score range: {out_df['abortion'].min():.3f} – {out_df['abortion'].max():.3f}")
    print(f"  Voteview members without FEC crosswalk: {unmatched:,}")

    # Spot-check known senators
    checks = {
        "S0VT00033": "Bernie Sanders",
        "S8WV01110": "Joe Manchin",
        "S4TX00483": "Ted Cruz",
        "S0ME00034": "Susan Collins",
    }
    spot = out_df[out_df["cand_id"].isin(checks)]
    if not spot.empty:
        print("\n  Spot-checks:")
        for _, r in spot.iterrows():
            name = checks.get(r["cand_id"], r["cand_id"])
            print(f"    {name:<20} score={r['abortion']:.3f}  ({r['notes']})")


if __name__ == "__main__":
    main()
