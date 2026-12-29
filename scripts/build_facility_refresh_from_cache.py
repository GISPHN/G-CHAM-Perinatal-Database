#!/usr/bin/env python3
"""Export facility-level tables from facility objects cached in December 2026.

``collect_postnatal_households.py`` keeps the full Birth Navi facility object
once per listing it visits. That object carries the same facility-level
prenatal-checkup, delivery, cost, staffing and postnatal fields as the annual
snapshot. This script normalises the cached objects with the annual parser
(``birth_navi_collector.normalize``) so that the refresh tables share the
annual schemas.

The refresh covers only listings visited by the December collection (postnatal
listings); it is not a full annual snapshot. Raw HTML was not stored, so
``raw_response_sha256`` holds the SHA-256 of the cached facility JSON.

Output: data/snapshots/2026/refresh_202612/<table>.csv
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from birth_navi_collector import normalize  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    cache = args.root / "work/facility_full_cache"
    out = args.root / "data/snapshots/2026/refresh_202612"
    tables: dict[str, list[dict]] = {}
    files = sorted(cache.glob("*.json"), key=lambda p: int(p.stem))
    for path in files:
        record = json.loads(path.read_text(encoding="utf-8"))
        facility = record["facility"]
        digest = hashlib.sha256(
            json.dumps(facility, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        source_url = f"https://birth-navi.mhlw.go.jp/facilities/{record['birth_navi_id']}"
        for name, rows in normalize(facility, source_url, record["retrieved_at_utc"], digest).items():
            tables.setdefault(name, []).extend(rows)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in tables.items():
        if not rows:
            continue
        with (out / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]), extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    print(json.dumps({"facilities": len(files), **{k: len(v) for k, v in tables.items()}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
