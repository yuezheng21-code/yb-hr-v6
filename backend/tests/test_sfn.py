"""§ 3b EStG: the paid shift bonus is split into tax-free / contribution-free / taxable — pay itself unchanged."""
import unittest
from datetime import date
from types import SimpleNamespace

from backend.services.settlement_calc import calc_settlement, calc_shift_bonus_rate
from backend.services.sfn import split_bonus, summarize
from backend.services.finance_exports import lodas_ascii

NO_HOLIDAYS = lambda y: set()  # noqa: E731


def row(day, start, end, rate=15.0, hours=None, holiday=False, settlement="hourly", pieces=0, piece_rate=0.0):
    from backend.services.settlement_calc import compute_hours
    hours = compute_hours(start, end) if hours is None else hours
    r = calc_shift_bonus_rate(day, start, end, is_holiday=holiday)
    amounts = calc_settlement(settlement, hours, rate, pieces=pieces, piece_rate=piece_rate, shift_bonus_rate=r)
    return SimpleNamespace(work_date=day, start_time=start, end_time=end, hours=hours, settlement_type=settlement, **amounts)


class SfnTests(unittest.TestCase):
    def test_weekday_night_is_fully_free(self):
        t = row(date(2026, 10, 14), "22:00", "06:00")  # Wednesday night, 8 h × 15 € × 25 % = 30 €
        s = split_bonus(t, NO_HOLIDAYS)
        self.assertEqual((s["bonus"], s["tax_free"], s["sv_free"], s["taxable"]), (30.0, 30.0, 30.0, 0.0))
        self.assertEqual(s["hours"]["night"], 8.0)

    def test_saturday_bonus_is_taxable_but_saturday_night_part_free(self):
        t = row(date(2026, 10, 17), "14:00", "23:00")  # Saturday 9 h: 50 % all shift, + 25 % for 22–23
        s = split_bonus(t, NO_HOLIDAYS)
        self.assertEqual(s["bonus"], round(15 * 9 * 0.5 + 15 * 0.25, 2))
        self.assertEqual(s["tax_free"], 3.75)  # only the night hour
        self.assertEqual(s["taxable"], round(s["bonus"] - 3.75, 2))
        self.assertGreater(s["hours"]["saturday"], 8.9)
        self.assertEqual(s["hours"]["night_unpaid_20_22"], 2.0)

    def test_sunday_and_holiday(self):
        sunday = split_bonus(row(date(2026, 10, 18), "08:00", "16:00"), NO_HOLIDAYS)
        self.assertEqual((sunday["tax_free"], sunday["taxable"]), (60.0, 0.0))
        hol = split_bonus(row(date(2026, 10, 3), "08:00", "16:00", holiday=True), lambda y: {date(2026, 10, 3)})
        self.assertEqual((hol["bonus"], hol["tax_free"]), (120.0, 120.0))  # 100 % paid ≤ 125 % cap

    def test_base_above_25_is_tax_free_but_not_contribution_free(self):
        s = split_bonus(row(date(2026, 10, 18), "08:00", "16:00", rate=40.0), NO_HOLIDAYS)
        self.assertEqual((s["tax_free"], s["sv_free"]), (160.0, 100.0))  # 8 × 50 % × 40 / × 25

    def test_no_times_no_proof(self):
        t = row(date(2026, 10, 18), "08:00", "16:00")
        t.start_time = t.end_time = None
        s = split_bonus(t, NO_HOLIDAYS)
        self.assertEqual((s["tax_free"], s["taxable"], s["proof"]), (0.0, 60.0, False))
        self.assertEqual(summarize([t])["unproven"], 60.0)

    def test_lodas_without_wage_types_keeps_everything_taxable(self):
        rows = [{"pnr": "1", "hours": 8, "piece": 0, "bonus": 5, "sfn_free": 30, "sfn_sv": 0, "deduction": 0}]
        plain = lodas_ascii({"lodas_la_hours": "100", "lodas_la_bonus": "300"}, "2026-10", rows).decode("cp1252")
        self.assertIn(";300;4;35,00;", plain)
        split = lodas_ascii({"lodas_la_hours": "100", "lodas_la_bonus": "300", "lodas_la_sfn_free": "320", "lodas_la_sfn_sv": "321"},
                            "2026-10", rows).decode("cp1252")
        self.assertIn(";300;4;5,00;", split)
        self.assertIn(";320;4;30,00;", split)


if __name__ == "__main__":
    unittest.main()
