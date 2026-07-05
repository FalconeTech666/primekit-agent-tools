from __future__ import annotations

import json
import sqlite3
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core import sha256_file


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"

__all__ = [
    "build_artifact_validation",
    "render_artifact_validation_markdown",
    "build_health_monitor",
    "render_health_monitor_markdown",
]


def build_artifact_validation(paths: Iterable[str | Path]) -> dict[str, Any]:
    files = _expand_paths(paths)
    rows = [_validate_file(path) for path in files]
    status_counts: dict[str, int] = {}
    for row in rows:
        status_counts[row["status"]] = status_counts.get(row["status"], 0) + 1
    return {
        "tool_id": "automation.artifact-validator",
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "summary": {
            "artifact_count": len(rows),
            "status_counts": status_counts,
            "failed_count": status_counts.get("fail", 0),
            "warning_count": status_counts.get("warn", 0),
        },
        "artifacts": rows,
    }


def render_artifact_validation_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Artifact Validator",
        "",
        f"Artifacts: {(payload.get('summary') or {}).get('artifact_count', 0)}",
        "",
        "| Path | Status | Type | Size | Message |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for row in payload.get("artifacts") or []:
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_md(str(row.get("path") or "")),
                    _escape_md(str(row.get("status") or "")),
                    _escape_md(str(row.get("artifact_type") or "")),
                    str(row.get("size_bytes") or 0),
                    _escape_md(str(row.get("message") or "")),
                ]
            )
            + " |"
        )
    return "\n".join(lines).rstrip() + "\n"


def build_health_monitor(runtime_dir: str | Path) -> dict[str, Any]:
    runtime = Path(runtime_dir)
    run_log = runtime / "runs.jsonl"
    checks: list[dict[str, Any]] = []
    runs = _load_runs(run_log)
    if not runtime.exists():
        checks.append(_check("runtime_dir", "fail", f"Runtime dir does not exist: {runtime}"))
    else:
        checks.append(_check("runtime_dir", "pass", f"Runtime dir exists: {runtime}"))
    if not run_log.exists():
        checks.append(_check("run_log", "warn", f"Run log not found: {run_log}"))
    elif not runs:
        checks.append(_check("run_log", "warn", "Run log exists but has no readable runs."))
    else:
        failed = [run for run in runs if run.get("status") == "failed"]
        warnings = [run for run in runs if run.get("status") == "warning"]
        last_run = runs[-1]
        run_status = "pass"
        if last_run.get("status") == "failed":
            run_status = "fail"
        elif failed or warnings:
            run_status = "warn"
        checks.append(
            _check(
                "run_log",
                run_status,
                f"{len(runs)} runs read; failed={len(failed)}, warning={len(warnings)}, last={last_run.get('tool_id')}",
            )
        )
    today_dir = runtime / date.today().isoformat()
    checks.append(
        _check(
            "today_runtime",
            "pass" if today_dir.exists() else "warn",
            f"Today runtime dir {'exists' if today_dir.exists() else 'not found'}: {today_dir}",
        )
    )

    status_counts: dict[str, int] = {}
    for check in checks:
        status_counts[check["status"]] = status_counts.get(check["status"], 0) + 1
    return {
        "tool_id": "automation.health-monitor",
        "domain_id": DOMAIN_ID,
        "marketplace": MARKETPLACE,
        "runtime_dir": str(runtime),
        "summary": {
            "check_count": len(checks),
            "status_counts": status_counts,
            "failed_count": status_counts.get("fail", 0),
            "warning_count": status_counts.get("warn", 0),
            "run_count": len(runs),
        },
        "checks": checks,
        "recent_runs": runs[-10:],
    }


def render_health_monitor_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Health Monitor",
        "",
        f"Runtime: {payload.get('runtime_dir')}",
        f"Checks: {(payload.get('summary') or {}).get('check_count', 0)}",
        "",
        "| Check | Status | Message |",
        "| --- | --- | --- |",
    ]
    for check in payload.get("checks") or []:
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_md(str(check.get("check") or "")),
                    _escape_md(str(check.get("status") or "")),
                    _escape_md(str(check.get("message") or "")),
                ]
            )
            + " |"
        )
    return "\n".join(lines).rstrip() + "\n"


def _validate_file(path: Path) -> dict[str, Any]:
    base = {
        "path": str(path),
        "artifact_type": path.suffix.lower().lstrip(".") or "file",
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else 0,
        "sha256": sha256_file(path) if path.exists() and path.is_file() else None,
    }
    if not path.exists() or not path.is_file():
        return {**base, "status": "fail", "message": "File does not exist."}
    if base["size_bytes"] == 0:
        return {**base, "status": "fail", "message": "File is empty."}
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            json.loads(path.read_text(encoding="utf-8"))
            return {**base, "status": "pass", "message": "Valid JSON."}
        if suffix in {".jsonl", ".ndjson"}:
            _validate_json_lines(path)
            return {**base, "status": "pass", "message": "Valid JSON lines."}
        if suffix in {".sqlite", ".db"}:
            _validate_sqlite(path)
            return {**base, "status": "pass", "message": "SQLite integrity check passed."}
        if suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                bad = archive.testzip()
            if bad:
                return {**base, "status": "fail", "message": f"ZIP has bad member: {bad}"}
            return {**base, "status": "pass", "message": "ZIP archive is readable."}
        if suffix in {".xlsx", ".docx", ".pptx"}:
            with zipfile.ZipFile(path) as archive:
                bad = archive.testzip()
            if bad:
                return {**base, "status": "fail", "message": f"Office ZIP has bad member: {bad}"}
            return {**base, "status": "pass", "message": "Office ZIP container is readable."}
        if suffix in {".md", ".txt", ".csv"}:
            path.read_text(encoding="utf-8")
            return {**base, "status": "pass", "message": "Text artifact is readable."}
    except Exception as error:  # noqa: BLE001 - validator returns error as data.
        return {**base, "status": "fail", "message": str(error)}
    return {**base, "status": "warn", "message": "Artifact type is not deeply validated."}


def _validate_json_lines(path: Path) -> None:
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"Invalid JSON on line {index}: {error}") from error


def _validate_sqlite(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
    finally:
        conn.close()
    if not result or result[0] != "ok":
        raise ValueError(f"SQLite integrity_check failed: {result}")


def _load_runs(run_log: Path) -> list[dict[str, Any]]:
    if not run_log.exists():
        return []
    runs: list[dict[str, Any]] = []
    for line in run_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            runs.append(json.loads(line))
        except json.JSONDecodeError:
            runs.append(
                {
                    "tool_id": "unknown",
                    "status": "failed",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "errors": ["Invalid JSON line in run log."],
                }
            )
    return runs


def _expand_paths(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for item in paths:
        path = Path(item)
        if path.is_dir():
            for child in path.rglob("*"):
                if child.is_file():
                    files.append(child)
        else:
            files.append(path)
    return sorted(dict.fromkeys(files))


def _check(name: str, status: str, message: str) -> dict[str, str]:
    return {"check": name, "status": status, "message": message}


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")

