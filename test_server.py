import itertools
import unittest
from server import Rung, CheckScan, verify_scenario, draft_ladder, review_il, simulate_il, diff_il


class Offline(unittest.TestCase):
    def test_parallel_truth_table(self):
        draft = draft_ladder([Rung(branches=[["X0", "!X1"], ["X2", "X3"], ["!X4"]], coil="Y0")])
        il = draft["instruction_list"]
        self.assertEqual(il, "LD X0\nANI X1\nLD X2\nAND X3\nORB\nORI X4\nOUT Y0")
        points = list(itertools.product((False, True), repeat=5))
        frames = [{f"X{i}": v for i, v in enumerate(p)} for p in points]
        observed = [r["coils"]["Y0"] for r in simulate_il(il, frames)["trace"]]
        self.assertEqual(observed, [(a and not b) or (c and d) or not e for a, b, c, d, e in points])

    def test_scan_order_and_missing_input(self):
        il = "LD X0\nOUT M0\nLD M0\nOUT Y0"
        t = simulate_il(il, [{"X0": True}, {}, {"X0": False}])["trace"]
        self.assertEqual([v["coils"]["Y0"] for v in t], [True, True, False])

    def test_previous_scan(self):
        il = "LD M0\nOUT Y0\nLD X0\nOUT M0"
        t = simulate_il(il, [{"X0": True}, {}])["trace"]
        self.assertEqual([v["coils"]["Y0"] for v in t], [False, True])

    def test_diagnostics(self):
        for il in [
            "LD X8\nOUT M0",
            "LD X0\nOUT X1",
            "LD X0\nLD X1\nOUT Y0",
            "LD X0\nORB\nOUT Y0",
            "LD X0",
            "LD X0\nTMR T0 K10",
        ]:
            with self.subTest(il=il):
                self.assertFalse(review_il(il)["ok"])
        duplicate = review_il("LD X0\nOUT M00\nLD X1\nOUT M0")
        self.assertFalse(duplicate["ok"])
        self.assertEqual(len(duplicate["warnings"]), 1)

    def test_duplicate_draft(self):
        with self.assertRaises(ValueError):
            draft_ladder([Rung(branches=[["X0"]], coil="Y0")] * 2)

    def test_diff(self):
        norm = diff_il("ld X00\nout y0 ;demo", "LD X0\nOUT Y0")
        self.assertTrue(norm["changed"])
        self.assertFalse(diff_il("ld X00\nout y0 ;demo", "LD X0\nOUT Y0", compare_comments=False)["changed"])
        self.assertIn("+LDI X0", diff_il("LD X0\nOUT Y0", "LDI X0\nOUT Y0")["diff"])

    def test_input_only(self):
        with self.assertRaises(ValueError):
            simulate_il("LD X0\nOUT Y0", [{"Y0": True}])

    def test_timer_reset_and_restart(self):
        il = "LD X0\nTMR T0 K2 K100\nLD T0\nOUT M0"
        scans = [{"X0": True}, {}, {"X0": False}, {"X0": True}, {}, {}]
        result = simulate_il(il, scans, scan_ms=100)["trace"]
        self.assertEqual([v["coils"]["M0"] for v in result], [False] * 5 + [True])

    def test_set_reset_scan_priority(self):
        il = "LD X0\nSET M0\nLD X1\nRST M0"
        self.assertTrue(review_il(il)["ok"])
        scans = [{"X0": True}, {"X0": False}, {"X0": True, "X1": True}]
        result = simulate_il(il, scans)["trace"]
        self.assertEqual([v["coils"]["M0"] for v in result], [True, True, False])
        self.assertFalse(review_il(il + "\nLD X2\nOUT M0")["ok"])

    def test_timer_restrictions(self):
        for bad in ("TMR T0 K0 K100", "TMR T0 K1 K2", "TMR T0 X0 K10", "TMR M0 K1 K10", "TMR T0 K32768 K10"):
            self.assertFalse(review_il("LD X0\n" + bad)["ok"])

    def test_failed_assertion(self):
        il = "LD X0\nOUT M0"
        result = verify_scenario(il, [CheckScan(inputs={"X0": False}, expect={"M0": True})])
        self.assertFalse(result["passed"])
        self.assertEqual(result["mismatches"][0]["scan"], 1)


if __name__ == "__main__":
    unittest.main()
