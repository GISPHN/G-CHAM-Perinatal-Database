# Postnatal-care program layer (産後ケア事業)

## Why a program-centred layer

産後ケア事業 is a municipal program (母子保健法第17条の2; a duty to endeavour
since April 2021; a 地域子ども・子育て支援事業 since April 2025). The
municipality decides eligibility, the number of uses and the user charge, and
contracts providers. In the 2026 taxable-household observations, 92% of
municipality × care-type combinations show one fee for every contracted
provider, while the same provider shows different fees for different
municipalities. A fee is therefore an attribute of the municipal program, not
of the provider.

The earlier tables keep one row per displayed service option. They remain
unchanged and are still the source of record. The tables below add a layer
keyed on the **implementing body** (実施主体).

```
postnatal_municipality_master      Birth Navi municipality -> implementing body
  ├─ postnatal_program_status      one row per implementing body (1,741)
  ├─ postnatal_contracts           implementing body x provider listing
  ├─ postnatal_service_attributes  structured conditions per displayed option
  ├─ postnatal_fee_components      fee text split into price components (long)
  └─ postnatal_municipality_fee_index  body x care type x household summary
```

## Key decisions

* **Implementing body.** Birth Navi lists designated-city wards (e.g. 札幌市中央区)
  next to the city. Wards are not implementing bodies, so
  `implementing_body_code` rolls them up to the city. Tokyo special wards remain
  implementing bodies. The 1,912 Birth Navi municipality codes map to 1,741
  implementing bodies.
* **Fee text is decomposed, not reduced to one number.** One text can contain
  prices that vary by use sequence (1～5回目 / 6回目以降, reflecting the national
  2,500 yen × 5 uses reduction), duration, income tier, infant age, room or
  service option. Each price becomes one row in `postnatal_fee_components.csv`
  with its tier, unit and reduction status. Income thresholds such as
  301,000 yen and subsidy shares (うち補助額) are never stored as fees.
  The earlier `fee_max_yen` stored such thresholds for 8 rows; the new layer
  corrects this without changing the earlier table.
* **Nested tiers.** A price under a header keeps the header's condition in
  `scope_*` columns: in `1～5回目：4時間0円・8時間300円 6回目以降：4時間1,400円・8時間2,000円`
  each price is a duration tier whose scope is use 1-5 or use 6+. Prices whose
  tier or scope is a use_sequence starting after the first use are later-use
  prices in the index. Clock times (9:30) and infant-age eligibility notes
  (※月齢0～4まで利用可能) are labels, never amounts.
* **Missing is not zero.** `ー`, contact-required text and pages without
  details produce no fee component. 0 yen is a valid free service.
* **Manual review.** Texts the rules cannot resolve are decomposed by hand in
  `data/quality/2026/postnatal_fee_manual_parse.csv`; texts whose meaning is not
  stated (e.g. `7,000円/12,000円`) are kept as `unspecified_alternatives` and
  excluded from the index.
* **Provider location** is derived from the public address by matching the
  longest municipality name within the prefecture. On standard facility
  listings whose municipality is known, the method agrees in 99.6% of cases.
  Contracts are classified as same municipality, another municipality in the
  prefecture, another prefecture, or unknown (no public address).

## Comparable fee index

`postnatal_municipality_fee_index.csv` summarises fees for each implementing
body × care type × household type:

* `first_use_fee_min/median/max_yen`: user charge for a first use, using only
  components whose unit is unspecified, per use, per day or per night. When a
  text shows a price before and after the fee reduction, the after-reduction
  price is used.
* `later_use_fee_min/max_yen`: charge for later uses when use-sequence tiers
  exist (e.g. 6回目以降).
* Flags for use-sequence, duration, income and infant-age tiers, the number of
  components excluded because of non-comparable units (per hour, per 1泊2日,
  ...), and `comparability_note`.

For a primary analysis use rows with `comparability_note = single_level`; add
`includes_tiers` in sensitivity analyses using the min and max columns.

## Household types and contract discovery (December 2026)

`scripts/collect_postnatal_households.py` requests canonical facility pages
only (`/facilities/{id}?municipality_code=…&household_type=…`). It never
requests `/api/`, which Birth Navi's robots.txt disallows. Requests are
sequential with at least 0.7 s between starts and stop on HTTP 429/503.

1. **Household types.** The 4,600 annual municipality–listing relations were
   requested for 住民税非課税世帯 (2) and 生活保護世帯 (3).
2. **Municipal program block.** Each page also returns a municipality-level
   block: `isConducted`, the municipal program URL, the cumulative-use text and
   application procedures. These are kept in
   `postnatal_municipality_program_observations.csv`.
3. **Contract discovery.** The annual relation table links standard facility
   listings only to the municipality where they are located, but such
   facilities also contract with other municipalities (e.g. a Fuchu hospital
   with Chofu). Every standard facility listing that offers postnatal care was
   probed against every municipality in its prefecture, municipalities without
   any relation first. A probe that returns no municipal block is not a
   contract. Contracts across prefecture borders are not probed.

## December 2026 results

| Item | Count |
|---|---|
| Implementing bodies | 1,741 |
| `implemented_confirmed` (Birth Navi / external) | 1,701 (1,474 / 227) |
| `not_implemented_confirmed` | 5 |
| `absent_from_official_list` | 3 |
| `unknown` | 32 |
| Contracts (of which found by discovery) | 13,222 (8,622) |
| Contracts with provider in another municipality of the prefecture | 9,339 |
| Household-type observations (relation rows) | 34,333 |
| Fee components | 59,887 |
| Fee index rows (single_level / includes_tiers / no_amount) | 10,913 (9,800 / 485 / 615) |

Requests: 9,109 household requests for annual relations, 76,937 discovery
probes and 17,244 household requests for discovered contracts, all on canonical
facility pages. The parser (version 1.2.0) resolves every distinct fee text
except those listed in the manual table; 11 texts whose amounts are not
distinguished on the page are kept as `unspecified_alternatives`.

Limitations: contracts across prefecture borders were not probed; provider
listings without a public address (1,262 contracts) have unknown location;
Birth Navi shows municipal blocks only when the municipality has registered its
program, so 25 bodies with contracts but no block were researched externally.

## Rebuilding

`python scripts/build_postnatal_program_layer.py` reads the December
observations from `work/postnatal_household_cache/` when it exists. Without the
cache (a fresh checkout, or `--from-snapshots`), it reads the committed
`postnatal_household_relations.csv`, `postnatal_household_services.csv` and
`postnatal_municipality_program_observations.csv` instead and does not rewrite
them; both routes produce identical derived tables.

## External evidence

`data/quality/2026/postnatal_program_external_evidence.csv` records evidence
from official prefectural, municipal or national sources (status, care types,
taxable-household fee text, fiscal year, URL, title, checked date) for:

* the 658 implementing bodies with no Birth Navi relation on 2026-12-29
  (research groups 1-6, split by prefecture), and
* the 25 bodies whose Birth Navi contracts show no municipal program block,
  including several designated cities (research group 7).

`evidence_strength` says what kind of source supports the status:
`official_list` (a prefecture table of municipalities), `municipal_page`,
`secondary_document` (plans, council minutes, budget statements, brochures,
indirect contract records) or `absent_from_official_list` (blank in an
official list of implementing municipalities without explicit 未実施 wording;
used for 3 Hokkaido island towns). `unknown` means no official evidence was
found; it is not evidence that the program is absent. Some sources describe
FY2022-FY2025; filter on `evidence_fiscal_year` when the year matters. The
group files are merged by `scripts/merge_external_evidence.py`; every cited URL
was opened on 2026-12-29/30.

`program_status` in `postnatal_program_status.csv` is derived as follows:
Birth Navi service details or `isConducted` → `implemented_confirmed`
(basis `birth_navi`); otherwise external `implemented` →
`implemented_confirmed` (basis `external_source`); external explicit
`not_implemented` → `not_implemented_confirmed`; external
`absent_from_official_list` → `absent_from_official_list`; Birth Navi contracts
without details → `listed_without_details`; otherwise `unknown`.
