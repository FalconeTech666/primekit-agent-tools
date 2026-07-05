import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PRIMEKIT = ROOT / "primekit"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class PrimeKitPlanTests(unittest.TestCase):
    def test_contracts_are_valid_json_objects(self):
        for path in (PRIMEKIT / "contracts").glob("*.json"):
            with self.subTest(path=path.name):
                self.assertIsInstance(load_json(path), dict)

    def test_catalog_tools_are_unique_free_and_local(self):
        catalog = load_json(PRIMEKIT / "catalog.json")
        tools = catalog["tools"]
        ids = [tool["id"] for tool in tools]
        self.assertEqual(len(ids), len(set(ids)))
        for tool in tools:
            self.assertTrue(tool["free_local_only"])
            self.assertFalse(tool["external_action_allowed"])
            self.assertIn(tool["priority"], {"P1", "P2", "P3"})
            self.assertIn(tool["wave"], {1, 2, 3})
            self.assertIn(tool["complexity"], {1, 2, 3, 4, 5})

    def test_catalog_owners_are_active_specialists(self):
        registry = load_json(ROOT / "iron_horde" / "registry.json")
        active_specialists = {
            agent["id"]
            for agent in registry["agents"]
            if agent["id"] != registry["commander"] and agent["status"] == "active"
        }
        catalog = load_json(PRIMEKIT / "catalog.json")
        for tool in catalog["tools"]:
            with self.subTest(tool=tool["id"]):
                self.assertIn(tool["owner_agent"], active_specialists)

    def test_backlog_dependencies_exist_and_are_acyclic(self):
        backlog = load_json(PRIMEKIT / "backlog.json")["items"]
        by_id = {item["id"]: item for item in backlog}
        self.assertEqual(len(backlog), len(by_id))
        for item in backlog:
            for dependency in item["dependencies"]:
                self.assertIn(dependency, by_id)

        visiting = set()
        visited = set()

        def visit(item_id):
            if item_id in visiting:
                self.fail(f"Circular dependency at {item_id}")
            if item_id in visited:
                return
            visiting.add(item_id)
            for dependency in by_id[item_id]["dependencies"]:
                visit(dependency)
            visiting.remove(item_id)
            visited.add(item_id)

        for item_id in by_id:
            visit(item_id)

    def test_wave_one_has_measurable_acceptance(self):
        backlog = load_json(PRIMEKIT / "backlog.json")["items"]
        wave_one = [item for item in backlog if item["wave"] == 1]
        self.assertGreaterEqual(len(wave_one), 6)
        for item in wave_one:
            self.assertTrue(item["outputs"])
            self.assertGreaterEqual(len(item["acceptance"]), 3)


if __name__ == "__main__":
    unittest.main()

