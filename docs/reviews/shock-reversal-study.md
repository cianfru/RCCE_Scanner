# Trading against extreme one-hour moves (declared 23 December 2026, before running)

The owner's question (22 December 2026): after an extreme move ("the price went up like 80% in the past hour ... someone is fishing for stop losses"), "maybe a reverse is a good thing to do, like taking a reverse trade".

**Question:** after a perp moves 20% or more in one hour, did a trade in the opposite direction, entered at the next hour's open and held 24 hours, make money after costs and funding?

Everything below is fixed before any outcome is computed. Unless the bar is met on both venues, the result reads **context, not a signal**. Nothing in the app, the alerts, the engine or the executor changes because of this study.

Code: `backend/research/shock_reversal.py`, tests in `backend/tests/test_shock_reversal.py`.

## Known before running

- The alert thresholds (20% in an hour, 30% swing) were chosen on 22 December from counts of Hyperliquid's hourly candles over the previous 30 days: 31 candles of 20% or more, 59 with a 30% range, many on ZETA and INIT. The size of a few of those candles was seen, and INIT's moves on 22 December. No return after an event was computed.
- The negative funding study (November 2025 to October 2026) is known: after extreme negative funding the median coin was about 10% lower a week later. It overlaps this window, and most alts fell in it, so a short held at any time tended to gain. That is why the comparison below exists.

## Data

- **Binance** (`bn`): every USDT perpetual in the public archive (data.binance.vision), listed and delisted, 1-hour candles, **December 2024 to November 2026**.
- **Hyperliquid** (`hl`): every perp in the main dex's meta, 1-hour candles from **1 June 2026 to 20 December 2026** (its API keeps the latest 5,000 candles).
- Funding prints for the coins with events, same windows.

## Definitions

- **Shock:** a 1-hour candle whose close is 20% or more above its open (**up**) or 20% or more below it (**down**).
  - The coin has at least 7 days (168 candles) of history before it.
  - It traded at least $1M over the 24 candles before it.
  - No earlier counted shock on that coin, in either direction, in the previous 24 hours, so trades on a coin do not overlap.
  - At least 72 hours of the window remain after it.
- **Trade:** the opposite direction, entered at the **open of the next candle**, held **24 hours**, closed at that candle's close. No stop, 1x.
  - **Costs:** 0.4% for the round trip (taker fees and slippage).
  - **Funding:** every print during the hold, received or paid.
  - **Liquidation:** a short whose price doubles during the hold counts as -100%.
  - A coin whose candles end first (delisted) closes at its last close.
- **Two families, judged separately:** short after an up shock; long after a down shock.
- **Comparison:** the same trade (same side, costs, funding, hold) on the same coins at ordinary times: entered at 00:00 UTC each day, with the same history and volume rules and no shock in the previous 72 hours.

## The bar (fixed now)

A family meets the bar on one venue only if all of these hold:
1. at least **40 trades**;
2. the **mean** net return is above 0, with a one-sided p of **0.005** or less, from 10,000 bootstrap resamples of whole calendar days (moves on one day are not independent; 0.005 is 0.01 split over two families);
3. the **median** net return is above 0;
4. the mean is above the **comparison's** mean;
5. splitting the trades at their median date, **each half's mean is above 0**.

A family reads "fading these moves paid" **only if it meets the bar on both venues**. Otherwise: **context, not a signal**.

## Also reported (context, no verdict)

- Holds of 4 and 72 hours, and of 24 hours with a stop at 15% and at 30% (filled at the stop, or at the candle's open when it opens beyond it).
- The share of winners, the worst trades, and how far the price went against the trade first.
- **Swings:** candles spanning 30% or more low to high with a net move under half of that, traded against the longer wick's direction.
- Splits of the primary trade: moves of 20-40% and 40%+; volume before the shock under $10M, $10-50M and above $50M; funding at the shock at or beyond 0.1% an hour, by sign, and the rest. A split that looks good is a question for new data, not a finding.

## Limits

- **Fills.** A thin market right after a 20% hour can cost more than 0.4%.
- **Hourly candles** miss moves that cross two candles, and the alert (rolling 60 minutes) can fire earlier than the candle closes.
- **When a candle holds both the stop and a better price**, the stop is taken as hit.
- **The venues overlap** in time and coins, so they are not independent.
- **Funding** uses the entry notional.
