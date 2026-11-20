"""An address under /api/ that no interface answers gets 404, a page address still gets the app."""
import unittest

from backend.main import catch_all


class UnknownApiAddressTests(unittest.TestCase):
    def test_an_unknown_interface_is_not_found(self):
        for path in ("api", "api/v1/nope", "api/v1/clock/nope/deeper"):
            answer = catch_all(path)
            self.assertEqual(answer.status_code, 404, path)
            self.assertEqual(answer.body, b'{"detail":"Not Found"}')

    def test_a_page_address_still_gets_the_app(self):
        # '/apiary' is a page address like any other: only the /api/ tree is the interface
        for path in ("", "employees", "apiary", "onboarding-docs"):
            self.assertEqual(catch_all(path).status_code, 200, path)


if __name__ == "__main__":
    unittest.main()
