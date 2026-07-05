import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import command_commitment_check, command_daily_report, command_message_context
from primekit.tools.communications import (
    build_daily_report,
    build_message_context,
    check_commitments,
    render_commitment_check_markdown,
    render_daily_report_text,
    render_message_context_markdown,
)


class CommunicationsTests(unittest.TestCase):
    def test_message_context_extracts_entities_and_relevant_sources(self):
        message = "@manager please check SKU-A ads and ETA by 2026-06-23"
        sources = {
            "memory/current-context.md": """
            ## Risks
            SKU-A and SKU-B have sellable stock 0; inbound expected 2026-06-23.
            Keep advertising off until receiving is confirmed.
            """,
            "memory/business chat/log.md": """
            ## 2026-06-11
            Uladzislau asked about agent routing.
            """,
        }

        payload = build_message_context(message, sources)

        self.assertEqual("task_request", payload["intent"])
        self.assertIn("manager", payload["entities"]["people"])
        self.assertIn("SKU-A", payload["entities"]["skus"])
        self.assertTrue(payload["relevant_context"])
        self.assertIn("SKU-A", render_message_context_markdown(payload))

    def test_commitment_checker_flags_risky_draft(self):
        draft = "I will restart SKU-A ads today and guarantee margin above 20%."

        payload = check_commitments(draft)
        flags = {flag["flag"] for flag in payload["flags"]}

        self.assertEqual("high", payload["risk_level"])
        self.assertIn("external_action_or_status_claim", flags)
        self.assertIn("amount_or_margin_present", flags)
        self.assertIn("absolute_wording", flags)
        self.assertIn("SKU-A", payload["entities"]["skus"])
        self.assertIn("stop and verify", render_commitment_check_markdown(payload))

    def test_commitment_checker_allows_low_risk_ack(self):
        simple_ack = check_commitments("Ok, received. Thanks.")
        self.assertEqual("low", simple_ack["risk_level"])

    def test_daily_report_composer_uses_factual_task_log_entries(self):
        task_log = """
## 2026-06-16 — PPC and stock control

- Area: PPC, sales planning, stock risk.
- SKU / scope: SKU-A, SKU-B, SKU-J, MRC-BLACK.
- Agent: AI task board agents under the user coordination.
- Prompt / request: Review advertising efficiency and stock-sensitive restart logic.
- Key findings: Checked OOS products, high ACoS products, indexing readiness and margin protection.
- Decision: Keep OOS products on hold and reduce inefficient advertising traffic.
- Next action: Follow up with campaign changes and restart checklist after stock confirmation.
- Owner: the user / relevant agents.
- Deadline: Current working day.
- Evidence: AI task board task outputs.
- Status: done.
"""
        payload = build_daily_report({"memory/AI task board/task-log.md": task_log}, report_date="2026-06-16")
        report = render_daily_report_text(payload)

        self.assertEqual(1, payload["entry_count"])
        self.assertIn("Brief report for today", report)
        self.assertIn("PPC / Advertising:", report)
        self.assertIn("SKU-A", report)
        self.assertFalse(payload["missing_data"])

    def test_daily_report_composer_warns_without_facts(self):
        payload = build_daily_report({"memory/AI task board/task-log.md": "# empty"}, report_date="2026-06-16")

        self.assertTrue(payload["missing_data"])
        self.assertIn("No factual", payload["report_text"])

    def test_cli_commands_write_outputs_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "context.md"
            message = root / "message.txt"
            draft = root / "draft.txt"
            context_json = root / "context.json"
            task_log = root / "task-log.md"
            source.write_text("## PPC\nMRC-BLACK has indexing risk and no sales from ads.", encoding="utf-8")
            message.write_text("@manager can you check MRC-BLACK PPC?", encoding="utf-8")
            draft.write_text("I will pause MRC-BLACK ads today.", encoding="utf-8")
            task_log.write_text(
                """
## 2026-06-16 — Daily work

- Area: PPC, listing, stock.
- SKU / scope: MRC-BLACK, SKU-A.
- Agent: AI task board.
- Prompt / request: Check PPC and stock controls.
- Key findings: Reviewed indexing, campaign spend and OOS guardrails.
- Decision: Keep stock-sensitive products under control.
- Next action: Continue follow-up.
- Owner: the user.
- Deadline: Today.
- Evidence: AI task board output.
- Status: done.
""",
                encoding="utf-8",
            )

            with patch("primekit.cli.append_run_record") as audit:
                result = command_message_context(
                    Namespace(
                        message=None,
                        message_file=str(message),
                        source=[str(source)],
                        top_k=5,
                        output_dir=str(root / "message-out"),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((root / "message-out" / "message-context.json").exists())
            self.assertEqual("completed", audit.call_args.kwargs["status"])

            context_json.write_text(
                json.dumps({"missing_data": ["exact owner"]}),
                encoding="utf-8",
            )
            with patch("primekit.cli.append_run_record") as audit:
                result = command_commitment_check(
                    Namespace(
                        draft=None,
                        draft_file=str(draft),
                        context=str(context_json),
                        output_dir=str(root / "check-out"),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((root / "check-out" / "commitment-check.md").exists())
            self.assertEqual("warning", audit.call_args.kwargs["status"])

            with patch("primekit.cli.append_run_record") as audit:
                result = command_daily_report(
                    Namespace(
                        source=[str(task_log)],
                        date="2026-06-16",
                        output_dir=str(root / "daily-out"),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((root / "daily-out" / "daily-report.txt").exists())
            self.assertEqual("completed", audit.call_args.kwargs["status"])


if __name__ == "__main__":
    unittest.main()

