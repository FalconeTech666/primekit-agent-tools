import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import command_decision_audit, command_memory_index, command_memory_search
from primekit.tools.knowledge import (
    build_decision_audit,
    build_memory_index,
    render_decision_audit_markdown,
    render_memory_search_markdown,
    search_memory,
)


class KnowledgeTests(unittest.TestCase):
    def test_memory_index_and_search_find_relevant_chunk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "memory.md"
            db = root / "memory.sqlite"
            source.write_text(
                """
                # Memory

                ## Stock
                SKU-A has sellable stock 0 and ETA 2026-06-23.

                ## PPC
                MRC-BLACK has ads spend without confirmed sales.
                """,
                encoding="utf-8",
            )

            index = build_memory_index([source], db)
            payload = search_memory(db, "SKU-A stock", top_k=3)

            self.assertEqual(1, index["summary"]["file_count"])
            self.assertGreater(index["summary"]["chunk_count"], 0)
            self.assertTrue(payload["results"])
            self.assertIn("[SKU]-A", payload["results"][0]["snippet"])
            self.assertIn("Memory Search", render_memory_search_markdown(payload))

    def test_decision_audit_flags_missing_fields_stale_and_marketplace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            decisions = root / "decisions.md"
            decisions.write_text(
                "# Decisions\n\n"
                "## 2026-06-01 — Old current stock\n\n"
                "- Контекст: current stock checked on 2026-06-01 and amazon.com was mentioned.\n"
                "- Решение: keep monitoring.\n"
                "- Владелец: Prime.\n"
                "- Статус: in_progress.\n",
                encoding="utf-8",
            )

            payload = build_decision_audit([decisions], as_of="2026-06-16", max_age_days=7)
            issue_types = {issue["issue_type"] for issue in payload["issues"]}

            self.assertIn("decision_missing_core_fields", issue_types)
            self.assertIn("possibly_stale_fact", issue_types)
            self.assertIn("marketplace_mismatch_risk", issue_types)
            self.assertIn("Freshness", render_decision_audit_markdown(payload))

    def test_cli_commands_write_outputs_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "memory.md"
            db = root / "memory.sqlite"
            source.write_text("## PPC\nSKU-A ads are paused.", encoding="utf-8")

            with patch("primekit.cli.append_run_record") as audit:
                result = command_memory_index(
                    Namespace(path=[str(source)], database=str(db), output_dir=str(root / "index-out"))
                )
            self.assertEqual(0, result)
            self.assertEqual("completed", audit.call_args.kwargs["status"])

            with patch("primekit.cli.append_run_record") as audit:
                result = command_memory_search(
                    Namespace(
                        database=str(db),
                        query="SKU-A",
                        top_k=5,
                        output_dir=str(root / "search-out"),
                    )
                )
            self.assertEqual(0, result)
            self.assertTrue((root / "search-out" / "memory-search.md").exists())
            self.assertEqual("completed", audit.call_args.kwargs["status"])

            with patch("primekit.cli.append_run_record") as audit:
                result = command_decision_audit(
                    Namespace(
                        path=[str(source)],
                        as_of="2026-06-16",
                        max_age_days=7,
                        output_dir=str(root / "audit-out"),
                    )
                )
            self.assertEqual(0, result)
            self.assertTrue((root / "audit-out" / "decision-audit.json").exists())
            self.assertIn(audit.call_args.kwargs["status"], {"completed", "warning"})


if __name__ == "__main__":
    unittest.main()

