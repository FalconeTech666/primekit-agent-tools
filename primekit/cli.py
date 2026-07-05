from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .context import build_context_pack, load_records
from .core import (
    append_run_record,
    berlin_now,
    default_output_dir,
    load_json,
    write_json,
    write_ndjson,
    write_text,
)


class PrimeKitError(RuntimeError):
    pass


def output_dir(value: str | None, tool_id: str) -> Path:
    return Path(value) if value else default_output_dir(tool_id)


def command_normalize(args: argparse.Namespace) -> int:
    from .adapters import load_economics_facts, load_weekly_facts

    started = berlin_now()
    inputs = [path for path in (args.economics, args.weekly) if path]
    facts = []
    if args.economics:
        facts.extend(load_economics_facts(Path(args.economics)))
    if args.weekly:
        facts.extend(load_weekly_facts(Path(args.weekly)))
    if not facts:
        raise PrimeKitError("No facts were produced. Provide at least one source.")
    destination = Path(args.output)
    write_ndjson(destination, facts)
    append_run_record(
        tool_id="core.intake-normalizer",
        tool_version=__version__,
        started_at=started,
        status="completed",
        inputs=inputs,
        outputs=[destination],
    )
    print(destination)
    return 0


def command_guardrails(args: argparse.Namespace) -> int:
    from .tools.finance import build_margin_guardrails, render_guardrails_markdown

    started = berlin_now()
    economics = load_json(args.economics)
    weekly = load_json(args.weekly) if args.weekly else None
    payload = build_margin_guardrails(economics, weekly)
    destination = output_dir(args.output_dir, "margin-guardrail")
    json_path = write_json(destination / "margin-guardrails.json", payload)
    md_path = write_text(
        destination / "margin-guardrails.md",
        render_guardrails_markdown(payload),
    )
    append_run_record(
        tool_id="finance.margin-guardrail",
        tool_version=__version__,
        started_at=started,
        status=(
            "warning"
            if payload.get("warnings")
            or payload.get("summary", {}).get("critical_count")
            or payload.get("summary", {}).get("needs_data_count")
            else "completed"
        ),
        inputs=[path for path in (args.economics, args.weekly) if path],
        outputs=[json_path, md_path],
        warnings=payload.get("warnings", []),
    )
    print(json_path)
    print(md_path)
    return 0


def command_delta(args: argparse.Namespace) -> int:
    from .tools.finance import build_sales_analytics_delta, render_delta_markdown

    started = berlin_now()
    current = load_json(args.current)
    previous = load_json(args.previous) if args.previous else None
    payload = build_sales_analytics_delta(current, previous)
    destination = output_dir(args.output_dir, "sales_analytics-delta")
    json_path = write_json(destination / "sales_analytics-delta.json", payload)
    md_path = write_text(
        destination / "sales_analytics-delta.md",
        render_delta_markdown(payload),
    )
    append_run_record(
        tool_id="finance.sales_analytics-delta",
        tool_version=__version__,
        started_at=started,
        status="warning" if payload.get("anomalies") else "completed",
        inputs=[path for path in (args.current, args.previous) if path],
        outputs=[json_path, md_path],
    )
    print(json_path)
    print(md_path)
    return 0


def command_tracker_sync(args: argparse.Namespace) -> int:
    from .tools.operations import (
        init_tracker,
        parse_decisions_markdown,
        render_commitments_markdown,
        upsert_commitments,
    )

    started = berlin_now()
    source = Path(args.decisions)
    db_path = Path(args.database)
    items = parse_decisions_markdown(source.read_text(encoding="utf-8"), str(source))
    init_tracker(db_path)
    upsert_commitments(db_path, items)
    markdown = render_commitments_markdown(items)
    summary_path = write_text(args.output, markdown)
    append_run_record(
        tool_id="operations.commitment-tracker",
        tool_version=__version__,
        started_at=started,
        status="completed",
        inputs=[source],
        outputs=[db_path, summary_path],
    )
    print(db_path)
    print(summary_path)
    return 0


def command_stock_alerts(args: argparse.Namespace) -> int:
    from .tools.operations import build_stock_alerts, render_stock_alerts_markdown

    started = berlin_now()
    stock_path = Path(args.stock)
    weekly = load_json(args.weekly) if args.weekly else None
    payload = build_stock_alerts(
        stock_path.read_text(encoding="utf-8"),
        weekly,
        as_of=args.as_of,
    )
    destination = output_dir(args.output_dir, "stock-radar")
    json_path = write_json(destination / "alerts.json", payload)
    md_path = write_text(
        destination / "alerts.md",
        payload.get("markdown") or render_stock_alerts_markdown(payload.get("alerts", []), as_of=args.as_of),
    )
    append_run_record(
        tool_id="operations.stock-deadline-radar",
        tool_version=__version__,
        started_at=started,
        status="warning" if payload.get("alerts") else "completed",
        inputs=[path for path in (args.stock, args.weekly) if path],
        outputs=[json_path, md_path],
    )
    print(json_path)
    print(md_path)
    return 0


def command_context_pack(args: argparse.Namespace) -> int:
    started = berlin_now()
    records, _ = load_records(args.input)
    pack, rendered = build_context_pack(
        agent_id=args.agent,
        domain_id=args.domain,
        goal=args.goal,
        records=records,
        character_budget=args.budget,
    )
    destination = output_dir(args.output_dir, "context-pack")
    json_path = write_json(destination / "context-pack.json", pack)
    md_path = write_text(destination / "context-pack.md", rendered)
    append_run_record(
        tool_id="core.context-pack",
        tool_version=__version__,
        started_at=started,
        status="warning" if pack["conflicts"] or pack["missing_data"] else "completed",
        inputs=args.input,
        outputs=[json_path, md_path],
        warnings=[
            *(
                [f"{len(pack['conflicts'])} conflicts included"]
                if pack["conflicts"]
                else []
            ),
            *(
                [f"{len(pack['missing_data'])} missing-data items included"]
                if pack["missing_data"]
                else []
            ),
        ],
    )
    print(json_path)
    print(md_path)
    return 0


def command_research_snapshot(args: argparse.Namespace) -> int:
    from .tools.research import build_research_snapshot, load_research_manifest

    started = berlin_now()
    manifest = load_research_manifest(args.manifest) if args.manifest else {}
    urls = list(manifest.get("urls", [])) + list(args.url or [])
    query = args.query or manifest.get("query")
    if not query:
        raise PrimeKitError("Research query is required.")
    domain = args.domain or manifest.get("domain_id") or "Prime-employment-amazon-de"
    marketplace = args.marketplace or manifest.get("marketplace") or "Amazon marketplace"
    destination = output_dir(args.output_dir, "research-snapshot")
    payload = build_research_snapshot(
        urls=urls,
        output_dir=destination,
        query=query,
        domain_id=domain,
        marketplace=marketplace,
        delay_seconds=args.delay,
        timeout_seconds=args.timeout,
        max_pages=args.max_pages,
    )
    outputs = [Path(path) for path in payload["outputs"]]
    evidence_summary = payload["evidence"].get("summary", {})
    append_run_record(
        tool_id="research.snapshot-source-ranker",
        tool_version=__version__,
        started_at=started,
        status=(
            "warning"
            if evidence_summary.get("blocked_count") or evidence_summary.get("failed_count")
            else "completed"
        ),
        inputs=[args.manifest] if args.manifest else [],
        outputs=outputs,
        warnings=[
            *(
                [f"{evidence_summary.get('blocked_count')} blocked/CAPTCHA suspected"]
                if evidence_summary.get("blocked_count")
                else []
            ),
            *(
                [f"{evidence_summary.get('failed_count')} fetch failures"]
                if evidence_summary.get("failed_count")
                else []
            ),
        ],
    )
    print(destination / "research-snapshot.json")
    print(destination / "evidence-table.json")
    print(destination / "evidence-table.md")
    return 0


def command_ppc_stoploss(args: argparse.Namespace) -> int:
    from .tools.marketing import build_ppc_stoploss, render_ppc_stoploss_markdown

    started = berlin_now()
    economics = load_json(args.economics)
    weekly = load_json(args.weekly)
    payload = build_ppc_stoploss(economics, weekly)
    destination = output_dir(args.output_dir, "ppc-stoploss")
    json_path = write_json(destination / "ppc-stoploss.json", payload)
    md_path = write_text(
        destination / "ppc-stoploss.md",
        render_ppc_stoploss_markdown(payload),
    )
    summary = payload.get("summary", {})
    append_run_record(
        tool_id="marketing.ppc-stoploss",
        tool_version=__version__,
        started_at=started,
        status=(
            "warning"
            if summary.get("pause_count")
            or summary.get("cut_count")
            or summary.get("needs_data_count")
            else "completed"
        ),
        inputs=[args.economics, args.weekly],
        outputs=[json_path, md_path],
        warnings=payload.get("warnings", []),
    )
    print(json_path)
    print(md_path)
    return 0


def command_listing_diff(args: argparse.Namespace) -> int:
    from .tools.marketing import (
        build_listing_keyword_diff,
        load_listing_snapshot,
        render_listing_keyword_diff_markdown,
    )

    started = berlin_now()
    current = load_listing_snapshot(args.current)
    previous = load_listing_snapshot(args.previous) if args.previous else None
    priority_keywords = list(args.keyword or [])
    if args.keyword_file:
        priority_keywords.extend(
            line.strip()
            for line in Path(args.keyword_file).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )
    payload = build_listing_keyword_diff(
        current,
        previous=previous,
        priority_keywords=priority_keywords,
        cannibalization_threshold=args.cannibalization_threshold,
    )
    destination = output_dir(args.output_dir, "listing-keyword-diff")
    json_path = write_json(destination / "listing-keyword-diff.json", payload)
    md_path = write_text(
        destination / "listing-keyword-diff.md",
        render_listing_keyword_diff_markdown(payload),
    )
    summary = payload.get("summary", {})
    append_run_record(
        tool_id="marketing.listing-keyword-diff",
        tool_version=__version__,
        started_at=started,
        status=(
            "warning"
            if summary.get("removed_priority_keyword_count")
            or summary.get("claim_warning_count")
            or summary.get("cannibalization_count")
            else "completed"
        ),
        inputs=[path for path in (args.current, args.previous, args.keyword_file) if path],
        outputs=[json_path, md_path],
        warnings=payload.get("warnings", []),
    )
    print(json_path)
    print(md_path)
    return 0


def command_message_context(args: argparse.Namespace) -> int:
    from .tools.communications import (
        build_message_context,
        load_text_sources,
        render_message_context_markdown,
    )

    started = berlin_now()
    message = Path(args.message_file).read_text(encoding="utf-8") if args.message_file else args.message
    source_paths = args.source or []
    sources = load_text_sources(source_paths)
    payload = build_message_context(
        message=message or "",
        sources=sources,
        top_k=args.top_k,
    )
    destination = output_dir(args.output_dir, "message-context")
    json_path = write_json(destination / "message-context.json", payload)
    md_path = write_text(
        destination / "message-context.md",
        render_message_context_markdown(payload),
    )
    append_run_record(
        tool_id="communications.message-context",
        tool_version=__version__,
        started_at=started,
        status="warning" if payload.get("missing_data") else "completed",
        inputs=[*(source_paths), *([args.message_file] if args.message_file else [])],
        outputs=[json_path, md_path],
        warnings=payload.get("missing_data", []),
    )
    print(json_path)
    print(md_path)
    return 0


def command_commitment_check(args: argparse.Namespace) -> int:
    from .tools.communications import check_commitments, render_commitment_check_markdown

    started = berlin_now()
    draft = Path(args.draft_file).read_text(encoding="utf-8") if args.draft_file else args.draft
    context = load_json(args.context) if args.context else None
    payload = check_commitments(draft or "", context=context)
    destination = output_dir(args.output_dir, "commitment-check")
    json_path = write_json(destination / "commitment-check.json", payload)
    md_path = write_text(
        destination / "commitment-check.md",
        render_commitment_check_markdown(payload),
    )
    append_run_record(
        tool_id="communications.commitment-check",
        tool_version=__version__,
        started_at=started,
        status="warning" if payload.get("risk_level") != "low" else "completed",
        inputs=[path for path in (args.draft_file, args.context) if path],
        outputs=[json_path, md_path],
        warnings=[flag.get("flag") for flag in payload.get("flags", [])],
    )
    print(json_path)
    print(md_path)
    return 0


def command_daily_report(args: argparse.Namespace) -> int:
    from .tools.communications import build_daily_report, load_text_sources

    started = berlin_now()
    sources = load_text_sources(args.source)
    payload = build_daily_report(sources, report_date=args.date)
    destination = output_dir(args.output_dir, "daily-report")
    json_path = write_json(destination / "daily-report.json", payload)
    text_path = write_text(destination / "daily-report.txt", payload.get("report_text") or "")
    append_run_record(
        tool_id="communications.daily-report-composer",
        tool_version=__version__,
        started_at=started,
        status="warning" if payload.get("missing_data") else "completed",
        inputs=args.source,
        outputs=[json_path, text_path],
        warnings=payload.get("missing_data", []),
    )
    print(json_path)
    print(text_path)
    return 0


def command_memory_index(args: argparse.Namespace) -> int:
    from .tools.knowledge import build_memory_index

    started = berlin_now()
    payload = build_memory_index(args.path, args.database)
    destination = output_dir(args.output_dir, "memory-index")
    json_path = write_json(destination / "memory-index.json", payload)
    append_run_record(
        tool_id="knowledge.memory-index",
        tool_version=__version__,
        started_at=started,
        status="completed",
        inputs=args.path,
        outputs=[args.database, json_path],
    )
    print(args.database)
    print(json_path)
    return 0


def command_memory_search(args: argparse.Namespace) -> int:
    from .tools.knowledge import render_memory_search_markdown, search_memory

    started = berlin_now()
    payload = search_memory(args.database, args.query, top_k=args.top_k)
    destination = output_dir(args.output_dir, "memory-search")
    json_path = write_json(destination / "memory-search.json", payload)
    md_path = write_text(destination / "memory-search.md", render_memory_search_markdown(payload))
    append_run_record(
        tool_id="knowledge.memory-index.search",
        tool_version=__version__,
        started_at=started,
        status="completed" if payload.get("results") else "warning",
        inputs=[args.database],
        outputs=[json_path, md_path],
        warnings=[] if payload.get("results") else ["No matching chunks found."],
    )
    print(json_path)
    print(md_path)
    return 0


def command_decision_audit(args: argparse.Namespace) -> int:
    from .tools.knowledge import build_decision_audit, render_decision_audit_markdown

    started = berlin_now()
    payload = build_decision_audit(args.path, as_of=args.as_of, max_age_days=args.max_age_days)
    destination = output_dir(args.output_dir, "decision-audit")
    json_path = write_json(destination / "decision-audit.json", payload)
    md_path = write_text(destination / "decision-audit.md", render_decision_audit_markdown(payload))
    severity_counts = payload.get("summary", {}).get("severity_counts", {})
    append_run_record(
        tool_id="knowledge.decision-auditor",
        tool_version=__version__,
        started_at=started,
        status="warning" if severity_counts else "completed",
        inputs=args.path,
        outputs=[json_path, md_path],
        warnings=[f"{key}: {value}" for key, value in severity_counts.items()],
    )
    print(json_path)
    print(md_path)
    return 0


def command_claims_scan(args: argparse.Namespace) -> int:
    from .tools.risk import build_claims_control_scan, render_claims_control_markdown

    started = berlin_now()
    payload = build_claims_control_scan(args.path)
    destination = output_dir(args.output_dir, "claims-scan")
    json_path = write_json(destination / "claims-scan.json", payload)
    md_path = write_text(destination / "claims-scan.md", render_claims_control_markdown(payload))
    verdict = payload.get("summary", {}).get("verdict")
    append_run_record(
        tool_id="risk.claims-control-scan",
        tool_version=__version__,
        started_at=started,
        status="warning" if verdict != "go" else "completed",
        inputs=args.path,
        outputs=[json_path, md_path],
        warnings=[verdict] if verdict != "go" else [],
    )
    print(json_path)
    print(md_path)
    return 0


def command_evidence_pack(args: argparse.Namespace) -> int:
    from .tools.risk import (
        build_evidence_pack,
        render_evidence_pack_markdown,
        write_evidence_pack_zip,
    )

    started = berlin_now()
    payload = build_evidence_pack(
        args.path,
        case_id=args.case_id,
        note=args.note,
        excerpt_chars=args.excerpt_chars,
    )
    destination = output_dir(args.output_dir, "evidence-pack")
    markdown = render_evidence_pack_markdown(payload)
    json_text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    json_path = write_text(destination / "evidence-pack.json", json_text)
    md_path = write_text(destination / "evidence-pack.md", markdown)
    zip_path = write_evidence_pack_zip(
        payload,
        destination / "evidence-pack.zip",
        manifest_json=json_text,
        manifest_markdown=markdown,
    )
    summary = payload.get("summary", {})
    input_files = [
        row["source_path"]
        for row in payload.get("files", [])
        if row.get("exists") and row.get("source_path")
    ]
    append_run_record(
        tool_id="risk.evidence-pack",
        tool_version=__version__,
        started_at=started,
        status="warning" if summary.get("missing_count") else "completed",
        inputs=input_files or args.path,
        outputs=[json_path, md_path, zip_path],
        warnings=[f"missing={summary.get('missing_count')}"] if summary.get("missing_count") else [],
    )
    print(json_path)
    print(md_path)
    print(zip_path)
    return 0


def command_artifact_validate(args: argparse.Namespace) -> int:
    from .tools.automation import build_artifact_validation, render_artifact_validation_markdown

    started = berlin_now()
    payload = build_artifact_validation(args.path)
    destination = output_dir(args.output_dir, "artifact-validator")
    json_path = write_json(destination / "artifact-validation.json", payload)
    md_path = write_text(destination / "artifact-validation.md", render_artifact_validation_markdown(payload))
    summary = payload.get("summary", {})
    append_run_record(
        tool_id="automation.artifact-validator",
        tool_version=__version__,
        started_at=started,
        status="warning" if summary.get("failed_count") or summary.get("warning_count") else "completed",
        inputs=args.path,
        outputs=[json_path, md_path],
        warnings=[
            *([f"failed={summary.get('failed_count')}"] if summary.get("failed_count") else []),
            *([f"warn={summary.get('warning_count')}"] if summary.get("warning_count") else []),
        ],
    )
    print(json_path)
    print(md_path)
    return 0


def command_health_monitor(args: argparse.Namespace) -> int:
    from .tools.automation import build_health_monitor, render_health_monitor_markdown

    started = berlin_now()
    payload = build_health_monitor(args.runtime_dir)
    destination = output_dir(args.output_dir, "health-monitor")
    json_path = write_json(destination / "health-monitor.json", payload)
    md_path = write_text(destination / "health-monitor.md", render_health_monitor_markdown(payload))
    summary = payload.get("summary", {})
    append_run_record(
        tool_id="automation.health-monitor",
        tool_version=__version__,
        started_at=started,
        status="warning" if summary.get("failed_count") or summary.get("warning_count") else "completed",
        inputs=[args.runtime_dir],
        outputs=[json_path, md_path],
        warnings=[
            *([f"failed={summary.get('failed_count')}"] if summary.get("failed_count") else []),
            *([f"warn={summary.get('warning_count')}"] if summary.get("warning_count") else []),
        ],
    )
    print(json_path)
    print(md_path)
    return 0


def command_wave1(args: argparse.Namespace) -> int:
    destination = Path(args.output_dir)
    economics = Path(args.economics)
    weekly = Path(args.weekly)
    stock = Path(args.stock)
    decisions = Path(args.decisions)

    command_normalize(
        argparse.Namespace(
            economics=str(economics),
            weekly=str(weekly),
            output=str(destination / "facts.ndjson"),
        )
    )
    command_guardrails(
        argparse.Namespace(
            economics=str(economics),
            weekly=str(weekly),
            output_dir=str(destination / "margin"),
        )
    )
    command_delta(
        argparse.Namespace(
            current=str(weekly),
            previous=args.previous,
            output_dir=str(destination / "delta"),
        )
    )
    command_tracker_sync(
        argparse.Namespace(
            decisions=str(decisions),
            database=str(destination / "tracker.sqlite"),
            output=str(destination / "open-actions.md"),
        )
    )
    command_stock_alerts(
        argparse.Namespace(
            stock=str(stock),
            weekly=str(weekly),
            as_of=args.as_of,
            output_dir=str(destination / "stock"),
        )
    )
    context_inputs = [
        str(destination / "facts.ndjson"),
        str(destination / "margin" / "margin-guardrails.json"),
        str(destination / "delta" / "sales_analytics-delta.json"),
        str(destination / "stock" / "alerts.json"),
    ]
    command_context_pack(
        argparse.Namespace(
            agent="finance",
            domain="Prime-employment-amazon-de",
            goal="Проверить маржу, потери, stock risks и приоритеты Amazon marketplace",
            input=context_inputs,
            budget=None,
            output_dir=str(destination / "context-finance"),
        )
    )
    print(f"PrimeKit wave 1 completed: {destination}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PrimeKit local deterministic tools.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    normalize = commands.add_parser("normalize")
    normalize.add_argument("--economics")
    normalize.add_argument("--weekly")
    normalize.add_argument("--output", required=True)
    normalize.set_defaults(handler=command_normalize)

    guardrails = commands.add_parser("guardrails")
    guardrails.add_argument("--economics", required=True)
    guardrails.add_argument("--weekly")
    guardrails.add_argument("--output-dir")
    guardrails.set_defaults(handler=command_guardrails)

    delta = commands.add_parser("delta")
    delta.add_argument("--current", required=True)
    delta.add_argument("--previous")
    delta.add_argument("--output-dir")
    delta.set_defaults(handler=command_delta)

    tracker = commands.add_parser("tracker-sync")
    tracker.add_argument("--decisions", required=True)
    tracker.add_argument("--database", required=True)
    tracker.add_argument("--output", required=True)
    tracker.set_defaults(handler=command_tracker_sync)

    stock = commands.add_parser("stock-alerts")
    stock.add_argument("--stock", required=True)
    stock.add_argument("--weekly")
    stock.add_argument("--as-of", required=True)
    stock.add_argument("--output-dir")
    stock.set_defaults(handler=command_stock_alerts)

    context_pack = commands.add_parser("context-pack")
    context_pack.add_argument("--agent", required=True)
    context_pack.add_argument("--domain", required=True)
    context_pack.add_argument("--goal", required=True)
    context_pack.add_argument("--input", action="append", required=True)
    context_pack.add_argument("--budget", type=int)
    context_pack.add_argument("--output-dir")
    context_pack.set_defaults(handler=command_context_pack)

    research = commands.add_parser("research-snapshot")
    research.add_argument("--url", action="append", default=[])
    research.add_argument("--manifest")
    research.add_argument("--query")
    research.add_argument("--domain")
    research.add_argument("--marketplace")
    research.add_argument("--delay", type=float, default=1.0)
    research.add_argument("--timeout", type=float, default=20.0)
    research.add_argument("--max-pages", type=int, default=20)
    research.add_argument("--output-dir")
    research.set_defaults(handler=command_research_snapshot)

    ppc = commands.add_parser("ppc-stoploss")
    ppc.add_argument("--economics", required=True)
    ppc.add_argument("--weekly", required=True)
    ppc.add_argument("--output-dir")
    ppc.set_defaults(handler=command_ppc_stoploss)

    listing_diff = commands.add_parser("listing-diff")
    listing_diff.add_argument("--current", required=True)
    listing_diff.add_argument("--previous")
    listing_diff.add_argument("--keyword", action="append", default=[])
    listing_diff.add_argument("--keyword-file")
    listing_diff.add_argument("--cannibalization-threshold", type=float, default=0.72)
    listing_diff.add_argument("--output-dir")
    listing_diff.set_defaults(handler=command_listing_diff)

    message_context = commands.add_parser("message-context")
    message_input = message_context.add_mutually_exclusive_group(required=True)
    message_input.add_argument("--message")
    message_input.add_argument("--message-file")
    message_context.add_argument("--source", action="append", required=True)
    message_context.add_argument("--top-k", type=int, default=8)
    message_context.add_argument("--output-dir")
    message_context.set_defaults(handler=command_message_context)

    commitment_check = commands.add_parser("commitment-check")
    draft_input = commitment_check.add_mutually_exclusive_group(required=True)
    draft_input.add_argument("--draft")
    draft_input.add_argument("--draft-file")
    commitment_check.add_argument("--context")
    commitment_check.add_argument("--output-dir")
    commitment_check.set_defaults(handler=command_commitment_check)

    daily_report = commands.add_parser("daily-report")
    daily_report.add_argument("--source", action="append", required=True)
    daily_report.add_argument("--date")
    daily_report.add_argument("--output-dir")
    daily_report.set_defaults(handler=command_daily_report)

    memory_index = commands.add_parser("memory-index")
    memory_index.add_argument("--path", action="append", required=True)
    memory_index.add_argument("--database", required=True)
    memory_index.add_argument("--output-dir")
    memory_index.set_defaults(handler=command_memory_index)

    memory_search = commands.add_parser("memory-search")
    memory_search.add_argument("--database", required=True)
    memory_search.add_argument("--query", required=True)
    memory_search.add_argument("--top-k", type=int, default=8)
    memory_search.add_argument("--output-dir")
    memory_search.set_defaults(handler=command_memory_search)

    decision_audit = commands.add_parser("decision-audit")
    decision_audit.add_argument("--path", action="append", required=True)
    decision_audit.add_argument("--as-of", required=True)
    decision_audit.add_argument("--max-age-days", type=int, default=14)
    decision_audit.add_argument("--output-dir")
    decision_audit.set_defaults(handler=command_decision_audit)

    claims_scan = commands.add_parser("claims-scan")
    claims_scan.add_argument("--path", action="append", required=True)
    claims_scan.add_argument("--output-dir")
    claims_scan.set_defaults(handler=command_claims_scan)

    evidence_pack = commands.add_parser("evidence-pack")
    evidence_pack.add_argument("--path", action="append", required=True)
    evidence_pack.add_argument("--case-id", required=True)
    evidence_pack.add_argument("--note")
    evidence_pack.add_argument("--excerpt-chars", type=int, default=600)
    evidence_pack.add_argument("--output-dir")
    evidence_pack.set_defaults(handler=command_evidence_pack)

    artifact_validate = commands.add_parser("artifact-validate")
    artifact_validate.add_argument("--path", action="append", required=True)
    artifact_validate.add_argument("--output-dir")
    artifact_validate.set_defaults(handler=command_artifact_validate)

    health_monitor = commands.add_parser("health-monitor")
    health_monitor.add_argument("--runtime-dir", required=True)
    health_monitor.add_argument("--output-dir")
    health_monitor.set_defaults(handler=command_health_monitor)

    wave1 = commands.add_parser("wave1")
    wave1.add_argument("--economics", required=True)
    wave1.add_argument("--weekly", required=True)
    wave1.add_argument("--previous")
    wave1.add_argument("--stock", required=True)
    wave1.add_argument("--decisions", required=True)
    wave1.add_argument("--as-of", required=True)
    wave1.add_argument("--output-dir", required=True)
    wave1.set_defaults(handler=command_wave1)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    started = berlin_now()
    try:
        return int(args.handler(args))
    except (PrimeKitError, ValueError, FileNotFoundError, json.JSONDecodeError) as error:
        input_paths = []
        for name in (
            "economics",
            "weekly",
            "current",
            "previous",
            "stock",
            "decisions",
            "manifest",
            "message_file",
            "draft_file",
            "context",
            "database",
            "runtime_dir",
            "keyword_file",
        ):
            value = getattr(args, name, None)
            if value:
                input_paths.append(value)
        input_paths.extend(getattr(args, "input", None) or [])
        input_paths.extend(getattr(args, "source", None) or [])
        input_paths.extend(getattr(args, "path", None) or [])
        append_run_record(
            tool_id=f"primekit.{args.command}",
            tool_version=__version__,
            started_at=started,
            status="failed",
            inputs=input_paths,
            outputs=[],
            errors=[str(error)],
        )
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

