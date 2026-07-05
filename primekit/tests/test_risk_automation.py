import json
import sqlite3
import tempfile
import unittest
import zipfile
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import (
    command_artifact_validate,
    command_claims_scan,
    command_evidence_pack,
    command_health_monitor,
)
from primekit.tools.automation import (
    build_artifact_validation,
    build_health_monitor,
    render_artifact_validation_markdown,
    render_health_monitor_markdown,
)
from primekit.tools.risk import (
    build_claims_control_scan,
    build_evidence_pack,
    render_claims_control_markdown,
    render_evidence_pack_markdown,
    write_evidence_pack_zip,
)


class RiskAutomationTests(unittest.TestCase):
    def test_claims_control_scan_flags_secret_claim_and_marketplace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "draft.md"
            source.write_text(
                "api_key=REDACTED_TEST_VALUE\n"
                "This is guaranteed best product.\n"
                "Check Amazon.com price.\n",
                encoding="utf-8",
            )

            payload = build_claims_control_scan([source])
            types = {finding["finding_type"] for finding in payload["findings"]}

            self.assertEqual("stop", payload["summary"]["verdict"])
            self.assertIn("secret_or_token", types)
            self.assertIn("unsupported_claim", types)
            self.assertIn("marketplace_mismatch", types)
            self.assertIn("Claims", render_claims_control_markdown(payload))

    def test_artifact_validator_checks_json_and_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good_json = root / "good.json"
            bad_json = root / "bad.json"
            db = root / "data.sqlite"
            archive = root / "pack.zip"
            good_json.write_text('{"ok": true}', encoding="utf-8")
            bad_json.write_text("{broken", encoding="utf-8")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE t (id INTEGER)")
            conn.commit()
            conn.close()
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("manifest.txt", "ok")

            payload = build_artifact_validation([good_json, bad_json, db, archive])
            statuses = {row["path"]: row["status"] for row in payload["artifacts"]}

            self.assertEqual("pass", statuses[str(good_json)])
            self.assertEqual("fail", statuses[str(bad_json)])
            self.assertEqual("pass", statuses[str(db)])
            self.assertEqual("pass", statuses[str(archive)])
            self.assertIn("Artifact Validator", render_artifact_validation_markdown(payload))

    def test_evidence_pack_builds_manifest_and_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "evidence.md"
            source.write_text("QC photo log and supplier evidence.", encoding="utf-8")

            payload = build_evidence_pack([source], case_id="SKU-H-QC", note="Supplier claim evidence")
            markdown = render_evidence_pack_markdown(payload)
            zip_path = write_evidence_pack_zip(
                payload,
                root / "pack.zip",
                manifest_json=json.dumps(payload, ensure_ascii=False),
                manifest_markdown=markdown,
            )

            self.assertEqual(1, payload["summary"]["file_count"])
            self.assertEqual(0, payload["summary"]["missing_count"])
            self.assertTrue(payload["files"][0]["sha256"])
            self.assertIn("QC photo log", payload["files"][0]["excerpt"])
            self.assertIn("Evidence Pack", markdown)
            with zipfile.ZipFile(zip_path) as archive:
                names = set(archive.namelist())
            self.assertIn("manifest/evidence-pack.json", names)
            self.assertIn("manifest/evidence-pack.md", names)
            self.assertTrue(any(name.startswith("files/001-evidence.md") for name in names))

    def test_health_monitor_reads_run_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "runtime"
            runtime.mkdir()
            (runtime / "runs.jsonl").write_text(
                json.dumps({"tool_id": "test.ok", "status": "completed"}) + "\n"
                + json.dumps({"tool_id": "test.warn", "status": "warning"}) + "\n",
                encoding="utf-8",
            )

            payload = build_health_monitor(runtime)

            self.assertEqual(2, payload["summary"]["run_count"])
            self.assertGreaterEqual(payload["summary"]["warning_count"], 1)
            self.assertIn("Health Monitor", render_health_monitor_markdown(payload))

    def test_cli_commands_write_outputs_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "safe.md"
            runtime = root / "runtime"
            source.write_text("Regular note with source marker.", encoding="utf-8")
            runtime.mkdir()
            (runtime / "runs.jsonl").write_text("", encoding="utf-8")

            with patch("primekit.cli.append_run_record") as audit:
                result = command_claims_scan(
                    Namespace(path=[str(source)], output_dir=str(root / "claims-out"))
                )
            self.assertEqual(0, result)
            self.assertEqual("completed", audit.call_args.kwargs["status"])

            with patch("primekit.cli.append_run_record") as audit:
                result = command_artifact_validate(
                    Namespace(path=[str(source)], output_dir=str(root / "artifact-out"))
                )
            self.assertEqual(0, result)
            self.assertEqual("completed", audit.call_args.kwargs["status"])

            with patch("primekit.cli.append_run_record") as audit:
                result = command_health_monitor(
                    Namespace(runtime_dir=str(runtime), output_dir=str(root / "health-out"))
                )
            self.assertEqual(0, result)
            self.assertEqual("warning", audit.call_args.kwargs["status"])

            with patch("primekit.cli.append_run_record") as audit:
                result = command_evidence_pack(
                    Namespace(
                        path=[str(source)],
                        case_id="safe-case",
                        note="Test evidence",
                        excerpt_chars=200,
                        output_dir=str(root / "evidence-out"),
                    )
                )
            self.assertEqual(0, result)
            self.assertEqual("completed", audit.call_args.kwargs["status"])
            self.assertTrue((root / "evidence-out" / "evidence-pack.zip").exists())


if __name__ == "__main__":
    unittest.main()

