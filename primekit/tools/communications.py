from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"

SKU_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,}(?:-[A-Z0-9]{1,})+\b")
ASIN_RE = re.compile(r"\bB0[A-Z0-9]{8}\b")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?\b")
AMOUNT_RE = re.compile(r"(?:€|\bEUR\b|\bUSD\b|\$)\s*\d+(?:[.,]\d+)?|\b\d+(?:[.,]\d+)?\s*%")
MENTION_RE = re.compile(r"@([A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9_.-]*(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9_.-]*)?)")
PERSON_HINT_RE = re.compile(r"\b(manager|Uladzislau|Vladislav|the user|Li|ops lead|Cindy|Nora|Max|Lisa|Kai|Ina)\b", re.I)

PROMISE_RE = re.compile(
    r"\b("
    r"i will|we will|i'll|we'll|i can|we can|will do|will send|will check|will prepare|"
    r"сделаю|сделаем|подготовлю|подготовим|проверю|проверим|отправлю|отправим|"
    r"запущу|запустим|исправлю|исправим|подтверждаю|беру|возьму|"
    r"готово|done|completed|fixed|sent"
    r")\b",
    re.I,
)
EXTERNAL_ACTION_RE = re.compile(
    r"\b("
    r"send|sent|launch|restart|approve|change price|pause ads|turn off|turn on|submit|publish|"
    r"отправ|запущ|перезапущ|утвержд|соглас|изменю цену|поставлю цену|отключ|включ|опублику"
    r")",
    re.I,
)
ABSOLUTE_RE = re.compile(
    r"(?:\b(?:guarantee|guaranteed|definitely|always|never|точно|гарантирую|сто процентов|без проблем)\b|100%)",
    re.I,
)
EVIDENCE_RE = re.compile(r"\b(link|file|screenshot|attached|source|evidence|output|report|ссылка|файл|скрин|источник|отчет)\b", re.I)
DEADLINE_RE = re.compile(
    r"\b(today|tomorrow|eod|by \d{1,2}|until \d{1,2}|сегодня|завтра|до \d{1,2}|к \d{1,2}|до конца дня)\b",
    re.I,
)

__all__ = [
    "build_message_context",
    "build_daily_report",
    "render_message_context_markdown",
    "render_daily_report_text",
    "check_commitments",
    "render_commitment_check_markdown",
]


def build_message_context(
    message: str,
    sources: Mapping[str, str],
    *,
    domain_id: str = DOMAIN_ID,
    marketplace: str = MARKETPLACE,
    top_k: int = 8,
) -> dict[str, Any]:
    message = message.strip()
    skus = _unique([*SKU_RE.findall(message), *ASIN_RE.findall(message)])
    people = _extract_people(message)
    dates = _unique(DATE_RE.findall(message))
    keywords = _keywords(message)
    terms = _unique([*skus, *people, *keywords])

    chunks = []
    for source_path, text in sources.items():
        for chunk in _source_chunks(source_path, text):
            score, matches = _score_chunk(chunk["text"], terms)
            if score:
                chunk["score"] = score
                chunk["matches"] = matches
                chunks.append(chunk)
    chunks.sort(key=lambda row: (-row["score"], row["source_path"], row["heading"]))
    selected = chunks[:top_k]

    missing = []
    if not message:
        missing.append("incoming message text")
    if not people:
        missing.append("sender or addressed person")
    if not skus and any(word in message.lower() for word in ("sku", "asin", "product", "position", "позици", "товар")):
        missing.append("exact SKU/ASIN")
    if not selected:
        missing.append("matching local context")

    return {
        "tool_id": "communications.message-context",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "message": message,
        "intent": _detect_intent(message),
        "entities": {
            "people": people,
            "skus": skus,
            "dates": dates,
            "amounts": _unique(AMOUNT_RE.findall(message)),
            "keywords": keywords[:12],
        },
        "relevant_context": selected,
        "missing_data": missing,
        "response_guardrails": [
            "Do not claim a message was sent unless the user confirms sending.",
            "Verify recipient, dates, amounts, prices and commitments before sending.",
            "Criticize the problem, not the person; preserve business face and hierarchy.",
            "For Amazon employment work, keep marketplace as Amazon marketplace unless explicitly changed.",
        ],
    }


def render_message_context_markdown(payload: Mapping[str, Any]) -> str:
    entities = payload.get("entities") or {}
    lines = [
        "# Message Context Pack",
        "",
        f"Marketplace: {payload.get('marketplace', MARKETPLACE)}",
        f"Intent: {payload.get('intent') or 'unknown'}",
        f"People: {', '.join(entities.get('people') or [])}",
        f"SKU/ASIN: {', '.join(entities.get('skus') or [])}",
        f"Dates: {', '.join(entities.get('dates') or [])}",
        "",
        "## Relevant Context",
    ]
    context_rows = payload.get("relevant_context") or []
    if not context_rows:
        lines.append("- No matching local context found.")
    else:
        for row in context_rows:
            lines.append(
                f"- `{row.get('source_path')}` / {row.get('heading') or 'section'} "
                f"(score {row.get('score')}): {_escape_md(row.get('excerpt') or '')}"
            )

    missing = payload.get("missing_data") or []
    if missing:
        lines.extend(["", "## Missing Data"])
        lines.extend(f"- {_escape_md(str(item))}" for item in missing)

    lines.extend(["", "## Guardrails"])
    lines.extend(f"- {_escape_md(str(item))}" for item in payload.get("response_guardrails", []))
    return "\n".join(lines).rstrip() + "\n"


def build_daily_report(
    sources: Mapping[str, str],
    *,
    report_date: str | None = None,
    domain_id: str = DOMAIN_ID,
    marketplace: str = MARKETPLACE,
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for source_path, text in sources.items():
        entries.extend(_parse_task_log_entries(source_path, text))
    if report_date:
        entries = [entry for entry in entries if entry.get("date") == report_date]
    factual_entries = [
        entry
        for entry in entries
        if str(entry.get("status") or "").strip(" .").casefold() in {"done", "completed", "follow-up", "in_progress", "in progress"}
    ]
    sections = _daily_report_sections(factual_entries)
    missing_data = []
    if not factual_entries:
        missing_data.append("No factual AI task board/task-log entries found for the requested date.")
    return {
        "tool_id": "communications.daily-report-composer",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "report_date": report_date,
        "entry_count": len(factual_entries),
        "entries": factual_entries,
        "sections": sections,
        "missing_data": missing_data,
        "report_text": render_daily_report_text({"sections": sections, "missing_data": missing_data}),
    }


def render_daily_report_text(payload: Mapping[str, Any]) -> str:
    sections = payload.get("sections") or {}
    lines = ["Brief report for today:", ""]
    for section_name in (
        "General / Team",
        "Sales / Planning",
        "PPC / Advertising",
        "Finance / Margin",
        "Listing / Positioning",
        "Operations / Stock / Risk Control",
    ):
        bullets = sections.get(section_name) or []
        if not bullets:
            continue
        lines.append(f"{section_name}:")
        lines.extend(f"- {bullet}" for bullet in bullets)
    missing = payload.get("missing_data") or []
    if missing and len(lines) == 2:
        lines.extend(["General / Team:", "- No factual completed task entries were found for the requested date."])
    return "\n".join(lines).rstrip() + "\n"


def check_commitments(
    draft: str,
    *,
    context: Mapping[str, Any] | None = None,
    domain_id: str = DOMAIN_ID,
    marketplace: str = MARKETPLACE,
) -> dict[str, Any]:
    draft = draft.strip()
    flags: list[dict[str, Any]] = []
    promises = _unique([match.group(0) for match in PROMISE_RE.finditer(draft)])
    amounts = _unique(AMOUNT_RE.findall(draft))
    dates = _unique(DATE_RE.findall(draft))
    skus = _unique([*SKU_RE.findall(draft), *ASIN_RE.findall(draft)])

    if promises and not dates and not DEADLINE_RE.search(draft):
        flags.append(
            _flag(
                "commitment_without_deadline",
                "high",
                "Draft contains a commitment but no clear deadline.",
                "Add a deadline or phrase it as a next check, not a promise.",
            )
        )
    if amounts:
        flags.append(
            _flag(
                "amount_or_margin_present",
                "medium",
                "Draft contains money, percentage or margin values.",
                "Verify every number against current source before sending.",
            )
        )
    if EXTERNAL_ACTION_RE.search(draft):
        flags.append(
            _flag(
                "external_action_or_status_claim",
                "high",
                "Draft may claim an external action, approval or completed status.",
                "Send only if the user actually performed or approved the action.",
            )
        )
    if ABSOLUTE_RE.search(draft):
        flags.append(
            _flag(
                "absolute_wording",
                "medium",
                "Draft uses absolute wording that can overcommit.",
                "Use conditional business wording and name the control condition.",
            )
        )
    if re.search(r"\b(done|completed|fixed|sent|готово|исправлено|отправлено)\b", draft, re.I) and not EVIDENCE_RE.search(draft):
        flags.append(
            _flag(
                "completion_without_evidence",
                "medium",
                "Draft says work is complete without an evidence marker.",
                "Attach or reference the evidence, or say that the check is in progress.",
            )
        )
    if re.search(r"amazon\.(com|ca|co\.uk|fr|it|es)\b", draft, re.I) and "Amazon marketplace" not in draft.lower():
        flags.append(
            _flag(
                "marketplace_mismatch",
                "high",
                "Draft references a non-Germany Amazon marketplace.",
                "Confirm domain before mixing marketplaces; employment work defaults to Amazon marketplace.",
            )
        )

    if context:
        missing = context.get("missing_data") or []
        if missing:
            flags.append(
                _flag(
                    "context_missing_data",
                    "medium",
                    "Message context pack has missing data.",
                    "Resolve missing context before making firm commitments.",
                    evidence=", ".join(str(item) for item in missing),
                )
            )

    risk_level = _risk_level(flags)
    return {
        "tool_id": "communications.commitment-check",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "risk_level": risk_level,
        "verdict": _verdict(risk_level),
        "entities": {
            "promises": promises,
            "amounts": amounts,
            "dates": dates,
            "skus": skus,
        },
        "flags": flags,
        "recommended_checks": _recommended_checks(flags),
    }


def render_commitment_check_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Commitment Checker",
        "",
        f"Marketplace: {payload.get('marketplace', MARKETPLACE)}",
        f"Risk level: {payload.get('risk_level')}",
        f"Verdict: {payload.get('verdict')}",
        "",
        "| Flag | Severity | Message | Recommended check |",
        "| --- | --- | --- | --- |",
    ]
    flags = payload.get("flags") or []
    if flags:
        for flag in flags:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _escape_md(str(flag.get("flag") or "")),
                        _escape_md(str(flag.get("severity") or "")),
                        _escape_md(str(flag.get("message") or "")),
                        _escape_md(str(flag.get("recommended_check") or "")),
                    ]
                )
                + " |"
            )
    else:
        lines.append("| none | low | No commitment risk detected. | Recheck recipient before sending. |")

    checks = payload.get("recommended_checks") or []
    if checks:
        lines.extend(["", "## Recommended Checks"])
        lines.extend(f"- {_escape_md(str(check))}" for check in checks)
    return "\n".join(lines).rstrip() + "\n"


def _parse_task_log_entries(source_path: str, text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current_heading: str | None = None
    current_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        heading_match = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})\s+—\s+(.*\S)\s*$", line)
        if heading_match:
            if current_heading:
                entries.append(_task_log_entry(source_path, current_heading, current_lines))
            current_heading = line
            current_lines = []
        elif current_heading:
            current_lines.append(raw_line)
    if current_heading:
        entries.append(_task_log_entry(source_path, current_heading, current_lines))
    return entries


def _task_log_entry(source_path: str, heading: str, lines: list[str]) -> dict[str, Any]:
    heading_match = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})\s+—\s+(.*\S)\s*$", heading)
    date = heading_match.group(1) if heading_match else ""
    title = heading_match.group(2) if heading_match else heading.lstrip("# ")
    fields: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in lines:
        line = raw_line.strip()
        field_match = re.match(r"^-\s*([^:]+):\s*(.*)$", line)
        if field_match:
            current_key = field_match.group(1).strip().casefold()
            fields[current_key] = field_match.group(2).strip()
        elif current_key and line.strip():
            fields[current_key] = f"{fields[current_key]} {line.strip()}"
    return {
        "source_path": source_path,
        "date": date,
        "title": title,
        "area": fields.get("area", ""),
        "sku_scope": fields.get("sku / scope", fields.get("sku", "")),
        "agent": fields.get("agent", ""),
        "prompt": fields.get("prompt / request", ""),
        "key_findings": fields.get("key findings", ""),
        "decision": fields.get("decision", ""),
        "next_action": fields.get("next action", ""),
        "owner": fields.get("owner", ""),
        "deadline": fields.get("deadline", ""),
        "evidence": fields.get("evidence", ""),
        "status": fields.get("status", ""),
    }


def _daily_report_sections(entries: list[Mapping[str, Any]]) -> dict[str, list[str]]:
    if not entries:
        return {}
    areas = _unique(_split_terms(" ".join(str(entry.get("area") or "") for entry in entries)))
    skus = _extract_entry_skus(entries)
    sections: dict[str, list[str]] = {
        "General / Team": [
            _general_coordination_bullet(entries, areas),
            "Controlled task execution through the AI workflow and kept follow-up actions aligned with the current weekly SKU plan.",
        ],
    }
    if skus:
        sections["General / Team"].append(f"Kept focus on priority SKU groups including {', '.join(skus[:12])}.")

    sales_entries = _filter_entries(entries, ("sales", "planning", "portfolio", "prime day", "buy box", "продаж", "план"))
    if sales_entries:
        sections["Sales / Planning"] = [
            _scope_bullet("Reviewed sales and planning priorities", sales_entries),
            "Separated products that can continue controlled activity from positions that require hold, restart preparation, or additional confirmation.",
            "Used current task outputs to support weekly action planning and practical SKU-level follow-up.",
        ]

    ppc_entries = _filter_entries(entries, ("ppc", "advertising", "ads", "acos", "campaign", "keyword", "реклам"))
    if ppc_entries:
        sections["PPC / Advertising"] = [
            _scope_bullet("Reviewed advertising efficiency and campaign logic", ppc_entries),
            "Checked weak traffic, conversion issues, campaign structure, indexing readiness, and spend-control logic.",
            "Prepared follow-up actions to reduce inefficient traffic and protect margin before further scaling.",
        ]

    finance_entries = _filter_entries(entries, ("finance", "margin", "profit", "economics", "price", "acos", "финанс", "марж"))
    if finance_entries:
        sections["Finance / Margin"] = [
            _scope_bullet("Reviewed product economics and margin-sensitive decisions", finance_entries),
            "Kept focus on minimum margin protection and controlled advertising ceilings before stronger promotion.",
        ]

    listing_entries = _filter_entries(entries, ("listing", "positioning", "image", "indexing", "keyword", "quality", "листинг", "индексац"))
    if listing_entries:
        sections["Listing / Positioning"] = [
            _scope_bullet("Reviewed listing, indexing, positioning, and readiness risks", listing_entries),
            "Checked whether weak performance may be connected with listing quality, product positioning, retail readiness, or claim-proof limitations.",
        ]

    ops_entries = _filter_entries(entries, ("stock", "oos", "risk", "quality", "refund", "deadline", "restart", "сток", "риск", "качест"))
    if ops_entries:
        sections["Operations / Stock / Risk Control"] = [
            _scope_bullet("Checked operational, stock, quality, and risk-control topics", ops_entries),
            "Kept guardrails in place to avoid aggressive push where stock, margin, quality, or readiness risks are not yet cleared.",
        ]
    return {name: _unique(bullets) for name, bullets in sections.items() if bullets}


def _general_coordination_bullet(entries: list[Mapping[str, Any]], areas: list[str]) -> str:
    if areas:
        return f"Coordinated active daily workstreams across {', '.join(areas[:8])}."
    return f"Coordinated {len(entries)} factual daily task workstreams across the active Amazon marketplace portfolio."


def _scope_bullet(prefix: str, entries: list[Mapping[str, Any]]) -> str:
    skus = _extract_entry_skus(entries)
    if skus:
        return f"{prefix} for {', '.join(skus[:10])}."
    scopes = _unique([str(entry.get("sku_scope") or "").strip() for entry in entries if str(entry.get("sku_scope") or "").strip()])
    if scopes:
        return f"{prefix} across {', '.join(scopes[:3])}."
    return f"{prefix} across the active portfolio."


def _filter_entries(entries: list[Mapping[str, Any]], markers: tuple[str, ...]) -> list[Mapping[str, Any]]:
    result = []
    for entry in entries:
        haystack = " ".join(str(entry.get(key) or "") for key in ("title", "area", "sku_scope", "prompt", "key_findings", "decision", "next_action")).casefold()
        if any(marker.casefold() in haystack for marker in markers):
            result.append(entry)
    return result


def _extract_entry_skus(entries: list[Mapping[str, Any]]) -> list[str]:
    values: list[str] = []
    for entry in entries:
        for key in ("title", "sku_scope", "prompt", "key_findings", "decision", "next_action"):
            values.extend(SKU_RE.findall(str(entry.get(key) or "")))
    return _unique(values)


def _split_terms(text: str) -> list[str]:
    terms: list[str] = []
    for chunk in re.split(r"[,;/]|\band\b|и", text, flags=re.I):
        cleaned = chunk.strip(" .").strip()
        if cleaned:
            terms.append(cleaned)
    return terms


def _source_chunks(source_path: str, text: str) -> list[dict[str, str]]:
    chunks: list[dict[str, str]] = []
    current_heading = "top"
    current_lines: list[str] = []
    for line in text.splitlines():
        heading_match = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if heading_match:
            if current_lines:
                chunks.append(_chunk(source_path, current_heading, "\n".join(current_lines)))
            current_heading = heading_match.group(2).strip()
            current_lines = [line]
        else:
            current_lines.append(line)
    if current_lines:
        chunks.append(_chunk(source_path, current_heading, "\n".join(current_lines)))
    return [chunk for chunk in chunks if chunk["text"].strip()]


def _chunk(source_path: str, heading: str, text: str) -> dict[str, str]:
    compact = _compact(text)
    return {
        "source_path": source_path,
        "heading": heading,
        "text": compact,
        "excerpt": compact[:500],
    }


def _score_chunk(text: str, terms: Iterable[str]) -> tuple[int, list[str]]:
    lower = text.lower()
    matches: list[str] = []
    score = 0
    for term in terms:
        cleaned = term.strip()
        if not cleaned:
            continue
        count = lower.count(cleaned.lower())
        if not count:
            continue
        matches.append(cleaned)
        score += count * (5 if SKU_RE.fullmatch(cleaned) or ASIN_RE.fullmatch(cleaned) else 1)
    return score, _unique(matches)


def _detect_intent(message: str) -> str:
    lower = message.lower()
    if "?" in message or any(marker in lower for marker in ("which", "what", "как", "что", "какой", "почему", "吗", "？")):
        return "question"
    if any(marker in lower for marker in ("please", "pls", "нужно", "сделай", "подготов", "проверь", "давай")):
        return "task_request"
    if any(marker in lower for marker in ("deadline", "срок", "today", "tomorrow", "сегодня", "завтра")):
        return "deadline_or_status"
    if any(marker in lower for marker in ("ok", "thanks", "收到", "好的")):
        return "acknowledgement"
    return "message"


def _extract_people(message: str) -> list[str]:
    people = [item.strip(" .") for item in MENTION_RE.findall(message)]
    people.extend(match.group(0) for match in PERSON_HINT_RE.finditer(message))
    return _unique(people)


def _keywords(message: str) -> list[str]:
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9_-]{3,}", message.lower())
    stop = {
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "you",
        "your",
        "как",
        "что",
        "это",
        "для",
        "или",
        "мне",
        "нам",
        "его",
        "она",
        "они",
    }
    return _unique([word for word in words if word not in stop])


def _recommended_checks(flags: list[dict[str, Any]]) -> list[str]:
    if not flags:
        return ["Confirm recipient and send only after the user approval."]
    checks = [str(flag["recommended_check"]) for flag in flags]
    checks.append("Confirm recipient, tone, deadline and owner before sending.")
    return _unique(checks)


def _risk_level(flags: list[dict[str, Any]]) -> str:
    severities = {flag.get("severity") for flag in flags}
    if "high" in severities:
        return "high"
    if "medium" in severities:
        return "medium"
    return "low"


def _verdict(risk_level: str) -> str:
    if risk_level == "high":
        return "stop and verify before sending"
    if risk_level == "medium":
        return "go with conditions"
    return "go"


def _flag(flag: str, severity: str, message: str, recommended_check: str, evidence: str | None = None) -> dict[str, Any]:
    return {
        "flag": flag,
        "severity": severity,
        "message": message,
        "recommended_check": recommended_check,
        "evidence": evidence,
    }


def _unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = str(value).strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def load_text_sources(paths: Iterable[str | Path]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for item in paths:
        path = Path(item)
        sources[str(path)] = path.read_text(encoding="utf-8")
    return sources

