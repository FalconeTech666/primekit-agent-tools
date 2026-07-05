from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable, Mapping


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"
MARGIN_FLOOR = Decimal("0.07")
TARGET_MARGIN = Decimal("0.20")

MONEY = Decimal("0.01")
RATIO = Decimal("0.0001")

__all__ = [
    "build_margin_guardrails",
    "render_guardrails_markdown",
    "build_sales_analytics_delta",
    "render_delta_markdown",
]


def build_margin_guardrails(
    economics: Mapping[str, Any],
    weekly: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    weekly_by_sku = _weekly_performance_by_sku(weekly)
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []

    for source_row in economics.get("rows", []):
        if not isinstance(source_row, Mapping):
            continue
        if source_row.get("active") is False:
            continue
        sku = str(source_row.get("sku") or "").strip()
        if not sku:
            warnings.append("Economics row without SKU was skipped.")
            continue

        weekly_row = weekly_by_sku.get(sku, {})
        row, row_warnings = _guardrail_row(source_row, weekly_row)
        rows.append(row)
        warnings.extend(row_warnings)

    summary_counts: dict[str, int] = {}
    for row in rows:
        summary_counts[row["guardrail_status"]] = summary_counts.get(row["guardrail_status"], 0) + 1

    return {
        "tool_id": "finance.margin-guardrail",
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "margin_floor": float(MARGIN_FLOOR),
        "target_margin": float(TARGET_MARGIN),
        "source_generated_on": economics.get("generated_on"),
        "weekly_generated_on": weekly.get("generated_on") if weekly else None,
        "summary": {
            "sku_count": len(rows),
            "status_counts": summary_counts,
            "critical_count": summary_counts.get("critical", 0),
            "needs_data_count": summary_counts.get("needs-data", 0),
        },
        "rows": rows,
        "warnings": sorted(set(warnings)),
    }


def render_guardrails_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Margin Guardrails",
        "",
        f"Marketplace: {payload.get('marketplace', MARKETPLACE)}",
        f"Margin floor: {_pct(payload.get('margin_floor'))}",
        f"Target margin: {_pct(payload.get('target_margin'))}",
        "",
        "| SKU | Status | Price | Planned margin | Weekly margin | Break-even ACoS | Max ACoS 7% | Target price 20% | Action |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in payload.get("rows", []):
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row.get("sku") or ""),
                    str(row.get("guardrail_status") or ""),
                    _eur(row.get("current_price")),
                    _pct(row.get("planned_margin")),
                    _pct(row.get("weekly_margin")),
                    _pct(row.get("break_even_acos")),
                    _pct(row.get("max_acos_floor")),
                    _eur(row.get("target_price_20")),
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


def build_sales_analytics_delta(
    current: Mapping[str, Any],
    previous: Mapping[str, Any] | list[Any] | None = None,
) -> dict[str, Any]:
    current_rows = _performance_by_sku(current)
    previous_rows = _previous_rows(previous, current.get("reporting_period"))
    observed_at = str(current.get("generated_on") or current.get("reporting_period") or "")
    source_path = str(current.get("source_path") or "weeks/2026-W25/analysis.json")
    rows: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    missing_data: list[str] = []

    for sku in sorted(current_rows):
        current_row = current_rows[sku]
        previous_row = previous_rows.get(sku)
        delta_row = _delta_row(sku, current_row, previous_row, observed_at, source_path)
        rows.append(delta_row)
        anomalies.extend(_delta_anomalies(delta_row))
        if _has_missing_operating_data(current_row):
            missing_data.append(sku)

    summary = dict(current.get("summary") or {})
    summary_delta = _summary_delta(summary, (previous or {}).get("summary") if isinstance(previous, Mapping) else None)

    return {
        "tool_id": "finance.sales_analytics-delta",
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "reporting_period": current.get("reporting_period"),
        "comparison_available": bool(previous_rows),
        "summary": summary,
        "summary_delta": summary_delta,
        "rows": rows,
        "anomalies": anomalies,
        "missing_data": sorted(set(missing_data)),
    }


def render_delta_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# sales_analytics Delta Digest",
        "",
        f"Marketplace: {payload.get('marketplace', MARKETPLACE)}",
        f"Reporting period: {payload.get('reporting_period') or ''}",
        f"Comparison available: {payload.get('comparison_available')}",
        "",
        "| SKU | Units | Profit | Margin | Real ACoS | Refunds | Status |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in payload.get("rows", []):
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row.get("sku") or ""),
                    _delta_cell(row.get("units"), row.get("units_delta")),
                    _delta_cell(row.get("net_profit"), row.get("net_profit_delta"), money=True),
                    _delta_cell(row.get("margin"), row.get("margin_delta"), pct=True),
                    _delta_cell(row.get("real_acos"), row.get("real_acos_delta"), pct=True),
                    _delta_cell(row.get("refunds"), row.get("refunds_delta")),
                    str(row.get("status") or ""),
                ]
            )
            + " |"
        )

    anomalies = payload.get("anomalies") or []
    if anomalies:
        lines.extend(["", "## Material anomalies"])
        for anomaly in anomalies:
            lines.append(
                f"- {anomaly.get('sku')}: {anomaly.get('metric')} "
                f"({anomaly.get('severity')}) - {anomaly.get('message')}"
            )
    missing = payload.get("missing_data") or []
    if missing:
        lines.extend(["", "## Missing data"])
        lines.extend(f"- {sku}" for sku in missing)
    return "\n".join(lines).rstrip() + "\n"


def _guardrail_row(source_row: Mapping[str, Any], weekly_row: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    sku = str(source_row.get("sku") or "").strip()
    required = {
        "current_price": _decimal(source_row.get("current_price")),
        "purchase_price": _decimal(source_row.get("purchase_price")),
        "shipping_cost": _decimal(source_row.get("shipping_cost")),
        "amazon_fee": _decimal(source_row.get("amazon_fee")),
        "vat": _decimal(source_row.get("vat")),
        "planned_acos": _decimal(source_row.get("planned_acos")),
    }
    missing = [name for name, value in required.items() if value is None]
    base = {
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "entity_type": "sku",
        "entity_id": sku,
        "sku": sku,
        "source_path": source_row.get("source_file") or "Sku economics/economics-master.json",
        "current_price": _float(required["current_price"]),
        "planned_acos": _float(required["planned_acos"]),
        "weekly_margin": _float(_decimal(weekly_row.get("margin"))),
        "weekly_real_acos": _float(_decimal(weekly_row.get("real_acos"))),
        "weekly_cvr": _float(_decimal(weekly_row.get("cvr"))),
        "weekly_status": weekly_row.get("status"),
    }
    if missing:
        warnings.append(f"{sku}: missing inputs: {', '.join(missing)}")
        base.update(
            {
                "metric": "margin_guardrail",
                "value": None,
                "guardrail_status": "needs-data",
                "recommended_action": "Confirm missing economics before price/PPC decision.",
                "stop_condition": "No price, discount or PPC increase before inputs are complete.",
            }
        )
        return base, warnings

    price = required["current_price"]
    purchase = required["purchase_price"]
    shipping = required["shipping_cost"]
    amazon_fee = required["amazon_fee"]
    vat = required["vat"]
    planned_acos = required["planned_acos"]
    assert price is not None and purchase is not None and shipping is not None
    assert amazon_fee is not None and vat is not None and planned_acos is not None

    vat_share = vat / (Decimal("1") + vat)
    fixed_cost = purchase + shipping
    denominator_base = Decimal("1") - vat_share - amazon_fee - planned_acos
    planned_margin = _safe_ratio(price * denominator_base - fixed_cost, price)
    floor_price = _price_for_margin(fixed_cost, vat_share, amazon_fee, planned_acos, MARGIN_FLOOR)
    target_price = _price_for_margin(fixed_cost, vat_share, amazon_fee, planned_acos, TARGET_MARGIN)
    break_even_acos = Decimal("1") - vat_share - amazon_fee - _safe_ratio(fixed_cost, price)
    max_acos_floor = break_even_acos - MARGIN_FLOOR
    max_acos_target = break_even_acos - TARGET_MARGIN

    cvr = _decimal(weekly_row.get("cvr"))
    max_cpc_floor = price * max_acos_floor * cvr if cvr is not None else None
    max_cpc_target = price * max_acos_target * cvr if cvr is not None else None

    status = _guardrail_status(planned_margin, _decimal(weekly_row.get("margin")))
    base.update(
        {
            "metric": "planned_margin",
            "value": _float(planned_margin),
            "purchase_price": _float(purchase),
            "shipping_cost": _float(shipping),
            "amazon_fee": _float(amazon_fee),
            "vat": _float(vat),
            "vat_share": _float(vat_share),
            "fixed_cost": _money(fixed_cost),
            "planned_margin": _float(planned_margin),
            "floor_price_7": _money(floor_price),
            "target_price_20": _money(target_price),
            "break_even_acos": _float(break_even_acos),
            "max_acos_floor": _float(max_acos_floor),
            "max_acos_target": _float(max_acos_target),
            "max_cpc_floor": _money(max_cpc_floor),
            "max_cpc_target": _money(max_cpc_target),
            "guardrail_status": status,
            "recommended_action": _recommend_margin_action(status, sku),
            "stop_condition": _stop_condition(status),
        }
    )
    return base, warnings


def _performance_by_sku(analysis: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    rows = analysis.get("performance_rows") if isinstance(analysis, Mapping) else []
    result: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if isinstance(row, Mapping) and row.get("sku"):
            result[str(row["sku"]).strip()] = dict(row)
    return result


def _weekly_performance_by_sku(weekly: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    if weekly is None:
        return {}
    return _performance_by_sku(weekly)


def _previous_rows(previous: Mapping[str, Any] | list[Any] | None, current_period: Any = None) -> dict[str, dict[str, Any]]:
    if previous is None:
        return {}
    if isinstance(previous, Mapping):
        return _performance_by_sku(previous)
    if isinstance(previous, list):
        return _previous_rows_from_history(previous, current_period)
    return {}


def _previous_rows_from_history(history: list[Any], current_period: Any = None) -> dict[str, dict[str, Any]]:
    if not history or not isinstance(history[0], list):
        return {}
    headers = [str(item).strip() for item in history[0]]
    rows = []
    for raw in history[1:]:
        if not isinstance(raw, list):
            continue
        row = dict(zip(headers, raw))
        period = row.get("Period")
        if current_period and str(period) in str(current_period):
            continue
        rows.append(row)
    if not rows:
        return {}
    latest_period = rows[-1].get("Period")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("Period") != latest_period:
            continue
        sku = str(row.get("SKU / Product Name") or "").strip()
        if not sku:
            continue
        result[sku] = {
            "sku": sku,
            "units": _number_or_none(row.get("Sales fact")),
            "net_profit": _number_or_none(row.get("Profit")),
            "margin": _number_or_none(row.get("Margin fact")),
            "real_acos": _number_or_none(row.get("Real ACOS")),
            "status": "historical",
        }
    return result


def _delta_row(
    sku: str,
    current_row: Mapping[str, Any],
    previous_row: Mapping[str, Any] | None,
    observed_at: str,
    source_path: str,
) -> dict[str, Any]:
    result = {
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "entity_type": "sku",
        "entity_id": sku,
        "sku": sku,
        "status": current_row.get("status"),
        "observed_at": observed_at,
        "source_path": source_path,
    }
    for metric in ("units", "sales", "ads", "net_profit", "margin", "real_acos", "sessions", "cvr", "refunds", "refund_rate"):
        current_value = _number_or_none(current_row.get(metric))
        previous_value = _number_or_none(previous_row.get(metric)) if previous_row else None
        result[metric] = current_value
        result[f"{metric}_previous"] = previous_value
        result[f"{metric}_delta"] = (
            _round_number(current_value - previous_value)
            if current_value is not None and previous_value is not None
            else None
        )
    return result


def _delta_anomalies(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    anomalies: list[dict[str, Any]] = []
    sku = row.get("sku")

    margin = row.get("margin")
    if margin is not None and margin < float(MARGIN_FLOOR):
        anomalies.append(_anomaly(row, "margin", "critical", f"margin below 7% floor ({_pct(margin)})", margin))

    real_acos = row.get("real_acos")
    margin_delta = row.get("margin_delta")
    profit_delta = row.get("net_profit_delta")
    refund_rate = row.get("refund_rate")

    if real_acos is not None and real_acos >= 0.3:
        anomalies.append(_anomaly(row, "real_acos", "high", f"Real ACoS is high ({_pct(real_acos)})", real_acos))
    if margin_delta is not None and margin_delta <= -0.05:
        anomalies.append(_anomaly(row, "margin_delta", "medium", f"margin dropped {_pct(abs(margin_delta))}", margin_delta))
    if profit_delta is not None and profit_delta <= -20:
        anomalies.append(_anomaly(row, "net_profit_delta", "medium", f"profit dropped {_eur(abs(profit_delta))}", profit_delta))
    if refund_rate is not None and refund_rate >= 0.2:
        anomalies.append(_anomaly(row, "refund_rate", "high", f"refund rate is elevated ({_pct(refund_rate)})", refund_rate))
    if row.get("status") in {"CRITICAL", "NO DATA"}:
        anomalies.append(_anomaly(row, "status", "medium", f"sales_analytics status is {row.get('status')}", row.get("status")))
    return anomalies


def _anomaly(row: Mapping[str, Any], metric: str, severity: str, message: str, value: Any) -> dict[str, Any]:
    sku = row.get("sku")
    return {
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "entity_type": "sku",
        "entity_id": sku,
        "sku": sku,
        "metric": metric,
        "value": value,
        "severity": severity,
        "message": message,
        "observed_at": row.get("observed_at"),
        "source_path": row.get("source_path"),
    }


def _summary_delta(current_summary: Mapping[str, Any], previous_summary: Mapping[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if previous_summary:
        for key in ("units", "sales", "profit", "margin", "real_acos", "refunds"):
            current_value = _number_or_none(current_summary.get(key))
            previous_value = _number_or_none(previous_summary.get(key))
            if current_value is not None and previous_value is not None:
                result[f"{key}_delta"] = _round_number(current_value - previous_value)
        return result
    if current_summary.get("previous_units") is not None:
        current_units = _number_or_none(current_summary.get("units"))
        previous_units = _number_or_none(current_summary.get("previous_units"))
        if current_units is not None and previous_units is not None:
            result["units_delta"] = _round_number(current_units - previous_units)
    if current_summary.get("previous_profit") is not None:
        current_profit = _number_or_none(current_summary.get("profit"))
        previous_profit = _number_or_none(current_summary.get("previous_profit"))
        if current_profit is not None and previous_profit is not None:
            result["profit_delta"] = _round_number(current_profit - previous_profit)
    return result


def _has_missing_operating_data(row: Mapping[str, Any]) -> bool:
    return row.get("units") is None and row.get("sales") is None and row.get("net_profit") is None


def _guardrail_status(planned_margin: Decimal | None, weekly_margin: Decimal | None) -> str:
    effective_margin = weekly_margin if weekly_margin is not None else planned_margin
    if effective_margin is None:
        return "needs-data"
    if effective_margin < MARGIN_FLOOR:
        return "critical"
    if effective_margin < TARGET_MARGIN:
        return "watch"
    return "healthy"


def _recommend_margin_action(status: str, sku: str) -> str:
    if status == "needs-data":
        return "Confirm economics inputs before changing price, discount or PPC."
    if status == "critical":
        return "Stop margin leakage: pause loss-making PPC, avoid discounts and check price floor."
    if status == "watch":
        return "Keep controlled push only; raise efficiency until margin reaches 20%."
    return "Maintain controlled scale while monitoring ACoS, stock and refunds."


def _stop_condition(status: str) -> str:
    if status == "critical":
        return "No PPC increase or discount until margin is back above 7% or exception is approved."
    if status == "watch":
        return "Do not scale if Real ACoS rises above max ACoS for 7% margin."
    if status == "needs-data":
        return "No external action before missing inputs are confirmed."
    return "Recheck after material price, ACoS, stock or refund change."


def _price_for_margin(
    fixed_cost: Decimal,
    vat_share: Decimal,
    amazon_fee: Decimal,
    planned_acos: Decimal,
    target_margin: Decimal,
) -> Decimal | None:
    denominator = Decimal("1") - vat_share - amazon_fee - planned_acos - target_margin
    if denominator <= 0:
        return None
    return fixed_cost / denominator


def _safe_ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator == 0:
        return None
    return numerator / denominator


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


def _number_or_none(value: Any) -> float | None:
    number = _decimal(value)
    return _float(number)


def _float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(RATIO, rounding=ROUND_HALF_UP))


def _money(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(MONEY, rounding=ROUND_HALF_UP))


def _round_number(value: float | None) -> float | None:
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(RATIO, rounding=ROUND_HALF_UP))


def _pct(value: Any) -> str:
    number = _number_or_none(value)
    if number is None:
        return ""
    return f"{number * 100:.1f}%"


def _eur(value: Any) -> str:
    number = _number_or_none(value)
    if number is None:
        return ""
    return f"€{number:.2f}"


def _delta_cell(value: Any, delta: Any, *, money: bool = False, pct: bool = False) -> str:
    if pct:
        base = _pct(value)
    elif money:
        base = _eur(value)
    else:
        base = "" if value is None else str(value)
    delta_number = _number_or_none(delta)
    if delta_number is None:
        return base
    if pct:
        suffix = f"{abs(delta_number) * 100:.1f}%"
    elif money:
        suffix = f"€{abs(delta_number):.2f}"
    else:
        suffix = f"{abs(delta_number):g}"
    if suffix:
        sign = "-" if delta_number < 0 else "+"
        return f"{base} ({sign}{suffix})"
    return base


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")

