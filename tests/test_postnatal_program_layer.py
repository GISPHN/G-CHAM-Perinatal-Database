import csv
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_postnatal_program_layer import (  # noqa: E402
    build_master, build_name_index, lg_code6, locate_address,
)
from postnatal_fee_parser import parse_fee  # noqa: E402

DERIVED = ROOT / "data/derived/2026"
QUALITY = ROOT / "data/quality/2026"


def read_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def fees(text):
    return [
        (c["tier_dimension"], c["tier_lower"], c["tier_upper"], c["amount_min_yen"],
         c["price_unit"], c["amount_basis"])
        for c in parse_fee(text)["components"] if c["amount_role"] == "fee"
    ]


class FeeParserTests(unittest.TestCase):
    def test_simple_amount_and_unit(self):
        self.assertEqual(parse_fee("2,500円")["status"], "single_amount")
        self.assertEqual(fees("500円/時")[0][4], "per_hour")
        self.assertEqual(fees("6,000円/泊")[0][4], "per_night")

    def test_missing_values_are_not_zero(self):
        for text in ("ー", "お問い合わせください", "市ホームページをご確認ください"):
            parsed = parse_fee(text)
            self.assertEqual(parsed["components"], [])
            self.assertIn(parsed["status"], {"not_stated", "contact_required"})

    def test_use_sequence_tiers(self):
        self.assertEqual(
            [(d, lo, hi, a) for d, lo, hi, a, *_ in fees("1～5回目：0円 6回目以降：2,000円")],
            [("use_sequence", 1, 5, 0), ("use_sequence", 6, None, 2000)],
        )
        self.assertEqual(
            [(lo, hi, a) for _, lo, hi, a, *_ in fees("0円（通算５回目まで） 2,000円（通算6回目以降）")],
            [(1, 5, 0), (6, None, 2000)],
        )
        self.assertEqual(
            [(lo, hi, a) for _, lo, hi, a, *_ in fees("1～5回0円（減免された状態） 6・7回1400円")],
            [(1, 5, 0), (6, 7, 1400)],
        )

    def test_income_thresholds_are_not_fees(self):
        text = ("市町村民税の所得割課税額301,000円以上：6,600円 "
                "市町村民税の所得割課税額48,600円以上301,000円未満：4,400円 "
                "市町村民税の所得割課税額48,600円未満：2,200円")
        parsed = fees(text)
        self.assertEqual([a for *_, a, _, _ in parsed], [6600, 4400, 2200])
        self.assertTrue(all(d == "income" for d, *_ in parsed))
        self.assertNotIn(301000, [a for *_, a, _, _ in parsed])

    def test_reduction_pairs(self):
        parsed = fees("6,000円 （減免後は3,500円）")
        self.assertEqual([(a, b) for *_, a, _, b in parsed],
                         [(6000, "before_reduction"), (3500, "after_reduction")])
        parsed = parse_fee("1泊につき8,300円（うち補助額：2,500円）")
        roles = [c["amount_role"] for c in parsed["components"]]
        self.assertIn("subsidy_share", roles)

    def test_duration_tiers_and_units(self):
        parsed = fees("1日：1,800円 半日：900円")
        self.assertEqual([d for d, *_ in parsed], ["duration", "duration"])
        self.assertEqual([u for *_, u, _ in parsed], ["unspecified", "unspecified"])

    def test_label_numbers_are_not_amounts(self):
        parsed = fees("個室A：6,800円 個室B：4,600円 2人部屋：4,160円 4人部屋：3,500円")
        self.assertEqual([a for *_, a, _, _ in parsed], [6800, 4600, 4160, 3500])


    def test_user_category_room_and_base_level(self):
        r = parse_fee("当院出産：4,500円 他院出産：6,500円")
        self.assertEqual(r["status"], "tiered")
        self.assertEqual({c["tier_dimension"] for c in r["components"]}, {"user_category"})
        r = parse_fee("A室：17,000円 B室：13,000円")
        self.assertEqual({c["tier_dimension"] for c in r["components"]}, {"service_option"})
        r = parse_fee("3,500円（6日から7日は6,000円）")
        first, later = r["components"]
        self.assertEqual((first["tier_lower"], first["tier_upper"]), (1, 5))
        self.assertEqual((later["tier_lower"], later["tier_upper"], later["amount_min_yen"]), (6, 7, 6000))

    def test_add_ons_and_reduction_notes_are_not_base_fees(self):
        r = parse_fee("8,000（他院分娩の場合初回利用時のみ2000円加算）１泊2日料金")
        self.assertEqual(r["status"], "single_amount")
        self.assertEqual(r["components"][1]["amount_role"], "add_on")
        r = parse_fee("5,500円（1子につき5回までの2,500円割引適用後の利用料）")
        self.assertEqual(r["components"][0]["amount_basis"], "after_reduction")
        self.assertEqual(r["components"][1]["amount_role"], "reduction_policy_note")
        self.assertEqual(parse_fee("問7-12-3「※その他」へ記載")["components"], [])


    def test_clock_times_and_age_notes_are_not_amounts(self):
        r = parse_fee("9:30～19:00：4,900円 9:30～13:00：1,800円 9:30～15:30及び13:00～19:00：3,100円")
        self.assertEqual([c["amount_min_yen"] for c in r["components"]], [4900, 1800, 3100])
        self.assertEqual({c["tier_dimension"] for c in r["components"]}, {"duration"})
        r = parse_fee("1日型：1500 ※月齢0～4まで利用可能 3時間型：750 2時間型：500")
        self.assertEqual([c["amount_min_yen"] for c in r["components"]], [1500, 750, 500])

    def test_header_scope_is_carried_to_nested_prices(self):
        r = parse_fee("1～5回目：4時間0円・8時間300円 6回目以降：4時間1,400円・8時間2,000円")
        scopes = [(c["tier_dimension"], c["scope_dimension"], c["scope_lower"]) for c in r["components"]]
        self.assertEqual(scopes, [("duration", "use_sequence", 1), ("duration", "use_sequence", 1),
                                  ("duration", "use_sequence", 6), ("duration", "use_sequence", 6)])
        r = parse_fee("生後3か月まで：5回まで5,300円、6-7回は7,800円 生後4か月から1歳未満：5回まで6,300円、6-7回8,800円")
        self.assertEqual([(c["scope_lower"], c["scope_upper"]) for c in r["components"]],
                         [(0, 3), (0, 3), (4, 11), (4, 11)])

    def test_income_bounds_survive_in_scope(self):
        r = parse_fee("市町村民税の所得割課税額301,000円以上：1泊2日19,800円・2泊目以降9,900円/泊 "
                      "市町村民税の所得割課税額48,600円以上301,000円未満：1泊2日13,200円・2泊目以降6,600円/泊 "
                      "市町村民税の所得割課税額48,600円未満：1泊2日6,600円・2泊目以降3,300円/泊")
        bounds = [(c["scope_dimension"], c["scope_lower"], c["scope_upper"]) for c in r["components"]]
        self.assertEqual(bounds, [("income", 301000, None)] * 2 + [("income", 48600, 301000)] * 2
                         + [("income", None, 48600)] * 2)
        self.assertNotIn(301000, [c["amount_min_yen"] for c in r["components"]])

    def test_infant_age_bounds(self):
        from postnatal_fee_parser import classify_label
        cases = {"（月齢）3か月以内": (0, 3), "4~5か月児": (4, 5), "6か月児以降": (6, None),
                 "生後4か月未満": (0, 3), "生後4か月から1歳未満": (4, 11)}
        for label, bounds in cases.items():
            info = classify_label(label)
            self.assertEqual((info["tier_lower"], info["tier_upper"]), bounds, label)


class MunicipalityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        summary = read_csv(DERIVED / "nationwide_municipality_postnatal_taxable_summary.csv")
        cls.master = build_master(summary)
        cls.index = build_name_index(cls.master)

    def test_check_digit(self):
        self.assertEqual(lg_code6("01100"), "011002")
        self.assertEqual(lg_code6("01101"), "011011")
        self.assertEqual(lg_code6("13101"), "131016")

    def test_wards_roll_up_to_designated_city(self):
        by_code = {r["birthnavi_municipality_code"]: r for r in self.master}
        self.assertEqual(by_code["01101"]["implementing_body_code"], "01100")
        self.assertEqual(by_code["13101"]["implementing_body_code"], "13101")
        self.assertEqual(len({r["implementing_body_code"] for r in self.master}), 1741)

    def test_address_location(self):
        self.assertEqual(locate_address("札幌市中央区旭ヶ丘２丁目２－７", "北海道", self.index)[0], "01101")
        self.assertEqual(locate_address("東京都府中市若松町2-7-20", "", self.index)[0], "13206")
        self.assertEqual(locate_address("岩手盛岡市愛宕町2番51号", "", self.index)[0], "03201")


class OutputTests(unittest.TestCase):
    def test_outputs_exist_and_are_consistent(self):
        status = read_csv(DERIVED / "postnatal_program_status.csv")
        self.assertEqual(len(status), 1741)
        self.assertTrue({r["program_status"] for r in status} <= {
            "implemented_confirmed", "not_implemented_confirmed", "absent_from_official_list",
            "listed_without_details", "unknown"})
        components = read_csv(DERIVED / "postnatal_fee_components.csv")
        for row in components:
            if row["amount_role"] == "fee":
                self.assertNotEqual(row["amount_min_yen"], "")
        self.assertFalse(any(
            r["tier_dimension"] == "income" and int(r["amount_min_yen"]) in {48600, 133000, 301000}
            for r in components))
        manual = read_csv(QUALITY / "postnatal_fee_manual_parse.csv")
        self.assertTrue(all(r["review_decision"] in {"resolved", "ambiguous"} for r in manual))
        contracts = read_csv(DERIVED / "postnatal_contracts.csv")
        keys = Counter((r["resident_municipality_code"], r["provider_id"], r["birth_navi_id"]) for r in contracts)
        self.assertEqual(max(keys.values()), 1)

    def test_december_snapshots_are_not_empty(self):
        # The rebuild must never replace committed December observations with empty
        # tables when work/ caches are absent (it falls back to these files).
        snap = ROOT / "data" / "snapshots" / "2026"
        for name in ("postnatal_household_relations.csv", "postnatal_household_services.csv",
                     "postnatal_municipality_program_observations.csv"):
            self.assertGreater(len(read_csv(snap / name)), 0, name)
        contracts = read_csv(DERIVED / "postnatal_contracts.csv")
        self.assertTrue(any("2026-12_contract_discovery" in r["evidence_rounds"] for r in contracts))


if __name__ == "__main__":
    unittest.main()
