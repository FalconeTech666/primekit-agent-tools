import tempfile
import unittest
from pathlib import Path

from primekit.tools.operations import (
    build_stock_alerts,
    init_tracker,
    list_commitments,
    parse_decisions_markdown,
    render_stock_alerts_markdown,
    upsert_commitments,
)


class OperationsTests(unittest.TestCase):
    def test_decisions_markdown_round_trips_to_sqlite(self):
        markdown = """# Decisions

## 2026-06-15 - Test decision

- Context: Something happened.
- Decision: Do the thing.
- Owner: Prime.
- Deadline: 2026-06-16.
- Source: Unit test.
- Status: in_progress.
"""
        items = parse_decisions_markdown(markdown, "memory/decisions.md")
        self.assertEqual(1, len(items))
        decision = [item for item in items if item["title"] == "Test decision"][0]
        self.assertEqual("Prime.", decision["owner"])

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "tracker.sqlite"
            init_tracker(db_path)
            result = upsert_commitments(db_path, [decision])
            rows = list_commitments(db_path)

        self.assertEqual(1, result["inserted"])
        self.assertEqual("in_progress", rows[0]["status"])

    def test_stock_alerts_apply_direct_overrides_and_oos_target_rule(self):
        stock_md = """# Stock

| SKU | Sellable stock | Status | ETA / action |
|---|---:|---|---|
| SKU-A | 13 | In stock | old |
| SKU-F | 18 | Passive | protect |
"""
        weekly = {
            "plan_rows": [
                {"sku": "SKU-A", "target_volume": 5, "owner": "the user", "control": "restart later"},
                {"sku": "SKU-F", "target_volume": 0, "owner": "the user", "control": "protect stock"},
            ],
            "stock": {
                "direct_overrides": {
                    "SKU-A": {
                        "stock": 0,
                        "eta": "2026-06-23",
                        "source": "Direct message from the user, 2026-06-15",
                    }
                }
            },
        }

        payload = build_stock_alerts(stock_md, weekly, as_of="2026-06-16")
        by_type = {alert["alert_type"]: alert for alert in payload["alerts"]}

        self.assertIn("oos", by_type)
        self.assertIn("target_gt_oos", by_type)
        self.assertEqual(0, by_type["oos"]["stock"])
        self.assertTrue(by_type["oos"]["override_applied"])
        self.assertIn("SKU-A", render_stock_alerts_markdown(payload["alerts"], as_of="2026-06-16"))


if __name__ == "__main__":
    unittest.main()

