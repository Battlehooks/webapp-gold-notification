"""Simulation-engine tests. In-memory frames only; no network, no DB.

Run from services/market-data:
    python -m unittest discover -s tests -v
"""
import unittest

import pandas as pd

from app import simulation


def _frame(sells, buybacks, source="btc", start="2026-01-01"):
    days = pd.date_range(start, periods=len(sells), freq="D")
    return pd.DataFrame(
        {
            "source": source,
            "sell": sells,
            "buyback": buybacks,
            "fetched_at": days,
        }
    )


class ReplayTests(unittest.TestCase):
    def test_spread_makes_flat_buy_a_loss(self):
        df = _frame([100.0] * 40, [95.0] * 40)
        result = simulation.simulate(df, "btc", horizon_days=7, lookback_days=365)

        # Entries 0..32 are the only ones with a full 7-day exit.
        self.assertEqual(result["buy"]["stats"]["samples"], 33)
        self.assertEqual(result["hold"]["stats"]["samples"], 33)
        self.assertEqual(result["buy"]["stats"]["median"], -5.0)
        self.assertEqual(result["hold"]["stats"]["median"], 0.0)
        self.assertEqual(result["buy"]["stats"]["win_rate"], 0.0)
        self.assertEqual(result["buy"]["windows"][0]["pct"], -5.0)

    def test_rising_prices_use_sell_in_and_buyback_out(self):
        sells = [100.0 + i for i in range(40)]
        buybacks = [98.0 + i for i in range(40)]
        result = simulation.simulate(_frame(sells, buybacks), "btc", 7, 365)

        first = result["buy"]["windows"][0]
        self.assertEqual(first["entry_date"], "2026-01-01")
        self.assertEqual(first["exit_date"], "2026-01-08")
        # 105 received / 100 paid - 1 = +5%.
        self.assertEqual(first["pct"], 5.0)
        # Holding the same window is buyback-to-buyback: 105/98 - 1 = +7.14%.
        self.assertEqual(result["hold"]["windows"][0]["pct"], 7.14)
        self.assertEqual(result["buy"]["stats"]["samples"], 33)

    def test_too_short_history_yields_no_windows_and_a_warning(self):
        df = _frame([100.0] * 5, [95.0] * 5)
        result = simulation.simulate(df, "btc", 30, 365)
        self.assertIsNone(result["buy"]["stats"])
        self.assertEqual(result["buy"]["windows"], [])
        self.assertTrue(any("Needs at least 31 days" in w for w in result["warnings"]))

    def test_missing_source_is_reported_not_raised(self):
        df = _frame([100.0] * 40, [95.0] * 40, source="btc")
        result = simulation.simulate(df, "eth", 7, 365)
        self.assertIsNone(result["current"])
        self.assertIsNone(result["projection"])
        self.assertTrue(any("No price history" in w for w in result["warnings"]))

    def test_a_long_data_gap_is_not_reported_as_a_short_hold(self):
        # 7-day horizon, but the nearest exit is four months later. That is a
        # 4-month hold, so it must not be counted as a 7-day window.
        df = _frame([100.0, 110.0], [100.0, 110.0], start="2026-01-01")
        df.loc[1, "fetched_at"] = pd.Timestamp("2026-05-01")
        result = simulation.simulate(df, "btc", 7, 365)
        self.assertEqual(result["buy"]["windows"], [])
        self.assertIsNone(result["buy"]["stats"])

    def test_a_gappy_series_explains_why_no_windows_were_used(self):
        # Plenty of rows, but every quote is 11 days apart, so a 7-day hold
        # cannot be measured without overshooting. The warning should say so
        # instead of claiming the series is too short.
        days = pd.date_range("2026-01-01", periods=20, freq="11D")
        df = pd.DataFrame(
            {"source": "btc", "sell": [100.0] * 20, "buyback": [100.0] * 20, "fetched_at": days}
        )
        result = simulation.simulate(df, "btc", 7, 365)
        self.assertEqual(result["buy"]["windows"], [])
        self.assertTrue(any("gaps longer" in w for w in result["warnings"]))

    def test_intraday_rows_collapse_to_one_quote_per_day(self):
        rows = []
        for day, sell in zip(
            pd.to_datetime(["2026-01-01 08:00", "2026-01-01 17:00", "2026-01-02 09:00"]),
            [100.0, 110.0, 120.0],
        ):
            rows.append({"source": "btc", "sell": sell, "buyback": sell - 5, "fetched_at": day})
        daily = simulation.daily_quotes(pd.DataFrame(rows), "btc")
        self.assertEqual(len(daily), 2)
        self.assertEqual(daily["sell"].iloc[0], 110.0)


class ProjectionTests(unittest.TestCase):
    def test_fan_and_stats_have_the_requested_shape(self):
        sells = [100.0 + i for i in range(60)]
        buybacks = [98.0 + i * 0.5 for i in range(60)]
        result = simulation.simulate(_frame(sells, buybacks), "btc", 30, 365, paths=500)

        projection = result["projection"]
        self.assertIsNotNone(projection)
        self.assertEqual(projection["paths"], 500)
        self.assertEqual(len(projection["fan"]), 30)
        self.assertEqual(projection["fan"][0]["day"], 1)
        for point in projection["fan"]:
            self.assertLessEqual(point["p10"], point["median"])
            self.assertLessEqual(point["median"], point["p90"])
        for key in ("min", "p10", "p25", "median", "p75", "p90", "max"):
            self.assertIn(key, projection["buy"])
            self.assertIn(key, projection["hold"])

    def test_projection_is_reproducible_for_the_same_request(self):
        sells = [100.0 + i for i in range(60)]
        buybacks = [98.0 + i * 0.5 for i in range(60)]
        df = _frame(sells, buybacks)
        first = simulation.simulate(df, "btc", 30, 365, paths=200)["projection"]
        second = simulation.simulate(df, "btc", 30, 365, paths=200)["projection"]
        self.assertEqual(first, second)

    def test_flat_prices_project_the_spread_only(self):
        df = _frame([100.0] * 40, [95.0] * 40)
        projection = simulation.simulate(df, "btc", 7, 365, paths=200)["projection"]
        # No daily moves: buying still costs the 5% spread, holding is flat.
        self.assertEqual(projection["buy"]["median"], -5.0)
        self.assertEqual(projection["hold"]["median"], 0.0)

    def test_too_little_history_has_no_projection(self):
        df = _frame([100.0] * 5, [95.0] * 5)
        result = simulation.simulate(df, "btc", 7, 365)
        self.assertIsNone(result["projection"])
        self.assertTrue(any("forward projection" in w for w in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
