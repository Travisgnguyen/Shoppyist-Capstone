"""
Fetch committee and subcommittee assignments for House and Senate members.

House: clerk.house.gov XML committee rosters
Senate: senate.gov committee pages (JSON where available, HTML fallback)

Writes committee_assignments.csv with columns:
  cand_id, chamber, committee_name, subcommittee_name, role

Usage:
    python fetch_committee_assignments.py
"""

import os
from xml.etree import ElementTree as ET

import pandas as pd
import requests
from bs4 import BeautifulSoup
from clean_utils import normalize_name, normalize_name_fec

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
CAND_CSV = os.path.join(DATA_DIR, "clean", "candidates.csv")
OUT_CSV = os.path.join(DATA_DIR, "clean", "committee_assignments.csv")

HOUSE_MEMBER_XML = "https://clerk.house.gov/xml/lists/MemberData.xml"
SENATE_COMMITTEES_URL = "https://www.senate.gov/general/committee_assignments/assignments.htm"


# ---------------------------------------------------------------------------
# House
# ---------------------------------------------------------------------------

def fetch_house_committees() -> pd.DataFrame:
    """Parse House committee assignments from clerk.house.gov MemberData.xml.

    The XML has a <committees> section mapping comcodes to full names, and
    each <member> has a <committee-assignments> block referencing those codes.
    """
    try:
        resp = requests.get(HOUSE_MEMBER_XML, timeout=30)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
    except Exception as e:
        print(f"  WARNING: House committee XML fetch failed: {e}")
        return pd.DataFrame()

    # Build comcode → name lookups
    cmte_names: dict[str, str] = {}
    subcmte_names: dict[str, tuple[str, str]] = {}  # subcomcode → (cmte_name, sub_name)
    committees_section = root.find("committees")
    if committees_section is not None:
        for cmte in committees_section.findall("committee"):
            comcode = cmte.get("comcode", "")
            cmte_full = cmte.findtext("committee-fullname", "")
            cmte_names[comcode] = cmte_full
            for sub in cmte.findall("subcommittee"):
                subcomcode = sub.get("subcomcode", "")
                sub_full = sub.findtext("subcommittee-fullname", "")
                subcmte_names[subcomcode] = (cmte_full, sub_full)

    rows = []
    members_section = root.find("members")
    if members_section is None:
        print("  WARNING: no <members> section in MemberData.xml")
        return pd.DataFrame()

    for member in members_section.findall("member"):
        name = member.findtext("member-info/official-name", "").strip()
        if not name:
            name = member.findtext("member-info/namelist", "").strip()

        ca = member.find("committee-assignments")
        if ca is None:
            continue

        for cmte_el in ca.findall("committee"):
            comcode = cmte_el.get("comcode", "")
            cmte_name = cmte_names.get(comcode, comcode)
            leadership = cmte_el.get("leadership", "").lower()
            role = "chair" if "chair" in leadership else "member"
            rows.append({
                "chamber": "house",
                "normalized_name": normalize_name(name),
                "raw_name": name,
                "committee_name": cmte_name,
                "subcommittee_name": None,
                "role": role,
            })

        for sub_el in ca.findall("subcommittee"):
            subcomcode = sub_el.get("subcomcode", "")
            cmte_name, sub_name = subcmte_names.get(subcomcode, ("", subcomcode))
            leadership = sub_el.get("leadership", "").lower()
            role = "subcommittee_chair" if "chair" in leadership else "member"
            rows.append({
                "chamber": "house",
                "normalized_name": normalize_name(name),
                "raw_name": name,
                "committee_name": cmte_name,
                "subcommittee_name": sub_name,
                "role": role,
            })

    df = pd.DataFrame(rows)
    print(f"  House: {len(df):,} assignment rows")
    return df


# ---------------------------------------------------------------------------
# Senate
# ---------------------------------------------------------------------------

def fetch_senate_committees() -> pd.DataFrame:
    """Scrape Senate committee assignments page."""
    rows = []
    try:
        resp = requests.get(
            SENATE_COMMITTEES_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"}
        )
        resp.raise_for_status()
    except Exception as e:
        print(f"  WARNING: Senate committee page fetch failed: {e}")
        return pd.DataFrame()

    soup = BeautifulSoup(resp.text, "lxml")
    current_committee = None
    current_subcommittee = None

    for tag in soup.find_all(["h2", "h3", "h4", "li", "a"]):
        text = tag.get_text(strip=True)
        if not text:
            continue

        if tag.name in ("h2", "h3"):
            current_committee = text
            current_subcommittee = None
        elif tag.name == "h4":
            current_subcommittee = text
        elif tag.name in ("li", "a") and current_committee:
            # Detect chair roles by surrounding text
            role = "member"
            parent_text = tag.parent.get_text(" ", strip=True) if tag.parent else ""
            if "chair" in parent_text.lower() and tag.name == "li":
                if "ranking" in parent_text.lower():
                    role = "ranking_member"
                else:
                    role = "subcommittee_chair" if current_subcommittee else "chair"

            rows.append({
                "chamber": "senate",
                "normalized_name": normalize_name(text),
                "raw_name": text,
                "committee_name": current_committee,
                "subcommittee_name": current_subcommittee,
                "role": role,
            })

    df = pd.DataFrame(rows)
    print(f"  Senate: {len(df):,} assignment rows")
    return df


# ---------------------------------------------------------------------------
# Join to candidates
# ---------------------------------------------------------------------------

def join_to_candidates(df: pd.DataFrame) -> pd.DataFrame:
    if not os.path.exists(CAND_CSV):
        print(f"WARNING: {CAND_CSV} not found — skipping cand_id join")
        df["cand_id"] = pd.NA
        return df

    cands = pd.read_csv(CAND_CSV, dtype=str)
    # FEC names are "LAST, FIRST" — convert to "first last" to match committee XML
    cands["normalized_name"] = cands["cand_name"].apply(normalize_name_fec)
    cands["chamber"] = cands["cand_office"].map({"H": "house", "S": "senate"})

    merged = df.merge(
        cands[["cand_id", "normalized_name", "chamber"]],
        on=["normalized_name", "chamber"],
        how="left",
    )
    unmatched = merged["cand_id"].isna().sum()
    if unmatched:
        print(f"  {unmatched:,} assignment rows could not be matched to a cand_id")
    return merged


def main():
    house_df = fetch_house_committees()
    senate_df = fetch_senate_committees()

    frames = [df for df in [house_df, senate_df] if not df.empty]
    if not frames:
        print("ERROR: no committee data fetched")
        return

    combined = pd.concat(frames, ignore_index=True)
    combined = join_to_candidates(combined)

    keep_cols = ["cand_id", "chamber", "raw_name", "committee_name", "subcommittee_name", "role"]
    combined = combined[[c for c in keep_cols if c in combined.columns]]

    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    combined.to_csv(OUT_CSV, index=False)
    print(f"Wrote {len(combined):,} committee assignments → {OUT_CSV}")


if __name__ == "__main__":
    main()
