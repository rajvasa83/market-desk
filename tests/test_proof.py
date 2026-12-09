import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["MARKET_DESK_DATA"] = tempfile.mkdtemp(prefix="desk-test-")   # BEFORE any desk import: never the real database
os.environ["MARKET_DESK_OFFLINE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import core, proof  # noqa: E402
from test_desk import Base  # noqa: E402

assert "desk-test-" in str(core.DATA), "tests must use a temporary database"


class Numbers(unittest.TestCase):
    def test_wilson_matches_known_values_and_shows_small_samples_are_wide(self):
        low, high = proof.wilson(3, 10)
        self.assertAlmostEqual(low, 10.8, places=1)
        self.assertAlmostEqual(high, 60.3, places=1)
        small, big = proof.wilson(7, 10), proof.wilson(700, 1000)
        self.assertGreater(small[1] - small[0], 5 * (big[1] - big[0]))
        self.assertEqual(proof.wilson(0, 0), (None, None))

    def test_t_stat_and_p_value(self):
        t = proof.t_stat([1.0, 2.0, 3.0, 2.0, 2.0, 1.5, 2.5, 2.0])
        self.assertGreater(t, 5)
        self.assertLess(proof.p_value(t), 0.01)
        self.assertGreater(proof.p_value(proof.t_stat([-1, 1, -1, 1, -1, 1])), 0.4)
        self.assertIsNone(proof.t_stat([1.0]))

    def test_bootstrap_interval_contains_the_mean_and_is_repeatable(self):
        r = [1.0, -0.5, 2.0, 0.5, -1.0, 1.5, 0.2, 0.8, -0.3, 1.1, 0.4, 0.9]
        low, high = proof.bootstrap_mean_ci(r)
        self.assertLess(low, sum(r) / len(r))
        self.assertGreater(high, sum(r) / len(r))
        self.assertEqual(proof.bootstrap_mean_ci(r), (low, high))
        self.assertIsNone(proof.bootstrap_mean_ci([1.0, 2.0]))

    def test_multiple_testing_keeps_only_the_clearest(self):
        survivors = proof.benjamini_hochberg({"a": 0.001, "b": 0.02, "c": 0.04, "d": 0.5, "e": 0.9})
        self.assertEqual(survivors, {"a", "b"})   # with 5 tried, 0.04 is not enough
        self.assertEqual(proof.benjamini_hochberg({"x": 0.04}), {"x"})

    def trades(self, returns):
        return [("AAA", f"2026-01-{i + 1:02d}", r) for i, r in enumerate(returns)]

    def test_verdicts(self):
        few = proof.stats(self.trades([1.0] * 10))
        self.assertEqual(proof.verdict(few, True, 0.01)[0], "Too few trades")
        loser = proof.stats(self.trades([-0.5, 0.2] * 20))
        self.assertEqual(proof.verdict(loser, True, 0.01)[0], "Loses money")
        good = proof.stats(self.trades([0.8, 1.2, 0.5, 1.0, -0.2, 0.9] * 8), extra_cost=0.3)
        self.assertEqual(proof.verdict(good, True, 0.01)[0], "Proven edge")
        self.assertEqual(proof.verdict(good, False, 0.01)[0], "Promising")   # fails the multiple-testing check
        self.assertIn("random entry", proof.verdict(good, True, 0.4)[1])

    def test_costs_doubling_can_turn_a_winner_into_a_loser(self):
        s = proof.stats(self.trades([0.4, 0.5, 0.3, 0.6, 0.2] * 8), extra_cost=0.5)
        self.assertLess(s["stress_avg_pct"], 0)
        self.assertIn("costs double", proof.verdict(s, True, 0.01)[1])


class Run(Base):
    def test_run_judges_rules_including_ones_with_no_trades(self):
        from unittest import mock
        from desk import scanner
        sink = {"P06": [("AAA", f"2026-01-{i + 1:02d}", 1.0 + (i % 3) * 0.1) for i in range(31)], "P07": []}
        def fake(ids, now, stocks=None, trade_sink=None, placebo=0, seed=7):
            trade_sink.update(sink)
            trade_sink["_placebo"] = {"P06": [0.1, 0.2, 0.0, -0.1] * 10}
            return []
        with mock.patch.object(scanner, "backtest", side_effect=fake), mock.patch.object(proof, "ensure_history", return_value=0), \
                mock.patch.object(proof, "liquid_stocks", return_value=[]):
            summary = proof.run(placebo=40)
        saved = proof.saved()
        self.assertEqual(saved["P06"]["verdict"], "Proven edge")
        self.assertEqual(saved["P07"]["verdict"], "No trades")
        self.assertEqual(summary["rules_tested"], 2)


class Forecasts(Base):
    def add(self, confidence, status, n=1):
        for _ in range(n):
            core.insert("predictions", ts=time.time(), symbol="GOLD", op="above", level=1.0, due="2026-12-01",
                        confidence=confidence, reason="x", status=status)

    def test_nothing_scored_yet(self):
        self.assertEqual(proof.forecast_report()["n"], 0)

    def test_brier_skill_and_calibration_bands(self):
        self.add(0.9, "right", 8)
        self.add(0.9, "wrong", 2)
        self.add(0.6, "right", 3)
        self.add(0.6, "wrong", 3)
        report = proof.forecast_report()
        self.assertEqual(report["n"], 16)
        bands = {b["claimed"]: b for b in report["bands"]}
        self.assertEqual(bands["80-99%"]["came_true_pct"], 80)
        self.assertEqual(bands["50-65%"]["came_true_pct"], 50)
        self.assertGreater(report["brier"], 0)
        self.assertIn("too few", report["note"])
        self.assertLess(abs(report["believable_hit_pct"] - 50), abs(report["hit_pct"] - 50))   # pulled toward 50% until proven


if __name__ == "__main__":
    unittest.main()
