# Shorting 20% hours on Hyperliquid: forward test (declared 23 December 2026, before any trade is logged)

The shock reversal study (`shock-reversal-study.md`) found 30 such shorts on Hyperliquid from June to December 2026: mean +14.6%, 83% winners, too few to judge. On Binance the same trade lost 0.8% on average over 1,300 trades. This test asks whether the Hyperliquid result holds on new spikes. **No order is placed, real or paper:** the outcome is computed afterwards from candles.

Code: `backend/spike_log.py` (daily log), using the study's own functions in `backend/research/shock_reversal.py`. Status: `GET /api/spike-log`.

**Seen while checking the code:** replayed from 15 October, the log returned the study's 13 trades exactly, plus two INIT shorts entered on 19 and 21 December (+25.2% and +16.7%). Both are before the start below and never count.

## What counts

- **Venue:** Hyperliquid's main-dex perps.
- **Spike:** exactly the study's up shock: a 1-hour candle closing 20% or more above its open, with 168 candles of history, $1M traded over the 24 before it, and no counted shock on that coin (either direction) in the previous 24 hours.
- **Trade:** exactly the study's: short at the next candle's open, 24 hours, no stop, 1x, 0.4% costs, actual funding, -100% if the price doubles.
- **From:** entries at or after **00:00 UTC on 24 December 2026**. The study's own trades never count.
- **Comparison:** the same short entered at 00:00 UTC each day on the coins with a counted spike, at ordinary times (the study's rule), over the same period.
- **Also logged, never judged:** longs after 20% drops, and the same trades with a 30% stop.

## The bar (fixed now, read once)

Read when **40** spikes have settled, on the first 40 by entry time. It is met only if:
1. the mean net return is above 0 with a one-sided day-resampled p of **0.01** or less (one family here, so no split);
2. the median is above 0;
3. the mean is above the comparison's;
4. each half's mean is above 0.

Met: "shorting 20% hours paid on Hyperliquid, over 40 new trades". Otherwise: **context, not a signal**. The running tally may be looked at; it decides nothing before 40. If 40 are not reached by 31 December 2027 the test ends undecided. At the study's pace, 40 takes about nine months.

A pass changes nothing by itself: any use in alerts or trading needs the owner's explicit approval.
