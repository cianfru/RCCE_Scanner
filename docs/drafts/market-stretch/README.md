# Market stretch: first design (1 January 2027)

A draft page, not part of the app: how far the typical coin is stretched from its own trend, the stage the market is in, every coin as a dot, and the average coin with its 300-day trend line. Requested by the owner: a picture of the market as a whole, with single coins read against it.

- **Score:** the engine's own daily z (`_calc_zscore_hybrid`); the typical coin is the median, as on the Market tab.
- **Stages:** above or below 0, and growing or easing; a stage turns when the median moves 0.75 back from its furthest point.
- **Average coin:** the mean daily log return of all coins with the day's largest and smallest 5% trimmed to the 5th and 95th percentile, chained. Its score moves with the typical coin's (correlation 0.99). Today's coin list: coins that died are missing.
- **Looked at after the fact, context and not a signal:** since May 2021 the score was back at 0 before a new extreme after 13 of 14 easings and 10 of 11 fadings (75% in made-up series with similar swings). From an easing to that day the typical coin's price was lower in 5 of 10 cases since mid-2022; from a fading in 8 of 10.

Rebuild: run the three scripts in order with a scratch folder holding `draw/` and `page/` as the argument, then serve `page/` with `index.html`.
