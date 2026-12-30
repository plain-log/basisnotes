#!/usr/bin/env python3
"""One-shot entry: fetch -> synthesize -> render for the 6-section event brief."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from fetch import fetch_all
from render import render
from synthesize import synthesise

BASE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser(description="Run the global event brief pipeline")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--mock", action="store_true", help="Skip fetch and render deterministic 6-section mock data")
    args = ap.parse_args()
    try:
        d = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(timezone.utc).date()
    except ValueError:
        print("--date must be YYYY-MM-DD", file=sys.stderr)
        return 2

    if not args.mock:
        fetch_all(d)
    data = synthesise(d, mock=args.mock)
    out = render(data)
    print(f"OK date={d.isoformat()} mode={data.get('mode')} html={out} json={BASE.parent.parent / 'briefs' / 'data' / (d.isoformat() + '.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
