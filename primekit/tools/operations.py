from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping


TRACKER_SCHEMA_VERSION = 1
LIMITED_STOCK_THRESHOLD = 20

_LABEL_ALIASES = {
    "owner": "owner",
    "владелец": "owner",
    "deadline": "deadline",
    "срок": "deadline",
    "status": "status",
    "статус": "status",
    "source": "source",
    "источник": "source",
    "evidence": "evidence",
    "доказательство": "evidence",
    "proof": "evidence",
    "decision": "decision",
    "решение": "decision",
    "context": "context",
    "контекст": "context",
    "reason": "reason",
    "причина": "reason",
    "criteria": "criteria",
    "критерий готовности": "criteria",
    "критерий": "criteria",
    "title": "title",
    "название": "title",
}

_CLOSED_STATUSES = {"done", "cancelled", "canceled", "closed", "resolved"}
_UNKNOWN_ETA_MARKERS = {
    "",
    "-",
    "n/a",
    "na",
    "none",
    "unknown",
    "not provided",
    "not confirmed",
    "not known",
    "tbd",
    "to be confirmed",
}

_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_HEADING_RE = re.compile(r"^(#{2,6})\s+(.*\S)\s*$")
_SECTION_DATE_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})(?:\s+[\u2013\u2014-]\s+|\s+)?(?P<title>.*\S)?$"
)

__all__ = [
    "TRACKER_SCHEMA_VERSION",
    "init_tracker",
    "upsert_commitments",
    "list_commitments",
    "parse_decisions_markdown",
    "build_stock_alerts",
    "render_commitments_markdown",
    "render_stock_alerts_markdown",
]


def init_tracker(db_path: str | Path) -> dict[str, Any]:
    path = Path(db_path)
    _ensure_parent(path)
    conn = sqlite3.connect(path)
    try:
        _ensure_tracker_schema(conn)
        conn.commit()
    finally:
        conn.close()
    return {"db_path": str(path), "schema_version": TRACKER_SCHEMA_VERSION}


def upsert_commitments(db_path: str | Path, items: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    path = Path(db_path)
    _ensure_parent(path)
    inserted = 0
    updated = 0
    now = _utc_now()

    conn = sqlite3.connect(path)
    try:
        _ensure_tracker_schema(conn)
        for raw_item in items:
            item = _normalize_commitment_item(raw_item)
            item["updated_at"] = now
            item["payload_json"] = json.dumps(item, ensure_ascii=False, sort_keys=True)

            exists = conn.execute(
                "SELECT 1 FROM commitments WHERE commitment_id = ?",
                (item["commitment_id"],),
            ).fetchone()
            if exists:
                updated += 1
            else:
                inserted += 1

            conn.execute(
                """
                INSERT INTO commitments (
                    commitment_id,
                    title,
                    owner,
                    deadline,
                    status,
                    source,
                    evidence,
                    source_path,
                    section_heading,
                    notes,
                    created_at,
                    updated_at,
                    payload_json
                )
                VALUES (
                    :commitment_id,
                    :title,
                    :owner,
                    :deadline,
                    :status,
                    :source,
                    :evidence,
                    :source_path,
                    :section_heading,
                    :notes,
                    :created_at,
                    :updated_at,
                    :payload_json
                )
                ON CONFLICT(commitment_id) DO UPDATE SET
                    title=excluded.title,
                    owner=excluded.owner,
                    deadline=excluded.deadline,
                    status=excluded.status,
                    source=excluded.source,
                    evidence=excluded.evidence,
                    source_path=excluded.source_path,
                    section_heading=excluded.section_heading,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at,
                    payload_json=excluded.payload_json
                """,
                item,
            )

        conn.commit()
    finally:
        conn.close()

    return {"inserted": inserted, "updated": updated, "total": inserted + updated}


def list_commitments(db_path: str | Path, status: str | None = None) -> list[dict[str, Any]]:
    path = Path(db_path)
    _ensure_parent(path)
    conn = sqlite3.connect(path)
    try:
        _ensure_tracker_schema(conn)
        conn.row_factory = sqlite3.Row
        sql = """
            SELECT
                commitment_id,
                title,
                owner,
                deadline,
                status,
                source,
                evidence,
                source_path,
                section_heading,
                notes,
                created_at,
                updated_at,
                payload_json
            FROM commitments
        """
        params: list[Any] = []
        if status is not None:
            sql += " WHERE lower(trim(status)) = lower(trim(?))"
            params.append(status)
        sql += " ORDER BY COALESCE(deadline, ''), COALESCE(owner, ''), COALESCE(title, '')"

        rows: list[dict[str, Any]] = []
        for row in conn.execute(sql, params):
            record = dict(row)
            payload = record.pop("payload_json")
            record["payload"] = json.loads(payload) if payload else None
            record["is_closed"] = _is_closed_status(record.get("status"))
            rows.append(record)
    finally:
        conn.close()

    return rows


def parse_decisions_markdown(text: str, source_path: str | Path) -> list[dict[str, Any]]:
    source_path_str = str(source_path)
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_fence = False

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            if current is not None:
                sections.append(_finalize_decision_section(current, source_path_str))
            current = {
                "heading_level": len(heading_match.group(1)),
                "heading": heading_match.group(2).strip(),
                "body_lines": [],
            }
            continue

        if current is not None:
            current["body_lines"].append(line)

    if current is not None:
        sections.append(_finalize_decision_section(current, source_path_str))

    return sections


def build_stock_alerts(
    stock_markdown: str,
    weekly_analysis: Any | None = None,
    as_of: str = "2026-06-15",
) -> dict[str, Any]:
    base_rows = _parse_stock_markdown(stock_markdown)
    analysis = _normalize_weekly_analysis(weekly_analysis)
    merged_rows = _merge_stock_rows(base_rows, analysis)

    as_of_date = date.fromisoformat(as_of)
    alerts: list[dict[str, Any]] = []
    for row in merged_rows:
        alerts.extend(_alerts_for_row(row, as_of_date))

    summary = {
        "as_of": as_of,
        "row_count": len(merged_rows),
        "alert_count": len(alerts),
        "alert_types": dict(Counter(alert["alert_type"] for alert in alerts)),
        "alerted_skus": sorted({alert["sku"] for alert in alerts}),
    }

    return {
        "as_of": as_of,
        "rows": merged_rows,
        "alerts": alerts,
        "summary": summary,
        "markdown": render_stock_alerts_markdown(alerts, as_of=as_of),
    }


def render_commitments_markdown(
    commitments: Iterable[Mapping[str, Any]],
    as_of: str | None = None,
) -> str:
    parsed_as_of = date.fromisoformat(as_of) if as_of else None
    rows = []
    for commitment in commitments:
        row = dict(commitment)
        row["deadline_state"] = _commitment_deadline_state(
            _clean_text(row.get("deadline")),
            row.get("status"),
            parsed_as_of,
        )
        rows.append(row)

    header = [
        "Commitment",
        "Owner",
        "Deadline",
        "Status",
        "Deadline state",
        "Source",
        "Evidence",
    ]
    data_rows = [
        [
            _clean_text(row.get("title") or row.get("heading") or row.get("commitment_id")),
            _clean_text(row.get("owner")),
            _clean_text(row.get("deadline")),
            _clean_text(row.get("status")),
            row.get("deadline_state") or "",
            _clean_text(row.get("source")),
            _clean_text(row.get("evidence")),
        ]
        for row in rows
    ]
    return _render_markdown_table(header, data_rows, title="Commitment Tracker")


def render_stock_alerts_markdown(alerts: Iterable[Mapping[str, Any]], as_of: str | None = None) -> str:
    header = [
        "SKU",
        "Alert",
        "Severity",
        "Stock",
        "Status",
        "ETA",
        "Target",
        "Owner",
        "Deadline",
        "Control",
        "Source",
    ]
    data_rows = [
        [
            _clean_text(alert.get("sku")),
            _clean_text(alert.get("alert_type")),
            _clean_text(alert.get("severity")),
            _format_cell(alert.get("stock")),
            _clean_text(alert.get("status")),
            _clean_text(alert.get("eta")),
            _format_cell(alert.get("target_volume")),
            _clean_text(alert.get("owner")),
            _clean_text(alert.get("deadline")),
            _clean_text(alert.get("control")),
            _clean_text(alert.get("source")),
        ]
        for alert in alerts
    ]
    title = "Stock and Deadline Radar"
    if as_of:
        title = f"{title} ({as_of})"
    return _render_markdown_table(header, data_rows, title=title)


def _ensure_tracker_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS commitments (
            commitment_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            owner TEXT,
            deadline TEXT,
            status TEXT,
            source TEXT,
            evidence TEXT,
            source_path TEXT,
            section_heading TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            payload_json TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_commitments_status ON commitments(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_commitments_owner ON commitments(owner)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_commitments_deadline ON commitments(deadline)")


def _normalize_commitment_item(raw_item: Mapping[str, Any]) -> dict[str, Any]:
    item = dict(raw_item)

    title = _clean_text(_first_present(item, "title", "heading", "name", "subject", "commitment"))
    source_path = _clean_text(item.get("source_path"))
    section_heading = _clean_text(_first_present(item, "section_heading", "heading"))
    owner = _clean_text(_first_present(item, "owner", "владелец"))
    deadline = _clean_text(_first_present(item, "deadline", "due_date", "due"))
    status = _normalize_status_text(_first_present(item, "status"))
    source = _clean_text(_first_present(item, "source", "источник"))
    evidence = _clean_text(_first_present(item, "evidence", "proof"))
    notes = _clean_text(_first_present(item, "notes", "comment", "comments"))

    if not title:
        title = section_heading or source_path or "untitled commitment"

    commitment_id = _clean_text(_first_present(item, "commitment_id", "id"))
    if not commitment_id:
        seed = "\n".join(
            [
                source_path or "",
                section_heading or title,
                owner or "",
                deadline or "",
                source or "",
            ]
        )
        commitment_id = hashlib.sha1(seed.encode("utf-8")).hexdigest()

    created_at = _clean_text(item.get("created_at")) or _utc_now()

    normalized = {
        "commitment_id": commitment_id,
        "title": title,
        "owner": owner,
        "deadline": deadline,
        "status": status,
        "source": source,
        "evidence": evidence,
        "source_path": source_path,
        "section_heading": section_heading,
        "notes": notes,
        "created_at": created_at,
        "updated_at": created_at,
    }
    normalized.update({k: v for k, v in item.items() if k not in normalized})
    return normalized


def _finalize_decision_section(section: dict[str, Any], source_path: str) -> dict[str, Any]:
    body_lines = section.pop("body_lines", [])
    body = "\n".join(body_lines).strip()
    parsed_fields = _extract_bullet_fields(body_lines)

    heading = section.get("heading", "")
    date_value, title = _split_heading_date(heading)
    record = {
        "commitment_id": hashlib.sha1(f"{source_path}\n{heading}".encode("utf-8")).hexdigest(),
        "title": title or heading,
        "heading": heading,
        "decision_date": date_value,
        "owner": parsed_fields.get("owner"),
        "deadline": parsed_fields.get("deadline"),
        "status": _normalize_status_text(parsed_fields.get("status")),
        "source": parsed_fields.get("source"),
        "evidence": parsed_fields.get("evidence"),
        "context": parsed_fields.get("context"),
        "decision": parsed_fields.get("decision"),
        "reason": parsed_fields.get("reason"),
        "criteria": parsed_fields.get("criteria"),
        "source_path": source_path,
        "body": body,
    }
    record["has_complete_core_fields"] = all(record.get(field) for field in ("owner", "deadline", "status", "source"))
    return record


def _extract_bullet_fields(lines: list[str]) -> dict[str, str | None]:
    fields: dict[str, str | None] = {}
    current_key: str | None = None

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("```"):
            continue

        match = re.match(r"^[-*]\s*([^:]+):\s*(.*)$", stripped)
        if match:
            label = _normalize_label(match.group(1))
            value = _clean_text(match.group(2))
            current_key = label
            if label:
                fields[label] = value
            continue

        if current_key and stripped and not stripped.startswith("-"):
            if fields.get(current_key):
                fields[current_key] = f"{fields[current_key]} {stripped}".strip()
            else:
                fields[current_key] = stripped

    return fields


def _normalize_label(label: str) -> str:
    normalized = re.sub(r"\s+", " ", label.strip().lower())
    return _LABEL_ALIASES.get(normalized, normalized)


def _split_heading_date(heading: str) -> tuple[str | None, str]:
    match = _SECTION_DATE_RE.match(heading.strip())
    if not match:
        return None, heading.strip()
    date_value = match.group("date")
    title = (match.group("title") or "").strip()
    return date_value, title or heading.strip()


def _normalize_status_text(value: Any) -> str | None:
    text = _clean_text(value)
    if not text:
        return None
    return text.rstrip(" .;")


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    return str(value).strip() or None


def _first_present(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_closed_status(status: Any) -> bool:
    text = _normalize_status_text(status)
    return bool(text and text.lower() in _CLOSED_STATUSES)


def _commitment_deadline_state(deadline: str | None, status: Any, as_of: date | None) -> str:
    status_text = _normalize_status_text(status)
    if status_text and status_text.lower() in _CLOSED_STATUSES:
        return "closed"
    if status_text and status_text.lower() in {"blocked", "awaiting-confirmation"}:
        return status_text.lower()
    if not deadline:
        return "no deadline"
    if as_of is None:
        return "dated"
    parsed = _parse_date_text(deadline)
    if parsed is None:
        return "dated"
    if parsed < as_of:
        return "overdue"
    if parsed == as_of:
        return "due today"
    return "scheduled"


def _render_markdown_table(headers: list[str], rows: list[list[Any]], title: str | None = None) -> str:
    lines: list[str] = []
    if title:
        lines.append(f"# {title}")
        lines.append("")
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        lines.append("| " + " | ".join(_clean_text(cell) or "" for cell in row) + " |")
    return "\n".join(lines).rstrip() + "\n"


def _format_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:g}"
    return str(value)


def _parse_stock_markdown(markdown: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for headers, table_rows in _extract_tables(markdown):
        normalized_headers = [_normalize_header_name(header) for header in headers]
        for table_row in table_rows:
            parsed = dict(zip(normalized_headers, table_row))
            sku = _clean_text(parsed.get("sku"))
            if not sku:
                continue
            stock_value = _parse_int(parsed.get("stock") or parsed.get("sellable stock"))
            rows.append(
                {
                    "sku": sku,
                    "stock": stock_value,
                    "status": _clean_text(parsed.get("status")),
                    "eta": _clean_text(parsed.get("eta / action") or parsed.get("eta") or parsed.get("action")),
                    "source": "stock_markdown",
                    "raw": parsed,
                }
            )
    return rows


def _extract_tables(markdown: str) -> list[tuple[list[str], list[list[str]]]]:
    lines = markdown.splitlines()
    tables: list[tuple[list[str], list[list[str]]]] = []
    index = 0

    while index < len(lines) - 1:
        header_line = lines[index]
        separator_line = lines[index + 1]
        if _is_table_row(header_line) and _TABLE_SEPARATOR_RE.match(separator_line):
            headers = _parse_table_row(header_line)
            index += 2
            table_rows: list[list[str]] = []
            while index < len(lines) and _is_table_row(lines[index]):
                table_rows.append(_parse_table_row(lines[index]))
                index += 1
            tables.append((headers, table_rows))
            continue
        index += 1

    return tables


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


def _parse_table_row(line: str) -> list[str]:
    stripped = line.strip().strip("|")
    return [cell.strip() for cell in stripped.split("|")]


def _normalize_header_name(header: str) -> str:
    return re.sub(r"\s+", " ", header.strip().lower())


def _parse_int(value: Any) -> int | None:
    text = _clean_text(value)
    if text is None:
        return None
    match = re.search(r"-?\d+", text.replace(",", ""))
    if not match:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def _normalize_weekly_analysis(weekly_analysis: Any | None) -> dict[str, Any]:
    if weekly_analysis is None:
        return {"direct_overrides": {}, "plan_rows": [], "summary": {}}

    if isinstance(weekly_analysis, Mapping):
        analysis = dict(weekly_analysis)
    else:
        text = str(weekly_analysis).strip()
        if not text:
            return {"direct_overrides": {}, "plan_rows": [], "summary": {}}
        if text[0] in "{[":
            analysis = json.loads(text)
        else:
            analysis = json.loads(Path(text).read_text(encoding="utf-8"))

    stock_block = analysis.get("stock") if isinstance(analysis.get("stock"), Mapping) else {}
    direct_overrides = stock_block.get("direct_overrides") if isinstance(stock_block, Mapping) else {}
    plan_rows = analysis.get("plan_rows") or []
    summary = analysis.get("summary") if isinstance(analysis.get("summary"), Mapping) else {}

    return {
        "direct_overrides": direct_overrides if isinstance(direct_overrides, Mapping) else {},
        "plan_rows": plan_rows if isinstance(plan_rows, list) else [],
        "summary": summary,
    }


def _merge_stock_rows(base_rows: list[dict[str, Any]], analysis: dict[str, Any]) -> list[dict[str, Any]]:
    rows_by_sku: dict[str, dict[str, Any]] = {row["sku"]: dict(row) for row in base_rows}

    for plan_row in analysis.get("plan_rows", []):
        if not isinstance(plan_row, Mapping):
            continue
        sku = _clean_text(plan_row.get("sku"))
        if not sku:
            continue
        row = rows_by_sku.setdefault(
            sku,
            {
                "sku": sku,
                "stock": None,
                "status": None,
                "eta": None,
                "source": "weekly_analysis",
                "raw": {},
            },
        )
        row["plan_row"] = dict(plan_row)
        if row.get("stock") is None:
            row["stock"] = _parse_int(plan_row.get("stock_last_known") or plan_row.get("stock"))
        if row.get("status") is None:
            row["status"] = _clean_text(plan_row.get("stock_status") or plan_row.get("status"))
        if row.get("eta") is None:
            row["eta"] = _clean_text(plan_row.get("eta"))
        row["owner"] = _clean_text(plan_row.get("owner"))
        row["deadline"] = _clean_text(plan_row.get("eta"))
        row["control"] = _clean_text(plan_row.get("control"))
        row["target_volume"] = _parse_int(plan_row.get("target_volume"))
        row["priority"] = _clean_text(plan_row.get("priority"))
        row["plan_status"] = _clean_text(plan_row.get("stock_status"))
        row["price"] = plan_row.get("price")

    for sku, override in analysis.get("direct_overrides", {}).items():
        sku_text = _clean_text(sku)
        if not sku_text or not isinstance(override, Mapping):
            continue
        row = rows_by_sku.setdefault(
            sku_text,
            {
                "sku": sku_text,
                "stock": None,
                "status": None,
                "eta": None,
                "source": "weekly_analysis",
                "raw": {},
            },
        )
        row["override_applied"] = True
        row["override_source"] = _clean_text(override.get("source")) or "weekly_analysis.direct_overrides"
        row["override_fields"] = []
        for field in ("stock", "status", "eta"):
            if field not in override or override[field] is None:
                continue
            old_value = row.get(field)
            new_value = _parse_int(override[field]) if field == "stock" else _clean_text(override[field])
            if new_value != old_value:
                row["override_fields"].append(field)
            row[field] = new_value

    rows = list(rows_by_sku.values())
    rows.sort(key=lambda row: (row.get("sku") or ""))
    return rows


def _alerts_for_row(row: Mapping[str, Any], as_of_date: date) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    sku = _clean_text(row.get("sku"))
    stock = row.get("stock")
    stock_int = stock if isinstance(stock, int) else _parse_int(stock)
    status = _clean_text(row.get("status"))
    eta = _clean_text(row.get("eta"))
    eta_date = _parse_date_text(eta)
    owner = _clean_text(row.get("owner"))
    deadline = _clean_text(row.get("deadline"))
    control = _clean_text(row.get("control"))
    target_volume = _parse_int(row.get("target_volume"))
    source = _clean_text(row.get("source")) or _clean_text(row.get("override_source")) or "stock_markdown"

    oos = _is_oos(stock_int, status)
    limited = _is_limited_stock(stock_int, status)

    if oos:
        alerts.append(
            {
                "sku": sku,
                "alert_type": "oos",
                "severity": "high",
                "message": "Sellable stock is zero or marked OOS.",
                "stock": stock_int,
                "status": status,
                "eta": eta,
                "target_volume": target_volume,
                "owner": owner,
                "deadline": deadline,
                "control": control,
                "source": source,
                "override_applied": bool(row.get("override_applied")),
            }
        )

        if eta_date is None:
            alerts.append(
                {
                    "sku": sku,
                    "alert_type": "eta_unknown",
                    "severity": "medium",
                    "message": "OOS item has no exact ETA.",
                    "stock": stock_int,
                    "status": status,
                    "eta": eta,
                    "target_volume": target_volume,
                    "owner": owner,
                    "deadline": deadline,
                    "control": control,
                    "source": source,
                    "override_applied": bool(row.get("override_applied")),
                }
            )
        elif eta_date <= as_of_date:
            alerts.append(
                {
                    "sku": sku,
                    "alert_type": "eta_due",
                    "severity": "high",
                    "message": "ETA is due or overdue relative to as_of.",
                    "stock": stock_int,
                    "status": status,
                    "eta": eta,
                    "target_volume": target_volume,
                    "owner": owner,
                    "deadline": deadline,
                    "control": control,
                    "source": source,
                    "override_applied": bool(row.get("override_applied")),
                }
            )

    if limited:
        alerts.append(
            {
                "sku": sku,
                "alert_type": "limited_stock",
                "severity": "medium",
                "message": "Stock is limited or passive and should be protected.",
                "stock": stock_int,
                "status": status,
                "eta": eta,
                "target_volume": target_volume,
                "owner": owner,
                "deadline": deadline,
                "control": control,
                "source": source,
                "override_applied": bool(row.get("override_applied")),
            }
        )

    if target_volume is not None and target_volume > 0 and oos:
        alerts.append(
            {
                "sku": sku,
                "alert_type": "target_gt_oos",
                "severity": "high",
                "message": "Positive target volume is set while the SKU is OOS.",
                "stock": stock_int,
                "status": status,
                "eta": eta,
                "target_volume": target_volume,
                "owner": owner,
                "deadline": deadline,
                "control": control,
                "source": source,
                "override_applied": bool(row.get("override_applied")),
            }
        )

    return alerts


def _is_oos(stock: int | None, status: str | None) -> bool:
    if stock == 0:
        return True
    if status and "oos" in status.lower():
        return True
    return False


def _is_limited_stock(stock: int | None, status: str | None) -> bool:
    if stock is None:
        return bool(status and "passive" in status.lower())
    if stock <= 0:
        return False
    if stock <= LIMITED_STOCK_THRESHOLD:
        return True
    return bool(status and "passive" in status.lower())


def _parse_date_text(value: str | None) -> date | None:
    text = _clean_text(value)
    if not text:
        return None
    if text.lower() in _UNKNOWN_ETA_MARKERS:
        return None
    match = _ISO_DATE_RE.search(text)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _ensure_parent(path: Path) -> None:
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)

