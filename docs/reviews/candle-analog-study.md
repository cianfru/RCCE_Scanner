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

# Results (23 December 2026)

**Neither bar met on either timeframe: context, not a signal.**

Unseen years, 1 January 2023 on:

| | 4-hour | Daily |
|---|---|---|
| **Direction:** setting picked | 10 candles, 50 matches, held 18 | 20 candles, 50 matches, held 3 |
| Trades | 483 | 483 |
| Right way | 52.0% | 47.0% |
| Mean net per trade | +0.17% (p 0.18) | -0.56% (p 0.99) |
| Always long, same costs | +0.19% | +0.19% |
| Random matches that did as well | 13% | 100% |
| **Range:** setting picked | 10 candles, 100 matches, 18 ahead | 60 candles, 25 matches, 7 ahead |
| Gain over the plain range | +1.9% (p 0.017; bar 2%, 0.0025) | -15.5% |
| Outcomes held (bar 77-83%) | 75.4% (plain 80.5%) | 80.9% (plain 80.4%) |
| **Settings profitable,** tuning / unseen | 6 / 4 of 36 | 3 / 4 of 36 |
| **Settings with a better range,** tuning / unseen | 5 / 9 of 36 | 1 / 0 of 36 |

When 65% or more of the matches agreed: 4-hour 30 cases, 57% right; daily 112 cases, 47% right.

A separate script sharing no code with the study gave the same trade counts, hit rates, mean returns, coverage and range gains (to rounding; daily gains differ by under 0.1 point because the plain range is refreshed at every moment there).

## A weakness in the declared rules

The declaration set no minimum number of tuning cases. On daily candles, stretches at least L apart run short of matches early on, so 18 of the 36 settings had fewer than 30 tuning cases, and the daily range setting was picked from only 3. It does not change the verdict: no daily setting had a better range than the plain one on the unseen years.

## Looked at after the results (not declared)

- The daily range setting reads "92% of matches rose" today. On the unseen years, when 80% or more of its matches had risen, Bitcoin rose in 7 of 17 cases (41%), against 50% over all its moments. The reading carries no information.
- The 4-hour setting (10 candles, 50 matches) reads 23 higher and 27 lower after three days.

## The next candle only (asked by the owner after the results; not declared)

The one-candle hold was in the grid but was not picked. All its settings, unseen years:

- **4-hour (8,711 candles):** right way 50.0-51.5%; none of the 12 settings covers the 0.1% cost. The best earned +0.03% a trade before costs.
- **Daily (up to 1,451 candles):** right way 48.8-51.2%. One of the 9 settings with enough cases made money (+0.04% net, p 0.31), and it lost on the tuning years.
- **Range:** the best 4-hour setting (10 candles, 100 matches) gains 1.7% over the plain range (p 0.0003) and holds 76.5%: both short of the declared bar. No daily setting beats the plain range.
- **When 65% or more of 50 matches agree (4-hour, 10 candles):** 818 cases, right 58.2%, +0.08% before costs, -0.02% after. Above half in every year from 2018 to 2026. In 76% of these cases the matches point against the last candle, and simply betting against the last candle in the same cases is right 58.1% for the same +0.08%: it is short-term reversal, not something the shape adds.
