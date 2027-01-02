# Hosting costs (Railway)

Written 27 October 2026, after the Sep 27 – Oct 27 cycle: the backend cost $18.76. RAM averaged about 1.4 GB, rising from about 1 GB to 1.7 GB over the month. Egress was 71 GB, almost all of it in the first three days.

## What Railway bills

| Resource | Price | This service |
|---|---|---|
| RAM | about $10 per GB-month | the bill |
| vCPU | about $20 per vCPU-month | about 0.05 vCPU on average, about $1 |
| Egress | $0.05 per GB | about 0.3 GB a month since #183 and #189 (the 71 GB was the full-state WebSocket push before them) |
| Volume | about $0.15 per GB-month | under 1 GB |

## Where the RAM goes

Railway's memory figure is the container's cgroup memory. That includes the kernel's **page cache**: every page of a volume file the app has read or written stays charged until the kernel needs the room. A service with a volume cannot have a memory limit, so the kernel never needs the room.

The growing files are:
- `fills.db`, about 270 MB;
- `hyperlens.db`, about 140 MB;
- `opportunities.db`, about 1,500 full scan rows a day;
- `cohorts.db`;
- the OHLCV pickle, 27 MB, rewritten every 10 minutes.

These made the bill grow with uptime. The process itself, RSS, was 560–580 MB and flat.

Since the October change (`backend/memlog.py`):

- **Page-cache release.** Every minute the clean cached pages of the volume's files are dropped with `posix_fadvise(DONTNEED)`. Nothing on disk changes, and SQLite re-reads what it needs. Descriptors of SQLite database files stay open for the life of the process, because closing one would release SQLite's locks.
- **One log line every 10 minutes**, also shown under `container` in `/api/admin/memory-snapshot`:
  ```
  memlog rss=.. anon=.. | cgroup=.. anon=.. file=.. (active, inactive, mapped) | released=.. | heap allocated=.. resident=.. | volume=.. (largest files) | cached (files with most pages in cache) | threads=.. up=..h
  ```
  `cgroup` is the figure Railway charges. `cgroup file` is the page cache, and `cached` shows which volume files hold it. `rss` and `heap` are the process's own memory.
- **Libraries no longer loaded in the server:**
  - ccxt: the Bybit fallback is now one REST call.
  - yfinance and pandas: HIP-3 has no DXY or VIX candles, so every TradFi pass still needs yfinance. It now runs in a short-lived child process (`backend/yf_source.py`). When the child exits, the server drops the cached pages of the library files it read (about 40 MB).

  Together that is about 90 MB of the server's own memory. Each child costs about 165 MB for a few seconds, 2–3 times per TradFi pass.
- **jemalloc** runs with `background_thread:true,max_background_threads:1,narenas:2`, so freed memory goes back to the OS.
- **View caches** (trader profiles, stored fills, portfolio answers, clearinghouse states) drop entries once they are past their reuse window.

## Settings

| Variable | Default | Effect |
|---|---|---|
| `MEMLOG` | on | `0` stops the log line |
| `MEMLOG_INTERVAL_S` | 600 | seconds between log lines |
| `CACHE_RELEASE` | on | `0` stops the page-cache release |
| `CACHE_RELEASE_S` | 60 | seconds between releases (some jobs read hundreds of MB in a burst) |
| `MALLOC_CONF` | set in the Dockerfile | jemalloc options |

## Not done, and why

- **Railway cron jobs.** The service must stay up: it runs the drip scan, wallet tracking, alerts, the WebSocket and the API. Every periodic job feeds in-process state, and a volume attaches to one service only. So no job is worth a separate cron service.
- **float32 candles.** That would save about 11 MB, but it changes engine outputs that reach signals and the executor.
- **Pruning OHLCV series of markets no longer scanned.** About 16 MB. The executor's price guard and the position monitor read stored candles for symbols that can be outside the scan, and the executor stays as it is.
- **Compressing `opportunities.db` rows.** About 4× smaller. It changes the stored format the research tools read. With the page-cache release the file no longer costs RAM, only volume space (cents).
- **The paper-ledger reload and the executor state rewrite.** Both need the owner's approval: paper and live trading code.
- **Idle mode while only hidden tabs are open.** Counting only visible tabs would cut CPU, but it would also slow the synthesis pass, where the executor's stop checks and the position alerts run. So an open hidden tab still keeps the app on the active cadence.

## Restarts (1 January 2027)

A restart stopped the server twice, and neither was memory or CPU: the volume answers a scattered read in about 4 ms, so a query that touches tens of thousands of pages takes minutes.

- About 130 s, half a minute after the start: the journal's 90-day clean-up of `opportunities.db` (2.3 GB) ran on the event loop and read about 32,000 pages. It now finds old rows in the primary key's index and deletes them from a thread.
- About 40 s before the server answers: the signal-age query read all of `signal_events.db`. It now walks each market's index.

Any new query on the volume's databases should use an index that covers it, or run in a thread on its own connection.

The pauses of 1 to 3 seconds outside restarts had the same cause. The trader sweep saved each batch of 200 readings on the event loop (about every 80 s), the journal committed each new row separately at a 4h close, and the Cohorts tab counted readings by scanning the whole table. The sweep and the journal now write from their own threads, every thread has its own connection to `cohorts.db`, and the count goes through an index.

After that change the live server still paused for 1 to 3 seconds about every 80 s. One more writer ran on the event loop after every batch: the position change log and the convergence tracker's opens in `hyperlens.db`. Both now go through `hl_persistence.write_later`. On a slowed test disk that step paused the loop for up to 0.34 s, so it does not explain all of the live pauses. `loop_watch.py` logs every pause of a second or more with the line that caused it: look for `Event loop blocked` in the Railway logs.

January 2027: two more causes found by running the real code with a fine-grained pause detector.

- **Every 80 s: the pass over all markets** (`scanner._run_synthesis_pass`, 60 s of waiting plus about 20 s of reading). It decided every market in one go: 0.25 s without a break for 230 coins on a fast machine, longer on Railway. It now gives the event loop a turn every 8 markets, and `capture_state` looks a market's history up instead of walking every market's. Longest stop 0.02 s, half the CPU. On 460 varied rows over four passes, every output field was identical before and after.
- **Every 10 minutes: the price cache** (`ohlcv_cache.pkl`, about 48 MB) was written to the volume on the event loop. `save_in_thread` writes it from a thread; only the save at shutdown still waits.
