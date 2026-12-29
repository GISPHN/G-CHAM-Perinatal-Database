#!/usr/bin/env python3
"""Merge per-group external evidence files into the quality table.

Inputs are ``work/external_targets_group*.csv`` (the bodies that were researched)
and the matching ``work/external_evidence_group*.csv`` (one row per target, in
the same order). The output is
``data/quality/2026/postnatal_program_external_evidence.csv``.

``evidence_strength`` records what kind of source supports ``evidence_status``:

* ``official_list``  - a prefecture (or national) table of municipalities
* ``municipal_page`` - the municipality's own program page or PDF
* ``secondary_document`` - plans, council minutes, budget statements,
  brochures or indirect contract records
* ``absent_from_official_list`` - the body is blank in an official list of
  implementing municipalities, without explicit 未実施 wording

Bodies listed in ``ABSENT_FROM_LIST`` were marked not_implemented by the
researcher only because they are blank in the Hokkaido list; they are kept
apart from explicit non-implementation.
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
OUT = ROOT / "data" / "quality" / "2026" / "postnatal_program_external_evidence.csv"

ABSENT_FROM_LIST = {"01517", "01518", "01519"}  # 礼文町, 利尻町, 利尻富士町
SECONDARY_RE = re.compile(r"計画|議事録|会議録|施政方針|予算|要綱|広報|パンフ|brochure|minutes|plan", re.I)
STANDARD_GOV_RE = re.compile(r"lg\.jp|go\.jp|^(www\.)?(pref|city|town|vill)\.|\.(pref|city|town|vill)\.")
STATUSES = {"implemented", "not_implemented", "unknown"}
FIELDS = [
    "implementing_body_code", "implementing_body_name", "evidence_status", "evidence_strength",
    "care_type_codes", "taxable_fee_text", "evidence_fiscal_year", "evidence_url", "evidence_url_host",
    "evidence_url_standard_gov_domain", "evidence_source_type", "evidence_title", "checked_date",
    "research_group", "note",
]


def strength(row: dict) -> str:
    status = row["evidence_status"]
    if status == "unknown":
        return ""
    if row["implementing_body_code"] in ABSENT_FROM_LIST:
        return "absent_from_official_list"
    source = row.get("evidence_source_type", "")
    text = row.get("note", "") + row.get("evidence_title", "")
    if source == "other_official" or (source != "prefecture_list" and SECONDARY_RE.search(text)):
        return "secondary_document"
    return {"prefecture_list": "official_list", "national_document": "official_list",
            "municipal_page": "municipal_page"}.get(source, "other")


def main() -> int:
    rows: list[dict] = []
    seen: set[str] = set()
    for target_path in sorted(WORK.glob("external_targets_group*.csv")):
        group = re.search(r"group(\d+)", target_path.name).group(1)
        evidence_path = WORK / f"external_evidence_group{group}.csv"
        if not evidence_path.exists():
            print(f"missing {evidence_path.name}; skipped", file=sys.stderr)
            continue
        with target_path.open(encoding="utf-8-sig", newline="") as fh:
            targets = [r["implementing_body_code"].zfill(5) for r in csv.DictReader(fh)]
        with evidence_path.open(encoding="utf-8-sig", newline="") as fh:
            evidence = list(csv.DictReader(fh))
        codes = [r["implementing_body_code"].zfill(5) for r in evidence]
        if codes != targets:
            raise SystemExit(f"group {group}: evidence rows do not match targets")
        for row in evidence:
            row["implementing_body_code"] = row["implementing_body_code"].zfill(5)
            if row["evidence_status"] not in STATUSES:
                raise SystemExit(f"bad status {row['evidence_status']!r} for {row['implementing_body_code']}")
            if row["implementing_body_code"] in seen:
                raise SystemExit(f"duplicate body {row['implementing_body_code']}")
            seen.add(row["implementing_body_code"])
            host = urlparse(row["evidence_url"]).netloc if row.get("evidence_url") else ""
            row["evidence_strength"] = strength(row)
            row["evidence_url_host"] = host
            row["evidence_url_standard_gov_domain"] = "" if not host else int(bool(STANDARD_GOV_RE.search(host)))
            row["research_group"] = group
            rows.append(row)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, FIELDS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} rows to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
