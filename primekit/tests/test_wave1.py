import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import command_wave1


ROOT = Path(__file__).resolve().parents[2]


class WaveOneTests(unittest.TestCase):
    def test_wave1_runs_on_real_workspace_sources(self):
        required = [
            ROOT / "Sku economics" / "economics-master.json",
            ROOT / "weeks" / "2026-W25" / "analysis.json",
            ROOT / "memory" / "stock.md",
            ROOT / "memory" / "decisions.md",
        ]
        if not all(path.exists() for path in required):
            self.skipTest("real workspace sources are not present")

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "wave1"
            with patch("primekit.cli.append_run_record"):
                result = command_wave1(
                    Namespace(
                        economics=str(required[0]),
                        weekly=str(required[1]),
                        previous=None,
                        stock=str(required[2]),
                        decisions=str(required[3]),
                        as_of="2026-06-16",
                        output_dir=str(output_dir),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((output_dir / "facts.ndjson").exists())
            self.assertTrue((output_dir / "margin" / "margin-guardrails.json").exists())
            self.assertTrue((output_dir / "delta" / "sales_analytics-delta.json").exists())
            self.assertTrue((output_dir / "stock" / "alerts.json").exists())
            self.assertTrue((output_dir / "context-finance" / "context-pack.md").exists())


if __name__ == "__main__":
    unittest.main()

