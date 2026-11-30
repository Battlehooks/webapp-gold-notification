"""Rule-signal and registry tests. stdlib unittest only; no network calls.

Run from services/market-data:
    python -m unittest discover -s tests -v
"""
import unittest

import pandas as pd

from app import fetchers_crypto, signals


def _stats(**overrides) -> dict:
    base = {
        "pct_rank_30d": None,
        "price_vs_avg30_pct": None,
        "rsi_14": None,
        "rsi_14_delta_7d": None,
        "days_of_data": 30,
    }
    base.update(overrides)
    return base


class PerSourceThresholdTests(unittest.TestCase):
    def test_usdt_band_is_tighter_than_default(self):
        # -1.5% is inside the default +-3% band but outside usdt's +-1%.
        s = _stats(pct_rank_30d=20, price_vs_avg30_pct=-1.5, rsi_14=50)
        usdt = signals.compute_rule_signal(dict(s), "usdt")
        self.assertEqual(usdt["signal"], "BUY")
        # Two votes fired: percentile rank and price vs average.
        self.assertEqual(len(usdt["signal_reasons"]), 2)
        for source in ("btc", None):
            with self.subTest(source=source):
                result = signals.compute_rule_signal(dict(s), source)
                self.assertEqual(result["signal"], "WAIT")
                # Only the percentile-rank vote fired; the price vote did not.
                self.assertEqual(len(result["signal_reasons"]), 1)

    def test_btc_and_usdt_both_vote_at_minus_3_5(self):
        s = _stats(pct_rank_30d=20, price_vs_avg30_pct=-3.5, rsi_14=50)
        for source in ("usdt", "btc"):
            with self.subTest(source=source):
                result = signals.compute_rule_signal(dict(s), source)
                self.assertEqual(result["signal"], "BUY")

    def test_default_behaviour_unchanged_for_sell(self):
        s = _stats(pct_rank_30d=80, price_vs_avg30_pct=3.0)
        for source in ("btc", None):
            with self.subTest(source=source):
                result = signals.compute_rule_signal(dict(s), source)
                self.assertEqual(result["signal"], "SELL")

    def test_fewer_than_two_indicators_is_wait_for_usdt_too(self):
        s = _stats(pct_rank_30d=None, price_vs_avg30_pct=None, rsi_14=50, days_of_data=10)
        for source in ("usdt", "btc"):
            with self.subTest(source=source):
                result = signals.compute_rule_signal(dict(s), source)
                self.assertEqual(result["signal"], "WAIT")
                self.assertEqual(len(result["signal_reasons"]), 1)
                self.assertIn("only 10 day(s) of history", result["signal_reasons"][0])


class MomentumGateTests(unittest.TestCase):
    """Momentum only gates BUY: a cheap asset whose RSI is still dropping is
    a downtrend, not a dip. SELL stays on the original three votes."""

    CHEAP = dict(pct_rank_30d=20, price_vs_avg30_pct=-3.5, rsi_14=35)

    def test_falling_momentum_withholds_buy(self):
        result = signals.compute_rule_signal({**_stats(**self.CHEAP), "rsi_14_delta_7d": -8})
        self.assertEqual(result["signal"], "WAIT")
        self.assertTrue(any("momentum still falling" in r for r in result["signal_reasons"]))
        self.assertTrue(any("BUY withheld" in r for r in result["signal_reasons"]))

    def test_rising_momentum_confirms_buy(self):
        result = signals.compute_rule_signal({**_stats(**self.CHEAP), "rsi_14_delta_7d": 8})
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(any("momentum turning up" in r for r in result["signal_reasons"]))

    def test_flat_momentum_does_not_block_buy(self):
        result = signals.compute_rule_signal({**_stats(**self.CHEAP), "rsi_14_delta_7d": 0})
        self.assertEqual(result["signal"], "BUY")

    def test_missing_momentum_history_does_not_block_buy(self):
        result = signals.compute_rule_signal(_stats(**self.CHEAP))
        self.assertEqual(result["signal"], "BUY")

    def test_sell_is_unaffected_by_rising_momentum(self):
        s = _stats(pct_rank_30d=80, price_vs_avg30_pct=3.0, rsi_14=75, rsi_14_delta_7d=8)
        self.assertEqual(signals.compute_rule_signal(s)["signal"], "SELL")

    def test_cheap_dip_in_downtrend_is_wait_not_buy(self):
        # The live BTC case that prompted this: cheap on both 30d measures,
        # RSI not yet oversold, but RSI still falling.
        s = _stats(pct_rank_30d=10.2, price_vs_avg30_pct=-10.17, rsi_14=34.8, rsi_14_delta_7d=-7.0)
        self.assertEqual(signals.compute_rule_signal(s)["signal"], "WAIT")

    def test_saturated_rsi_in_downtrend_withholds_buy(self):
        # RSI pinned near the floor makes the 7-day change read flat even while
        # the decline continues. In a confirmed downtrend that is still falling.
        s = {**_stats(**self.CHEAP), "rsi_14": 24, "rsi_14_delta_7d": 0.0, "trend": "down"}
        result = signals.compute_rule_signal(s)
        self.assertEqual(result["signal"], "WAIT")
        self.assertTrue(any("pinned" in r for r in result["signal_reasons"]))

    def test_saturated_rsi_outside_a_downtrend_does_not_block(self):
        s = {**_stats(**self.CHEAP), "rsi_14": 24, "rsi_14_delta_7d": 0.0, "trend": "flat"}
        self.assertEqual(signals.compute_rule_signal(s)["signal"], "BUY")


class BearMarketLockTests(unittest.TestCase):
    """A cheap reading below a falling 200-day average is a confirmed bear
    market, not a dip: BUY is withheld. Below a *rising* 200-day average is a
    pullback and stays eligible."""

    CHEAP = dict(pct_rank_30d=20, price_vs_avg30_pct=-3.5, rsi_14=35, rsi_14_delta_7d=0)

    def test_below_falling_200d_withholds_buy(self):
        result = signals.compute_rule_signal({**_stats(**self.CHEAP), "long_trend": "down"})
        self.assertEqual(result["signal"], "WAIT")
        self.assertTrue(any("200-day average" in r for r in result["signal_reasons"]))

    def test_below_rising_200d_allows_buy(self):
        result = signals.compute_rule_signal(
            {**_stats(**self.CHEAP), "trend": "down", "long_trend": "up"}
        )
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(any("pullback" in r for r in result["signal_reasons"]))

    def test_unknown_long_term_trend_does_not_block(self):
        result = signals.compute_rule_signal(_stats(**self.CHEAP))
        self.assertEqual(result["signal"], "BUY")

    def test_flat_long_term_trend_does_not_block(self):
        result = signals.compute_rule_signal({**_stats(**self.CHEAP), "long_trend": "flat"})
        self.assertEqual(result["signal"], "BUY")

    def test_bear_market_and_falling_momentum_both_reported(self):
        result = signals.compute_rule_signal(
            {**_stats(**self.CHEAP), "rsi_14_delta_7d": -8, "long_trend": "down"}
        )
        self.assertEqual(result["signal"], "WAIT")
        reasons = result["signal_reasons"]
        self.assertTrue(any("momentum is still falling" in r for r in reasons))
        self.assertTrue(any("200-day average" in r for r in reasons))

    def test_sell_is_unaffected_by_bear_regime(self):
        s = _stats(pct_rank_30d=80, price_vs_avg30_pct=3.0, rsi_14=75, long_trend="down")
        self.assertEqual(signals.compute_rule_signal(s)["signal"], "SELL")


class ComputeStatsTests(unittest.TestCase):
    """In-memory frame through compute_stats: checks the per-source band is
    applied via the groupby key, with identical price data for both sources."""

    def test_usdt_band_applies_through_compute_stats(self):
        days = pd.date_range("2026-10-01", periods=30, freq="D")
        # The 1.2% drop happened eight days ago, so both the latest RSI and the
        # RSI seven days ago are near zero and the momentum gate stays out of
        # this band test.
        sells = [18000.0] * 22 + [17700.0] * 8
        rows = [
            {"source": src, "sell": sell, "buyback": sell, "fetched_at": ts}
            for src in ("usdt", "btc")
            for ts, sell in zip(days, sells)
        ]
        stats = signals.compute_stats(pd.DataFrame(rows))

        usdt_reasons = stats["usdt"]["signal_reasons"]
        btc_reasons = stats["btc"]["signal_reasons"]
        self.assertTrue(any("below its 30d average" in r for r in usdt_reasons), usdt_reasons)
        self.assertFalse(any("below its 30d average" in r for r in btc_reasons), btc_reasons)
        self.assertEqual(stats["usdt"]["signal"], "BUY")


class MomentumStatsTests(unittest.TestCase):
    def test_momentum_fields_come_from_the_last_seven_days(self):
        days = pd.date_range("2026-10-01", periods=30, freq="D")
        down_then_up = [100 - i for i in range(20)] + [81, 83, 85, 87, 89, 91, 93, 95, 97, 99]
        rows = [
            {"source": "btc", "sell": p, "buyback": p, "fetched_at": ts}
            for ts, p in zip(days, down_then_up)
        ]
        s = signals.compute_stats(pd.DataFrame(rows))["btc"]
        self.assertIsNotNone(s["rsi_14_delta_7d"])
        self.assertGreater(s["rsi_14_delta_7d"], signals.MOMENTUM_RSI_DELTA_THRESHOLD)
        self.assertEqual(s["momentum"], "rising")

    def test_short_history_has_no_momentum(self):
        days = pd.date_range("2026-10-01", periods=10, freq="D")
        rows = [
            {"source": "btc", "sell": 100 + i, "buyback": 100 + i, "fetched_at": ts}
            for i, ts in enumerate(days)
        ]
        s = signals.compute_stats(pd.DataFrame(rows))["btc"]
        self.assertIsNone(s["rsi_14_delta_7d"])
        self.assertIsNone(s["momentum"])


class FeatureStatsTests(unittest.TestCase):
    """Trend, momentum and volatility features added for context. They must be
    None rather than wrong when there is not enough history."""

    @staticmethod
    def _frame(prices, start="2026-05-01"):
        days = pd.date_range(start, periods=len(prices), freq="D")
        return pd.DataFrame(
            [
                {"source": "btc", "sell": p, "buyback": p, "fetched_at": ts}
                for ts, p in zip(days, prices)
            ]
        )

    def test_rising_series_reports_uptrend_and_features(self):
        s = signals.compute_stats(self._frame([100 + i for i in range(130)]))["btc"]
        self.assertEqual(s["trend"], "up")
        self.assertIsNotNone(s["sma_20"])
        self.assertIsNotNone(s["sma_50"])
        self.assertGreater(s["price_vs_sma50_pct"], 0)
        self.assertGreater(s["sma50_slope_pct"], 0)
        self.assertIsNotNone(s["macd_hist_pct"])
        self.assertIsNotNone(s["atr_pct_14"])
        self.assertIsNotNone(s["volatility_20d_pct"])
        self.assertIsNotNone(s["pct_change_14d"])

    def test_falling_series_reports_downtrend(self):
        s = signals.compute_stats(self._frame([400 - i for i in range(130)]))["btc"]
        self.assertEqual(s["trend"], "down")
        self.assertLess(s["price_vs_sma50_pct"], 0)
        self.assertLess(s["sma50_slope_pct"], 0)

    def test_thirty_day_stats_stay_pinned_to_the_last_30(self):
        # 90 old days at 500 plus 30 recent days at 1000..1029. If the 30d
        # stats accidentally used the whole 120-day frame, min would be 500.
        prices = [500.0] * 90 + [1000.0 + i for i in range(30)]
        s = signals.compute_stats(self._frame(prices))["btc"]
        self.assertEqual(s["days_of_data"], 120)
        self.assertEqual(s["min_30d"], 1000.0)
        self.assertEqual(s["max_30d"], 1029.0)

    def test_short_history_has_no_trend_features(self):
        s = signals.compute_stats(self._frame([100 + i for i in range(10)]))["btc"]
        for field in (
            "sma_20",
            "sma_50",
            "price_vs_sma50_pct",
            "sma50_slope_pct",
            "trend",
            "sma_200",
            "price_vs_sma200_pct",
            "sma200_slope_pct",
            "long_trend",
            "macd_hist_pct",
            "atr_pct_14",
        ):
            with self.subTest(field=field):
                self.assertIsNone(s[field])

    def test_long_term_regime_follows_the_200d_average(self):
        rising = signals.compute_stats(self._frame([100 + i for i in range(260)]))["btc"]
        self.assertEqual(rising["long_trend"], "up")
        self.assertIsNotNone(rising["sma_200"])
        self.assertGreater(rising["price_vs_sma200_pct"], 0)
        self.assertGreater(rising["sma200_slope_pct"], 0)

        falling = signals.compute_stats(self._frame([400 - i for i in range(260)]))["btc"]
        self.assertEqual(falling["long_trend"], "down")
        self.assertLess(falling["price_vs_sma200_pct"], 0)
        self.assertLess(falling["sma200_slope_pct"], 0)

    def test_200d_needs_full_history_and_the_slope_window(self):
        # 219 closes is enough for a 200-day mean but not for a 20-day slope of
        # that mean, so the regime stays unknown rather than guessed.
        s = signals.compute_stats(self._frame([100 + i for i in range(219)]))["btc"]
        self.assertIsNotNone(s["sma_200"])
        self.assertIsNone(s["sma200_slope_pct"])
        self.assertIsNone(s["long_trend"])

    def test_trend_context_appears_in_reasons_without_voting(self):
        cheap = dict(
            pct_rank_30d=20,
            price_vs_avg30_pct=-3.5,
            rsi_14=35,
            rsi_14_delta_7d=0,
            days_of_data=130,
        )
        up = signals.compute_rule_signal({**cheap, "trend": "up"})
        down = signals.compute_rule_signal({**cheap, "trend": "down"})
        self.assertEqual(up["signal"], "BUY")
        self.assertEqual(down["signal"], "BUY")
        self.assertTrue(any("uptrend" in r for r in up["signal_reasons"]))
        self.assertTrue(any("counter-trend bounce" in r for r in down["signal_reasons"]))


class RegistryTests(unittest.TestCase):
    def test_fx_group_contains_usdt(self):
        self.assertIn("fx", signals.GROUPS)
        self.assertEqual(signals.GROUPS["fx"]["sources"], ["usdt"])

    def test_usdt_is_meta_but_not_in_crypto(self):
        self.assertIn("usdt", signals.SOURCE_META)
        self.assertNotIn("usdt", signals.GROUPS["crypto"]["sources"])

    def test_usdt_fetcher_and_pair_registered(self):
        self.assertIn("usdt", fetchers_crypto.FETCHERS)
        self.assertEqual(fetchers_crypto.PAIRS["usdt"], "usdtidr")


if __name__ == "__main__":
    unittest.main()
