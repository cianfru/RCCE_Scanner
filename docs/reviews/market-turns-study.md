# Four market-wide signs around turns (declared 24 December 2026, before running)

The owner (24 December 2026) asked for "other angles that ... give better signs of things being ... some sort of extreme or just about to turn in a way or another", looking at the market as a whole, and then: "Go with all of them in sequence". The four angles were proposed the same day. Each is tested both ways: as a sign that a downturn is ending (**up**) and that an uptrend is ending (**down**).

Everything below is fixed before any outcome is computed. Code: `backend/research/market_turns.py` and `market_turns_data.py`, tests in `backend/tests/test_market_turns.py`. Nothing in the app, the engine or the executor changes because of this study.

## Known before running

- Earlier market studies (turn signs, turning points, market breadth, uptrend band, positioning extremes): on days since May 2021, no daily reading told the typical coin's next month in both halves; the median z turned before breadth did, without a reliable price move after it; washed-out breadth with extreme fear came before further falls (5 of 5). Daily breadth rising 25 points in 10 days was looked at in the market breadth study. So the shape of 2021-26 is known, and which months rose.
- **Today's readings** started this: on 24 December 2026 the app read 167 of 200 coins in Uptrend on 4H and 6 of 187 on 1D; the median daily z was -1.97 on 16 December against -2.72 on 5 December with BTC near the same price.
- **Not known:** 4H breadth on any past day, total open interest before this year, new lows across coins, how far coins move together, anything before May 2021 on breadth, and any outcome after the signs below.

## What is new in the data

- **Coins that died are in.** Every Binance USDT spot pair, trading or delisted (719; currencies, dollar coins, gold and wrapped copies left out), 4-hour candles from June 2018. The earlier studies used today's list. Each day's market is the **100 most traded coins of the 30 days before**, among those with 200 days of history; days with fewer than 30 such coins are left out. A coin that stops trading keeps its last price in the outcome. A ticker missing for more than 5 days and used again is another coin.
- **It starts on 7 October 2019**, the first day with 30 such coins: 19 months earlier than before, so it holds March 2020 and the 2020-21 rise.
- **Open interest** from Binance futures, each day's first reading, from September 2020, for BTC, ETH and the 25 most traded other coins of the day.
- **Breadth:** the live engine on each coin's last 600 candles at the daily close. **Slow** = share of coins in Uptrend or Overheated on 1D; **fast** = the same on 4H.

## The signs (each known at the day's close)

| | Up: a downturn may be ending | Down: an uptrend may be ending |
|---|---|---|
| **1. Fast against slow** | fast 70% or more while slow is 25% or less | fast 30% or less while slow is 55% or more |
| **2. Total open interest** (coins, not dollars, so price does not move it) | down 20% or more in 14 days | up 15% or more in 14 days (declared at 25%; see Counts) |
| **3. Sellers or buyers running out** | BTC within 3% of its 60-day closing low, set 7 to 60 days before, after a bounce of 5% or more; at that low 30% or more of coins were at 60-day lows, now half as many or fewer | the mirror, with highs |
| **4. Moving together** (average correlation of the 50 most traded coins over 14 days of 4H moves, ranked in its last 365 days) | ranked 90% or more in the last 14 days, now 70% or less, and the typical coin is down over 30 days | ranked 10% or less in the last 14 days, now 30% or more, and the typical coin is up over 30 days |

**Event:** the first day a sign turns on, 30 days or more after its last event.

## The bar

**Outcome:** the typical coin's (median, without BTC) change over the next 30 days. **Comparison:** all days with slow breadth within 10 points of the event's, not within 30 days after an event of the same sign. So a sign must say more than "breadth is low", which is known already.

A sign is met only if:
1. at least **8 events**, with at least 3 in each half (before and from 1 January 2023);
2. the events' median excess over their comparison days is at least **5 points** the right way;
3. at most **2%** of 10,000 random draws (one comparison day for each event) do as well;
4. the median excess is the right way in **both halves**.

Eight signs are tested; at 2% each, one passing by luck alone has a chance of about 1 in 7 before the other conditions. A sign that passes is a candidate for a forward test, not a signal. Everything else: **context, not a signal**.

**Order of work:** the signs' counts and event days are looked at first, without outcomes (`shape`). If a sign fires fewer than 8 times or has fewer than 3 events in a half, its threshold may be changed once, before any outcome is read, and the change is written here.

## Also reported (context)

BTC's next 30 and 60 days; the typical coin's next 60; the outcome by how many signs agree (up minus down, each counted for 30 days after its event); today's readings.

## Limits

- Signs around the same turn are not independent of each other, and there are few market turns.
- One exchange. Its open interest covers Binance only, and a listing or delisting changes the basket (the index is chained, so it does not jump).
- The app reads its own coin list from Hyperliquid, so its breadth will differ from this one by some points.

# Counts (24 December 2026, no outcome read)

2,635 days, 7 October 2019 to 23 December 2026. On the 2,063 days both cover, slow breadth here and the app's own record move together (correlation 0.99, median gap 4 points).

| Sign | Up: events (before / from 2023) | Down: events (before / from 2023) |
|---|---|---|
| 1. Fast against slow | 23 (10 / 13) | 27 (11 / 16) |
| 2. Open interest | 15 (10 / 5) | 7 (7 / 0) at 25% |
| 3. Running out | 16 (7 / 9) | 13 (8 / 5) |
| 4. Moving together | 14 (4 / 10) | 10 (6 / 4) |

- **One threshold changed, as allowed:** open interest built up, from 25% to **15%** in 14 days: 23 events (16 / 7). Nothing else changed.
- **Open interest before December 2021 is Bitcoin's alone.** Binance's archive starts later for the other coins (one coin on file on the days checked through September 2021, about 26 from December 2021).

# Results (24 December 2026)

**No sign is met: context, not a signal.** None said more about the typical coin's next 30 days than the level of daily breadth already does.

Typical coin, next 30 days:

| Sign | Events | Median | Comparison | Median excess | Right way | p (2% or less) | Halves (before / from 2023) |
|---|---:|---:|---:|---:|---:|---:|---|
| 1 up: 4H recovered, daily washed out | 22 | -4.4% | -0.3% | -2.6 | 9 of 22 | 0.91 | +1.7 / -16.8 |
| 1 down: 4H broken, daily broad | 27 | -3.3% | -5.0% | +1.2 | 13 of 27 | 0.82 | -13.0 / +2.2 |
| 2 up: open interest flushed | 15 | -3.4% | -5.0% | +1.1 | 9 of 15 | 0.32 | +13.5 / +0.3 |
| 2 down: open interest built up | 22 | -6.8% | -3.9% | -1.8 | 12 of 22 | 0.30 | +7.2 / -11.3 |
| 3 up: BTC near its low, fewer new lows | 15 | -3.6% | -3.8% | +3.5 | 8 of 15 | 0.48 | -4.7 / +4.6 |
| 3 down: BTC near its high, fewer new highs | 13 | -8.8% | -3.9% | -2.5 | 7 of 13 | 0.37 | +6.3 / -9.5 |
| 4 up: panic easing | 14 | -9.2% | -4.1% | -8.4 | 4 of 14 | 0.80 | -1.3 / -8.4 |
| 4 down: calm ending | 10 | -11.2% | -5.4% | -8.3 | 6 of 10 | 0.23 | -11.5 / -5.1 |

- **Panic easing went the wrong way.** The typical coin was lower 60 days later after 12 of 14 (median -20%).
- **Calm ending is the only one with the size and the same side in both halves,** but 10 events are few and chance does as well 23% of the time.
- **BTC's next 30 and 60 days:** no sign would pass there either (30-day p from 0.13 to 0.90).
- **Counting how many signs agree** gave no order: days with a net +2 were followed by -8%, days with a net -2 by -13%, days at 0 by -4%.

**Check.** A separate script, written from this document, recomputed the signs from the raw candles and open interest: same number of events, same median and same excess for all eight; new lows, new highs and the correlation agreed on every sampled day. It reuses the engine's regimes. Two numeric types had to be converted before the result could be saved; no rule changed.

## Looked at after the results (not declared)

- **The market changed in 2023.** With 25% or fewer coins in uptrend, the typical coin was higher 30 days later on 60% of days before 2023 (BTC 72%) and on 22% since (BTC 47%). Since 2023 it rose over 34% of all 30-day windows (BTC 56%). Days overlap, so this is a few episodes.
- **4H recovered, daily washed out, since 2023:** the typical coin was lower 30 days later after 10 of 12 (median -16%), BTC after 8 of 12. The one on 10 November 2026 was followed by -34% (BTC -36%).
- **BTC near its low with fewer new lows, since 2023:** BTC was higher 30 days later after 7 of 8 (median +5%), the typical coin after 4 of 8. Before 2023, 4 and 3 of 7.
- **Today:** signs 1 up (14 December) and 3 up (15 December) are both recent. The eight earlier times they came within 15 days of each other, the typical coin rose after 2 and BTC after 4.
- **Open interest today:** up 2% over 14 days on 20 December, after building up 16% during the fall to 4 December: no flush.

## In the app (24-25 December 2026)

The 4H share and the past cases of sign 1 up were added to the Market tab on 24 December and removed on 25 December at the owner's request: no link to what followed, and a busier chart. The study's code and results stay here.
