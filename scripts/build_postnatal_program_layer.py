#!/usr/bin/env python3
"""Build a municipality-program-centred layer for postnatal-care analysis.

Postnatal care (産後ケア事業) is a municipal program: the municipality decides
eligibility, the number of uses and the user charge, and contracts providers.
The earlier tables store one row per displayed service option, which makes
municipal comparisons hard. This script adds tables keyed on the
implementing municipality without changing any existing file.

Inputs (all existing unless noted)
  data/derived/2026/nationwide_municipality_postnatal_taxable_summary.csv
  data/derived/2026/nationwide_postnatal_taxable_fees.csv
  data/snapshots/2026/nationwide_postnatal_taxable_relations.csv
  data/derived/2026/providers.csv, data/snapshots/2026/facilities.csv
  data/quality/2026/postnatal_fee_manual_parse.csv
  work/postnatal_household_cache/*.json            (optional, local cache)
  data/quality/2026/postnatal_program_external_evidence.csv   (optional)

Outputs
  data/snapshots/2026/postnatal_household_relations.csv
  data/snapshots/2026/postnatal_household_services.csv
  data/snapshots/2026/postnatal_municipality_program_observations.csv
  data/derived/2026/postnatal_municipality_master.csv
  data/derived/2026/postnatal_contracts.csv
  data/derived/2026/postnatal_service_attributes.csv
  data/derived/2026/postnatal_fee_components.csv
  data/derived/2026/postnatal_municipality_fee_index.csv
  data/derived/2026/postnatal_program_status.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_western_japan_postnatal_taxable import (  # noqa: E402
    INCLUDED_SERVICE_NAMES, PREFECTURES, SERVICE_NAMES, USAGE_TYPE_NAMES,
    clean_text, display_acceptance, display_age, display_included_services,
    display_value, format_modified_at,
)
from postnatal_fee_parser import PARSER_VERSION, parse_fee  # noqa: E402

BUILD_VERSION = "postnatal-program-layer-1.2.0"
HOUSEHOLD_TYPES = {"1": "住民税課税世帯", "2": "住民税非課税世帯", "3": "生活保護世帯"}
PROCEDURE_NAMES = {
    1: "自治体の子育てアプリからの申請", 2: "自治体HPからの電子申請",
    3: "自治体へのオンライン申請（アプリ・HP以外）", 4: "各種家庭訪問時に対面で申請",
    5: "自治体への電話申請", 6: "自治体への郵送申請", 7: "自治体窓口にて対面で申請",
    8: "産後ケア事業施設へのオンライン申請", 9: "産後ケア事業施設へのオンライン以外での申請",
    10: "その他",
}
PREF_NAMES = set(PREFECTURES.values())
PREF_SHORT = {re.sub(r"[都道府県]$", "", n): n for n in PREF_NAMES}
PREF_SHORT["北海道"] = "北海道"
COMPARABLE_UNITS = {"unspecified", "per_use", "per_day", "per_night"}


# ----------------------------------------------------------------- helpers
def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or (list(rows[0]) if rows else [])
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})


def lg_code6(code5: str) -> str:
    """Append the JIS X 0402 check digit to a five-digit local-government code."""
    digits = [int(c) for c in code5]
    total = sum(d * w for d, w in zip(digits, (6, 5, 4, 3, 2)))
    return code5 + str((11 - total % 11) % 10)


def to_int(text: str) -> int | None:
    m = re.search(r"\d+", unicodedata.normalize("NFKC", text or "").replace(",", ""))
    return int(m.group()) if m else None


# --------------------------------------------------- municipality master
def build_master(summary: list[dict]) -> list[dict]:
    by_pref_name = {(r["resident_prefecture_code"], r["resident_municipality_name"]): r for r in summary}
    rows = []
    for r in summary:
        code, name, pref = r["resident_municipality_code"], r["resident_municipality_name"], r["resident_prefecture_code"]
        parent = None
        m = re.match(r"^(.+?市)(.+区)$", name)
        if m:
            parent = by_pref_name.get((pref, m.group(1)))
        is_ward = parent is not None
        rows.append({
            "birthnavi_municipality_code": code,
            "lg_code": lg_code6(code),
            "prefecture_code": pref,
            "prefecture_name": r["resident_prefecture_name"],
            "municipality_name": name,
            "unit_type": "designated_city_ward" if is_ward else (
                "tokyo_special_ward" if pref == "13" and code.startswith("131") else "municipality"),
            "implementing_body_code": parent["resident_municipality_code"] if is_ward else code,
            "implementing_body_lg_code": lg_code6(parent["resident_municipality_code"] if is_ward else code),
            "implementing_body_name": parent["resident_municipality_name"] if is_ward else name,
            "note": "行政区は実施主体（政令指定都市）に集約" if is_ward else "",
        })
    return rows


# ------------------------------------------------ provider location by address
def build_name_index(master: list[dict]) -> dict[str, list[tuple[str, str]]]:
    index = defaultdict(list)
    for r in master:
        index[r["prefecture_name"]].append((r["municipality_name"], r["birthnavi_municipality_code"]))
    for pref in index:
        index[pref].sort(key=lambda x: -len(x[0]))
    return index


def locate_address(address: str, fallback_pref: str, index) -> tuple[str, str]:
    text = unicodedata.normalize("NFKC", address or "").replace(" ", "")
    for variant, standard in (("塩竃", "塩竈"), ("諌早", "諫早"), ("宮﨑", "宮崎"), ("檮原", "梼原")):
        text = text.replace(variant, standard)
    if not text:
        return "", ""
    pref = None
    for full in sorted(PREF_NAMES, key=len, reverse=True):
        if text.startswith(full):
            pref, text = full, text[len(full):]
            break
    if pref is None:
        for short, full in sorted(PREF_SHORT.items(), key=lambda x: -len(x[0])):
            if text.startswith(short) and short != full:
                pref, text = full, text[len(short):]
                break
    pref = pref or fallback_pref
    candidates = index.get(pref, [])
    for attempt in (text, re.sub(r"^[^市区町村]{1,6}?郡", "", text)):
        for name, code in candidates:
            if attempt.startswith(name):
                return code, "address_prefix_match"
    return "", ""


# ------------------------------------------------------ cache conversion
def municipal_block(observation: dict) -> dict:
    return ((observation.get("postnatalCareData") or {}).get("municipalityPostnatalCare")) or {}


def cache_service_rows(observation: dict, relation: dict, provider_id: str, listing_role: str) -> tuple[dict, list[dict]]:
    household = observation["household_type_code"]
    muni = observation["municipality_code"]
    pref = muni[:2]
    facility = observation.get("facility") or {}
    block = municipal_block(observation)
    care = block.get("postnatalCare") or {}
    care_types = care.get("postnatalCareTypes") or []
    usage = care.get("usageTypes") or []
    eligibility = "; ".join(USAGE_TYPE_NAMES[x] for x in usage if x in USAGE_TYPE_NAMES) if usage \
        else ("備考欄に記載" if care.get("usageTypeOther") else ("ー" if block else ""))
    modified = facility.get("lastModifiedAt") or ""
    common = {
        "provider_id": provider_id,
        "birth_navi_id": observation["birth_navi_id"],
        "listing_role": listing_role,
        "resident_prefecture_code": pref,
        "resident_prefecture_name": PREFECTURES.get(pref, ""),
        "resident_municipality_code": muni,
        "resident_municipality_name": relation.get("municipality_name", ""),
        "household_type_code": household,
        "household_type": HOUSEHOLD_TYPES[household],
        "facility_name_displayed": clean_text(facility.get("name")),
        "source_last_modified_at": modified,
        "source_last_modified_text": format_modified_at(modified),
        "source_url": observation["source_url"],
        "retrieved_at_utc": observation["retrieved_at_utc"],
        "collector_version": observation.get("collector_version", ""),
    }
    if observation.get("error_status"):
        detail = observation["error_status"]
    elif not block:
        detail = "no_municipal_contract_displayed"
    elif care_types:
        detail = "services_displayed"
    else:
        detail = "no_service_details_displayed_after_selection"
    rel = {
        **common,
        "eligibility_text": eligibility,
        "overall_remarks": clean_text(care.get("usageTypeOther")) if care.get("usageTypeOther") is not None else ("ー" if block else ""),
        "observed_service_count": len(care_types),
        "detail_status": detail,
    }
    services = []
    municipal_types = {int(t["type"]): t for t in (block.get("types") or [])}
    option_index = Counter()
    for item in sorted(care_types, key=lambda x: (int(x["type"]), int(x.get("id", 0)))):
        stype = int(item["type"])
        option_index[stype] += 1
        hh = [x for x in (item.get("postnatalCareHouseholdType") or []) if str(x.get("type")) == household]
        hh = hh[0] if hh else {}
        if stype == 4:
            included = multiple = sibling = notes = ""
        else:
            included = display_included_services(stype, hh.get("includedServices"))
            multiple = display_acceptance(item.get("canMultipleBabies"), item.get("multipleBabiesCost"))
            sibling = display_acceptance(item.get("canSibling"), item.get("siblingCost"))
            notes = clean_text(hh.get("includedServiceOther")) if hh.get("includedServiceOther") is not None else "ー"
        services.append({
            **common,
            "postnatal_care_type_code": str(stype),
            "postnatal_care_type": SERVICE_NAMES.get(stype, f"code:{stype}"),
            "postnatal_care_option_index": option_index[stype],
            "postnatal_care_source_id": item.get("id", ""),
            "fee_text": display_value(hh.get("cost"), "円"),
            "fee_includes_text": included,
            "max_use_text": display_value(municipal_types.get(stype, {}).get("maxAvailableDays"), "日間"),
            "eligible_infant_age_text": display_age(item.get("minAvailableMonth"), item.get("maxAvailableMonth")),
            "multiple_birth_acceptance_text": multiple,
            "sibling_acceptance_text": sibling,
            "service_notes_text": notes,
        })
    return rel, services


# ------------------------------------------------------- service attributes
def acceptance(text: str) -> tuple[str, str]:
    t = (text or "").strip()
    if t.startswith("あり"):
        fee = to_int(t.split("/", 1)[1]) if "/" in t else None
        return "1", "" if fee is None else str(fee)
    if t == "なし":
        return "0", ""
    return "", ""


def infant_age(text: str) -> tuple[str, str]:
    nums = [int(x) for x in re.findall(r"生後(\d+)ヶ月", text or "")]
    if "~" in (text or "") and len(nums) == 2:
        return str(nums[0]), str(nums[1])
    if "以上" in (text or "") and nums:
        return str(nums[0]), ""
    if "まで" in (text or "") and nums:
        return "", str(nums[0])
    return "", ""


def service_attributes(row: dict) -> dict:
    includes = row.get("fee_includes_text", "")
    multi, multi_fee = acceptance(row.get("multiple_birth_acceptance_text", ""))
    sib, sib_fee = acceptance(row.get("sibling_acceptance_text", ""))
    age_min, age_max = infant_age(row.get("eligible_infant_age_text", ""))
    max_days = to_int(row.get("max_use_text", "")) if "日間" in row.get("max_use_text", "") else None
    elig = row.get("eligibility_text", "")
    out = {
        "service_key": row["service_key"],
        "implementing_body_code": row["implementing_body_code"],
        "resident_municipality_code": row["resident_municipality_code"],
        "provider_id": row["provider_id"], "birth_navi_id": row["birth_navi_id"],
        "household_type_code": row["household_type_code"],
        "postnatal_care_type_code": row["postnatal_care_type_code"],
        "postnatal_care_type": row["postnatal_care_type"],
        "max_available_days": "" if max_days is None else max_days,
        "infant_age_min_months": age_min, "infant_age_max_months": age_max,
        "multiple_birth_accepted": multi, "multiple_birth_extra_fee_yen": multi_fee,
        "sibling_accepted": sib, "sibling_extra_fee_yen": sib_fee,
        "eligibility_anyone": "1" if "どなたでも" in elig else ("0" if elig and elig not in {"ー", "備考欄に記載"} else ""),
        "eligibility_own_delivery_only": "1" if "分娩する方のみ" in elig else ("0" if elig and elig not in {"ー", "備考欄に記載"} else ""),
        "eligibility_own_prenatal_only": "1" if "妊婦健診を受診した方のみ" in elig else ("0" if elig and elig not in {"ー", "備考欄に記載"} else ""),
    }
    applicable = row["postnatal_care_type_code"] != "4"
    for code, label in INCLUDED_SERVICE_NAMES.items():
        key = f"includes_{['', 'mother_meals', 'formula_milk', 'baby_food', 'diapers', 'private_room', 'bottle_sterilization', 'laundry'][code]}"
        out[key] = ("1" if label in includes else "0") if applicable and includes not in {"", None} else ""
    return out


# ------------------------------------------------------------------ main
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--from-snapshots", action="store_true",
                        help="use the committed December snapshot tables instead of work/ caches")
    args = parser.parse_args()
    root = args.root
    snap, der, qual = root / "data/snapshots/2026", root / "data/derived/2026", root / "data/quality/2026"

    summary = read_csv(der / "nationwide_municipality_postnatal_taxable_summary.csv")
    master = build_master(summary)
    master_by_code = {r["birthnavi_municipality_code"]: r for r in master}
    write_csv(der / "postnatal_municipality_master.csv", master)

    providers = {r["provider_id"]: r for r in read_csv(der / "providers.csv")}
    listing_map = {r["birth_navi_id"]: r for r in read_csv(der / "provider_listing_map.csv")}
    facilities = {r["birth_navi_id"]: r for r in read_csv(snap / "facilities.csv")}
    base_relations = read_csv(der / "municipality_postnatal_services.csv")
    rel_by_key = {(r["birth_navi_id"], r["municipality_code"]): r for r in base_relations}

    # ---- provider location
    name_index = build_name_index(master)
    provider_location = {}
    for pid, p in providers.items():
        fac = facilities.get(p["representative_birth_navi_id"], {})
        fallback = PREFECTURES.get(f"{int(fac['prefecture_id']):02d}", "") if fac.get("prefecture_id") else ""
        code, method = locate_address(p.get("public_address", ""), fallback, name_index)
        provider_location[pid] = (code, method)

    # ---- October taxable observations (existing tables)
    taxable_services = read_csv(der / "nationwide_postnatal_taxable_fees.csv")
    taxable_relations = read_csv(snap / "nationwide_postnatal_taxable_relations.csv")
    for r in taxable_services:
        r["observation_round"] = "2026-10_taxable"
    for r in taxable_relations:
        r["observation_round"] = "2026-10_taxable"

    # ---- December cache observations (households 2/3 and contract discovery)
    cache_dir = root / "work/postnatal_household_cache"
    cache_paths = [] if args.from_snapshots or not cache_dir.exists() else sorted(cache_dir.glob("*.json"))
    use_cache = bool(cache_paths)
    if not use_cache:
        # A fresh checkout has no work/ cache. Never overwrite the committed December
        # observations with empty tables: read them back as inputs instead.
        snapshot_inputs = [snap / "postnatal_household_relations.csv", snap / "postnatal_household_services.csv",
                           snap / "postnatal_municipality_program_observations.csv"]
        missing = [p.name for p in snapshot_inputs if not p.exists()]
        if missing:
            raise SystemExit("no work/postnatal_household_cache and missing snapshot inputs: " + ", ".join(missing))
        print("no local cache: using committed December snapshot tables", file=sys.stderr)
    new_relations, new_services, program_obs = [], [], []
    for path in cache_paths:
        obs = json.loads(path.read_text(encoding="utf-8"))
        key = (obs["birth_navi_id"], obs["municipality_code"])
        base = rel_by_key.get(key)
        mapped = listing_map.get(obs["birth_navi_id"], {})
        provider_id = base["provider_id"] if base else mapped.get("provider_id", f"GCP-{obs['birth_navi_id']}")
        role = base["listing_role"] if base else "facility_listing_discovered_contract"
        relation_meta = base or {"municipality_name": master_by_code.get(obs["municipality_code"], {}).get("municipality_name", "")}
        rel, services = cache_service_rows(obs, relation_meta, provider_id, role)
        rel["observation_round"] = "2026-12_households" if base else "2026-12_contract_discovery"
        for s in services:
            s["observation_round"] = rel["observation_round"]
        if not base and rel["detail_status"] == "no_municipal_contract_displayed":
            continue  # probe found no contract: not a relation
        new_relations.append(rel)
        new_services.extend(services)
        block = municipal_block(obs)
        if block:
            program_obs.append({
                "resident_municipality_code": obs["municipality_code"],
                "birth_navi_id": obs["birth_navi_id"],
                "household_type_code": obs["household_type_code"],
                "is_conducted": {True: "1", False: "0"}.get(block.get("isConducted"), ""),
                "program_url": block.get("url") or "",
                "max_available_days_text": clean_text(block.get("maxAvailableDaysText")),
                "max_available_days_by_type": ";".join(
                    f"{t['type']}:{t['maxAvailableDays']}" for t in (block.get("types") or []) if t.get("maxAvailableDays")),
                "program_care_type_codes": ";".join(str(t["type"]) for t in (block.get("types") or [])),
                "procedure_codes": ";".join(str(p["type"]) for p in (block.get("procedures") or [])),
                "procedure_labels": ";".join(PROCEDURE_NAMES.get(p["type"], str(p["type"])) for p in (block.get("procedures") or [])),
                "retrieved_at_utc": obs["retrieved_at_utc"],
            })
    if use_cache:
        write_csv(snap / "postnatal_household_relations.csv", new_relations)
        write_csv(snap / "postnatal_household_services.csv", new_services)
    else:
        new_relations = read_csv(snap / "postnatal_household_relations.csv")
        new_services = read_csv(snap / "postnatal_household_services.csv")

    # one program observation per municipality (most frequent variant) + variant count
    prog_by_muni = defaultdict(list)
    for p in program_obs:
        prog_by_muni[p["resident_municipality_code"]].append(p)
    program_rows = []
    for code, obs_list in sorted(prog_by_muni.items()):
        variant_key = lambda p: (p["is_conducted"], p["program_url"], p["max_available_days_text"],
                                 p["max_available_days_by_type"], p["procedure_codes"])
        counts = Counter(variant_key(p) for p in obs_list)
        top = counts.most_common(1)[0][0]
        rep = next(p for p in obs_list if variant_key(p) == top)
        m = master_by_code.get(code, {})
        program_rows.append({
            "resident_municipality_code": code,
            "resident_municipality_name": m.get("municipality_name", ""),
            "implementing_body_code": m.get("implementing_body_code", code),
            **{k: rep[k] for k in ("is_conducted", "program_url", "max_available_days_text",
                                   "max_available_days_by_type", "program_care_type_codes",
                                   "procedure_codes", "procedure_labels")},
            "observation_count": len(obs_list),
            "distinct_variant_count": len(counts),
            "retrieved_at_utc_max": max(p["retrieved_at_utc"] for p in obs_list),
        })
    if use_cache:
        write_csv(snap / "postnatal_municipality_program_observations.csv", program_rows)
    else:
        program_rows = read_csv(snap / "postnatal_municipality_program_observations.csv")

    # ---- unified service rows
    all_services = taxable_services + new_services
    all_relations = taxable_relations + new_relations
    rel_lookup = {(r["birth_navi_id"], r["resident_municipality_code"], r["household_type_code"], r["observation_round"]): r
                  for r in all_relations}
    for i, s in enumerate(all_services, 1):
        m = master_by_code.get(s["resident_municipality_code"], {})
        s["implementing_body_code"] = m.get("implementing_body_code", s["resident_municipality_code"])
        rel = rel_lookup.get((s["birth_navi_id"], s["resident_municipality_code"], s["household_type_code"], s["observation_round"]), {})
        s["eligibility_text"] = rel.get("eligibility_text", "")
        s["service_key"] = "|".join([s["observation_round"], s["resident_municipality_code"], s["birth_navi_id"],
                                     s["household_type_code"], s["postnatal_care_type_code"],
                                     str(s["postnatal_care_option_index"])])
    write_csv(der / "postnatal_service_attributes.csv", [service_attributes(s) for s in all_services])

    # ---- contracts (municipality x provider)
    contracts = {}
    for r in all_relations:
        if r.get("detail_status") in {"source_page_not_found"}:
            continue
        key = (r["resident_municipality_code"], r["provider_id"], r["birth_navi_id"])
        c = contracts.setdefault(key, {
            "resident_municipality_code": r["resident_municipality_code"],
            "resident_municipality_name": master_by_code.get(r["resident_municipality_code"], {}).get("municipality_name", ""),
            "implementing_body_code": master_by_code.get(r["resident_municipality_code"], {}).get("implementing_body_code", r["resident_municipality_code"]),
            "provider_id": r["provider_id"], "birth_navi_id": r["birth_navi_id"],
            "listing_role": r["listing_role"], "rounds": set(), "types": set(), "households": set(),
        })
        c["rounds"].add(r["observation_round"])
        c["households"].add(r["household_type_code"])
    for s in all_services:
        key = (s["resident_municipality_code"], s["provider_id"], s["birth_navi_id"])
        if key in contracts:
            contracts[key]["types"].add(s["postnatal_care_type_code"])
    for key, r in rel_by_key.items():  # annual snapshot relations (all retained)
        c = contracts.setdefault((r["municipality_code"], r["provider_id"], r["birth_navi_id"]), {
            "resident_municipality_code": r["municipality_code"], "resident_municipality_name": r["municipality_name"],
            "implementing_body_code": master_by_code.get(r["municipality_code"], {}).get("implementing_body_code", r["municipality_code"]),
            "provider_id": r["provider_id"], "birth_navi_id": r["birth_navi_id"], "listing_role": r["listing_role"],
            "rounds": set(), "types": set(), "households": set()})
        c["rounds"].add("2026-10_annual_snapshot")
        if not c["types"]:
            c["types"].update(x for x in r["postnatal_care_type_codes"].split(";") if x)
    contract_rows = []
    for c in contracts.values():
        loc_code, method = provider_location.get(c["provider_id"], ("", ""))
        loc_body = master_by_code.get(loc_code, {}).get("implementing_body_code", "") if loc_code else ""
        if not loc_code:
            relation = "unknown"
        elif loc_body == c["implementing_body_code"]:
            relation = "same_municipality"
        elif loc_code[:2] == c["resident_municipality_code"][:2]:
            relation = "other_municipality_same_prefecture"
        else:
            relation = "other_prefecture"
        p = providers.get(c["provider_id"], {})
        contract_rows.append({
            "implementing_body_code": c["implementing_body_code"],
            "resident_municipality_code": c["resident_municipality_code"],
            "resident_municipality_name": c["resident_municipality_name"],
            "provider_id": c["provider_id"], "birth_navi_id": c["birth_navi_id"],
            "provider_name": p.get("provider_name", ""), "provider_type": p.get("provider_type", ""),
            "listing_role": c["listing_role"],
            "postnatal_care_type_codes": ";".join(sorted(c["types"])),
            "offers_short_stay": int("1" in c["types"]), "offers_day_individual": int("2" in c["types"]),
            "offers_day_group": int("3" in c["types"]), "offers_outreach": int("4" in c["types"]),
            "household_types_observed": ";".join(sorted(c["households"])),
            "evidence_rounds": ";".join(sorted(c["rounds"])),
            "provider_location_municipality_code": loc_code,
            "provider_location_implementing_body_code": loc_body,
            "provider_location_method": method,
            "provider_location_relation": relation,
            "provider_latitude": p.get("latitude", ""), "provider_longitude": p.get("longitude", ""),
            "coordinate_is_address_representative_point": p.get("coordinate_is_address_representative_point", ""),
        })
    contract_rows.sort(key=lambda r: (r["resident_municipality_code"], int(r["birth_navi_id"])))
    write_csv(der / "postnatal_contracts.csv", contract_rows)

    # ---- fee components
    manual = defaultdict(list)
    for r in read_csv(qual / "postnatal_fee_manual_parse.csv"):
        manual[r["fee_text"]].append(r)
    components = []
    status_by_service = {}
    for s in all_services:
        text = s["fee_text"]
        if text in manual:
            comps = [{
                **{k: r[k] for k in ("tier_dimension", "tier_label", "tier_lower", "tier_upper", "tier_unit",
                                     "price_unit", "amount_role", "amount_basis")},
                "amount_min_yen": int(r["amount_min_yen"]), "amount_max_yen": int(r["amount_max_yen"]),
                "amount_is_range": int(r["amount_min_yen"] != r["amount_max_yen"]), "open_ended_range": 0,
                "segment_text": r["tier_label"], "unit_source": "manual",
                "scope_dimension": "", "scope_label": "", "scope_lower": None, "scope_upper": None, "scope_unit": "",
            } for r in sorted(manual[text], key=lambda x: int(x["component_index"]))]
            ambiguous = any(r["review_decision"] == "ambiguous" for r in manual[text])
            status, flags, method = ("ambiguous_manual" if ambiguous else "manual_parse"), parse_fee(text)["flags"], "manual"
        else:
            parsed = parse_fee(text)
            comps, status, flags, method = parsed["components"], parsed["status"], parsed["flags"], "rule"
        status_by_service[s["service_key"]] = (status, flags)
        for i, c in enumerate(comps, 1):
            components.append({
                "service_key": s["service_key"], "component_index": i,
                "observation_round": s["observation_round"],
                "implementing_body_code": s["implementing_body_code"],
                "resident_municipality_code": s["resident_municipality_code"],
                "provider_id": s["provider_id"], "birth_navi_id": s["birth_navi_id"],
                "household_type_code": s["household_type_code"],
                "postnatal_care_type_code": s["postnatal_care_type_code"],
                "postnatal_care_type": s["postnatal_care_type"],
                "fee_text": text, "fee_parse_status": status, "parse_method": method,
                "tier_dimension": c["tier_dimension"], "tier_label": c["tier_label"],
                "tier_lower": c["tier_lower"], "tier_upper": c["tier_upper"], "tier_unit": c["tier_unit"],
                "scope_dimension": c["scope_dimension"], "scope_label": c["scope_label"],
                "scope_lower": c["scope_lower"], "scope_upper": c["scope_upper"], "scope_unit": c["scope_unit"],
                "amount_min_yen": c["amount_min_yen"],
                "amount_max_yen": c["amount_max_yen"] if c["amount_max_yen"] is not None else "",
                "amount_is_range": c["amount_is_range"], "open_ended_range": c["open_ended_range"],
                "price_unit": c["price_unit"], "amount_role": c["amount_role"], "amount_basis": c["amount_basis"],
                "meal_extra": flags["meal_extra"], "variable_amount": flags["variable"],
                "transport_extra": flags["transport_extra"], "mentions_reduction": flags["mentions_reduction"],
                "parser_version": PARSER_VERSION,
            })
    write_csv(der / "postnatal_fee_components.csv", components)

    # ---- municipality fee index (implementing body x care type x household)
    groups = defaultdict(list)
    for s in all_services:
        groups[(s["implementing_body_code"], s["postnatal_care_type_code"], s["household_type_code"])].append(s)
    comps_by_service = defaultdict(list)
    for c in components:
        comps_by_service[c["service_key"]].append(c)
    index_rows = []
    for (body, ctype, hh), services in sorted(groups.items()):
        rounds = ";".join(sorted({s["observation_round"] for s in services}))
        first, later, excluded_units = [], [], Counter()
        dims = Counter()
        no_amount = 0
        for s in services:
            st, _ = status_by_service[s["service_key"]]
            cs = [c for c in comps_by_service[s["service_key"]] if c["amount_role"] == "fee" and c["amount_basis"] != "before_reduction"]
            if not cs:
                no_amount += 1
            for c in cs:
                dims[c["tier_dimension"]] += 1
                if c["scope_dimension"]:
                    dims[c["scope_dimension"]] += 1
                if c["price_unit"] not in COMPARABLE_UNITS or c["tier_dimension"] == "unspecified_alternatives":
                    excluded_units[c["price_unit"]] += 1
                    continue
                lo = c["amount_min_yen"]
                hi = c["amount_max_yen"] if c["amount_max_yen"] != "" else lo
                # a later-use price is a use_sequence tier, or a price nested under one ("6回目以降:4時間…")
                is_later = (c["tier_dimension"] == "use_sequence" and c["tier_lower"] not in (None, "", 1, "1")) or \
                    (c["scope_dimension"] == "use_sequence" and c["scope_lower"] not in (None, "", 1, "1"))
                (later if is_later else first).append((lo, hi))
        m = master_by_code.get(body, {})
        firsts = [x for pair in first for x in pair]
        index_rows.append({
            "implementing_body_code": body,
            "implementing_body_name": m.get("implementing_body_name", m.get("municipality_name", "")),
            "prefecture_code": body[:2],
            "postnatal_care_type_code": ctype, "postnatal_care_type": SERVICE_NAMES.get(int(ctype), ctype),
            "household_type_code": hh, "household_type": HOUSEHOLD_TYPES[hh],
            "observation_rounds": rounds,
            "service_row_count": len(services),
            "provider_count": len({s["provider_id"] for s in services}),
            "distinct_fee_text_count": len({s["fee_text"] for s in services}),
            "fee_uniform_across_providers": int(len({s["fee_text"] for s in services if s["fee_text"] not in {"ー", ""}}) == 1),
            "rows_without_amount": no_amount,
            "first_use_fee_min_yen": min(firsts) if firsts else "",
            "first_use_fee_median_yen": statistics.median([lo for lo, _ in first]) if first else "",
            "first_use_fee_max_yen": max(firsts) if firsts else "",
            "later_use_fee_min_yen": min(x for p in later for x in p) if later else "",
            "later_use_fee_max_yen": max(x for p in later for x in p) if later else "",
            "first_use_free_available": int(bool(first) and min(firsts) == 0),
            "has_use_sequence_tiers": int(dims["use_sequence"] > 0),
            "has_duration_tiers": int(dims["duration"] > 0),
            "has_income_tiers": int(dims["income"] > 0),
            "has_infant_age_tiers": int(dims["infant_age"] > 0),
            "has_user_category_tiers": int(dims["user_category"] > 0),
            "components_excluded_noncomparable_unit": sum(excluded_units.values()),
            "excluded_units": ";".join(f"{k}:{v}" for k, v in sorted(excluded_units.items())),
            "comparability_note": (
                "no_amount" if not first and not later else
                "first_use_not_shown" if not first else
                "includes_tiers" if any(dims[d] for d in ("use_sequence", "duration", "income", "infant_age", "service_option", "user_category")) else
                "single_level"),
        })
    write_csv(der / "postnatal_municipality_fee_index.csv", index_rows)

    # ---- program status per implementing body
    external = defaultdict(list)
    for r in read_csv(qual / "postnatal_program_external_evidence.csv"):
        external[r["implementing_body_code"]].append(r)
    contracts_by_body = defaultdict(list)
    for c in contract_rows:
        contracts_by_body[c["implementing_body_code"]].append(c)
    services_by_body = defaultdict(list)
    for s in all_services:
        services_by_body[s["implementing_body_code"]].append(s)
    prog_by_body = defaultdict(list)
    for p in program_rows:
        prog_by_body[p["implementing_body_code"]].append(p)
    bodies = sorted({r["implementing_body_code"] for r in master})
    status_rows = []
    for body in bodies:
        m = master_by_code[body]
        cs, ss, ps = contracts_by_body.get(body, []), services_by_body.get(body, []), prog_by_body.get(body, [])
        conducted = {p["is_conducted"] for p in ps if p["is_conducted"]}
        ext = external.get(body, [])
        ext_status = ext[0]["evidence_status"] if ext else ""
        ext_strength = ext[0].get("evidence_strength", "") if ext else ""
        if ss or "1" in conducted:
            final, basis = "implemented_confirmed", "birth_navi"
        elif ext_status == "implemented":
            final, basis = "implemented_confirmed", "external_source"
        elif ext_status == "not_implemented" and ext_strength == "absent_from_official_list":
            final, basis = "absent_from_official_list", "external_source"
        elif ext_status == "not_implemented":
            final, basis = "not_implemented_confirmed", "external_source"
        elif cs:
            final, basis = "listed_without_details", "birth_navi"
        else:
            final, basis = "unknown", ""
        types_bn = sorted({s["postnatal_care_type_code"] for s in ss} | {t for c in cs for t in c["postnatal_care_type_codes"].split(";") if t})
        status_rows.append({
            "implementing_body_code": body, "implementing_body_lg_code": m["implementing_body_lg_code"],
            "prefecture_code": m["prefecture_code"], "prefecture_name": m["prefecture_name"],
            "implementing_body_name": m["implementing_body_name"],
            "birthnavi_contract_count": len(cs),
            "birthnavi_provider_count": len({c["provider_id"] for c in cs}),
            "birthnavi_service_row_count": len(ss),
            "birthnavi_care_type_codes": ";".join(types_bn),
            "birthnavi_is_conducted": ";".join(sorted(conducted)),
            "program_url": next((p["program_url"] for p in ps if p["program_url"]), ""),
            "max_available_days_text": next((p["max_available_days_text"] for p in ps if p["max_available_days_text"]), ""),
            "contracts_outside_body": sum(c["provider_location_relation"] in {"other_municipality_same_prefecture", "other_prefecture"} for c in cs),
            "contracts_location_unknown": sum(c["provider_location_relation"] == "unknown" for c in cs),
            "external_evidence_status": ext_status,
            "external_evidence_strength": ext_strength,
            "external_evidence_fiscal_year": ext[0].get("evidence_fiscal_year", "") if ext else "",
            "external_taxable_fee_text": ext[0].get("taxable_fee_text", "") if ext else "",
            "external_care_type_codes": ext[0].get("care_type_codes", "") if ext else "",
            "external_evidence_url": ext[0].get("evidence_url", "") if ext else "",
            "external_checked_date": ext[0].get("checked_date", "") if ext else "",
            "program_status": final, "program_status_basis": basis,
        })
    write_csv(der / "postnatal_program_status.csv", status_rows)

    print(json.dumps({
        "build_version": BUILD_VERSION,
        "municipality_master_rows": len(master),
        "implementing_bodies": len(bodies),
        "new_relation_rows": len(new_relations), "new_service_rows": len(new_services),
        "contracts": len(contract_rows), "fee_components": len(components),
        "fee_index_rows": len(index_rows),
        "program_status": Counter(r["program_status"] for r in status_rows),
        "contract_location": Counter(r["provider_location_relation"] for r in contract_rows),
    }, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
