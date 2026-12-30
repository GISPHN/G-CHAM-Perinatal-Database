#!/usr/bin/env python3
"""Collect Birth Navi postnatal-care displays for selected household types.

This collector requests only canonical public facility pages
(``/facilities/{id}?municipality_code=...&household_type=...``). It never
requests ``/api/`` paths, which Birth Navi's robots.txt disallows.

Unlike the earlier taxable-household collector, it keeps the
municipality-level program block returned with each page
(``isConducted``, municipal program URL, cumulative-use text, application
procedures) because these describe the municipal program rather than the
provider.

Requests are strictly sequential, separated by at least
``--request-interval`` seconds, and the run stops immediately on HTTP 429,
HTTP 503, or repeated failures. A per-request cache makes the run resumable.

Input: a CSV with ``birth_navi_id`` and ``municipality_code`` columns
(default: data/derived/2026/municipality_postnatal_services.csv).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from birth_navi_access import assert_allowed_url  # noqa: E402
from build_western_japan_postnatal_taxable import extract_loader_payload  # noqa: E402

BASE_URL = "https://birth-navi.mhlw.go.jp"
COLLECTOR_VERSION = "postnatal-household-loader-2.0.0"
USER_AGENT = (
    "G-CHAM-Perinatal-Database/2026 "
    "(public research collector; sequential rate limited access)"
)
HOUSEHOLD_TYPES = {"1": "住民税課税世帯", "2": "住民税非課税世帯", "3": "生活保護世帯"}


FACILITY_CACHE_DIR: Path | None = None


class StopCollection(RuntimeError):
    """Raised when the source signals load or structural problems."""


def cache_path(cache_dir: Path, bid: str, muni: str, household: str) -> Path:
    return cache_dir / f"{bid}_{muni}_{household}.json"


def write_json_atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def fetch(bid: str, muni: str, household: str) -> dict:
    source_url = f"{BASE_URL}/facilities/{bid}"
    query = urllib.parse.urlencode(
        {"municipality_code": muni, "household_type": household}
    )
    request = urllib.request.Request(
        assert_allowed_url(f"{source_url}?{query}"),
        headers={"Accept": "text/html", "User-Agent": USER_AGENT},
    )
    base = {
        "birth_navi_id": bid,
        "municipality_code": muni,
        "household_type_code": household,
        "source_url": source_url,
        "collector_version": COLLECTOR_VERSION,
    }
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            page = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        if error.code in {429, 503}:
            raise StopCollection(f"HTTP {error.code} for {bid}/{muni}") from error
        if error.code in {404, 410}:
            return {
                **base,
                "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                "http_status": error.code,
                "error_status": "source_page_not_found",
            }
        raise
    loader = extract_loader_payload(page)
    facility = loader.get("facility") or {}
    if FACILITY_CACHE_DIR is not None:
        facility_file = FACILITY_CACHE_DIR / f"{bid}.json"
        if not facility_file.exists():
            # Keep the full facility object once per listing: it carries the
            # facility-level prenatal-checkup, delivery and cost fields.
            write_json_atomic(facility_file, {
                "birth_navi_id": bid,
                "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                "collector_version": COLLECTOR_VERSION,
                "facility": facility,
            })
    return {
        **base,
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        "http_status": 200,
        "facility": {
            key: facility.get(key)
            for key in ("id", "name", "type", "lastModifiedAt", "municipality")
        },
        "postnatalCareData": loader.get("postnatalCareData") or {},
    }


def read_pairs(path: Path) -> list[tuple[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    seen, pairs = set(), []
    for r in rows:  # keep file order so callers can prioritise pairs
        key = (r["birth_navi_id"].strip(), r["municipality_code"].strip())
        if key not in seen:
            seen.add(key)
            pairs.append(key)
    return pairs


def main() -> int:
    parser = argparse.ArgumentParser()
    root_default = Path(__file__).resolve().parents[1]
    parser.add_argument("--root", type=Path, default=root_default)
    parser.add_argument(
        "--pairs", type=Path,
        default=root_default / "data/derived/2026/municipality_postnatal_services.csv",
    )
    parser.add_argument("--household-types", default="2,3")
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--request-interval", type=float, default=1.0)
    parser.add_argument("--max-requests", type=int, default=0,
                        help="Stop after this many network requests (0 = no limit)")
    args = parser.parse_args()
    if args.request_interval < 0.5:
        parser.error("--request-interval must be at least 0.5 seconds")
    households = [h.strip() for h in args.household_types.split(",") if h.strip()]
    if not households or set(households) - set(HOUSEHOLD_TYPES):
        parser.error("--household-types must be drawn from 1,2,3")
    cache_dir = args.cache_dir or (args.root / "work/postnatal_household_cache")
    global FACILITY_CACHE_DIR
    FACILITY_CACHE_DIR = args.root / "work/facility_full_cache"

    pairs = read_pairs(args.pairs)
    tasks = [
        (bid, muni, h) for bid, muni in pairs for h in households
        if not cache_path(cache_dir, bid, muni, h).exists()
    ]
    total = len(pairs) * len(households)
    print(f"pairs={len(pairs)} households={households} total={total} "
          f"pending={len(tasks)}", flush=True)

    consecutive_errors = 0
    done = 0
    next_start = 0.0
    for bid, muni, household in tasks:
        if args.max_requests and done >= args.max_requests:
            break
        delay = next_start - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        next_start = time.monotonic() + args.request_interval
        try:
            result = fetch(bid, muni, household)
            write_json_atomic(cache_path(cache_dir, bid, muni, household), result)
            consecutive_errors = 0
        except StopCollection as error:
            print(f"STOP {error}", flush=True)
            return 2
        except Exception as error:  # cache permits a safe rerun
            consecutive_errors += 1
            print(f"ERROR {bid} {muni} {household} {error!r}", flush=True)
            if consecutive_errors >= 5:
                print("STOP five consecutive errors", flush=True)
                return 3
            time.sleep(min(60, 2 ** consecutive_errors))
        done += 1
        if done % 200 == 0:
            print(f"progress {done}/{len(tasks)} "
                  f"{datetime.now(timezone.utc).isoformat()}", flush=True)
    print(f"finished requests={done}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
