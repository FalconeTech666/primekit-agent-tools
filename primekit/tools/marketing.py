from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"
MARGIN_FLOOR = Decimal("0.07")
TARGET_MARGIN = Decimal("0.20")
MONEY = Decimal("0.01")
RATIO = Decimal("0.0001")

__all__ = [
    "build_listing_keyword_diff",
    "build_ppc_stoploss",
    "load_listing_snapshot",
    "render_listing_keyword_diff_markdown",
    "render_ppc_stoploss_markdown",
]

FIELD_WEIGHTS = {
    "title": 5,
    "bullets": 3,
    "description": 2,
    "backend_keywords": 4,
    "search_terms": 4,
    "claims": 3,
}
TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9_-]{2,}")
STOPWORDS = {
    "and",
    "the",
    "for",
    "with",
    "und",
    "oder",
    "mit",
    "der",
    "die",
    "das",
    "ein",
    "eine",
    "von",
    "für",
    "zur",
    "zum",
    "auf",
    "без",
    "для",
    "или",
    "как",
    "это",
}
STRONG_CLAIM_RE = re.compile(
    r"\b(best|guaranteed|guarantee|100%|always|never|perfect|medical|safe for all|"
    r"beste|garantiert|immer|nie|perfekt|medizinisch|"
    r"лучший|гарантир|100%|всегда|никогда|идеальн|медицин)\b",
    re.I,
)


def load_listing_snapshot(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return {
            "source_path": str(source),
            "listings": [_listing_from_text(text, source_path=str(source))],
        }
    return _normalize_listing_payload(payload, source_path=str(source))


def build_listing_keyword_diff(
    current: Mapping[str, Any],
    *,
    previous: Mapping[str, Any] | None = None,
    priority_keywords: list[str] | None = None,
    domain_id: str = DOMAIN_ID,
    marketplace: str = MARKETPLACE,
    cannibalization_threshold: float = 0.72,
) -> dict[str, Any]:
    current_listings = _listing_map(current)
    previous_listings = _listing_map(previous or {})
    priority_tokens = [_normalize_phrase(keyword) for keyword in (priority_keywords or []) if keyword.strip()]
    listing_rows: list[dict[str, Any]] = []
    warnings: list[str] = []

    for listing_id in _ordered_listing_ids(current_listings, previous_listings):
        current_listing = current_listings.get(listing_id)
        previous_listing = previous_listings.get(listing_id)
        if current_listing is None:
            listing_rows.append(_removed_listing_row(listing_id, previous_listing or {}))
            continue
        row = _listing_diff_row(
            listing_id=listing_id,
            current_listing=current_listing,
            previous_listing=previous_listing,
            priority_keywords=priority_tokens,
        )
        listing_rows.append(row)
        warnings.extend(row.get("warnings", []))

    cannibalization = _cannibalization_rows(
        current_listings,
        threshold=Decimal(str(cannibalization_threshold)),
    )
    summary = _listing_summary(listing_rows, cannibalization)
    return {
        "tool_id": "marketing.listing-keyword-diff",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "current_source": current.get("source_path"),
        "previous_source": (previous or {}).get("source_path"),
        "summary": summary,
        "priority_keywords": priority_tokens,
        "listings": listing_rows,
        "cannibalization": cannibalization,
        "warnings": sorted(set(warnings)),
    }


def render_listing_keyword_diff_markdown(payload: Mapping[str, Any]) -> str:
    summary = payload.get("summary") or {}
    lines = [
        "# Listing & Keyword Diff",
        "",
        f"Marketplace: {payload.get('marketplace', MARKETPLACE)}",
        f"Current source: {payload.get('current_source') or ''}",
        f"Previous source: {payload.get('previous_source') or ''}",
        "",
        "## Summary",
        f"- Listings checked: {summary.get('listing_count', 0)}",
        f"- Changed listings: {summary.get('changed_count', 0)}",
        f"- Removed priority keywords: {summary.get('removed_priority_keyword_count', 0)}",
        f"- Strong claim warnings: {summary.get('claim_warning_count', 0)}",
        f"- Cannibalization warnings: {summary.get('cannibalization_count', 0)}",
        "",
        "| Listing | Status | Changed fields | Added keywords | Removed keywords | Missing priority | Claim warnings |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in payload.get("listings", []):
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_md(str(row.get("listing_id") or "")),
                    _escape_md(str(row.get("status") or "")),
                    _escape_md(", ".join(row.get("changed_fields") or [])),
                    _escape_md(", ".join((row.get("added_keywords") or [])[:8])),
                    _escape_md(", ".join((row.get("removed_keywords") or [])[:8])),
                    _escape_md(", ".join(row.get("missing_priority_keywords") or [])),
                    _escape_md("; ".join(row.get("claim_warnings") or [])),
                ]
            )
            + " |"
        )

    cannibalization = payload.get("cannibalization") or []
    if cannibalization:
        lines.extend(["", "## Cannibalization"])
        lines.append("| Pair | Overlap | Shared keywords | Action |")
        lines.append("| --- | ---: | --- | --- |")
        for row in cannibalization:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _escape_md(f"{row.get('listing_a')} / {row.get('listing_b')}"),
                        _pct(row.get("overlap")),
                        _escape_md(", ".join((row.get("shared_keywords") or [])[:12])),
                        _escape_md(str(row.get("recommended_action") or "")),
                    ]
                )
                + " |"
            )

    warnings = payload.get("warnings") or []
    if warnings:
        lines.extend(["", "## Warnings"])
        lines.extend(f"- {_escape_md(str(warning))}" for warning in warnings)
    return "\n".join(lines).rstrip() + "\n"


def _normalize_listing_payload(payload: Any, *, source_path: str) -> dict[str, Any]:
    if isinstance(payload, list):
        listings = payload
    elif isinstance(payload, Mapping):
        listings = payload.get("listings") or payload.get("variants")
        if listings is None:
            listings = [payload]
    else:
        raise ValueError("Listing snapshot must be a JSON object, JSON list or plain text.")
    normalized = [
        _normalize_listing(item, fallback_source=source_path)
        for item in listings
        if isinstance(item, Mapping)
    ]
    if not normalized:
        raise ValueError("Listing snapshot does not contain any listing records.")
    return {"source_path": source_path, "listings": normalized}


def _listing_from_text(text: str, *, source_path: str) -> dict[str, Any]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    sections: dict[str, list[str]] = {
        "title": [],
        "bullets": [],
        "description": [],
        "backend_keywords": [],
        "search_terms": [],
        "claims": [],
    }
    current = "description"
    for line in lines:
        heading = line.rstrip(":").casefold()
        if heading in {"title", "заголовок"}:
            current = "title"
            continue
        if heading in {"bullets", "bullet points", "пули", "буллеты"}:
            current = "bullets"
            continue
        if heading in {"description", "описание"}:
            current = "description"
            continue
        if heading in {"backend keywords", "keywords", "search terms", "ключи", "ключевые слова"}:
            current = "backend_keywords"
            continue
        if heading in {"claims", "заявления", "обещания"}:
            current = "claims"
            continue
        sections[current].append(line.lstrip("-*• ").strip())

    if not sections["title"] and lines:
        sections["title"].append(lines[0])
    return {
        "listing_id": Path(source_path).stem,
        "sku": Path(source_path).stem,
        "asin": None,
        "title": " ".join(sections["title"]),
        "bullets": sections["bullets"],
        "description": "\n".join(sections["description"]),
        "backend_keywords": _split_keywords(sections["backend_keywords"]),
        "search_terms": _split_keywords(sections["search_terms"]),
        "claims": sections["claims"],
        "source_path": source_path,
    }


def _normalize_listing(row: Mapping[str, Any], *, fallback_source: str) -> dict[str, Any]:
    sku = _string(row.get("sku") or row.get("seller_sku") or row.get("item_sku"))
    asin = _string(row.get("asin") or row.get("ASIN"))
    listing_id = _string(row.get("listing_id") or sku or asin or row.get("id") or "unknown")
    bullets = _as_string_list(
        row.get("bullets")
        or row.get("bullet_points")
        or row.get("features")
        or row.get("product_features")
    )
    backend_keywords = _as_string_list(
        row.get("backend_keywords")
        or row.get("generic_keywords")
        or row.get("search_keywords")
        or row.get("subject_matter")
    )
    search_terms = _as_string_list(row.get("search_terms") or row.get("keywords"))
    claims = _as_string_list(row.get("claims") or row.get("value_claims"))
    if not claims:
        claims = _extract_claim_sentences(
            " ".join(
                [
                    _string(row.get("title")),
                    " ".join(bullets),
                    _string(row.get("description") or row.get("product_description")),
                ]
            )
        )
    return {
        "listing_id": listing_id,
        "sku": sku,
        "asin": asin,
        "title": _string(row.get("title") or row.get("item_name")),
        "bullets": bullets,
        "description": _string(row.get("description") or row.get("product_description")),
        "backend_keywords": backend_keywords,
        "search_terms": search_terms,
        "claims": claims,
        "source_path": _string(row.get("source_path")) or fallback_source,
    }


def _listing_map(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in payload.get("listings", []) or []:
        if isinstance(row, Mapping):
            listing = _normalize_listing(row, fallback_source=str(payload.get("source_path") or ""))
            result[str(listing["listing_id"])] = listing
    return result


def _ordered_listing_ids(
    current: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for source in (current, previous):
        for key in source:
            if key not in seen:
                seen.add(key)
                ordered.append(key)
    return ordered


def _listing_diff_row(
    *,
    listing_id: str,
    current_listing: Mapping[str, Any],
    previous_listing: Mapping[str, Any] | None,
    priority_keywords: list[str],
) -> dict[str, Any]:
    current_weighted = _weighted_keywords(current_listing)
    previous_weighted = _weighted_keywords(previous_listing or {})
    current_keywords = set(current_weighted)
    previous_keywords = set(previous_weighted)
    added = sorted(current_keywords - previous_keywords, key=lambda item: (-current_weighted[item], item))
    removed = sorted(previous_keywords - current_keywords, key=lambda item: (-previous_weighted[item], item))
    missing_priority = [keyword for keyword in priority_keywords if keyword and keyword not in current_keywords]
    removed_priority = [keyword for keyword in priority_keywords if keyword and keyword in removed]
    changed_fields = _changed_fields(current_listing, previous_listing)
    claim_warnings = _claim_warnings(current_listing)
    warnings: list[str] = []
    if removed_priority:
        warnings.append(f"{listing_id}: removed priority keywords: {', '.join(removed_priority)}")
    if claim_warnings:
        warnings.append(f"{listing_id}: strong claims need evidence check.")
    status = "new" if previous_listing is None else ("changed" if changed_fields or added or removed else "unchanged")
    return {
        "listing_id": listing_id,
        "sku": current_listing.get("sku"),
        "asin": current_listing.get("asin"),
        "status": status,
        "changed_fields": changed_fields,
        "added_keywords": added[:30],
        "removed_keywords": removed[:30],
        "missing_priority_keywords": missing_priority,
        "removed_priority_keywords": removed_priority,
        "claim_warnings": claim_warnings,
        "keyword_count": len(current_keywords),
        "previous_keyword_count": len(previous_keywords),
        "source_path": current_listing.get("source_path"),
        "warnings": warnings,
    }


def _removed_listing_row(listing_id: str, previous_listing: Mapping[str, Any]) -> dict[str, Any]:
    previous_keywords = sorted(_weighted_keywords(previous_listing))
    return {
        "listing_id": listing_id,
        "sku": previous_listing.get("sku"),
        "asin": previous_listing.get("asin"),
        "status": "removed",
        "changed_fields": ["listing"],
        "added_keywords": [],
        "removed_keywords": previous_keywords[:30],
        "missing_priority_keywords": [],
        "removed_priority_keywords": [],
        "claim_warnings": [],
        "keyword_count": 0,
        "previous_keyword_count": len(previous_keywords),
        "source_path": previous_listing.get("source_path"),
        "warnings": [f"{listing_id}: listing is missing from current snapshot."],
    }


def _weighted_keywords(listing: Mapping[str, Any]) -> dict[str, int]:
    weighted: dict[str, int] = {}
    for field, weight in FIELD_WEIGHTS.items():
        value = listing.get(field)
        text = " ".join(_as_string_list(value)) if isinstance(value, list) else _string(value)
        for keyword in _keywords_from_text(text):
            weighted[keyword] = weighted.get(keyword, 0) + weight
    return weighted


def _keywords_from_text(text: str) -> list[str]:
    result: list[str] = []
    for token in TOKEN_RE.findall(text):
        normalized = _normalize_phrase(token)
        if normalized and normalized not in STOPWORDS and not normalized.isdigit():
            result.append(normalized)
    for phrase in _quoted_phrases(text):
        normalized = _normalize_phrase(phrase)
        if normalized and normalized not in STOPWORDS:
            result.append(normalized)
    return result


def _quoted_phrases(text: str) -> list[str]:
    phrases = re.findall(r"[\"“”']([^\"“”']{4,80})[\"“”']", text)
    return [phrase for phrase in phrases if len(phrase.split()) <= 6]


def _changed_fields(
    current_listing: Mapping[str, Any],
    previous_listing: Mapping[str, Any] | None,
) -> list[str]:
    if previous_listing is None:
        return ["listing"]
    fields = ["title", "bullets", "description", "backend_keywords", "search_terms", "claims"]
    changed = []
    for field in fields:
        if _canonical_value(current_listing.get(field)) != _canonical_value(previous_listing.get(field)):
            changed.append(field)
    return changed


def _claim_warnings(listing: Mapping[str, Any]) -> list[str]:
    warnings: list[str] = []
    for claim in _as_string_list(listing.get("claims")):
        if STRONG_CLAIM_RE.search(claim):
            warnings.append(f"Strong claim needs evidence: {claim[:120]}")
    return warnings


def _extract_claim_sentences(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return [sentence.strip() for sentence in sentences if STRONG_CLAIM_RE.search(sentence)]


def _cannibalization_rows(
    listings: Mapping[str, Mapping[str, Any]],
    *,
    threshold: Decimal,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    ids = list(listings)
    keyword_sets = {listing_id: set(_weighted_keywords(listings[listing_id])) for listing_id in ids}
    for index, listing_a in enumerate(ids):
        for listing_b in ids[index + 1 :]:
            left = keyword_sets[listing_a]
            right = keyword_sets[listing_b]
            if not left or not right:
                continue
            shared = left & right
            overlap = Decimal(len(shared)) / Decimal(min(len(left), len(right)))
            if overlap >= threshold:
                rows.append(
                    {
                        "listing_a": listing_a,
                        "listing_b": listing_b,
                        "overlap": _float(overlap),
                        "shared_keywords": sorted(shared)[:30],
                        "recommended_action": "Check if variants need clearer differentiation, separate keyword focus or different main positioning.",
                    }
                )
    rows.sort(key=lambda row: (-(row.get("overlap") or 0), row["listing_a"], row["listing_b"]))
    return rows


def _listing_summary(
    listing_rows: list[Mapping[str, Any]],
    cannibalization: list[Mapping[str, Any]],
) -> dict[str, Any]:
    changed_count = sum(1 for row in listing_rows if row.get("status") != "unchanged")
    claim_warning_count = sum(len(row.get("claim_warnings") or []) for row in listing_rows)
    removed_priority_count = sum(len(row.get("removed_priority_keywords") or []) for row in listing_rows)
    missing_priority_count = sum(len(row.get("missing_priority_keywords") or []) for row in listing_rows)
    return {
        "listing_count": len(listing_rows),
        "changed_count": changed_count,
        "new_count": sum(1 for row in listing_rows if row.get("status") == "new"),
        "removed_count": sum(1 for row in listing_rows if row.get("status") == "removed"),
        "removed_priority_keyword_count": removed_priority_count,
        "missing_priority_keyword_count": missing_priority_count,
        "claim_warning_count": claim_warning_count,
        "cannibalization_count": len(cannibalization),
    }


def _split_keywords(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        result.extend(part.strip() for part in re.split(r"[,;|]", value) if part.strip())
    return result


def _as_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"\n|;", value) if part.strip()]
    if isinstance(value, (list, tuple, set)):
        result: list[str] = []
        for item in value:
            if item is None:
                continue
            if isinstance(item, str):
                result.append(item.strip())
            else:
                result.append(str(item).strip())
        return [item for item in result if item]
    return [str(value).strip()] if str(value).strip() else []


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _normalize_phrase(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("_", " ").replace("-", " ")).casefold().strip()


def _canonical_value(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(_normalize_phrase(str(item)) for item in value)
    return _normalize_phrase(str(value or ""))


def build_ppc_stoploss(
    economics: Mapping[str, Any],
    weekly: Mapping[str, Any],
) -> dict[str, Any]:
    economics_by_sku = _economics_by_sku(economics)
    performance_by_sku = _rows_by_sku(weekly.get("performance_rows", []))
    plan_by_sku = _rows_by_sku(weekly.get("plan_rows", []))
    observed_at = str(
        weekly.get("generated_on")
        or weekly.get("reporting_period")
        or economics.get("generated_on")
        or ""
    )
    source_path = str(weekly.get("source_path") or "weeks/2026-W25/analysis.json")

    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    for sku in _ordered_skus(performance_by_sku, plan_by_sku, economics_by_sku):
        row, row_warnings = _ppc_row(
            sku=sku,
            economics_row=economics_by_sku.get(sku, {}),
            performance_row=performance_by_sku.get(sku, {}),
            plan_row=plan_by_sku.get(sku, {}),
            observed_at=observed_at,
            source_path=source_path,
        )
        rows.append(row)
        warnings.extend(row_warnings)

    rows.sort(key=_row_sort_key)
    action_counts: dict[str, int] = {}
    severity_counts: dict[str, int] = {}
    avoidable_spend = Decimal("0")
    for row in rows:
        action = str(row.get("ppc_action") or "needs-data")
        severity = str(row.get("severity") or "medium")
        action_counts[action] = action_counts.get(action, 0) + 1
        severity_counts[severity] = severity_counts.get(severity, 0) + 1
        if action in {"pause", "cut"}:
            spend = _decimal(row.get("ads_spend"))
            if spend is not None:
                avoidable_spend += spend

    return {
        "tool_id": "marketing.ppc-stoploss",
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "margin_floor": _float(MARGIN_FLOOR),
        "target_margin": _float(TARGET_MARGIN),
        "source_generated_on": economics.get("generated_on"),
        "weekly_generated_on": weekly.get("generated_on"),
        "reporting_period": weekly.get("reporting_period"),
        "summary": {
            "sku_count": len(rows),
            "action_counts": action_counts,
            "severity_counts": severity_counts,
            "pause_count": action_counts.get("pause", 0),
            "cut_count": action_counts.get("cut", 0),
            "cap_count": action_counts.get("cap", 0),
            "needs_data_count": action_counts.get("needs-data", 0),
            "estimated_weekly_spend_under_stoploss": _money(avoidable_spend),
        },
        "rows": rows,
        "warnings": sorted(set(warnings)),
    }


def render_ppc_stoploss_markdown(payload: Mapping[str, Any]) -> str:
    summary = payload.get("summary") or {}
    lines = [
        "# PPC Stop-Loss Ranker",
        "",
        f"Marketplace: {payload.get('marketplace', MARKETPLACE)}",
        f"Reporting period: {payload.get('reporting_period') or ''}",
        f"Margin floor: {_pct(payload.get('margin_floor'))}",
        f"Target margin: {_pct(payload.get('target_margin'))}",
        f"Estimated weekly spend under stop-loss: {_eur(summary.get('estimated_weekly_spend_under_stoploss'))}",
        "",
        "| SKU | Action | Severity | Ads spend | Margin | Real ACoS | Max ACoS 7% | Max CPC 7% | Stock | Reason | Next step |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for row in payload.get("rows", []):
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_md(str(row.get("sku") or "")),
                    _escape_md(str(row.get("ppc_action") or "")),
                    _escape_md(str(row.get("severity") or "")),
                    _eur(row.get("ads_spend")),
                    _pct(row.get("margin")),
                    _pct(row.get("real_acos")),
                    _pct(row.get("max_acos_floor")),
                    _eur(row.get("max_cpc_floor")),
                    "" if row.get("stock_last_known") is None else str(row.get("stock_last_known")),
                    _escape_md(str(row.get("reason") or "")),
                    _escape_md(str(row.get("recommended_action") or "")),
                ]
            )
            + " |"
        )

    warnings = payload.get("warnings") or []
    if warnings:
        lines.extend(["", "## Warnings"])
        lines.extend(f"- {_escape_md(str(warning))}" for warning in warnings)
    return "\n".join(lines).rstrip() + "\n"


def _ppc_row(
    *,
    sku: str,
    economics_row: Mapping[str, Any],
    performance_row: Mapping[str, Any],
    plan_row: Mapping[str, Any],
    observed_at: str,
    source_path: str,
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    required = {
        "current_price": _first_decimal(plan_row.get("price"), economics_row.get("current_price")),
        "purchase_price": _decimal(economics_row.get("purchase_price")),
        "shipping_cost": _decimal(economics_row.get("shipping_cost")),
        "amazon_fee": _decimal(economics_row.get("amazon_fee")),
        "vat": _decimal(economics_row.get("vat")),
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        warnings.append(f"{sku}: missing economics inputs: {', '.join(missing)}")

    units = _decimal(performance_row.get("units"))
    sales = _decimal(performance_row.get("sales"))
    raw_ads = _decimal(performance_row.get("ads"))
    ads_spend = abs(raw_ads) if raw_ads is not None else None
    margin = _decimal(performance_row.get("margin"))
    real_acos = _decimal(performance_row.get("real_acos"))
    cvr = _decimal(performance_row.get("cvr"))
    refund_rate = _decimal(performance_row.get("refund_rate"))
    stock_last_known = _first_decimal(plan_row.get("stock_last_known"), performance_row.get("stock_last_known"))
    stock_status = str(plan_row.get("stock_status") or "").strip()
    target_volume = _decimal(plan_row.get("target_volume"))
    plan_hold_reason = _plan_hold_reason(
        target_volume=target_volume,
        stock_status=stock_status,
        strategy=str(plan_row.get("strategy") or ""),
        control=str(plan_row.get("control") or ""),
    )

    break_even_acos = None
    max_acos_floor = None
    max_acos_target = None
    max_cpc_floor = None
    max_cpc_target = None
    if not missing:
        price = required["current_price"]
        purchase = required["purchase_price"]
        shipping = required["shipping_cost"]
        amazon_fee = required["amazon_fee"]
        vat = required["vat"]
        assert price is not None
        assert purchase is not None
        assert shipping is not None
        assert amazon_fee is not None
        assert vat is not None
        if price <= 0:
            warnings.append(f"{sku}: non-positive price blocks PPC stop-loss math.")
        else:
            vat_share = vat / (Decimal("1") + vat)
            fixed_cost = purchase + shipping
            break_even_acos = Decimal("1") - vat_share - amazon_fee - _safe_ratio(fixed_cost, price)
            max_acos_floor = break_even_acos - MARGIN_FLOOR
            max_acos_target = break_even_acos - TARGET_MARGIN
            if cvr is not None:
                max_cpc_floor = price * _non_negative(max_acos_floor) * cvr
                max_cpc_target = price * _non_negative(max_acos_target) * cvr

    decision = _decision(
        missing=missing,
        stock_last_known=stock_last_known,
        stock_status=stock_status,
        units=units,
        sales=sales,
        ads_spend=ads_spend,
        margin=margin,
        real_acos=real_acos,
        max_acos_floor=max_acos_floor,
        max_acos_target=max_acos_target,
        refund_rate=refund_rate,
        plan_hold_reason=plan_hold_reason,
    )
    if decision["ppc_action"] == "needs-data" and cvr is None:
        warnings.append(f"{sku}: missing CVR; max CPC cannot be calculated.")

    return {
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "entity_type": "sku",
        "entity_id": sku,
        "sku": sku,
        "current_price": _money(required["current_price"]),
        "units": _float(units),
        "sales": _money(sales),
        "ads_spend": _money(ads_spend),
        "net_profit": _money(_decimal(performance_row.get("net_profit"))),
        "margin": _float(margin),
        "real_acos": _float(real_acos),
        "cvr": _float(cvr),
        "sessions": _float(_decimal(performance_row.get("sessions"))),
        "refund_rate": _float(refund_rate),
        "stock_last_known": _float(stock_last_known),
        "stock_status": stock_status or _derived_stock_status(stock_last_known),
        "weekly_status": performance_row.get("status"),
        "plan_strategy": plan_row.get("strategy"),
        "target_volume": _float(target_volume),
        "break_even_acos": _float(break_even_acos),
        "max_acos_floor": _float(max_acos_floor),
        "max_acos_target": _float(max_acos_target),
        "max_cpc_floor": _money(max_cpc_floor),
        "max_cpc_target": _money(max_cpc_target),
        "ppc_action": decision["ppc_action"],
        "severity": decision["severity"],
        "reason": decision["reason"],
        "recommended_action": decision["recommended_action"],
        "stop_condition": decision["stop_condition"],
        "source_path": source_path,
        "observed_at": observed_at,
    }, warnings


def _decision(
    *,
    missing: list[str],
    stock_last_known: Decimal | None,
    stock_status: str,
    units: Decimal | None,
    sales: Decimal | None,
    ads_spend: Decimal | None,
    margin: Decimal | None,
    real_acos: Decimal | None,
    max_acos_floor: Decimal | None,
    max_acos_target: Decimal | None,
    refund_rate: Decimal | None,
    plan_hold_reason: str | None,
) -> dict[str, str]:
    if _is_oos(stock_last_known, stock_status):
        return {
            "ppc_action": "pause",
            "severity": "critical",
            "reason": "Stock is zero or OOS; PPC must not push unavailable offer.",
            "recommended_action": "Keep ads off, confirm sellable stock and restart only with controlled budget.",
            "stop_condition": "No PPC restart until stock, Buy Box and listing readiness are confirmed.",
        }

    if ads_spend is not None and ads_spend > 0 and _zero_or_missing(units) and _zero_or_missing(sales):
        return {
            "ppc_action": "pause",
            "severity": "high",
            "reason": "Ads spent money without confirmed sales.",
            "recommended_action": "Pause waste, check indexing, Buy Box, targeting and listing eligibility.",
            "stop_condition": "No restart until the root cause is fixed and first conversion signal is visible.",
        }

    if plan_hold_reason:
        return {
            "ppc_action": "pause",
            "severity": "high" if ads_spend is not None and ads_spend > 0 else "medium",
            "reason": plan_hold_reason,
            "recommended_action": "Respect weekly plan: keep ads off, monitor organic sales and wait for restart approval.",
            "stop_condition": "No PPC restart until target volume, stock cover and owner approval are updated.",
        }

    if margin is not None and margin < MARGIN_FLOOR:
        if max_acos_floor is not None and real_acos is not None and real_acos > max_acos_floor:
            return {
                "ppc_action": "pause",
                "severity": "critical",
                "reason": "Margin is below 7% and Real ACoS exceeds the 7% margin ceiling.",
                "recommended_action": "Pause loss-making traffic; reopen only exact/proven terms after margin recovery.",
                "stop_condition": "No PPC increase until margin is at least 7% and Real ACoS is under max ACoS floor.",
            }
        return {
            "ppc_action": "cut",
            "severity": "high",
            "reason": "Weekly margin is below the 7% floor.",
            "recommended_action": "Cut bids/budgets, remove weak targets and review price or cost leakage.",
            "stop_condition": "Do not scale until weekly margin is at least 7%.",
        }

    if max_acos_floor is not None and max_acos_floor <= 0:
        return {
            "ppc_action": "pause",
            "severity": "critical",
            "reason": "Current economics leave no safe PPC room above the 7% margin floor.",
            "recommended_action": "Pause PPC and fix price/cost structure before buying traffic.",
            "stop_condition": "No PPC until max ACoS for 7% margin becomes positive.",
        }

    if max_acos_floor is not None and real_acos is not None and real_acos > max_acos_floor:
        return {
            "ppc_action": "cut",
            "severity": "high",
            "reason": "Real ACoS exceeds the maximum ACoS allowed for 7% margin.",
            "recommended_action": "Cut inefficient spend and keep only proven low-ACoS targets.",
            "stop_condition": "Do not raise bids until Real ACoS is below the 7% margin ceiling.",
        }

    if missing:
        return {
            "ppc_action": "needs-data",
            "severity": "medium",
            "reason": "Economics inputs are incomplete; safe CPC and ACoS ceiling cannot be trusted.",
            "recommended_action": "Confirm missing economics before changing bids, budgets or discounts.",
            "stop_condition": "No bid or budget increase before economics are complete.",
        }

    if margin is not None and margin < TARGET_MARGIN:
        return {
            "ppc_action": "cap",
            "severity": "medium",
            "reason": "Margin is between 7% floor and 20% target.",
            "recommended_action": "Keep controlled budget cap and improve efficiency before scaling.",
            "stop_condition": "Scale only after margin reaches target or Real ACoS falls below target band.",
        }

    if max_acos_floor is not None and real_acos is not None and real_acos >= max_acos_floor * Decimal("0.85"):
        return {
            "ppc_action": "cap",
            "severity": "medium",
            "reason": "Real ACoS is close to the 7% margin ceiling.",
            "recommended_action": "Hold budget cap and monitor CPC/CVR before any bid increase.",
            "stop_condition": "No scale if Real ACoS moves above max ACoS floor.",
        }

    if refund_rate is not None and refund_rate >= Decimal("0.15"):
        return {
            "ppc_action": "cap",
            "severity": "medium",
            "reason": "Refund rate is elevated, so traffic growth can amplify quality loss.",
            "recommended_action": "Keep PPC controlled until quality/refund reason is checked.",
            "stop_condition": "Do not scale before refund risk is under control.",
        }

    if max_acos_target is not None and real_acos is not None and real_acos <= max_acos_target:
        reason = "Real ACoS is inside the 20% target-margin band."
    else:
        reason = "No stop-loss trigger found from current weekly PPC and economics."
    return {
        "ppc_action": "keep",
        "severity": "low",
        "reason": reason,
        "recommended_action": "Maintain controlled campaigns and recheck after material price, CPC, CVR or stock change.",
        "stop_condition": "Recheck if Real ACoS rises, margin drops, stock tightens or refunds increase.",
    }


def _economics_by_sku(economics: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in economics.get("rows", []) or []:
        if isinstance(row, Mapping) and row.get("active") is not False and row.get("sku"):
            result[str(row["sku"]).strip()] = dict(row)
    return result


def _rows_by_sku(rows: Any) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if isinstance(row, Mapping) and row.get("sku"):
            result[str(row["sku"]).strip()] = dict(row)
    return result


def _ordered_skus(*sources: Mapping[str, Any]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for source in sources:
        for sku in source:
            if sku not in seen:
                seen.add(sku)
                ordered.append(sku)
    return ordered


def _row_sort_key(row: Mapping[str, Any]) -> tuple[int, int, float, str]:
    severity_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    action_rank = {"pause": 0, "cut": 1, "cap": 2, "needs-data": 3, "keep": 4}
    spend = _decimal(row.get("ads_spend")) or Decimal("0")
    return (
        severity_rank.get(str(row.get("severity")), 9),
        action_rank.get(str(row.get("ppc_action")), 9),
        -float(spend),
        str(row.get("sku") or ""),
    )


def _first_decimal(*values: Any) -> Decimal | None:
    for value in values:
        number = _decimal(value)
        if number is not None:
            return number
    return None


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        cleaned = value.strip().replace("€", "").replace("%", "").replace(",", ".")
        if not cleaned or cleaned.upper() in {"N/A", "NA", "OOS", "-"}:
            return None
        try:
            number = Decimal(cleaned)
        except InvalidOperation:
            return None
        return number / Decimal("100") if "%" in value else number
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    return None


def _safe_ratio(numerator: Decimal, denominator: Decimal) -> Decimal:
    if denominator == 0:
        return Decimal("0")
    return numerator / denominator


def _non_negative(value: Decimal | None) -> Decimal:
    if value is None or value < 0:
        return Decimal("0")
    return value


def _is_oos(stock_last_known: Decimal | None, stock_status: str) -> bool:
    if stock_status.strip().upper() in {"OOS", "OUT OF STOCK", "NO STOCK"}:
        return True
    return stock_last_known is not None and stock_last_known <= 0


def _derived_stock_status(stock_last_known: Decimal | None) -> str:
    if stock_last_known is None:
        return "UNKNOWN"
    return "OOS" if stock_last_known <= 0 else "IN_STOCK"


def _plan_hold_reason(
    *,
    target_volume: Decimal | None,
    stock_status: str,
    strategy: str,
    control: str,
) -> str | None:
    text = " ".join([stock_status, strategy, control]).lower()
    hold_markers = (
        "ads off",
        "advertising off",
        "no advertising restart",
        "pause spend",
        "passive",
        "immediate hold",
        "keep ads off",
    )
    if target_volume == 0 and any(marker in text for marker in hold_markers):
        return "Weekly plan sets target volume to zero and keeps advertising on hold."
    return None


def _zero_or_missing(value: Decimal | None) -> bool:
    return value is None or value == 0


def _float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(RATIO, rounding=ROUND_HALF_UP))


def _money(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(MONEY, rounding=ROUND_HALF_UP))


def _pct(value: Any) -> str:
    number = _decimal(value)
    if number is None:
        return ""
    return f"{float(number) * 100:.1f}%"


def _eur(value: Any) -> str:
    number = _decimal(value)
    if number is None:
        return ""
    return f"€{float(number):.2f}"


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")

