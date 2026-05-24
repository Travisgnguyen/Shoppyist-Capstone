"""Generate data/companies.txt from the Fortune 1000 CSV."""

import argparse
import csv
from pathlib import Path

DATA_DIR = Path(__file__).parent.parent / "data"
FORTUNE_CSV = DATA_DIR / "raw" / "fortune1000.csv"
DEFAULT_OUT_TXT = DATA_DIR / "companies_fortune1000.txt"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default=FORTUNE_CSV, type=Path)
    parser.add_argument("--output", default=DEFAULT_OUT_TXT, type=Path)
    args = parser.parse_args()

    with open(args.input, newline="") as f:
        reader = csv.DictReader(f)
        seen: set[str] = set()
        companies: list[str] = []
        for row in reader:
            name = row["Company"].strip()
            if name and name not in seen:
                seen.add(name)
                companies.append(name)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(companies) + "\n")
    print(f"Wrote {len(companies)} companies → {args.output}")


if __name__ == "__main__":
    main()
