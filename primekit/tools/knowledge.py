from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

from .operations import parse_decisions_markdown


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"
SUPPORTED_EXTENSIONS = {".md", ".txt", ".json", ".jsonl", ".ndjson"}
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
STALE_MARKERS = (
    "current",
    "actual",
    "fresh",
    "today",
    "now",
    "eta",
    "stock",
    "актуаль",
    "свеж",
    "сегодня",
    "сейчас",
    "ожида",
    "остат",
)

__all__ = [
    "build_memory_index",
    "search_memory",
    "render_memory_search_markdown",
    "build_decision_audit",
    "render_decision_audit_markdown",
]


def build_memory_index(
    paths: Iterable[str | Path],
    database: str | Path,
    *,
    domain_id: str = DOMAIN_ID,
) -> dict[str, Any]:
    files = _expand_paths(paths)
    db_path = Path(database)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        _ensure_index_schema(conn)
        conn.execute("DELETE FROM memory_chunks")
        conn.execute("DELETE FROM memory_fts")
        chunks = []
        for file_path in files:
            text = file_path.read_text(encoding="utf-8")
            source_type = _source_type(file_path)
            for chunk in _chunks_for_file(file_path, text):
                digest = hashlib.sha256(
                    f"{file_path}\n{chunk['heading']}\n{chunk['text']}".encode("utf-8")
                ).hexdigest()
                row = {
                    "chunk_id": digest,
                    "domain_id": domain_id,
                    "source_path": str(file_path),
                    "source_type": source_type,
                    "heading": chunk["heading"],
                    "text": chunk["text"],
                    "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "modified_at": date.fromtimestamp(file_path.stat().st_mtime).isoformat(),
                }
                conn.execute(
                    """
                    INSERT OR REPLACE INTO memory_chunks (
                        chunk_id, domain_id, source_path, source_type, heading, text, sha256, modified_at
                    ) VALUES (
                        :chunk_id, :domain_id, :source_path, :source_type, :heading, :text, :sha256, :modified_at
                    )
                    """,
                    row,
                )
                fts_cursor = conn.execute(
                    """
                    INSERT INTO memory_fts (text, source_path, heading, domain_id, source_type)
                    VALUES (:text, :source_path, :heading, :domain_id, :source_type)
                    """,
                    row,
                )
                row["rowid"] = fts_cursor.lastrowid
                chunks.append(row)
        conn.commit()
    finally:
        conn.close()

    by_type: dict[str, int] = {}
    for row in chunks:
        by_type[row["source_type"]] = by_type.get(row["source_type"], 0) + 1
    return {
        "tool_id": "knowledge.memory-index",
        "domain_id": domain_id,
        "marketplace": MARKETPLACE,
        "database": str(db_path),
        "summary": {
            "file_count": len(files),
            "chunk_count": len(chunks),
            "chunks_by_type": by_type,
        },
        "files": [str(path) for path in files],
    }


def search_memory(
    database: str | Path,
    query: str,
    *,
    top_k: int = 8,
    domain_id: str | None = DOMAIN_ID,
) -> dict[str, Any]:
    db_path = Path(database)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        fts_query = _fts_query(query)
        rows: list[dict[str, Any]] = []
        if fts_query:
            sql = """
                SELECT
                    rowid,
                    source_path,
                    heading,
                    domain_id,
                    source_type,
                    snippet(memory_fts, 0, '[', ']', ' ... ', 18) AS snippet,
                    bm25(memory_fts) AS rank
                FROM memory_fts
                WHERE memory_fts MATCH ?
            """
            params: list[Any] = [fts_query]
            if domain_id:
                sql += " AND domain_id = ?"
                params.append(domain_id)
            sql += " ORDER BY rank LIMIT ?"
            params.append(top_k)
            rows = [dict(row) for row in conn.execute(sql, params)]
        if not rows:
            rows = _like_search(conn, query, top_k, domain_id)
    finally:
        conn.close()

    return {
        "tool_id": "knowledge.memory-index",
        "domain_id": domain_id,
        "marketplace": MARKETPLACE,
        "database": str(db_path),
        "query": query,
        "results": rows,
        "summary": {"result_count": len(rows), "top_k": top_k},
    }


def render_memory_search_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Memory Search",
        "",
        f"Query: {payload.get('query')}",
        f"Results: {(payload.get('summary') or {}).get('result_count', 0)}",
        "",
    ]
    results = payload.get("results") or []
    if not results:
        lines.append("- No matching chunks found.")
    else:
        for row in results:
            lines.append(
                f"- `{row.get('source_path')}` / {row.get('heading')}: "
                f"{_escape_md(str(row.get('snippet') or ''))}"
            )
    return "\n".join(lines).rstrip() + "\n"


def build_decision_audit(
    paths: Iterable[str | Path],
    *,
    as_of: str,
    max_age_days: int = 14,
    domain_id: str = DOMAIN_ID,
) -> dict[str, Any]:
    as_of_date = date.fromisoformat(as_of)
    cutoff = as_of_date - timedelta(days=max_age_days)
    issues: list[dict[str, Any]] = []
    files = _expand_paths(paths)

    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.name.lower() == "decisions.md":
            for item in parse_decisions_markdown(text, path):
                if not item.get("heading") or str(item.get("heading", "")).startswith("YYYY-MM-DD"):
                    continue
                if not item.get("has_complete_core_fields"):
                    missing = [
                        field
                        for field in ("owner", "deadline", "status", "source")
                        if not item.get(field)
                    ]
                    issues.append(
                        _issue(
                            path,
                            "decision_missing_core_fields",
                            "medium",
                            f"Decision section misses: {', '.join(missing)}",
                            item.get("heading"),
                        )
                    )
        issues.extend(_stale_line_issues(path, text, cutoff))
        issues.extend(_marketplace_issues(path, text, domain_id))

    severity_counts: dict[str, int] = {}
    for issue in issues:
        severity_counts[issue["severity"]] = severity_counts.get(issue["severity"], 0) + 1
    return {
        "tool_id": "knowledge.decision-auditor",
        "domain_id": domain_id,
        "marketplace": MARKETPLACE,
        "as_of": as_of,
        "max_age_days": max_age_days,
        "summary": {
            "file_count": len(files),
            "issue_count": len(issues),
            "severity_counts": severity_counts,
        },
        "issues": issues,
    }


def render_decision_audit_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Freshness and Decision Auditor",
        "",
        f"As of: {payload.get('as_of')}",
        f"Issues: {(payload.get('summary') or {}).get('issue_count', 0)}",
        "",
        "| Source | Issue | Severity | Message | Evidence |",
        "| --- | --- | --- | --- | --- |",
    ]
    issues = payload.get("issues") or []
    if issues:
        for issue in issues:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _escape_md(str(issue.get("source_path") or "")),
                        _escape_md(str(issue.get("issue_type") or "")),
                        _escape_md(str(issue.get("severity") or "")),
                        _escape_md(str(issue.get("message") or "")),
                        _escape_md(str(issue.get("evidence") or "")),
                    ]
                )
                + " |"
            )
    else:
        lines.append("| none | pass | low | No issues found. |  |")
    return "\n".join(lines).rstrip() + "\n"


def _ensure_index_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_chunks (
            chunk_id TEXT PRIMARY KEY,
            domain_id TEXT,
            source_path TEXT,
            source_type TEXT,
            heading TEXT,
            text TEXT,
            sha256 TEXT,
            modified_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            text,
            source_path UNINDEXED,
            heading UNINDEXED,
            domain_id UNINDEXED,
            source_type UNINDEXED
        )
        """
    )


def _expand_paths(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for item in paths:
        path = Path(item)
        if path.is_dir():
            for child in path.rglob("*"):
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                    files.append(child)
        elif path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
            files.append(path)
    return sorted(dict.fromkeys(files))


def _chunks_for_file(path: Path, text: str) -> list[dict[str, str]]:
    if path.suffix.lower() in {".json", ".jsonl", ".ndjson"}:
        return _json_chunks(path, text)
    return _markdown_chunks(text)


def _markdown_chunks(text: str) -> list[dict[str, str]]:
    chunks: list[dict[str, str]] = []
    heading = "top"
    lines: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if match:
            if lines:
                chunks.append({"heading": heading, "text": _compact("\n".join(lines))})
            heading = match.group(2).strip()
            lines = [line]
        else:
            lines.append(line)
    if lines:
        chunks.append({"heading": heading, "text": _compact("\n".join(lines))})
    return [chunk for chunk in chunks if chunk["text"]]


def _json_chunks(path: Path, text: str) -> list[dict[str, str]]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        rows = [line for line in text.splitlines() if line.strip()]
        return [{"heading": f"{path.name}:{index + 1}", "text": _compact(row)} for index, row in enumerate(rows)]
    if isinstance(parsed, Mapping):
        chunks = []
        for key, value in parsed.items():
            chunks.append({"heading": str(key), "text": _compact(json.dumps(value, ensure_ascii=False))})
        return chunks or [{"heading": path.name, "text": _compact(text)}]
    if isinstance(parsed, list):
        return [
            {"heading": f"{path.name}:{index + 1}", "text": _compact(json.dumps(value, ensure_ascii=False))}
            for index, value in enumerate(parsed)
        ]
    return [{"heading": path.name, "text": _compact(text)}]


def _source_type(path: Path) -> str:
    parts = {part.lower() for part in path.parts}
    if "business chat" in parts:
        return "business chat"
    if "weeks" in parts:
        return "weekly"
    if "runtime" in parts:
        return "artifact"
    if "memory" in parts:
        return "memory"
    return path.suffix.lower().lstrip(".") or "file"


def _fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-zА-Яа-яЁё0-9]{2,}", query)
    return " OR ".join(tokens[:12])


def _like_search(
    conn: sqlite3.Connection,
    query: str,
    top_k: int,
    domain_id: str | None,
) -> list[dict[str, Any]]:
    tokens = re.findall(r"[A-Za-zА-Яа-яЁё0-9-]{2,}", query.lower())
    params: list[Any] = []
    sql = "SELECT source_path, heading, domain_id, source_type, text FROM memory_chunks"
    if domain_id:
        sql += " WHERE domain_id = ?"
        params.append(domain_id)
    rows = []
    for row in conn.execute(sql, params):
        text = str(row["text"])
        lower = text.lower()
        score = sum(lower.count(token) for token in tokens)
        if score:
            rows.append(
                {
                    "source_path": row["source_path"],
                    "heading": row["heading"],
                    "domain_id": row["domain_id"],
                    "source_type": row["source_type"],
                    "snippet": text[:300],
                    "rank": -score,
                }
            )
    rows.sort(key=lambda item: item["rank"])
    return rows[:top_k]


def _stale_line_issues(path: Path, text: str, cutoff: date) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        lower = line.lower()
        if not any(marker in lower for marker in STALE_MARKERS):
            continue
        for match in DATE_RE.finditer(line):
            try:
                found_date = date.fromisoformat(match.group(1))
            except ValueError:
                continue
            if found_date < cutoff:
                issues.append(
                    _issue(
                        path,
                        "possibly_stale_fact",
                        "medium",
                        f"Date {found_date.isoformat()} is older than freshness cutoff {cutoff.isoformat()}.",
                        line.strip()[:300],
                        line_number=line_number,
                    )
                )
    return issues


def _marketplace_issues(path: Path, text: str, domain_id: str) -> list[dict[str, Any]]:
    if domain_id != DOMAIN_ID:
        return []
    path_text = str(path).lower().replace("\\", "/")
    if "Owned Brand" in path_text:
        return []
    issues: list[dict[str, Any]] = []
    lines = text.splitlines()
    for line_number, line in enumerate(lines, start=1):
        if not re.search(r"amazon\.(ca|com|co\.uk|fr|it|es)\b", line, re.I):
            continue
        window = " ".join(lines[max(0, line_number - 3) : min(len(lines), line_number + 2)]).lower()
        if "Owned Brand" in window or "owned-business" in window or "собствен" in window:
            continue
        issues.append(
            _issue(
                path,
                "marketplace_mismatch_risk",
                "high",
                "Employment Amazon domain defaults to Amazon marketplace, but another Amazon marketplace is mentioned.",
                line.strip()[:300],
                line_number=line_number,
            )
        )
    return issues


def _issue(
    path: Path,
    issue_type: str,
    severity: str,
    message: str,
    evidence: Any,
    *,
    line_number: int | None = None,
) -> dict[str, Any]:
    return {
        "source_path": str(path),
        "line_number": line_number,
        "issue_type": issue_type,
        "severity": severity,
        "message": message,
        "evidence": evidence,
    }


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")

