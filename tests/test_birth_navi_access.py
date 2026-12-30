import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from birth_navi_access import DisallowedRequest, assert_allowed_url  # noqa: E402
from build_western_japan_postnatal_taxable import (  # noqa: E402
    WESTERN_PREFECTURE_CODES, load_municipality_catalog,
)

CATALOG = ROOT / "data" / "reference" / "2026" / "birth_navi_municipalities.csv"
FIELDS = ["resident_prefecture_code", "resident_prefecture_name",
          "resident_municipality_code", "resident_municipality_name"]


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


class AccessRuleTests(unittest.TestCase):
    def test_api_paths_are_refused(self):
        for url in ("https://birth-navi.mhlw.go.jp/api/municipalities.json?prefectureIds=29",
                    "https://birth-navi.mhlw.go.jp/api/facilities/search"):
            with self.assertRaises(DisallowedRequest):
                assert_allowed_url(url)

    def test_facility_pages_robots_and_sitemap_are_allowed(self):
        for url in ("https://birth-navi.mhlw.go.jp/facilities/10002?municipality_code=13208&household_type=2",
                    "https://birth-navi.mhlw.go.jp/robots.txt",
                    "https://birth-navi.mhlw.go.jp/sitemap.xml"):
            self.assertEqual(assert_allowed_url(url), url)

    def test_no_collector_requests_the_api(self):
        for path in (ROOT / "scripts").glob("*.py"):
            if path.name == "birth_navi_access.py":
                continue
            self.assertNotIn("/api/municipalities", path.read_text(encoding="utf-8"), path.name)


class MunicipalityCatalogTests(unittest.TestCase):
    def test_catalog_reproduces_committed_summaries(self):
        for prefix, codes in (("western_japan", list(WESTERN_PREFECTURE_CODES)),
                              ("nationwide", [f"{i:02d}" for i in range(1, 48)])):
            summary = read_csv(ROOT / "data" / "derived" / "2026" / f"{prefix}_municipality_postnatal_taxable_summary.csv")
            expected = [{k: r[k] for k in FIELDS} for r in summary]
            self.assertEqual(load_municipality_catalog(CATALOG, codes), expected, prefix)

    def test_catalog_must_cover_every_prefecture_in_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.csv"
            with open(path, "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, FIELDS)
                writer.writeheader()
                writer.writerow({"resident_prefecture_code": "29", "resident_prefecture_name": "奈良県",
                                 "resident_municipality_code": "29201", "resident_municipality_name": "奈良市"})
            self.assertEqual(len(load_municipality_catalog(path, ["29"])), 1)
            with self.assertRaises(ValueError):
                load_municipality_catalog(path, ["29", "30"])
            with self.assertRaises(FileNotFoundError):
                load_municipality_catalog(Path(tmp) / "missing.csv", ["29"])


if __name__ == "__main__":
    unittest.main()
