"""Trading cost shared by the backtest and the live scoring, in basis points
per round trip. Backfilled candles are close-only, so this constant is the
only friction in the numbers: 2 x 0.2% Indodax taker.
"""
COST_BPS = 40.0
