from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core import sha256_file


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"
SUPPORTED_EXTENSIONS = {".md", ".txt", ".json", ".jsonl", ".ndjson", ".csv"}

SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}|"
    r"(?:api[_-]?key|token|password|secret)\s*[:=]\s*['\"]?[^'\"\s]{8,})",
    re.I,
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?:\+?\d[\d\s().-]{8,}\d)")
CLAIM_RE = re.compile(
    r"\b(best|guaranteed|guarantee|100%|always|never|medical|cure|safe for all|"
    r"лучший|гарантир|100%|всегда|никогда|лечит|безопасен для всех)\b",
    re.I,
)
EVIDENCE_RE = re.compile(r"\b(source|evidence|proof|test|report|certificate|ссылка|источник|доказ|тест|отчет|сертификат)\b", re.I)
MARKETPLACE_RE = re.compile(r"amazon\.(ca|com|co\.uk|fr|it|es)\b", re.I)

__all__ = [
    "build_claims_control_scan",
    "build_evidence_pack",
    "render_claims_control_markdown",
    "render_evidence_pack_markdown",
    "write_evidence_pack_zip",
]


def build_claims_control_scan(
    paths: Iterable[str | Path],
    *,
    domain_id: str = DOMAIN_ID,
) -> dict[str, Any]:
    files = _expand_paths(paths)
    findings: list[dict[str, Any]] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for line_number, line in enumerate(lines, start=1):
            findings.extend(_line_findings(path, line_number, line, lines, domain_id))

    severity_counts: dict[str, int] = {}
    for finding in findings:
        severity_counts[finding["severity"]] = severity_counts.get(finding["severity"], 0) + 1
    verdict = _verdict(severity_counts, files)
    return {
        "tool_id": "risk.claims-control-scan",
        "domain_id": domain_id,
        "marketplace": MARKETPLACE,
        "summary": {
            "file_count": len(files),
            "finding_count": len(findings),
            "severity_counts": severity_counts,
            "verdict": verdict,
        },
        "findings": findings,
    }


def render_claims_control_markdown(payload: Mapping[str, Any]) -> str:
    summary = payload.get("summary") or {}
    lines = [
        "# Claims and Control Scanner",
        "",
        f"Verdict: {summary.get('verdict')}",
        f"Findings: {summary.get('finding_count', 0)}",
        "",
        "| Source | Line | Severity | Type | Message | Evidence |",
        "| --- | ---: | --- | --- | --- | --- |",
    ]
    findings = payload.get("findings") or []
    if findings:
        for finding in findings:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _escape_md(str(finding.get("source_path") or "")),
                        "" if finding.get("line_number") is None else str(finding.get("line_number")),
                        _escape_md(str(finding.get("severity") or "")),
                        _escape_md(str(finding.get("finding_type") or "")),
                        _escape_md(str(finding.get("message") or "")),
                        _escape_md(str(finding.get("evidence") or "")),
                    ]
                )
                + " |"
            )
    else:
        lines.append("| none |  | low | pass | No claims/control issues found. |  |")
    return "\n".join(lines).rstrip() + "\n"


def build_evidence_pack(
    paths: Iterable[str | Path],
    *,
    case_id: str,
    note: str | None = None,
    domain_id: str = DOMAIN_ID,
    marketplace: str = MARKETPLACE,
    excerpt_chars: int = 600,
) -> dict[str, Any]:
    files = _expand_all_paths(paths)
    rows = [
        _evidence_row(path, index=index, excerpt_chars=excerpt_chars)
        for index, path in enumerate(files, start=1)
    ]
    type_counts: dict[str, int] = {}
    total_size = 0
    for row in rows:
        artifact_type = str(row.get("artifact_type") or "file")
        type_counts[artifact_type] = type_counts.get(artifact_type, 0) + 1
        total_size += int(row.get("size_bytes") or 0)
    return {
        "tool_id": "risk.evidence-pack",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "case_id": case_id,
        "note": note or "",
        "summary": {
            "file_count": len(rows),
            "missing_count": sum(1 for row in rows if not row.get("exists")),
            "total_size_bytes": total_size,
            "type_counts": type_counts,
        },
        "files": rows,
        "external_action_taken": False,
    }


def render_evidence_pack_markdown(payload: Mapping[str, Any]) -> str:
    summary = payload.get("summary") or {}
    lines = [
        "# Evidence Pack",
        "",
        f"Case: {payload.get('case_id') or ''}",
        f"Marketplace: {payload.get('marketplace') or ''}",
        f"Files: {summary.get('file_count', 0)}",
        f"Missing: {summary.get('missing_count', 0)}",
        "",
    ]
    if payload.get("note"):
        lines.extend(["## Note", str(payload.get("note") or ""), ""])
    lines.extend(
        [
            "| # | Path | Type | Size | SHA-256 | Excerpt |",
            "| ---: | --- | --- | ---: | --- | --- |",
        ]
    )
    for row in payload.get("files") or []:
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row.get("index") or ""),
                    _escape_md(str(row.get("source_path") or "")),
                    _escape_md(str(row.get("artifact_type") or "")),
                    str(row.get("size_bytes") or 0),
                    _escape_md(str(row.get("sha256") or ""))[:16],
                    _escape_md(str(row.get("excerpt") or ""))[:180],
                ]
            )
            + " |"
        )
    return "\n".join(lines).rstrip() + "\n"


def write_evidence_pack_zip(
    payload: Mapping[str, Any],
    zip_path: str | Path,
    *,
    manifest_json: str,
    manifest_markdown: str,
) -> Path:
    destination = Path(zip_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest/evidence-pack.json", manifest_json)
        archive.writestr("manifest/evidence-pack.md", manifest_markdown)
        for row in payload.get("files") or []:
            source_path = Path(str(row.get("source_path") or ""))
            if source_path.exists() and source_path.is_file():
                archive.write(source_path, arcname=str(row.get("pack_path") or source_path.name))
    return destination


def _evidence_row(path: Path, *, index: int, excerpt_chars: int) -> dict[str, Any]:
    exists = path.exists() and path.is_file()
    suffix = path.suffix.lower().lstrip(".") or "file"
    return {
        "index": index,
        "source_path": str(path),
        "pack_path": _pack_path(path, index=index),
        "artifact_type": suffix,
        "exists": exists,
        "size_bytes": path.stat().st_size if exists else 0,
        "sha256": sha256_file(path) if exists else None,
        "modified_at": _modified_at(path) if exists else None,
        "excerpt": _evidence_excerpt(path, excerpt_chars=excerpt_chars) if exists else "",
    }


def _expand_all_paths(paths: Iterable[str | Path]) -> list[Path]:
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


def _evidence_excerpt(path: Path, *, excerpt_chars: int) -> str:
    if path.suffix.lower() not in {".md", ".txt", ".json", ".jsonl", ".ndjson", ".csv"}:
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned[:excerpt_chars]


def _modified_at(path: Path) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")


def _pack_path(path: Path, *, index: int) -> str:
    return f"files/{index:03d}-{_safe_name(path.name)}"


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned or "evidence"


def _line_findings(
    path: Path,
    line_number: int,
    line: str,
    lines: list[str],
    domain_id: str,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    if SECRET_RE.search(line):
        findings.append(
            _finding(
                path,
                line_number,
                "secret_or_token",
                "critical",
                "Potential secret/token/password found. Remove from files and rotate if real.",
                _redact(line),
            )
        )
    if EMAIL_RE.search(line):
        findings.append(
            _finding(
                path,
                line_number,
                "pii_email",
                "medium",
                "Email-like personal data found; avoid sharing unless needed.",
                _redact(line),
            )
        )
    if PHONE_RE.search(line) and not _looks_like_business_metric(line):
        findings.append(
            _finding(
                path,
                line_number,
                "pii_phone",
                "medium",
                "Phone-like personal data found; avoid sharing unless needed.",
                _redact(line),
            )
        )
    if CLAIM_RE.search(line) and not EVIDENCE_RE.search(line):
        findings.append(
            _finding(
                path,
                line_number,
                "unsupported_claim",
                "medium",
                "Strong claim appears without evidence/source marker.",
                line.strip()[:300],
            )
        )
    if domain_id == DOMAIN_ID and MARKETPLACE_RE.search(line):
        window = " ".join(lines[max(0, line_number - 3) : min(len(lines), line_number + 2)]).lower()
        if "Owned Brand" not in window and "собствен" not in window:
            findings.append(
                _finding(
                    path,
                    line_number,
                    "marketplace_mismatch",
                    "high",
                    "Employment Amazon domain defaults to Amazon marketplace; another marketplace is mentioned.",
                    line.strip()[:300],
                )
            )
    return findings


def _finding(
    path: Path,
    line_number: int,
    finding_type: str,
    severity: str,
    message: str,
    evidence: str,
) -> dict[str, Any]:
    return {
        "source_path": str(path),
        "line_number": line_number,
        "finding_type": finding_type,
        "severity": severity,
        "message": message,
        "evidence": evidence,
    }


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


def _verdict(severity_counts: Mapping[str, int], files: list[Path]) -> str:
    if not files:
        return "needs-data"
    if severity_counts.get("critical") or severity_counts.get("high"):
        return "stop"
    if severity_counts.get("medium"):
        return "go with conditions"
    return "go"


def _looks_like_business_metric(line: str) -> bool:
    lower = line.lower()
    if re.search(r"\b\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?\b|\b\d{1,2}[.-]\d{1,2}\.\d{2}\b", lower):
        return True
    return any(marker in lower for marker in ("asin", "sku", "€", "margin", "acos", "sales", "units", "2026-"))


def _redact(value: str) -> str:
    value = SECRET_RE.sub("[REDACTED_SECRET]", value)
    value = EMAIL_RE.sub("[REDACTED_EMAIL]", value)
    value = PHONE_RE.sub("[REDACTED_PHONE]", value)
    return value.strip()[:300]


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")

