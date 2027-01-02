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

Run 2 January 2027. **none** equalled the recorded replay row for row in all four sets. Compounded return, windows 1 to 9 (October 2021 to March 2026); worst is the worst single window.

| Set | none | noise mean (lowest to highest) | bull20 | bull50 | bear50 | worst: none / noise mean |
|---|---|---|---|---|---|---|
| Primary 4H | +57.3% | +53.1% (47.6 to 56.1) | +59.6% | +49.6% | +57.0% | -7.8 / -9.2 |
| Primary 1D | +43.9% | +40.1% (38.5 to 42.6) | +43.0% | +35.5% | +43.9% | -9.8 / -10.3 |
| Secondary 4H | +35.1% | +35.7% (34.3 to 37.2) | +35.5% | +35.9% | +35.3% | -7.7 / -8.8 |
| Secondary 1D | +13.3% | +12.4% (11.5 to 13.2) | +12.9% | +12.0% | +13.3% | -8.3 / -8.7 |

**neutral** equals **none** in every set. **rebuilt** (BTC, ETH, SOL, windows 9 and 10) returned the same as **none** on both timeframes: -7.1% on 4H (11 trades) and -1.8% on 1D (8 trades).

The bar:
1. Noise mean not above none: 3 of 4 sets (not secondary 4H). Met, at the minimum.
2. none's worst window no more than 3 points worse: met in all four; it was the milder one each time.
3. rebuilt does not beat none by 3 points: met, with 0 points on both. With 8 and 11 trades this condition had little chance to fail.

**Verdict: removing the checks is supported.** They are not "too small to matter": bull50 cost 7.8 points (primary 4H) and 8.3 points (primary 1D).

How to read it:
- The checks act almost only by turning Accumulate or Wait into Light long. A list that knows nothing adds trades and made the worst window deeper in all four sets.
- The case is modest. Clear gaps are on the 10 primary coins only, and window by window the noise arms were below none in 84 of 180 cases (others tied or above).
- This does not show that the real tracked list is wrong. It shows that the checks cost something unless the list knows something, and nothing here shows that it does. The live 90-day record could add to that and was not read.

The live landing feed showed 11 checks on HYPE: core and wallets, no CoinGlass, as in the replay. Were CoinGlass checks to return, the smaller total would also let some coins through that today stop just short (weighted score 9.0 of 12, where the Strong long path starts).

## The change, approved by the owner on 2 January 2027

`WALLET_CHECKS = False` in `signal_synthesizer.py`: no wallet entry checks, no extra point in the total, no upgrade. The wallets' lean stays in the reason and the warnings and on the Traders views. Setting it to True brings the checks back. Proof on the recorded inputs, every coin given a strong long reading: 0 of 191,463 decisions differ from the run without the checks (primary 1D and 4H, secondary 1D); a strong short reading, primary 1D: 0 of 19,417. The study sets it on for its own arms.
