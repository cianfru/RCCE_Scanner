# Do the tracked-wallet checks help the signals? (declared 2 January 2027, before running)

The owner (2 January 2027): "Test the signals with and without the tracked-wallets checks, which still use the daily-changing list." No signal changes without the owner's approval.

## What the checks do today

`backend/signal_synthesizer.py`, from HyperLens's reading of each coin (trend, strength, wallet balance):

- Two entry checks at half weight: wallets lean long; wallets do not lean short. They also add 1 point to the total the score is measured against.
- When the wallets lean clearly long (strength 30+, balance above +0.2), an Accumulate signal becomes Light long. Light long is traded; Accumulate is not.
- Warnings in the signal's text. These do not change a signal.

The list is picked again every day by the last 30 days' return; about 85% of it is new each month.

## What can and cannot be tested

- The exact readings of past years do not exist. Every replay so far ran without these checks.
- The live record (each decision with the reading it used, 90 days) is on the server and was not read here.
- So the replay's decision inputs are run again with readings put in, and the limits are measured.

## Method

1. `backend/backtest/rule_capture.py` records the inputs: 10 primary and 30 secondary coins, 4H and 1D (four sets), as in `rule-lab-study.md`.
2. `backend/backtest/wallet_checks_study.py` runs the decision pipeline once per arm and scores it with the same costed position manager, windows 1 to 9 (October 2021 to March 2026).
3. Arms: **none** (checks out); **neutral**, **bull20**, **bull50**, **bear50** (the same reading on every coin, always); **noise0** to **noise4** (a reading drawn per coin and week, a third each: a list that knows nothing).
4. **rebuilt**: BTC, ETH and SOL, windows 9 and 10. Smart-money wallets rebuilt from their trades, by wallet count, each bar reading the last finished day. These are not the tracked list: they are the nearest record there is. Window 10 was already read in the rule lab, so it is not an untouched test.

Check before any arm is read: **none** must equal the recorded replay row for row (the script stops if not).

## Bar (fixed now)

**Removing the checks is supported** only if all three hold:
1. the mean of the five noise arms is not above **none** in at least 3 of the 4 sets (compounded, windows 1 to 9);
2. in no set is **none**'s worst window more than 3 points worse than the noise arms' mean worst window;
3. **rebuilt** does not beat **none** by 3 points or more on both timeframes.

**The checks are called too small to matter** if neutral, bull20, bull50 and bear50 each stay within 3 points of **none** in all four sets.

Otherwise: context, not a reason to change. Either way nothing changes without the owner's approval.

## Results

Not computed yet.
