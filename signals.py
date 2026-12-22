"""Signal maths for the Archipelago Steady Momentum Desk.

The race is scored by MPPM at gamma = 10 over two 12-hour splits.
That measure punishes variance far harder than it rewards a single
large win: a +0.2% split followed by a -0.2% split scores below
cash, while two steady +0.1% splits score near the top of the
field.  Every choice in this module follows from that arithmetic:

* exposure is a basket (BTC / ETH / SOL), never one coin;
* each asset is sized by a trend score, not by conviction theatre;
* target weights are small (the whole book is roughly a fifth of
  equity at full signal) so a normal 12-hour crypto move maps to a
  split return of a few tenths of a percent, not several percent;
* a falling trend takes the weight to zero instead of averaging
  down, because the gamma-10 penalty for riding a drawdown through
  a split boundary dwarfs the rebound it might catch.

All functions are pure: candles in, numbers out.  The live bot in
``bot.py`` owns every network call and every order.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Base (full-signal) portfolio weights, as a share of equity.
BASE_WEIGHTS = {
    "BTC-USD": 0.085,
    "ETH-USD": 0.065,
    "SOL-USD": 0.050,
}

# Hard cap on total long exposure even if every signal maxes out.
MAX_TOTAL_WEIGHT = 0.22

# A single rebalance tranche never exceeds this share of equity, so
# the book is built and unwound in slices rather than one print.
MAX_TRANCHE_WEIGHT = 0.045

# Ignore rebalances smaller than this share of equity; churn costs
# fees and adds variance without moving the split return.
MIN_TRADE_WEIGHT = 0.006


@dataclass
class TrendReading:
    """One asset's trend state, distilled from its candle closes."""

    symbol: str
    last: float
    ema_fast: float
    ema_slow: float
    momentum_1h: float
    momentum_4h: float
    volatility_1h: float
    score: float  # -1 (hard down) .. +1 (hard up)


def ema(values: list[float], period: int) -> float:
    """Exponential moving average of the tail of ``values``."""
    if not values:
        return 0.0
    if len(values) <= period:
        return sum(values) / len(values)
    k = 2.0 / (period + 1.0)
    acc = sum(values[:period]) / period
    for value in values[period:]:
        acc = value * k + acc * (1.0 - k)
    return acc


def pct_change(values: list[float], lookback: int) -> float:
    """Fractional change versus ``lookback`` bars ago (0 if unknown)."""
    if len(values) <= lookback or values[-1 - lookback] == 0:
        return 0.0
    return values[-1] / values[-1 - lookback] - 1.0


def realised_volatility(values: list[float], lookback: int) -> float:
    """Stdev of per-bar log returns over the last ``lookback`` bars."""
    if len(values) < 3:
        return 0.0
    window = values[-(lookback + 1):]
    rets = [
        math.log(window[i] / window[i - 1])
        for i in range(1, len(window))
        if window[i - 1] > 0 and window[i] > 0
    ]
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var)


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def read_trend(symbol: str, closes: list[float]) -> TrendReading:
    """Distil 5-minute closes into a -1..+1 trend score.

    Three votes, weighted toward the slower one because the split
    is 12 hours long and 5-minute noise is mostly variance the
    scorer will punish:
      * EMA(12) vs EMA(48) separation  (1h vs 4h trend)   weight 0.45
      * 4-hour momentum, saturating at +/-1.5%            weight 0.35
      * 1-hour momentum, saturating at +/-0.8%            weight 0.20
    A volatility brake then shrinks the score when the last hour
    has been unusually violent for crypto spot.
    """
    if not closes:
        return TrendReading(symbol, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    last = closes[-1]
    fast = ema(closes, 12)
    slow = ema(closes, 48)
    mom_1h = pct_change(closes, 12)
    mom_4h = pct_change(closes, 48)
    vol_1h = realised_volatility(closes, 12)

    ema_vote = clamp((fast / slow - 1.0) / 0.004, -1.0, 1.0) if slow else 0.0
    mom4_vote = clamp(mom_4h / 0.015, -1.0, 1.0)
    mom1_vote = clamp(mom_1h / 0.008, -1.0, 1.0)
    score = 0.45 * ema_vote + 0.35 * mom4_vote + 0.20 * mom1_vote

    # Volatility brake: 5-minute stdev above ~0.35% is a storm;
    # halve the score there, scaling in from 0.20%.
    if vol_1h > 0.0020:
        brake = clamp(1.0 - (vol_1h - 0.0020) / 0.0030, 0.45, 1.0)
        score *= brake
    return TrendReading(symbol, last, fast, slow, mom_1h, mom_4h, vol_1h, score)


def target_weight(reading: TrendReading) -> float:
    """Map a trend score to a target portfolio weight.

    Long-only spot book: a negative score means flat, not short.
    The mapping is deliberately concave -- the first slice of
    exposure is earned by a mild uptrend (so the desk participates
    in ordinary drift), while full size needs a clear trend.
    """
    base = BASE_WEIGHTS.get(reading.symbol, 0.0)
    if reading.score <= -0.10:
        return 0.0
    if reading.score < 0.10:
        # Neutral tape: keep a toe in the water, one third size.
        return base * 0.34
    frac = 0.34 + 0.66 * clamp((reading.score - 0.10) / 0.55, 0.0, 1.0)
    return base * frac


def target_weights(readings: dict[str, TrendReading]) -> dict[str, float]:
    """Per-asset target weights, scaled to the total exposure cap."""
    weights = {sym: target_weight(r) for sym, r in readings.items()}
    total = sum(weights.values())
    if total > MAX_TOTAL_WEIGHT and total > 0:
        scale = MAX_TOTAL_WEIGHT / total
        weights = {sym: w * scale for sym, w in weights.items()}
    return weights


def mppm_gamma10(split_returns: list[float]) -> float:
    """Annualised MPPM(gamma=10) of the given split returns.

    Mirrors the published scorer (risk-free rate taken as zero,
    which is within a rounding error of the real rf over 12h) so
    the bot can reason about locking a split in.  Used for logging
    and for the profit-lock decision, never for reporting a score.
    """
    if not split_returns:
        return 0.0
    terms = []
    for r in split_returns:
        if 1.0 + r <= 0:
            return -100.0
        terms.append((1.0 + r) ** -9)
    mean_g = sum(terms) / len(terms)
    return (365.0 / -9.0) * math.log(mean_g)
