"""Every interface address a page calls exists on the server.

After a rename on one side only, the page gets "not found" the moment somebody uses it. The comparison is
scripts/patrol/contract_check.py (the patrol runs it too); here it runs with every change.
"""
import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("contract_check", Path(__file__).resolve().parents[2] / "scripts" / "patrol" / "contract_check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

H, OPEN = check.HOLE_MARK, check.OPEN_END


class FrontendAddressTests(unittest.TestCase):
    def test_pages_call_only_addresses_the_server_has(self):
        routes, calls = check.server_routes(), check.called_addresses()
        self.assertGreater(len(calls), 500, "the reader no longer finds the calls in the frontend source")
        missing = [f"{f}:{n} {a.replace(H, '…').replace(OPEN, '…')}" for a, f, n in calls
                   if not any(check.answers(r, a.strip("/").split("/")) for r in routes)]
        self.assertEqual(missing, [], "a page calls an address no interface answers")

    def test_how_a_called_address_is_matched(self):
        route = ["api", "v1", "employees", "*", "files"]
        self.assertTrue(check.answers(route, ["api", "v1", "employees", H, "files"]))        # ${id} for the parameter
        self.assertTrue(check.answers(["api", "v1", "settlements", "employee"], ["api", "v1", "settlements", H]))  # ${kind} for a fixed word
        self.assertFalse(check.answers(route, ["api", "v1", "employees", H, "filez"]))
        self.assertFalse(check.answers(route, ["api", "v1", "employees", H]))               # too short
        self.assertTrue(check.answers(route, ["api", "v1", "employees", OPEN]))            # '/employees/' + id + ...: only the start is known
        self.assertFalse(check.answers(route, ["api", "v1", "employeez", OPEN]))
        self.assertTrue(check.answers(["api", "v1", "files", "**"], ["api", "v1", "files", "a", "b.pdf"]))


if __name__ == "__main__":
    unittest.main()
