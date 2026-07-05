import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import main
from primekit.context import build_context_pack
from primekit.core import append_run_record, berlin_now, sha256_file, write_json


class CoreTests(unittest.TestCase):
    def test_atomic_json_and_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "value.json"
            write_json(path, {"value": 1})
            self.assertEqual({"value": 1}, json.loads(path.read_text(encoding="utf-8")))
            self.assertEqual(64, len(sha256_file(path)))

    def test_context_pack_filters_cross_domain_and_respects_budget(self):
        records = [
            {
                "fact_id": "1",
                "domain_id": "commerce-ops",
                "entity_type": "sku",
                "entity_id": "SKU-C",
                "metric": "margin",
                "value": 0.19,
                "unit": "ratio",
                "observed_at": "2026-06-15",
                "source_path": "weekly.json",
                "source_type": "structured-report",
                "source_priority": 2,
                "freshness_status": "fresh",
                "is_assumption": False,
                "confidence": 1.0,
            },
            {
                "fact_id": "2",
                "domain_id": "owned-brand",
                "entity_type": "sku",
                "entity_id": "51300C",
                "metric": "margin",
                "value": 0.5,
                "observed_at": "2026-06-15",
                "source_path": "Owned Brand.json",
                "source_type": "structured-report",
                "source_priority": 2,
                "freshness_status": "fresh",
                "is_assumption": False,
                "confidence": 1.0,
            },
        ]
        pack, rendered = build_context_pack(
            agent_id="finance",
            domain_id="commerce-ops",
            goal="Проверить маржу SKU-C",
            records=records,
            character_budget=1000,
        )
        self.assertEqual(1, len(pack["facts"]))
        self.assertEqual("SKU-C", pack["facts"][0]["entity_id"])
        self.assertLessEqual(len(rendered), 1000)

    def test_audit_record_forces_no_external_action(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.txt"
            path.write_text("test", encoding="utf-8")
            record = append_run_record(
                tool_id="test.tool",
                tool_version="0.1",
                started_at=berlin_now(),
                status="completed",
                inputs=[path],
                outputs=[],
                run_log=Path(directory) / "runs.jsonl",
            )
        self.assertFalse(record["external_action_taken"])

    def test_cli_failure_is_audited(self):
        with tempfile.TemporaryDirectory() as directory:
            args = Namespace(
                command="normalize",
                handler=lambda _: (_ for _ in ()).throw(ValueError("bad input")),
                economics=None,
                weekly=None,
                input=None,
            )
            with (
                patch("primekit.cli.build_parser") as build_parser,
                patch("primekit.cli.append_run_record") as audit,
            ):
                build_parser.return_value.parse_args.return_value = args
                self.assertEqual(2, main())
                self.assertEqual("failed", audit.call_args.kwargs["status"])
                self.assertEqual(["bad input"], audit.call_args.kwargs["errors"])


if __name__ == "__main__":
    unittest.main()

