#!/usr/bin/env python3
"""Decompose Birth Navi postnatal-care fee text into price components.

Birth Navi lets municipalities type the user charge as free text. One text
can contain several prices that differ by

* use sequence  (``1～5回目：0円 6回目以降：2,000円``),
* duration      (``2時間：2,000円 4時間：3,800円``),
* income tier   (``市町村民税の所得割課税額301,000円以上：6,600円``),
* infant age    (``生後3か月まで：1,900円``),
* room / option (``個室：... 多床室：...``),

and a price can be shown before and after the fee reduction
(``6,000円（減免後は3,500円）``) or together with the subsidy share
(``8,300円（うち補助額：2,500円）``).

``parse_fee`` returns one dictionary per price component. Amounts that are
income thresholds or subsidy shares are never reported as fees. Text that
does not fit the rules is returned with ``parse_status = needs_review``; the
original text always remains the authoritative source.
"""
from __future__ import annotations

import re
import unicodedata

PARSER_VERSION = "postnatal-fee-parser-1.2.0"

CONTACT_PATTERNS = (
    "問い合わせ", "問合せ", "要確認", "ホームページ", "HP", "市町村が入力",
    "その他", "異なります", "市が定めた",
)
NO_VALUE_TEXTS = {"", "ー", "-", "－"}

AMOUNT = r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+)(?![\d.])"
RANGE_RE = re.compile(AMOUNT + r"\s*円?\s*~\s*" + AMOUNT + r"?\s*円?")
AMOUNT_RE = re.compile(AMOUNT + r"\s*(円)?")
UNIT_SUFFIX_RE = re.compile(
    r"^(?:\s*(?:/|／)\s*|につき|あたり)?"
    r"(1\s*時間あたり|1時間あたり|1時間|時間|時|30分|半日|日|泊|回|食)(?![目まで以降])"
)
LABEL_NUMBER_RE = re.compile(
    r"^(?:\s*(?:時間|時|h|H|ｈ|か月|ヶ月|回|日|泊|分|:|歳|人|割|子|万|目|型|階)"
    r"|\s*[・,、\-]\s*\d+\s*(?:回|日|泊|時間|時)"
    r"|\s*[・,、]\s*\d+\s*[・,、])"
)
POSTFIX_RE = re.compile(r"^\s*[(（]([^()（）]*)[)）]")
TIER_HINT_RE = re.compile(r"回|日目|時間|まで|以降|~|日\b|1日|半日|コース|型|利用時|泊")
REDUCTION_NOTE_RE = re.compile(r"減免します|減額が可能|が上限|割引適用後の|減免支援あり|減免があります|償還払い")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("〜", "~").replace("～", "~").replace("−", "-")
    text = re.sub(r"\s+", " ", text).strip()
    # clock times are labels, not amounts: 9:30 -> 9時30分
    text = re.sub(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", r"\1時\2分", text)
    # eligibility notes such as "※月齢0~4まで利用可能" are not part of the price
    text = re.sub(r"※[^※:]*?(?:月齢|生後)[^※:]*?(?:まで利用可能|利用可能|まで|未満|以下)\s*", " ", text)
    # remaining unit-less infant ages are months: 月齢0~4 -> 月齢0か月~4か月
    text = re.sub(r"(月齢|生後)\s*(\d+)\s*~\s*(\d+)(?!\s*(?:か月|ヶ月|歳|\d))", r"\1\2か月~\3か月", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"回\s*\(泊\)", "回", text)                      # 5回(泊)目 -> 5回目
    text = re.sub(r"(\d+)\s*日から\s*(\d+)\s*日", r"\1~\2日目", text)  # 6日から7日 -> 6~7日目
    text = re.sub(r"(\d+\s*(?:回|日|泊)目)より", r"\1以降", text)     # 6泊目より -> 6泊目以降
    return text


def to_int(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    return int(value.replace(",", ""))


def classify_unit(after: str, label: str) -> tuple[str, str]:
    """Return (price_unit, unit_source) from text after the amount or label."""
    match = UNIT_SUFFIX_RE.match(after)
    if match:
        token = match.group(1).replace(" ", "")
        return {
            "1時間あたり": "per_hour", "1時間": "per_hour", "時間": "per_hour",
            "時": "per_hour", "30分": "per_30min", "半日": "per_half_day",
            "日": "per_day", "泊": "per_night", "回": "per_use", "食": "per_meal",
        }[token], "suffix"
    compact = label.replace(" ", "")
    if re.search(r"1泊2日", compact):
        return "per_stay_1n2d", "label"
    if compact in {"1泊", "1泊あたり"}:
        return "per_night", "label"
    if re.search(r"(1時間あたり|時間あたり)$", compact):
        return "per_hour", "label"
    if re.search(r"(1泊につき|1泊追加につき|追泊|1泊増える毎に)", compact):
        return "per_night", "label"
    if re.search(r"1日(あたり|につき)?$", compact) or compact.endswith("1日"):
        return "per_day", "label"
    return "unspecified", ""


def sequence_bounds(label: str) -> tuple[int | None, int | None, str]:
    """Parse use-sequence tiers such as 1～5回目, 6回目以降, 初回, 2泊目以降."""
    s = label.replace(" ", "")
    unit_kind = "use"
    if re.search(r"泊", s):
        unit_kind = "night"
    elif re.search(r"日目|日まで|日以降|日\)", s):
        unit_kind = "day"
    if "初回" in s:
        return 1, 1, unit_kind
    m = re.search(r"(\d+)\s*[~・,-]\s*(\d+)\s*(?:回|日|泊)", s)
    if m:
        return int(m.group(1)), int(m.group(2)), unit_kind
    m = re.search(r"(\d+)\s*(?:回|日|泊)目?\s*(?:以降|以上|~)", s)
    if m:
        return int(m.group(1)), None, unit_kind
    m = re.search(r"(?:通算)?(\d+)\s*(?:回|日|泊)目?\s*まで", s)
    if m:
        return 1, int(m.group(1)), unit_kind
    m = re.search(r"(\d+)\s*(?:回|日|泊)目", s)
    if m:
        return int(m.group(1)), int(m.group(1)), unit_kind
    return None, None, unit_kind


def classify_label(label: str) -> dict:
    s = label.replace(" ", "")
    info = {
        "tier_dimension": "none", "tier_label": label.strip(" :：・,、/()（）【】<>＜＞"),
        "tier_lower": None, "tier_upper": None, "tier_unit": "",
        "amount_role": "fee", "amount_basis": "as_displayed",
    }
    if re.search(r"うち補助|補助額", s):
        info["amount_role"] = "subsidy_share"
    elif re.search(r"減免後|減免された|クーポン|補助券|割引適用後|併用", s):
        info["amount_basis"] = "after_reduction"
    if re.search(r"加算|交通費", s):
        info["amount_role"] = "add_on"
    if re.search(r"当院(出産|分娩)|他院(出産|分娩)|自院(出産|分娩)|里帰り|市外在住|住民以外", s):
        info["tier_dimension"] = "user_category"
        return info
    if re.search(r"所得|課税|階層|一般世帯|均等割|\d+(以上|未満)", s):
        info["tier_dimension"] = "income"
        info["tier_unit"] = "municipal_tax_income_levy_yen"
        return info
    if re.search(r"生後|か月|ヶ月|月齢|1歳", s) and not re.search(r"回|日目", s):
        info["tier_dimension"] = "infant_age"
        lower = upper = None
        m = re.search(r"(\d+)\s*~\s*(\d+)\s*(?:か月|ヶ月)", s)
        if m:
            lower, upper = int(m.group(1)), int(m.group(2))
        m = re.search(r"(\d+)\s*(?:か月|ヶ月)\s*児?\s*(?:から|以上|以降|~)", s)
        if m:
            lower = int(m.group(1))
        m = re.search(r"(\d+)\s*(?:か月|ヶ月)\s*児?\s*(?:まで|以内|以下)", s)
        if m:
            upper = int(m.group(1))
        m = re.search(r"(\d+)\s*(?:か月|ヶ月)\s*児?\s*未満", s)
        if m:
            upper = int(m.group(1)) - 1
        m = re.search(r"(\d+)\s*歳\s*未満", s)
        if m:
            upper = 12 * int(m.group(1)) - 1
        m = re.search(r"~\s*(\d+)\s*(?:か月|ヶ月)", s)
        if m and upper is None and lower is None:
            upper = int(m.group(1))
        if upper is not None and lower is None:
            lower = 0
        if lower is None and upper is None:
            nums = [int(x) for x in re.findall(r"(\d+)\s*(?:か月|ヶ月)", s)]
            if nums:
                lower = upper = nums[0]
        info["tier_lower"], info["tier_upper"] = lower, upper
        info["tier_unit"] = "months"
        return info
    if re.search(r"(その後|以後)?連泊(毎|ごと)", s):
        info.update(tier_dimension="use_sequence", tier_lower=2, tier_upper=None, tier_unit="night_number")
        return info
    if re.search(r"回目|回まで|回以降|回分|初回|日目|泊目|泊以降|通算|日まで|日以降|回\)|日\)|追泊|2泊目", s) or \
            re.search(r"\d+\s*[~・,]\s*\d+\s*(回|日|泊)", s) or re.search(r"\d+回(以上)?", s):
        lower, upper, kind = sequence_bounds(s)
        if lower is not None or upper is not None:
            info["tier_dimension"] = "use_sequence"
            info["tier_lower"], info["tier_upper"] = lower, upper
            info["tier_unit"] = f"{kind}_number"
            return info
    if re.search(r"1泊2日|泊\d+日|追泊|1泊追加|1泊増える", s):
        info["tier_dimension"] = "stay_component"
        return info
    hours = re.findall(r"(\d+(?:\.\d+)?)\s*(?:時間|h|H|ｈ)", s)
    if hours or re.search(r"半日|1日型|1日|日帰り|ショート|ロング|長時間|短時間|コース|型|基本|延長|時~|分~|:\d\d", s):
        info["tier_dimension"] = "duration"
        if hours:
            values = [float(h) for h in hours]
            if "未満" in s or "以内" in s:
                info["tier_upper"] = max(values)
            elif "以上" in s:
                info["tier_lower"] = min(values)
            else:
                info["tier_lower"] = info["tier_upper"] = values[0] if len(values) == 1 else None
                if len(values) > 1:
                    info["tier_lower"], info["tier_upper"] = min(values), max(values)
            info["tier_unit"] = "hours"
        return info
    if re.search(r"[A-Z]室|個室|多床|大部屋|人部屋|人室|双子|多胎|シャワー|マッサージ|乳房|母乳|相談|初診|再診|平日|土日|時間外|デイ|訪問|通所|宿泊|ショートステイ|母子|母のみ|授乳", s):
        info["tier_dimension"] = "service_option"
        return info
    return info


def parse_fee(text: str) -> dict:
    """Return {'status': ..., 'components': [...], 'flags': {...}}."""
    raw = text or ""
    norm = normalize(raw)
    flags = {
        "meal_extra": int(bool(re.search(r"食事代|食費", norm) and re.search(r"別途|\+|＋", norm))),
        "variable": int("変動" in norm),
        "transport_extra": int("交通費" in norm),
        "mentions_reduction": int(bool(re.search(r"減免|補助|クーポン|割引|減額", norm))),
    }
    if norm in NO_VALUE_TEXTS:
        return {"status": "not_stated", "components": [], "flags": flags}
    if re.search(r"問\s*\d+(?:-\d+)*\s*「", norm):
        # a reference to an item of the source questionnaire, not a fee
        return {"status": "contact_required", "components": [], "flags": flags}
    if not re.search(r"\d", norm):
        status = "contact_required" if any(p in norm for p in CONTACT_PATTERNS) else "no_amount_text"
        return {"status": status, "components": [], "flags": flags}

    tokens = []  # (start, end, min, max, is_range)
    for m in RANGE_RE.finditer(norm):
        tokens.append((m.start(), m.end(), to_int(m.group(1)), to_int(m.group(2)), True))
    covered = [(a, b) for a, b, *_ in tokens]
    for m in AMOUNT_RE.finditer(norm):
        if any(a <= m.start() < b for a, b in covered):
            continue
        tokens.append((m.start(), m.end(), to_int(m.group(1)), to_int(m.group(1)), False))
    tokens.sort()

    components = []
    current_scope = None  # classification of the latest "header:" that applies to following prices
    pending_label = ""
    pending_threshold: list[int] = []
    prev_end = 0
    in_note = False
    for start, end, lo, hi, is_range in tokens:
        if start < prev_end:
            continue
        before = norm[prev_end:start]
        after = norm[end:end + 14]
        label = (pending_label + " " + before).strip()
        token_text = norm[start:end]
        threshold = re.match(r"^\s*(?:円)?\s*(以上|未満|以下|超)", after)
        if threshold and re.search(r"所得|課税|税額|【|円|世帯", label + after[:8]):
            pending_threshold.append(lo)
            pending_label = label + f" {lo}" + threshold.group(1)
            prev_end = end + threshold.end()
            continue
        if not token_text.rstrip().endswith("円") and LABEL_NUMBER_RE.match(norm[end:]):
            # e.g. the "2" in "2時間：", "6" in "6・7回", "2" in "2人部屋"
            pending_label = label + " " + token_text
            prev_end = end
            continue
        if REDUCTION_NOTE_RE.search(label) or (
            components and REDUCTION_NOTE_RE.search(norm[start:])
            and re.search(r"減免|減額|割引|補助", label)
        ):
            role_override = "reduction_policy_note"
            in_note = True
        else:
            role_override = "reduction_policy_note" if in_note else ""
        cursor = end
        um = UNIT_SUFFIX_RE.match(norm[cursor:])
        unit, unit_source = classify_unit(norm[cursor:], label)
        if um:
            cursor += um.end()
        postfix = POSTFIX_RE.match(norm[cursor:])
        postfix_label = ""
        if postfix:
            inner = postfix.group(1)
            if not re.search(r"\d[\d,]*\s*円", inner) and not re.search(
                r"減免後|クーポン|補助券|うち補助|併用", inner
            ):
                cursor += postfix.end()
                if TIER_HINT_RE.search(inner):
                    postfix_label = inner
        info, scope = classify_label(label), None
        if ":" in label:
            head, _, sub = label.rpartition(":")
            head_info = classify_label(head) if head.strip(" ・、,/") else None
            current_scope = head_info if head_info and head_info["tier_dimension"] != "none" else None
            sub_info = classify_label(sub) if sub.strip() else None
            if sub_info and sub_info["tier_dimension"] != "none" and current_scope:
                info = sub_info
                if sub_info["tier_dimension"] != current_scope["tier_dimension"]:
                    scope = current_scope
        elif current_scope and re.match(r"^\s*[・、,/]", label):
            # "1~5回目:4時間0円・8時間300円": the 8時間 price is still within 1~5回目
            if info["tier_dimension"] != current_scope["tier_dimension"]:
                scope = current_scope
        else:
            current_scope = None
        if re.match(r"\s*円?\s*(?:ずつ)?\s*加算", norm[end:]):
            info["amount_role"] = "add_on"
        if components and re.match(r"\s*円?\s*の?\s*(?:減額|減免|割引)", norm[end:]):
            info["amount_role"] = "reduction_policy_note"
            if re.match(r"\s*円?\s*の?\s*(?:減額|減免|割引)適用後", norm[end:]):
                # "5,500円(…2,500円割引適用後の利用料)": the earlier price is the reduced one
                for prior in components:
                    if prior["amount_role"] == "fee" and prior["amount_basis"] == "as_displayed":
                        prior["amount_basis"] = "after_reduction"
        if postfix_label and info["tier_dimension"] in {"none", "stay_component"}:
            post = classify_label(postfix_label)
            if post["tier_dimension"] != "none":
                post["amount_basis"] = info["amount_basis"]
                post["amount_role"] = info["amount_role"]
                info = post
        if info["tier_dimension"] == "none" and re.fullmatch(r"[\s、,・。]*以降[\s:：]*", label) \
                and components and components[-1]["tier_dimension"] == "use_sequence" \
                and components[-1]["tier_upper"] is not None:
            info.update(tier_dimension="use_sequence", tier_label="以降",
                        tier_lower=components[-1]["tier_upper"] + 1, tier_upper=None,
                        tier_unit=components[-1]["tier_unit"])
        if role_override:
            info["amount_role"] = role_override
        if unit == "unspecified" and postfix_label:
            unit, unit_source = classify_unit("", postfix_label)
        # Income thresholds belong to the income tier, whether it is the price's own
        # tier or the header scope ("所得割301,000円以上：1泊2日19,800円・2泊目以降…").
        income_target = info if info["tier_dimension"] == "income" else (
            scope if scope and scope["tier_dimension"] == "income" else None)
        if pending_threshold and income_target is not None:
            thresholds = sorted(pending_threshold)
            if "未満" in label and "以上" in label and len(thresholds) >= 2:
                income_target["tier_lower"], income_target["tier_upper"] = thresholds[0], thresholds[-1]
            elif "以上" in label:
                income_target["tier_lower"] = thresholds[-1]
            elif "未満" in label:
                income_target["tier_upper"] = thresholds[-1]
        components.append({
            **info,
            "amount_min_yen": lo,
            "amount_max_yen": hi if hi is not None else None,
            "amount_is_range": int(is_range),
            "open_ended_range": int(is_range and hi is None),
            "price_unit": unit,
            "unit_source": unit_source,
            "segment_text": (label + " " + norm[start:cursor]).strip(),
            "scope_dimension": scope["tier_dimension"] if scope else "",
            "scope_label": scope["tier_label"] if scope else "",
            "scope_lower": scope["tier_lower"] if scope else None,
            "scope_upper": scope["tier_upper"] if scope else None,
            "scope_unit": scope["tier_unit"] if scope else "",
        })
        pending_label = ""
        pending_threshold = []
        prev_end = cursor
    # A price shown "after reduction" belongs to the tier of the price before it.
    last_displayed = None
    for comp in components:
        if comp["amount_role"] != "fee":
            continue
        if comp["amount_basis"] == "after_reduction" and last_displayed is not None:
            last_displayed["amount_basis"] = "before_reduction"
            if comp["tier_dimension"] == "none":
                for key in ("tier_dimension", "tier_label", "tier_lower", "tier_upper", "tier_unit"):
                    comp[key] = last_displayed[key]
            if comp["price_unit"] == "unspecified":
                comp["price_unit"] = last_displayed["price_unit"]
        elif comp["amount_basis"] == "as_displayed":
            last_displayed = comp
    fees = [c for c in components if c["amount_role"] == "fee"]
    # A leading untiered price followed by tiers is the base level of those tiers:
    # "3,500円(6~7日目は6,000円)" -> uses 1-5; "16,000円 母のみ:8,000円" -> standard option.
    if len(fees) >= 2 and fees[0]["tier_dimension"] in {"none", "stay_component"} \
            and fees[0]["amount_basis"] != "after_reduction":
        rest = {c["tier_dimension"] for c in fees[1:]}
        if len(rest) == 1:
            dim = rest.pop()
            nxt = fees[1]
            if dim == "use_sequence" and nxt["tier_lower"] not in (None, 1):
                fees[0].update(tier_dimension="use_sequence", tier_lower=1,
                               tier_upper=nxt["tier_lower"] - 1, tier_unit=nxt["tier_unit"],
                               tier_label=fees[0]["tier_label"] or "base_level")
            elif dim in {"service_option", "duration", "user_category"}:
                fees[0].update(tier_dimension=dim, tier_label=fees[0]["tier_label"] or "base_level")
    shown = [c for c in fees if c["amount_basis"] != "after_reduction"]
    if fees and len(shown) == 1 and len(fees) == 2 and shown[0]["tier_dimension"] == "none" \
            and not shown[0]["amount_is_range"]:
        return {"status": "single_amount_with_reduction", "components": components, "flags": flags}
    if not fees:
        status = "needs_review"
    elif len(fees) == 1 and fees[0]["tier_dimension"] in {"none", "stay_component"} \
            and not fees[0]["amount_is_range"]:
        status = "single_amount"
    elif len(fees) == 1 and fees[0]["amount_is_range"]:
        status = "range"
    else:
        dims = {c["tier_dimension"] for c in fees}
        status = "needs_review" if "none" in dims and len(fees) > 1 else "tiered"
    return {"status": status, "components": components, "flags": flags}


if __name__ == "__main__":
    import json
    import sys
    for line in sys.argv[1:]:
        print(json.dumps(parse_fee(line), ensure_ascii=False, indent=1))
