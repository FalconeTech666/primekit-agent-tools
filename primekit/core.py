from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PRIMEKIT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PRIMEKIT_DIR.parent
RUNTIME_DIR = PRIMEKIT_DIR / "runtime"
RUN_LOG = RUNTIME_DIR / "runs.jsonl"


def berlin_now() -> datetime:
    try:
        return datetime.now(ZoneInfo("Europe/Berlin"))
    except ZoneInfoNotFoundError:
        now_utc = datetime.now(timezone.utc)
        year = now_utc.year

        def last_sunday(month: int) -> int:
            probe = datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(days=1)
            return probe.day - ((probe.weekday() + 1) % 7)

        dst_start = datetime(year, 3, last_sunday(3), 1, tzinfo=timezone.utc)
        dst_end = datetime(year, 10, last_sunday(10), 1, tzinfo=timezone.utc)
        offset = 2 if dst_start <= now_utc < dst_end else 1
        name = "CEST" if offset == 2 else "CET"
        return now_utc.astimezone(timezone(timedelta(hours=offset), name=name))


def load_json(path: str | Path) -> Any:
    source = Path(path)
    return json.loads(source.read_text(encoding="utf-8"))


def read_text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_characters(path: str | Path) -> int:
    source = Path(path)
    if not source.exists() or not source.is_file():
        return 0
    try:
        return len(source.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return source.stat().st_size


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
        os.replace(temporary_name, path)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def write_json(path: str | Path, payload: Any) -> Path:
    destination = Path(path)
    _atomic_write(
        destination,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return destination


def write_text(path: str | Path, text: str) -> Path:
    destination = Path(path)
    _atomic_write(destination, text.rstrip() + "\n")
    return destination


def write_ndjson(path: str | Path, records: Iterable[dict[str, Any]]) -> Path:
    destination = Path(path)
    content = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in records
    )
    _atomic_write(destination, content)
    return destination


def artifact_manifest(paths: Iterable[str | Path]) -> list[dict[str, str]]:
    artifacts: list[dict[str, str]] = []
    for item in paths:
        path = Path(item).resolve()
        if path.exists() and path.is_file():
            try:
                display_path = str(path.relative_to(PROJECT_ROOT))
            except ValueError:
                display_path = str(path)
            artifacts.append({"path": display_path, "sha256": sha256_file(path)})
    return artifacts


def append_run_record(
    *,
    tool_id: str,
    tool_version: str,
    started_at: datetime,
    status: str,
    inputs: Iterable[str | Path],
    outputs: Iterable[str | Path],
    warnings: Iterable[str] = (),
    errors: Iterable[str] = (),
    run_log: str | Path | None = None,
) -> dict[str, Any]:
    finished_at = berlin_now()
    input_paths = [Path(item) for item in inputs]
    output_paths = [Path(item) for item in outputs]
    input_characters = sum(file_characters(path) for path in input_paths)
    output_characters = sum(file_characters(path) for path in output_paths)
    compression_ratio = (
        output_characters / input_characters if input_characters else None
    )
    run_id = (
        f"{started_at:%Y%m%d-%H%M%S}-{tool_id.replace('.', '-')}-"
        f"{hashlib.sha256(started_at.isoformat().encode()).hexdigest()[:8]}"
    )
    record = {
        "run_id": run_id,
        "tool_id": tool_id,
        "tool_version": tool_version,
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "status": status,
        "inputs": artifact_manifest(input_paths),
        "outputs": artifact_manifest(output_paths),
        "input_characters": input_characters,
        "output_characters": output_characters,
        "compression_ratio": compression_ratio,
        "warnings": list(warnings),
        "errors": list(errors),
        "external_action_taken": False,
    }
    destination = Path(run_log) if run_log is not None else RUN_LOG
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def default_output_dir(tool_id: str) -> Path:
    return RUNTIME_DIR / berlin_now().strftime("%Y-%m-%d") / tool_id

