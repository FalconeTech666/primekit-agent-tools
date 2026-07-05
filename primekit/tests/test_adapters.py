import json
import tempfile
import unittest
from pathlib import Path

from primekit.adapters import (
    DOMAIN_ID,
    MARKETPLACE,
    load_economics_facts,
    load_weekly_facts,
    write_ndjson,
)


ROOT = Path(__file__).resolve().parents[2]


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def assert_fact_contract(testcase: unittest.TestCase, fact: dict) -> None:
    required = {
        "fact_id",
        "domain_id",
        "marketplace",
        "entity_type",
        "entity_id",
        "metric",
        "value",
        "observed_at",
        "source_path",
        "source_type",
        "source_priority",
        "freshness_status",
        "is_assumption",
        "confidence",
    }
    allowed = {
        "fact_id",
        "domain_id",
        "marketplace",
        "entity_type",
        "entity_id",
        "metric",
        "value",
        "unit",
        "valid_from",
        "valid_to",
        "observed_at",
        "source_path",
        "source_type",
        "source_priority",
        "freshness_status",
        "is_assumption",
        "confidence",
        "tags",
        "notes",
    }
    testcase.assertTrue(required.issubset(fact))
    testcase.assertTrue(set(fact).issubset(allowed))
    testcase.assertEqual(fact["domain_id"], DOMAIN_ID)
    testcase.assertEqual(fact["marketplace"], MARKETPLACE)
    testcase.assertIsInstance(fact["fact_id"], str)
    testcase.assertEqual(len(fact["fact_id"]), 64)
    testcase.assertTrue(all(ch in "0123456789abcdef" for ch in fact["fact_id"]))


class AdapterTests(unittest.TestCase):
    def test_write_ndjson_round_trip(self):
        facts = [
            {
                "fact_id": "abc123",
                "domain_id": DOMAIN_ID,
                "marketplace": MARKETPLACE,
                "entity_type": "sku_economics",
                "entity_id": "SKU-1",
                "metric": "price",
                "value": 12.34,
                "observed_at": "2026-06-15",
                "source_path": "fixtures/example.json",
                "source_type": "structured-report",
                "source_priority": 2,
                "freshness_status": "fresh",
                "is_assumption": False,
                "confidence": 1.0,
            }
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            output = write_ndjson(facts, Path(tmpdir) / "facts.ndjson")
            lines = output.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0]), facts[0])

    def test_load_economics_facts_from_temp_fixture(self):
        payload = {
            "generated_on": "2026-06-15T08:46:35.261Z",
            "rows": [
                {
                    "sku": "SKU-1",
                    "current_price": 19.99,
                    "purchase_price": 4.5,
                    "shipping_cost": 2.0,
                    "amazon_fee": 0.15,
                    "vat": 0.19,
                    "planned_acos": 0.12,
                    "target_margin": 0.2,
                    "units_last_week": 5,
                    "sales_last_week": 99.95,
                    "asp_last_week": 19.99,
                    "sales_analytics_margin": 0.25,
                    "real_acos": 0.08,
                    "refunds": 1,
                    "source_margin": 0.18,
                    "source_break_even_acos": 0.3,
                    "source_break_even_price": 16.0,
                    "source_formula_errors": 0,
                    "source_modified": "2026-06-15T08:45:00Z",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            fixture = Path(tmpdir) / "economics.json"
            expected_source_path = fixture.resolve().as_posix()
            fixture.write_text(json.dumps(payload), encoding="utf-8")
            facts = load_economics_facts(fixture)

        self.assertGreaterEqual(len(facts), 8)
        for fact in facts:
            assert_fact_contract(self, fact)
            self.assertEqual(fact["source_path"], expected_source_path)

        price_fact = next(f for f in facts if f["metric"] == "price")
        self.assertEqual(price_fact["entity_id"], "SKU-1")
        self.assertEqual(price_fact["value"], 19.99)
        self.assertEqual(price_fact["unit"], "EUR")

    def test_load_weekly_facts_from_temp_fixture(self):
        payload = {
            "reporting_period": "2026-06-08 to 2026-06-14",
            "generated_on": "2026-06-15",
            "summary": {
                "units": 10,
                "sales": 100.0,
                "ads": -20.0,
                "profit": 15.0,
                "sessions": 50,
                "refunds": 1,
                "margin": 0.15,
                "real_acos": 0.2,
                "cvr": 0.1,
                "refund_rate": 0.1,
                "previous_units": 9,
                "previous_profit": 14.0,
                "previous_goal": 12,
                "target_volume": 11,
                "profit_ex_rc": 16.0,
                "margin_ex_rc": 0.16,
            },
            "performance_rows": [
                {
                    "sku": "SKU-1",
                    "units": 4,
                    "sales": 40.0,
                    "ads": -5.0,
                    "net_profit": 3.0,
                    "margin": 0.075,
                    "real_acos": 0.125,
                    "sessions": 20,
                    "cvr": 0.2,
                    "refunds": 0,
                    "refund_rate": 0.0,
                    "previous_goal": 5,
                    "goal_attainment": 0.8,
                    "previous_units": 3,
                    "unit_change": 0.3333333333,
                    "stock_last_known": 100,
                    "status": "HEALTHY",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            fixture = Path(tmpdir) / "weekly.json"
            fixture.write_text(json.dumps(payload), encoding="utf-8")
            facts = load_weekly_facts(fixture)

        self.assertGreaterEqual(len(facts), 17)
        for fact in facts:
            assert_fact_contract(self, fact)

        summary_fact = next(f for f in facts if f["entity_type"] == "weekly_summary" and f["metric"] == "sales")
        self.assertEqual(summary_fact["value"], 100.0)
        self.assertEqual(summary_fact["valid_from"], "2026-06-08")
        self.assertEqual(summary_fact["valid_to"], "2026-06-14")

        status_fact = next(f for f in facts if f["entity_type"] == "weekly_performance" and f["metric"] == "status")
        self.assertEqual(status_fact["value"], "HEALTHY")

    def test_real_files_if_present(self):
        economics = ROOT / "Sku economics" / "economics-master.json"
        weekly = ROOT / "weeks" / "2026-W25" / "analysis.json"
        if economics.exists():
            econ_facts = load_economics_facts(economics)
            self.assertGreater(len(econ_facts), 0)
            for fact in econ_facts[:5]:
                assert_fact_contract(self, fact)
            self.assertTrue(any(f["entity_id"] == "SKU-C" and f["metric"] == "price" for f in econ_facts))

        if weekly.exists():
            week_facts = load_weekly_facts(weekly)
            self.assertGreater(len(week_facts), 0)
            for fact in week_facts[:5]:
                assert_fact_contract(self, fact)
            self.assertTrue(any(f["entity_type"] == "weekly_summary" and f["metric"] == "units" for f in week_facts))
            self.assertTrue(any(f["entity_type"] == "weekly_performance" and f["entity_id"] == "SKU-C" and f["metric"] == "status" for f in week_facts))


if __name__ == "__main__":
    unittest.main()

