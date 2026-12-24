"""Private browser bridge boundaries, without Docker or Playwright."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from management import Console


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.console = Console(1, "x" * 32, "world", ["west"], ["run/warehouse/all"])
        self.console.call = Mock(return_value=(200, {}))

    def test_denies_destructive_or_unconfirmed_commands(self):
        source = "source/west"
        stock = "stock/run/warehouse/all"
        change = dict(id="20", expectedRevision=1, ticket={})
        edit = dict(index=0, expectedCut=0, action="Assign")
        for target, action, body, confirmed in [
            (source, "edit", change, False), (source, "edit", dict(change, Ticket=None), True),
            (source, "edit", dict(change, ticket=None), True), (stock, "edit", dict(edit, Action="Delete"), True),
            (stock, "edit", dict(edit, action="Withdraw"), True), (stock, "reset-group", {}, True),
            ("world", "reset", {}, True), (source, "fault", {}, 1), ("source/east", "edit", change, True),
        ]:
            with self.subTest(target=target, action=action):
                status, _ = self.console.dispatch(dict(target=target, action=action, body=body, confirmed=confirmed))
                self.assertEqual(status, 403)
        self.console.call.assert_not_called()

    def test_filters_source_configuration(self):
        source = dict(config=dict(provider="Jira", marker="14", destination="Direct", objectKind="issue",
                                  profile={}, reader="reader1"), attempts=[], history=[], faults={},
                      effects=0, acceptedWrites=0, positions={})
        self.console.call.return_value = (200, {"evidence": source})
        _, data = self.console.dispatch(dict(target="source/west", action="evidence"))
        self.assertEqual(data["provider"], "Jira")
        self.assertFalse({"config", "reader", "profile", "positions"}.intersection(data))


if __name__ == "__main__":
    unittest.main()
