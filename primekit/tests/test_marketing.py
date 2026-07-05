import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from primekit.cli import command_listing_diff, command_ppc_stoploss
from primekit.tools.marketing import (
    build_listing_keyword_diff,
    build_ppc_stoploss,
    load_listing_snapshot,
    render_listing_keyword_diff_markdown,
    render_ppc_stoploss_markdown,
)


class MarketingTests(unittest.TestCase):
    def test_listing_keyword_diff_flags_removed_priority_claims_and_cannibalization(self):
        previous = {
            "source_path": "previous.json",
            "listings": [
                {
                    "sku": "ZLF-BLACK",
                    "title": "Foldable shopping trolley with wheels and removable bag",
                    "bullets": ["Large capacity", "Reflectors for visibility"],
                    "backend_keywords": ["foldable trolley", "shopping cart"],
                }
            ],
        }
        current = {
            "source_path": "current.json",
            "listings": [
                {
                    "sku": "ZLF-BLACK",
                    "title": "Shopping trolley with removable bag",
                    "bullets": ["Large capacity", "Best trolley for every customer"],
                    "backend_keywords": ["shopping cart"],
                    "claims": ["Best trolley for every customer"],
                },
                {
                    "sku": "ZLF-GREY",
                    "title": "Shopping trolley with removable bag",
                    "bullets": ["Large capacity", "Reflectors for visibility"],
                    "backend_keywords": ["shopping cart"],
                },
            ],
        }

        payload = build_listing_keyword_diff(
            current,
            previous=previous,
            priority_keywords=["foldable", "reflectors"],
            cannibalization_threshold=0.5,
        )
        by_sku = {row["sku"]: row for row in payload["listings"]}

        self.assertIn("foldable", by_sku["ZLF-BLACK"]["removed_priority_keywords"])
        self.assertTrue(by_sku["ZLF-BLACK"]["claim_warnings"])
        self.assertEqual(1, payload["summary"]["cannibalization_count"])
        self.assertIn("ZLF-BLACK", render_listing_keyword_diff_markdown(payload))

    def test_listing_snapshot_loads_plain_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "listing.txt"
            path.write_text(
                "\n".join(
                    [
                        "Title:",
                        "Premium folding trolley",
                        "Bullets:",
                        "- Removable bag",
                        "- Stable wheels",
                        "Keywords:",
                        "folding trolley; shopping cart",
                    ]
                ),
                encoding="utf-8",
            )

            payload = load_listing_snapshot(path)

        listing = payload["listings"][0]
        self.assertEqual("listing", listing["sku"])
        self.assertIn("Stable wheels", listing["bullets"])

    def test_listing_diff_cli_writes_outputs_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current_path = root / "current.json"
            previous_path = root / "previous.json"
            current_path.write_text(
                json.dumps({"sku": "CLI", "title": "Shopping trolley", "bullets": ["Large wheels"]}),
                encoding="utf-8",
            )
            previous_path.write_text(
                json.dumps({"sku": "CLI", "title": "Foldable shopping trolley", "bullets": ["Large wheels"]}),
                encoding="utf-8",
            )

            with patch("primekit.cli.append_run_record") as audit:
                result = command_listing_diff(
                    Namespace(
                        current=str(current_path),
                        previous=str(previous_path),
                        keyword=["foldable"],
                        keyword_file=None,
                        cannibalization_threshold=0.72,
                        output_dir=str(root / "out"),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((root / "out" / "listing-keyword-diff.json").exists())
            self.assertTrue((root / "out" / "listing-keyword-diff.md").exists())
            self.assertEqual("warning", audit.call_args.kwargs["status"])

    def test_ppc_stoploss_flags_loss_making_and_oos_skus(self):
        economics = {
            "generated_on": "2026-06-15",
            "rows": [
                {
                    "sku": "LOSS",
                    "active": True,
                    "current_price": 100,
                    "purchase_price": 40,
                    "shipping_cost": 10,
                    "amazon_fee": 0.15,
                    "vat": 0.19,
                },
                {
                    "sku": "OOS",
                    "active": True,
                    "current_price": 50,
                    "purchase_price": 10,
                    "shipping_cost": 5,
                    "amazon_fee": 0.15,
                    "vat": 0.19,
                },
            ],
        }
        weekly = {
            "generated_on": "2026-06-15",
            "reporting_period": "2026-06-08 to 2026-06-14",
            "performance_rows": [
                {
                    "sku": "LOSS",
                    "units": 3,
                    "sales": 300,
                    "ads": -120,
                    "margin": -0.02,
                    "real_acos": 0.4,
                    "cvr": 0.03,
                    "stock_last_known": 25,
                },
                {
                    "sku": "OOS",
                    "units": 5,
                    "sales": 250,
                    "ads": -10,
                    "margin": 0.22,
                    "real_acos": 0.04,
                    "cvr": 0.05,
                    "stock_last_known": 0,
                },
            ],
            "plan_rows": [
                {"sku": "LOSS", "price": 100, "stock_last_known": 25},
                {"sku": "OOS", "price": 50, "stock_last_known": 0, "stock_status": "OOS"},
            ],
        }

        payload = build_ppc_stoploss(economics, weekly)
        by_sku = {row["sku"]: row for row in payload["rows"]}

        self.assertEqual("pause", by_sku["LOSS"]["ppc_action"])
        self.assertEqual("critical", by_sku["LOSS"]["severity"])
        self.assertEqual("pause", by_sku["OOS"]["ppc_action"])
        self.assertEqual(130.0, payload["summary"]["estimated_weekly_spend_under_stoploss"])
        self.assertIn("LOSS", render_ppc_stoploss_markdown(payload))

    def test_ppc_stoploss_keeps_healthy_sku_and_calculates_cpc(self):
        economics = {
            "rows": [
                {
                    "sku": "HEALTHY",
                    "active": True,
                    "current_price": 100,
                    "purchase_price": 20,
                    "shipping_cost": 10,
                    "amazon_fee": 0.15,
                    "vat": 0.19,
                }
            ]
        }
        weekly = {
            "performance_rows": [
                {
                    "sku": "HEALTHY",
                    "units": 10,
                    "sales": 1000,
                    "ads": -50,
                    "margin": 0.3,
                    "real_acos": 0.05,
                    "cvr": 0.05,
                    "stock_last_known": 100,
                }
            ]
        }

        payload = build_ppc_stoploss(economics, weekly)
        row = payload["rows"][0]

        self.assertEqual("keep", row["ppc_action"])
        self.assertAlmostEqual(0.3203, row["max_acos_floor"], places=4)
        self.assertAlmostEqual(1.60, row["max_cpc_floor"], places=2)

    def test_ppc_stoploss_respects_weekly_passive_ads_off_plan(self):
        economics = {
            "rows": [
                {
                    "sku": "PASSIVE",
                    "active": True,
                    "current_price": 100,
                    "purchase_price": 20,
                    "shipping_cost": 10,
                    "amazon_fee": 0.15,
                    "vat": 0.19,
                }
            ]
        }
        weekly = {
            "performance_rows": [
                {
                    "sku": "PASSIVE",
                    "units": 1,
                    "sales": 100,
                    "ads": 0,
                    "margin": 0.4,
                    "real_acos": 0,
                    "cvr": 0.03,
                    "stock_last_known": 18,
                }
            ],
            "plan_rows": [
                {
                    "sku": "PASSIVE",
                    "target_volume": 0,
                    "stock_last_known": 18,
                    "stock_status": "Passive / ads off",
                    "strategy": "Keep the listing passive and advertising off.",
                    "control": "No advertising restart.",
                }
            ],
        }

        row = build_ppc_stoploss(economics, weekly)["rows"][0]

        self.assertEqual("pause", row["ppc_action"])
        self.assertEqual("medium", row["severity"])
        self.assertIn("weekly plan", row["reason"].lower())

    def test_ppc_stoploss_marks_needs_data_without_guessing(self):
        payload = build_ppc_stoploss(
            {"rows": [{"sku": "BROKEN", "active": True, "current_price": 10}]},
            {
                "performance_rows": [
                    {
                        "sku": "BROKEN",
                        "ads": -5,
                        "units": 1,
                        "sales": 10,
                        "margin": 0.3,
                        "stock_last_known": 10,
                    }
                ]
            },
        )

        row = payload["rows"][0]
        self.assertEqual("needs-data", row["ppc_action"])
        self.assertIsNone(row["max_cpc_floor"])
        self.assertTrue(payload["warnings"])

    def test_cli_command_writes_outputs_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            economics_path = root / "economics.json"
            weekly_path = root / "weekly.json"
            economics_path.write_text(
                json.dumps(
                    {
                        "rows": [
                            {
                                "sku": "CLI",
                                "active": True,
                                "current_price": 20,
                                "purchase_price": 5,
                                "shipping_cost": 2,
                                "amazon_fee": 0.15,
                                "vat": 0.19,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            weekly_path.write_text(
                json.dumps(
                    {
                        "performance_rows": [
                            {
                                "sku": "CLI",
                                "units": 0,
                                "sales": 0,
                                "ads": -3,
                                "margin": 0.1,
                                "real_acos": None,
                                "cvr": 0,
                                "stock_last_known": 10,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            with patch("primekit.cli.append_run_record") as audit:
                result = command_ppc_stoploss(
                    Namespace(
                        economics=str(economics_path),
                        weekly=str(weekly_path),
                        output_dir=str(root / "out"),
                    )
                )

            self.assertEqual(0, result)
            self.assertTrue((root / "out" / "ppc-stoploss.json").exists())
            self.assertTrue((root / "out" / "ppc-stoploss.md").exists())
            self.assertEqual("warning", audit.call_args.kwargs["status"])


if __name__ == "__main__":
    unittest.main()

