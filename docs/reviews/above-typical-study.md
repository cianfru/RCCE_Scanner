# Did coins stretched above the typical coin do better or worse, by market stage? (declared 1 January 2027, before running)

The owner (1 January 2027), looking at the market stretch draft: "what happens to those coins that are above the average ... Starknet, which is sitting above the typical coin. What happened in the past? Did they outperform or underperform during the same market stage?"

Everything below is fixed before any return is computed. Code: `backend/research/above_typical.py`, tests in `backend/tests/test_above_typical.py`. Nothing in the engine or the executor changes because of this study.

## Known before running

- The ranking study found that on crowded days neither strength against the market nor the priority score picked coins that did better over 10 or 20 days. The relative band study found coins did worse against BTC after crossing above their band against it. Neither split days by these stages or used the z-score's distance from the typical coin.
- The market's stages and the typical coin's prices after them are known (`docs/drafts/market-stretch`). Starknet's score on 31 December 2026 has been seen on the draft by the owner. No return of coins above or below the typical coin has been computed.

## Data

Every Binance USDT spot pair, trading or delisted (the market turns study's list), daily candles from January 2018 to 31 December 2026. Each day's market is the **100 most traded coins of the 30 days before** with 200 days of history and a score; days with fewer than 30 are left out. BTC is in the market but never in a group. A coin that stops trading keeps its last price. A ticker missing for more than 5 days and used again is another coin.

## Definitions

- **Score:** the engine's daily z (`_calc_zscore_hybrid`, 200 and 300 days). **Typical coin:** the median of the day's market.
- **Stage:** typical coin above or below 0, and growing or easing: the direction turns when the median moves 0.75 back from its furthest point. Rally building, rally fading, selling off, selling easing. An **episode** is an unbroken run of days in one stage.
- **Above:** the fifth of the day's coins with the highest score. **Below:** the fifth with the lowest.
- **Days read:** the 1st, 11th, 21st ... day of each episode.
- **Result of a group on a day:** the median change of its coins over the next 30 days minus the median change of the whole market. An episode's result is the average of its days.

## The bar (four tests, one a stage, two-sided)

"Coins above the typical coin did better (or worse) in this stage" only if:
1. at least **8 episodes** with a result, 3 or more in each half (before and from 1 January 2023);
2. the average over episodes is at least **3 points** from 0;
3. it is on that side in at least 98.75% of 10,000 bootstrap resamples of episodes on one side, two-sided p of **0.0125** or less (0.05 over four);
4. same side in **both halves**.

Otherwise: **context, not a signal**.

## Also reported (context)

- The same for the lowest fifth, and for the whole upper half.
- The same from the day read to the end of its episode ("during the same stage").
- Group averages in place of medians.
- How many of the highest fifth were still in the upper half 30 days later.
- Where Starknet stands on 31 December 2026, and its own earlier days in the highest fifth during the same stage.

## Limits

Episodes are few and some last only days. Neighbouring episodes share part of their 30 days. A high score can mean a strong coin or one whose earlier fall made its usual range wide.

# Results (1 January 2027)

587 coins, 7 October 2019 to 31 December 2026 (2,643 days, 30 to 100 coins a day).

**Coins in the highest fifth did worse than the market in three of the four stages.** The bar is met for rally building, selling off and selling easing; rally fading is not.

Highest fifth, median change over the next 30 days minus the market's median:

| Stage | Episodes | Average | Better in | p | Before / from 2023 | |
|---|---:|---:|---:|---:|---|---|
| Rally building | 46 | -3.1 | 14 | 0.007 | -2.6 / -3.9 | **met: worse** |
| Rally fading | 26 | -0.3 | 6 | 0.83 | +0.6 / -0.9 | not met |
| Selling off | 32 | -3.7 | 1 | under 0.001 | -4.1 / -3.3 | **met: worse** |
| Selling easing | 50 | -5.3 | 12 | under 0.001 | -5.2 / -5.4 | **met: worse** |

Context, by the same rules:

- **Lowest fifth:** selling easing +3.4 (36 of 50, but +0.6 from 2023), rally building +2.2, selling off -0.2, rally fading -1.3.
- **To the end of the stage** instead of 30 days, the highest fifth: -1.2, +0.3, -0.8, -0.8. The gap came mostly after the stage had ended.
- **Still in the upper half 30 days later:** 55%, 60%, 62%, 60% of the highest fifth, against 50% by chance.
- **Starknet, 31 December 2026:** +1.2 with the typical coin at -1.2, higher than 95% of coins. Two earlier readings in the highest fifth during an easing: 24 March 2025 (-15% over 30 days, market -9%) and 10 November 2025 (-35%, market -27%).

## Looked at after the results (not declared): does it hold?

Group averages in the declared output are unusable before 2023: four coins changed their unit under the same ticker (COCOS, DREP, QUICK, SUN) and LUNA fell to almost nothing in a day. Five tokenised stocks were also in the 2026 market. The checks below leave all ten out, read every day rather than every tenth, and resample 60-day blocks, which handles neighbouring episodes better than the declared resampling.

| Stage | Median gap | p | Average gap | p | Against coins that swing as much |
|---|---:|---:|---:|---:|---:|
| Rally building | -2.1 | 0.018 | -2.5 | 0.048 | -2.2 |
| Rally fading | +0.7 | 0.65 | +2.4 | 0.29 | +2.1 |
| Selling off | -3.1 | under 0.001 | -0.6 | 0.53 | -3.2 |
| Selling easing | -3.3 | under 0.001 | -3.6 | under 0.001 | -3.1 |

- **Selling easing holds on every check.** Worse than the market on 74% of days; -3.7 before 2023 and -2.9 since.
- **Selling off holds for the median coin, not for the average:** a few large winners made up for the rest.
- **Rally building is weaker** than the declared test suggests.
- It is the top fifth only. In an easing, the fifths from highest to lowest read -3.1, 0.0, +0.8, +1.3, +1.7.

Three points in 30 days is small beside what a coin moves in a month, and the whole market fell after many of these days. It says which coins trailed, not which ones fell, and it is not a trade by itself.

**Check.** A separate script written from this document gave the same number of episodes, averages and counts for both groups in all four stages; it shares only the engine's score. No deviation from the rules.
