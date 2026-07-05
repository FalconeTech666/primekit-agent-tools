from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"
SOURCE_TYPE = "structured-report"
SOURCE_PRIORITY = 2
FRESHNESS_STATUS = "fresh"
CONFIDENCE = 1.0
ROOT = Path(__file__).resolve().parents[1]


def _read_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _normalize_source_path(path: str | Path) -> str:
    resolved = Path(path).resolve(strict=False)
    try:
        return resolved.relative_to(ROOT).as_posix()
    except ValueError:
        return resolved.as_posix()


def _fact_id(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _build_fact(
    *,
    entity_type: str,
    entity_id: str,
    metric: str,
    value: Any,
    source_path: str,
    observed_at: str,
    unit: str | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    fact: dict[str, Any] = {
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "metric": metric,
        "value": value,
        "observed_at": observed_at,
        "source_path": source_path,
        "source_type": SOURCE_TYPE,
        "source_priority": SOURCE_PRIORITY,
        "freshness_status": FRESHNESS_STATUS,
        "is_assumption": False,
        "confidence": CONFIDENCE,
    }
    if unit is not None:
        fact["unit"] = unit
    if valid_from is not None:
        fact["valid_from"] = valid_from
    if valid_to is not None:
        fact["valid_to"] = valid_to
    if tags:
        fact["tags"] = tags
    if notes is not None:
        fact["notes"] = notes
    fact["fact_id"] = _fact_id(fact)
    return fact


def _period_bounds(period: str | None) -> tuple[str | None, str | None]:
    if not period:
        return None, None
    if " to " in period:
        start, end = period.split(" to ", 1)
        return start.strip(), end.strip()
    if " - " in period:
        start, end = period.split(" - ", 1)
        return start.strip(), end.strip()
    return period.strip(), period.strip()


def _emit_numeric_facts(
    *,
    rows: Iterable[Mapping[str, Any]],
    source_path: str,
    observed_at: str,
    entity_type: str,
    entity_id_key: str,
    metric_specs: list[tuple[str, str | None, str]],
    valid_from: str | None = None,
    valid_to: str | None = None,
) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    for row in rows:
        entity_id = str(row[entity_id_key])
        for metric_name, unit, field_name in metric_specs:
            value = row.get(field_name)
            if value is None:
                continue
            facts.append(
                _build_fact(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    metric=metric_name,
                    value=value,
                    unit=unit,
                    source_path=source_path,
                    observed_at=observed_at,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    tags=[entity_type],
                )
            )
    return facts


def load_economics_facts(path: str | Path) -> list[dict[str, Any]]:
    data = _read_json(path)
    source_path = _normalize_source_path(path)
    observed_at_default = str(data.get("generated_on") or "")
    facts: list[dict[str, Any]] = []

    metric_specs = [
        ("price", "EUR", "current_price"),
        ("purchase_price", "EUR", "purchase_price"),
        ("shipping_cost", "EUR", "shipping_cost"),
        ("amazon_fee", "ratio", "amazon_fee"),
        ("vat", "ratio", "vat"),
        ("planned_acos", "ratio", "planned_acos"),
        ("target_margin", "ratio", "target_margin"),
        ("discount", "ratio", "discount"),
        ("units_last_week", "count", "units_last_week"),
        ("sales_last_week", "EUR", "sales_last_week"),
        ("asp_last_week", "EUR", "asp_last_week"),
        ("sales_analytics_margin", "ratio", "sales_analytics_margin"),
        ("real_acos", "ratio", "real_acos"),
        ("refunds", "count", "refunds"),
        ("source_margin", "ratio", "source_margin"),
        ("source_break_even_acos", "ratio", "source_break_even_acos"),
        ("source_break_even_price", "EUR", "source_break_even_price"),
        ("source_formula_errors", "count", "source_formula_errors"),
    ]

    for row in data.get("rows", []):
        observed_at = str(row.get("source_modified") or observed_at_default)
        facts.extend(
            _emit_numeric_facts(
                rows=[row],
                source_path=source_path,
                observed_at=observed_at,
                entity_type="sku_economics",
                entity_id_key="sku",
                metric_specs=metric_specs,
                valid_from=observed_at,
            )
        )

    return facts


def load_weekly_facts(path: str | Path) -> list[dict[str, Any]]:
    data = _read_json(path)
    source_path = _normalize_source_path(path)
    observed_at = str(data.get("generated_on") or "")
    valid_from, valid_to = _period_bounds(str(data.get("reporting_period") or ""))
    facts: list[dict[str, Any]] = []

    summary_specs = [
        ("units", "count", "units"),
        ("sales", "EUR", "sales"),
        ("ads", "EUR", "ads"),
        ("profit", "EUR", "profit"),
        ("sessions", "count", "sessions"),
        ("refunds", "count", "refunds"),
        ("margin", "ratio", "margin"),
        ("real_acos", "ratio", "real_acos"),
        ("cvr", "ratio", "cvr"),
        ("refund_rate", "ratio", "refund_rate"),
        ("previous_units", "count", "previous_units"),
        ("previous_profit", "EUR", "previous_profit"),
        ("previous_goal", "count", "previous_goal"),
        ("target_volume", "count", "target_volume"),
        ("profit_ex_rc", "EUR", "profit_ex_rc"),
        ("margin_ex_rc", "ratio", "margin_ex_rc"),
    ]
    summary = data.get("summary", {})
    for metric_name, unit, field_name in summary_specs:
        value = summary.get(field_name)
        if value is None:
            continue
        facts.append(
            _build_fact(
                entity_type="weekly_summary",
                entity_id=str(data.get("reporting_period") or "weekly-summary"),
                metric=metric_name,
                value=value,
                unit=unit,
                source_path=source_path,
                observed_at=observed_at,
                valid_from=valid_from,
                valid_to=valid_to,
                tags=["weekly", "summary"],
            )
        )

    performance_specs = [
        ("units", "count", "units"),
        ("sales", "EUR", "sales"),
        ("ads", "EUR", "ads"),
        ("net_profit", "EUR", "net_profit"),
        ("margin", "ratio", "margin"),
        ("real_acos", "ratio", "real_acos"),
        ("sessions", "count", "sessions"),
        ("cvr", "ratio", "cvr"),
        ("refunds", "count", "refunds"),
        ("refund_rate", "ratio", "refund_rate"),
        ("previous_goal", "count", "previous_goal"),
        ("goal_attainment", "ratio", "goal_attainment"),
        ("previous_units", "count", "previous_units"),
        ("unit_change", "ratio", "unit_change"),
        ("stock_last_known", "count", "stock_last_known"),
    ]
    for row in data.get("performance_rows", []):
        sku = str(row.get("sku"))
        for metric_name, unit, field_name in performance_specs:
            value = row.get(field_name)
            if value is None:
                continue
            facts.append(
                _build_fact(
                    entity_type="weekly_performance",
                    entity_id=sku,
                    metric=metric_name,
                    value=value,
                    unit=unit,
                    source_path=source_path,
                    observed_at=observed_at,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    tags=["weekly", "performance"],
                )
            )
        if row.get("status") is not None:
            facts.append(
                _build_fact(
                    entity_type="weekly_performance",
                    entity_id=sku,
                    metric="status",
                    value=row["status"],
                    source_path=source_path,
                    observed_at=observed_at,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    tags=["weekly", "performance"],
                )
            )

    return facts


def write_ndjson(facts: Iterable[Mapping[str, Any]], path: str | Path) -> Path:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        for fact in facts:
            if "fact_id" not in fact:
                raise ValueError("facts must be normalized before writing")
            handle.write(json.dumps(fact, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            handle.write("\n")
    return output_path

