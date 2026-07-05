import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import command_research_snapshot
from primekit.tools.research import build_research_snapshot, load_research_manifest


class ResearchTests(unittest.TestCase):
    def test_snapshot_extracts_signals_and_ranks_blocked_lower(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            product = root / "product.html"
            blocked = root / "blocked.html"
            product.write_text(
                """
                <html>
                  <head><title>Faltbarer Einkaufstrolley XXL - Amazon marketplace 2026-06-16</title></head>
                  <body>
                    <h1>Faltbarer Einkaufstrolley fuer Senioren</h1>
                    ASIN B0TEST1234
                    Preis: €29,99
                    4,5 von 5 Sternen
                    1.234 Sternebewertungen
                    Nr. 12 in Einkaufstrolleys
                    Updated 2026-06-16
                  </body>
                </html>
                """,
                encoding="utf-8",
            )
            blocked.write_text(
                "<html><title>Robot Check</title><body>Enter the characters you see below CAPTCHA</body></html>",
                encoding="utf-8",
            )

            payload = build_research_snapshot(
                urls=[product.as_uri(), blocked.as_uri()],
                output_dir=root / "out",
                query="faltbarer einkaufstrolley senioren",
                delay_seconds=0,
            )

            evidence = payload["evidence"]["evidence"]
            self.assertEqual(2, len(evidence))
            self.assertEqual("fetched", payload["snapshot"]["snapshots"][0]["fetch_status"])
            self.assertIn("B0TEST1234", evidence[0]["signals"]["asins"])
            self.assertIn(29.99, evidence[0]["signals"]["prices_eur"])
            self.assertFalse(evidence[0]["blocked_or_captcha"])
            self.assertTrue(any(row["blocked_or_captcha"] for row in evidence))
            self.assertTrue((root / "out" / "evidence-table.md").exists())

    def test_manifest_and_cli_command(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "page.html"
            manifest = root / "manifest.json"
            page.write_text("<html><title>Amazon marketplace Test</title><body>Price €19.99 ASIN B0ABCDEFGH</body></html>", encoding="utf-8")
            manifest.write_text(
                '{"query":"test product","urls":["' + page.as_uri().replace("\\", "\\\\") + '"]}',
                encoding="utf-8",
            )

            loaded = load_research_manifest(manifest)
            self.assertEqual("test product", loaded["query"])
            with patch("primekit.cli.append_run_record") as audit:
                result = command_research_snapshot(
                    Namespace(
                        url=[],
                        manifest=str(manifest),
                        query=None,
                        domain=None,
                        marketplace=None,
                        delay=0,
                        timeout=5,
                        max_pages=5,
                        output_dir=str(root / "cli-out"),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((root / "cli-out" / "research-snapshot.json").exists())
            self.assertEqual("completed", audit.call_args.kwargs["status"])

    def test_rejects_implicit_or_unsupported_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build_research_snapshot(
                    urls=[],
                    output_dir=Path(directory),
                    query="empty",
                    delay_seconds=0,
                )
            with self.assertRaises(ValueError):
                build_research_snapshot(
                    urls=["ftp://example.com/file"],
                    output_dir=Path(directory),
                    query="bad scheme",
                    delay_seconds=0,
                )


if __name__ == "__main__":
    unittest.main()

