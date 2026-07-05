import unittest

from primekit.tools.finance import (
    build_margin_guardrails,
    build_sales_analytics_delta,
    render_delta_markdown,
    render_guardrails_markdown,
)


class FinanceTests(unittest.TestCase):
    def test_margin_guardrail_calculates_floor_target_and_cpc(self):
        economics = {
            "generated_on": "2026-06-15",
            "rows": [
                {
                    "sku": "TEST-SKU",
                    "active": True,
                    "current_price": 100,
                    "purchase_price": 20,
                    "shipping_cost": 10,
                    "amazon_fee": 0.15,
                    "vat": 0.19,
                    "planned_acos": 0.10,
                    "source_file": "fixture.csv",
                }
            ],
        }
        weekly = {
            "generated_on": "2026-06-15",
            "performance_rows": [
                {"sku": "TEST-SKU", "margin": 0.25, "real_acos": 0.08, "cvr": 0.05}
            ],
        }

        payload = build_margin_guardrails(economics, weekly)
        row = payload["rows"][0]

        self.assertEqual("healthy", row["guardrail_status"])
        self.assertAlmostEqual(0.2903, row["planned_margin"], places=4)
        self.assertAlmostEqual(57.66, row["floor_price_7"], places=2)
        self.assertAlmostEqual(76.86, row["target_price_20"], places=2)
        self.assertAlmostEqual(0.3903, row["break_even_acos"], places=4)
        self.assertAlmostEqual(1.60, row["max_cpc_floor"], places=2)
        self.assertIn("TEST-SKU", render_guardrails_markdown(payload))

    def test_margin_guardrail_marks_missing_inputs(self):
        payload = build_margin_guardrails(
            {
                "rows": [
                    {
                        "sku": "BROKEN",
                        "active": True,
                        "current_price": None,
                        "purchase_price": 1,
                        "shipping_cost": 1,
                        "amazon_fee": 0.15,
                        "vat": 0.19,
                        "planned_acos": 0.1,
                    }
                ]
            }
        )

        self.assertEqual("needs-data", payload["rows"][0]["guardrail_status"])
        self.assertTrue(payload["warnings"])

    def test_sales_analytics_delta_reports_material_anomalies(self):
        current = {
            "reporting_period": "2026-06-08 to 2026-06-14",
            "summary": {"units": 10, "previous_units": 12, "profit": -5, "previous_profit": 20},
            "performance_rows": [
                {
                    "sku": "LOSS",
                    "units": 2,
                    "net_profit": -30,
                    "margin": -0.1,
                    "real_acos": 0.45,
                    "refund_rate": 0.25,
                    "status": "CRITICAL",
                }
            ],
        }
        previous = {
            "performance_rows": [
                {
                    "sku": "LOSS",
                    "units": 3,
                    "net_profit": 10,
                    "margin": 0.12,
                    "real_acos": 0.1,
                    "refund_rate": 0,
                    "status": "WATCH",
                }
            ]
        }

        payload = build_sales_analytics_delta(current, previous)

        self.assertTrue(payload["comparison_available"])
        self.assertLess(payload["rows"][0]["net_profit_delta"], 0)
        self.assertGreaterEqual(len(payload["anomalies"]), 4)
        self.assertIn("LOSS", render_delta_markdown(payload))


if __name__ == "__main__":
    unittest.main()

