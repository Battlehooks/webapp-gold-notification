"""Trading cost shared by the backtest and the live scoring, in basis points.
Both charge it on each side, once when buying and once when selling, so a round
trip costs twice this. Backfilled candles are close-only, so this constant is
the only friction in the numbers. The value is 2 x 0.2% Indodax taker.
"""
COST_BPS = 40.0
