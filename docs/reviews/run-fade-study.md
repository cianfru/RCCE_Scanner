# Shorting a coin after a run of 50% or more in a day (declared 23 December 2026, before running)

The owner's point (23 December 2026): "20% in an hour is not a good benchmark because sometimes price moves beyond the hour. SKR is a good example of that: god candle for a day and then down only since." NOT was given as a second example.

**Question:** after a perp rises 50% or more within any 24 hours, did a short make money after costs, funding and liquidations, entered at once or only after a first 20% drop from the high, and held 7 or 30 days?

Everything below is fixed before any outcome is computed. Code: `backend/research/run_fade.py`, tests in `backend/tests/test_run_fade.py`. Nothing in the app, the alerts, the engine or the executor changes because of this study.

## Known before running

- **SKR and NOT** gave the idea and their prices after the runs were looked at. Both are left out on every venue.
- **The recent data has been read before.** The shock reversal study used the same Binance and Hyperliquid candles: shorts after a 20% hour averaged -0.8% over 24 hours and -1.9% over 72 on Binance, with medians of +7.9% and +11.4%, and did better on Hyperliquid (30 trades). Many runs here contain such an hour. That is why an older Binance period, never read, is added and must agree.
- No count or outcome for the rules below has been seen.

## Data (1-hour candles, funding prints)

- **Binance, older** (`bn_old`): December 2022 to November 2024. Not read by any earlier study.
- **Binance, recent** (`bn`): December 2024 to November 2026.
- **Hyperliquid** (`hl`): 1 June to 20 December 2026.
- Every USDT perpetual (Binance, listed and delisted) or main-dex perp (Hyperliquid). A gap of more than 24 hours in a coin's candles splits it into separate coins.

## Definitions

- **Run:** an hourly close 50% or more above the close 24 hours earlier.
  - The coin has at least 192 hours of candles before it.
  - No run was counted on it in the previous 37 days, so trades on a coin never overlap.
  - At least 37 days of the window remain.
- **Size of the market:** average daily dollar volume over the 7 days that ended before the 24-hour run began. **Liquid:** $1M or more. **Thin:** $25,000 to $1M. Below that a run is skipped. The two are judged separately.
- **Entries,** always at the next candle's open:
  - **At once:** after the hour that completes the run.
  - **After a drop:** after the first hourly close 20% or more below the highest price since the run's 24 hours began, looked for from the run's own hour up to 7 days later. No drop, no trade.
- **Hold:** 7 days or 30 days, no stop, 1x. A coin that stops trading closes at its last close.
- **Costs:** 0.4% a round trip for liquid coins, 1.5% for thin ones.
- **Funding:** every print during the hold, on the position's value at that hour.
- **Liquidation:** when the loss plus the funding paid reaches 100% of the margin, the trade counts as -100%.
- **Comparison:** the same short on the same coins at ordinary times: every 00:00 UTC with the same history and volume rules and no 50% day in the previous 7 days, same hold, same costs, same market-size group.

## The bar

Eight tests: two entries, two holds, two market sizes. One passes in a period only if:
1. at least **40 trades**;
2. the **mean** net return is above 0 with a one-sided p of **0.01** or less (10,000 bootstrap resamples of calendar blocks as long as the hold);
3. the **median** is above 0;
4. the mean is above the **comparison's**.

A test reads "shorting these runs paid" **only if it passes in both Binance periods**, and Hyperliquid, where it has 40 trades or more, also has a mean above 0. Otherwise: **context, not a signal**. Asking for two separate periods is what covers testing eight things.

## Also reported (context)

- A 1-day hold, and both holds with a 30% and a 50% stop (filled at the stop, or the candle's open beyond it).
- Winners, liquidations, how far price first went against the trade, funding paid.
- How much further price rose after the run was complete.

## Limits

Hourly candles hide the order of moves inside an hour. Real fills after a run can cost more than assumed, above all on thin coins, where size is small. Real liquidation comes before a 100% loss. Runs cluster in time, and coins move together.

# Results (23 December 2026)

**No test passes: context, not a signal.** Most of these shorts won, and on liquid coins the average trade still lost in both Binance periods, for both entries and both holds.

Mean / median net, with trades and p:

| Liquid coins | Binance 2022-24 | Binance 2024-26 | Hyperliquid 2026 |
|---|---|---|---|
| At once, 7 days | -5.4% / +9.8% (163, p 0.94) | -2.1% / +14.8% (858, p 0.88) | 0.0% / +20.9% (12) |
| At once, 30 days | -7.1% / +8.1% (163, p 0.89) | -2.8% / +20.6% (858, p 0.84) | +4.6% / +19.4% (12) |
| After a drop, 7 days | -3.7% / +4.7% (151, p 0.80) | -2.0% / +9.9% (845, p 0.89) | +5.7% / +10.9% (12) |
| After a drop, 30 days | -6.0% / +9.8% (151, p 0.86) | -3.0% / +18.2% (845, p 0.88) | -0.2% / +10.4% (12) |

| Thin coins | Binance 2022-24 | Binance 2024-26 | Hyperliquid 2026 |
|---|---|---|---|
| At once, 7 days | no runs | +3.2% / +16.1% (44, p 0.28) | +13.7% / +15.4% (23) |
| At once, 30 days | no runs | -3.7% / +17.1% (44, p 0.72) | +8.5% / +22.9% (23) |
| After a drop, 7 days | no runs | +6.7% / +12.2% (43, p 0.05) | +14.6% / +14.2% (22) |
| After a drop, 30 days | no runs | +2.6% / +16.2% (43, p 0.30) | +8.1% / +17.1% (22) |

- **Winners on liquid coins:** 58-66% on Binance. **Liquidated at 1x:** at once, 7 days, 20 of 163 and 132 of 858; at 30 days, 33 and 203.
- **Waiting for a 20% drop** cut 7-day liquidations (10 of 151, 101 of 845) and also the median gain. It did not turn the average positive.
- **How much further liquid coins ran within 7 days of the signal (Binance):** the median rose another 18% and 24%; 22% and 30% rose another half or more; 12% and 15% doubled again.
- **Stops** (30% or 50%) did not turn any liquid average positive on Binance.
- **Funding** cost liquid shorts 0.2-3.4% on average, far less than in SKR.
- **One-day hold, at once:** liquid +1.8% and -0.7% on Binance.
- **Thin coins** averaged above their comparison everywhere, but had no runs at all in the older period and too few on Hyperliquid, so they could not pass. This is a question for new data, not a finding.

## Looked at after the results (not declared)

Liquid, at once, 7 days: the average winner made 19% and 26% in the two periods, the average loser lost 49% and 57%.

## Check and deviations

A separate script written from this document gave the same trade counts, means, medians and liquidations for every test on every venue. No deviation from the rules.
