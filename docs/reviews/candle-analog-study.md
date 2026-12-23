# Do past stretches that look like today say anything about what came next? (declared 23 December 2026, before running)

The owner's question: take the last stretch of Bitcoin candles (for example ten 4-hour candles), find the past stretches that resemble it most, bundle them, and read what followed. Does that beat not looking at the shape at all?

Everything below is fixed before any match is computed. Code: `backend/research/candle_analog.py`, tests in `backend/tests/test_candle_analog.py`. Nothing in the app, the engine or the executor changes because of this study.

## Data

Binance spot BTCUSDT, 4-hour and daily candles (open, high, low, close), 17 August 2017 to 22 December 2026. The two timeframes are judged separately.

- **Tuning years:** to 31 December 2022. **Unseen years:** 1 January 2023 on, read once.

## Matching

- **A stretch** is the last L candles. Every open, high, low and close is taken as a log distance from the stretch's last close, divided by the stretch's volatility (the standard deviation of its close-to-close moves). So shape is compared, not price level or size.
- **Distance:** Euclidean over all 4 x L numbers.
- **Matches for a moment T:** the k nearest stretches among those ending at least 60 candles before T, whose ends are at least L candles apart from each other. Only the past is used.
- **What followed:** the log move over the next H candles, divided by the matched stretch's volatility, then multiplied by today's.
- **Moments scored:** every H-th candle, so outcomes do not overlap, from the 2,000th candle on (4-hour) or the 500th (daily).
- **Settings tried on the tuning years only:** L 10, 20, 30, 60; k 25, 50, 100; H 1, 6, 18 candles on 4-hour, 1, 3, 7 on daily (36 per timeframe). One setting is picked for direction (highest mean net return per trade) and one for range (largest gain over the plain range). Only those are read on the unseen years.

## Two questions, each judged on the unseen years

**Direction.** Long when the matches' mean following move is up, short when it is down, held H candles, 0.1% costs a round trip (no funding). Met only if:
1. the mean net return per trade is above 0 with a one-sided p of **0.0025** or less (0.01 over four tests; bootstrap of blocks of 20 trades, 10,000 resamples);
2. it is above the mean of always being long, after the same costs.

**Range.** The 10th to 90th percentile of what followed the matches, against the **plain range**: the same percentiles over *all* earlier stretches, scaled by today's volatility in the same way. The only difference is the shape. Met only if:
1. its pinball loss (both percentiles together) is at least **2% lower** than the plain range's, with a one-sided p of 0.0025 or less (same bootstrap);
2. it held **77% to 83%** of the outcomes.

Met: "similar past stretches said something about direction (or range)". Otherwise: **context, not a signal**.

## Also reported (context)

- Hit rate on direction, and the same when at least 65% of the matches agree.
- Random matches: the chosen direction setting with k random past stretches instead of the nearest, 200 times. It shows how good chance alone can look.
- How many of the 36 settings were profitable on the tuning years, and on the unseen years.
- What the chosen range setting reads today.

## Limits

One coin and one venue. Bitcoin rose over much of the unseen period. Other distances, features (volume, funding) or learned models are not tested here.
