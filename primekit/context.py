from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

from .core import PROJECT_ROOT, berlin_now, load_json


TOKEN_PATTERN = re.compile(r"[a-zA-Zа-яА-ЯёЁ0-9_-]+")


def tokenize(text: str) -> set[str]:
    text = text.replace("_", " ")
    return {token.casefold() for token in TOKEN_PATTERN.findall(text) if len(token) > 1}


def load_registry() -> dict[str, Any]:
    return load_json(PROJECT_ROOT / "iron_horde" / "registry.json")


def load_policy() -> dict[str, Any]:
    return load_json(
        PROJECT_ROOT / "iron_horde" / "protocols" / "orchestration-policy.json"
    )


def load_records(paths: Iterable[str | Path]) -> tuple[list[dict[str, Any]], int]:
    records: list[dict[str, Any]] = []
    input_characters = 0
    for item in paths:
        path = Path(item)
        text = path.read_text(encoding="utf-8")
        input_characters += len(text)
        if path.suffix.casefold() in {".ndjson", ".jsonl"}:
            for line in text.splitlines():
                if line.strip():
                    value = json.loads(line)
                    if isinstance(value, dict):
                        records.append(value)
            continue
        payload = json.loads(text)
        if isinstance(payload, list):
            records.extend(value for value in payload if isinstance(value, dict))
        elif isinstance(payload, dict):
            extracted = False
            for key in (
                "facts",
                "rows",
                "items",
                "alerts",
                "anomalies",
                "changes",
                "performance_rows",
                "plan_rows",
            ):
                values = payload.get(key)
                if isinstance(values, list):
                    records.extend(value for value in values if isinstance(value, dict))
                    extracted = True
            if not extracted:
                records.append(payload)
    return records, input_characters


def record_text(record: dict[str, Any]) -> str:
    fields = [
        record.get("sku"),
        record.get("entity_id"),
        record.get("entity_type"),
        record.get("metric"),
        record.get("value"),
        record.get("status"),
        record.get("guardrail_status"),
        record.get("alert_type"),
        record.get("severity"),
        record.get("message"),
        record.get("recommendation"),
        record.get("recommended_action"),
        record.get("notes"),
    ]
    return " ".join(str(value) for value in fields if value is not None)


def score_record(
    record: dict[str, Any],
    *,
    goal_tokens: set[str],
    routing_tokens: set[str],
    domain_id: str,
) -> int:
    record_domain = record.get("domain_id")
    if record_domain and record_domain != domain_id:
        return -1000
    tokens = tokenize(record_text(record))
    score = 3 * len(tokens & goal_tokens) + len(tokens & routing_tokens)
    freshness = record.get("freshness_status")
    if freshness == "fresh":
        score += 2
    elif freshness == "conflicted":
        score += 1
    elif freshness == "stale":
        score -= 2
    if record.get("is_assumption"):
        score -= 2
    status_text = " ".join(
        str(record.get(key, ""))
        for key in ("guardrail_status", "severity", "alert_type", "status")
    ).casefold()
    if record.get("guardrail_status") or record.get("severity") or record.get("alert_type"):
        score += 8
    if "critical" in status_text or "high" in status_text or "oos" in status_text:
        score += 5
    elif "watch" in status_text or "medium" in status_text:
        score += 2
    metric = str(record.get("metric", "")).casefold()
    if any(token in metric for token in ("margin", "profit", "acos", "refund", "stock")):
        score += 3
    if metric in {"amazon_fee", "vat", "purchase_price", "shipping_cost"}:
        score -= 4
    priority = record.get("source_priority")
    if isinstance(priority, int):
        score += max(0, 4 - priority)
    return score


def compact_fact(record: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "fact_id",
        "entity_type",
        "entity_id",
        "metric",
        "value",
        "unit",
        "sku",
        "guardrail_status",
        "alert_type",
        "severity",
        "message",
        "current_price",
        "planned_margin",
        "weekly_margin",
        "max_acos_floor",
        "target_price_20",
        "observed_at",
        "source_path",
        "freshness_status",
        "confidence",
        "status",
        "recommendation",
        "recommended_action",
        "stop_condition",
    )
    return {key: record[key] for key in allowed if key in record}


def render_context_pack(pack: dict[str, Any]) -> str:
    lines = [
        f"# Context Pack — {pack['agent_id']}",
        "",
        f"Goal: {pack['goal']}",
        f"Domain: {pack['domain_id']}",
        f"Created: {pack['created_at']}",
        f"Budget: {pack['character_budget']} characters",
        "",
        "## Key facts",
    ]
    if not pack["facts"]:
        lines.append("- No relevant confirmed facts found.")
    for fact in pack["facts"]:
        entity = fact.get("entity_id", fact.get("entity_type", "unknown"))
        metric = fact.get("metric", fact.get("status", "fact"))
        value = fact.get("value", fact.get("recommendation", ""))
        source = fact.get("source_path", "unknown source")
        observed = fact.get("observed_at", "unknown date")
        lines.append(f"- {entity} | {metric}: {value} | {observed} | {source}")

    lines.extend(["", "## Conflicts"])
    lines.extend(
        f"- {item.get('entity_id', 'unknown')}: {item.get('metric', 'conflict')}"
        for item in pack["conflicts"]
    )
    if not pack["conflicts"]:
        lines.append("- None.")

    lines.extend(["", "## Missing data"])
    lines.extend(f"- {item}" for item in pack["missing_data"])
    if not pack["missing_data"]:
        lines.append("- None.")

    lines.extend(["", "## Do not use"])
    lines.extend(f"- {item}" for item in pack["do_not_use"])
    if not pack["do_not_use"]:
        lines.append("- None.")

    lines.extend(["", "## Sources"])
    lines.extend(f"- {item}" for item in pack["sources"])
    return "\n".join(lines).rstrip() + "\n"


def build_context_pack(
    *,
    agent_id: str,
    domain_id: str,
    goal: str,
    records: Iterable[dict[str, Any]],
    character_budget: int | None = None,
) -> tuple[dict[str, Any], str]:
    registry = load_registry()
    policy = load_policy()
    agents = {agent["id"]: agent for agent in registry["agents"]}
    domains = {domain["id"] for domain in registry.get("domains", [])}
    if agent_id not in agents or agent_id == registry["commander"]:
        raise ValueError(f"Unknown specialist: {agent_id}")
    if domain_id not in domains:
        raise ValueError(f"Unknown domain: {domain_id}")
    budget = character_budget or policy["budgets"]["single_context_chars"]
    if budget < 500:
        raise ValueError("Character budget must be at least 500.")

    goal_tokens = tokenize(goal)
    routing_tokens = set()
    for signal in agents[agent_id].get("routing_signals", []):
        routing_tokens.update(tokenize(signal))

    candidates = []
    conflicts = []
    missing_data: list[str] = []
    do_not_use: list[str] = []
    sources: list[str] = []
    for record in records:
        score = score_record(
            record,
            goal_tokens=goal_tokens,
            routing_tokens=routing_tokens,
            domain_id=domain_id,
        )
        if score <= -1000:
            continue
        if record.get("freshness_status") == "conflicted":
            conflicts.append(compact_fact(record))
        if record.get("freshness_status") == "stale":
            do_not_use.append(
                f"{record.get('entity_id', 'unknown')} / "
                f"{record.get('metric', 'unknown')}: stale"
            )
        if record.get("is_assumption"):
            do_not_use.append(
                f"{record.get('entity_id', 'unknown')} / "
                f"{record.get('metric', 'unknown')}: assumption"
            )
        if record.get("value") is None:
            missing_data.append(
                f"{record.get('entity_id', 'unknown')} / "
                f"{record.get('metric', 'unknown')}"
            )
        source = record.get("source_path")
        if source and source not in sources:
            sources.append(source)
        if score > 0 and record.get("value") is not None:
            candidates.append((score, compact_fact(record)))
    candidates.sort(
        key=lambda item: (
            -item[0],
            str(item[1].get("entity_id", "")),
            str(item[1].get("metric", "")),
        )
    )
    facts = [fact for _, fact in candidates[:10]]
    created_at = berlin_now().isoformat(timespec="seconds")
    pack_seed = f"{created_at}|{agent_id}|{domain_id}|{goal}"
    pack = {
        "pack_id": f"pack-{hashlib.sha256(pack_seed.encode()).hexdigest()[:16]}",
        "created_at": created_at,
        "domain_id": domain_id,
        "agent_id": agent_id,
        "goal": goal,
        "character_budget": budget,
        "summary": f"Selected {len(facts)} relevant facts from local PrimeKit artifacts.",
        "facts": facts,
        "changes": [],
        "conflicts": conflicts[:10],
        "missing_data": sorted(set(missing_data))[:10],
        "sources": sources[:20],
        "do_not_use": sorted(set(do_not_use))[:10],
        "rendered_characters": 0,
    }
    rendered = render_context_pack(pack)
    while len(rendered) > budget and pack["facts"]:
        pack["facts"].pop()
        rendered = render_context_pack(pack)
    if len(rendered) > budget:
        pack["sources"] = pack["sources"][:5]
        pack["missing_data"] = pack["missing_data"][:3]
        pack["do_not_use"] = pack["do_not_use"][:3]
        rendered = render_context_pack(pack)
    if len(rendered) > budget:
        raise ValueError("Context pack cannot fit the requested character budget.")
    pack["rendered_characters"] = len(rendered)
    return pack, rendered

