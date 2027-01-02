"""
RCCE Scanner API
FastAPI backend for multi-signal crypto scanning
"""
import asyncio
import aiohttp
import logging
import os
import time

# Cap maths-library threads before numpy is imported (see run_server.py).
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_var, "1")
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional

# Load .env file if present (before any env var reads)
try:
    from dotenv import load_dotenv
    _env_file = Path(__file__).resolve().parent / ".env"
    if _env_file.exists():
        load_dotenv(_env_file, override=True)
except ImportError:
    pass

from fastapi import Depends, FastAPI, Query, HTTPException, WebSocket, WebSocketDisconnect, Request, Path as PathParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.middleware.gzip import GZipMiddleware

from scanner import cache, run_scan, run_rolling_scan, run_tradfi_scan, get_scan_status, \
    run_drip_scan, _run_synthesis_pass
from ws_hub import WebSocketHub
from models import (
    ScanResponse,
    ScanResult,
    ConsensusResponse,
    StatusResponse,
    WatchlistResponse,
    WatchlistUpdate,
    WatchlistAddRequest,
    GlobalMetricsResponse,
    SymbolSearchResult,
    SentimentResponse,
    StablecoinResponse,
    ConfluenceResponse,
    PositioningResponse,
    BacktestRequest,
    WalkForwardRequest,
    ExecutorInitRequest,
    ExecutorStatusResponse,
    ExecutorTradeResponse,
    WhitelistUpdate,
    WhitelistAddRequest,
    HLLeverageRequest,
    TradeLogRequest,
    TradeCloseLogRequest,
    PortfolioGroupResponse,
    PortfolioGroupCreate,
    PortfolioGroupUpdate,
    PortfolioGroupAddSymbol,
    PortfolioGroupReorder,
    WhaleTokenAddRequest,
    WhaleWalletLabelRequest,
    ChatRequest,
    ChatResponse,
    BriefingResponse,
    ModelsResponse,
    SetModelRequest,
    SetModelResponse,
)
from portfolio_groups import PortfolioGroupManager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)      # its INFO line is the full address of every request
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exchange symbol cache for search (lazy-loaded)
# ---------------------------------------------------------------------------

_exchange_symbols: Optional[List[dict]] = None
_exchange_symbols_lock = asyncio.Lock()
_EXCHANGE_SYMBOLS_JSON = Path(os.environ.get(
    "EXCHANGE_SYMBOLS_PATH",
    str(Path("/data" if Path("/data").is_dir() else ".") / "exchange_symbols.json"),
))
_EXCHANGE_SYMBOLS_MAX_AGE = 24 * 3600  # refresh daily


async def _load_exchange_symbols() -> List[dict]:
    """Load available trading pairs. Reads from disk cache first; fetches from
    exchanges only if stale or missing (avoids loading ccxt into RAM on every boot)."""
    global _exchange_symbols
    if _exchange_symbols is not None:
        return _exchange_symbols

    async with _exchange_symbols_lock:
        if _exchange_symbols is not None:
            return _exchange_symbols

        # Try disk cache first
        if _EXCHANGE_SYMBOLS_JSON.exists():
            try:
                import json as _json
                data = _json.loads(_EXCHANGE_SYMBOLS_JSON.read_text())
                age = time.time() - data.get("saved_at", 0)
                if age < _EXCHANGE_SYMBOLS_MAX_AGE and data.get("symbols"):
                    _exchange_symbols = data["symbols"]
                    logger.info("Loaded %d exchange symbols from disk cache (%.0fh old)",
                                len(_exchange_symbols), age / 3600)
                    return _exchange_symbols
            except Exception as exc:
                logger.warning("Failed to read exchange symbols cache: %s", exc)

        # Cache miss — fetch from exchanges (loads ccxt on demand)
        _exchange_symbols = await _fetch_exchange_symbols_live()
        return _exchange_symbols


async def _fetch_exchange_symbols_live() -> List[dict]:
    """Fetch symbol lists from 4 CEXes + Hyperliquid, save to disk, return result."""
    import ccxt.async_support as ccxt

    sym_map: dict = {}

    for exch_id in ("kraken", "kucoin", "binance", "bybit"):
        try:
            exchange = getattr(ccxt, exch_id)({"enableRateLimit": True})
            await exchange.load_markets()
            for sym, market in exchange.markets.items():
                quote = market.get("quote", "")
                if quote in ("USDT", "BTC") and market.get("active", True):
                    if sym in sym_map:
                        sym_map[sym]["exchanges"].append(exch_id)
                    else:
                        sym_map[sym] = {
                            "symbol": sym,
                            "base": market.get("base", ""),
                            "quote": quote,
                            "exchanges": [exch_id],
                        }
            await exchange.close()
            logger.info("Loaded exchange symbols from %s (%d total so far)", exch_id, len(sym_map))
        except Exception as exc:
            logger.warning("Failed to load markets from %s: %s", exch_id, exc)

    try:
        from hyperliquid_data import fetch_hyperliquid_metrics
        metrics = await fetch_hyperliquid_metrics()
        hl_added = 0
        for m in metrics.values():
            sym = f"{m.coin}/USDT"
            if sym in sym_map:
                sym_map[sym]["exchanges"].append("hyperliquid")
            else:
                sym_map[sym] = {
                    "symbol": sym,
                    "base": m.coin,
                    "quote": "USDT",
                    "exchanges": ["hyperliquid"],
                }
                hl_added += 1
        logger.info("Added %d Hyperliquid-only symbols (%d total)", hl_added, len(sym_map))
    except Exception as exc:
        logger.warning("Failed to load Hyperliquid symbols: %s", exc)

    result = sorted(sym_map.values(), key=lambda x: x["symbol"])

    # Persist to disk so next boot skips the ccxt import
    try:
        import json as _json
        tmp = _EXCHANGE_SYMBOLS_JSON.with_suffix(".tmp")
        tmp.write_text(_json.dumps({"saved_at": time.time(), "symbols": result}))
        tmp.rename(_EXCHANGE_SYMBOLS_JSON)
        logger.info("Saved %d exchange symbols to disk cache", len(result))
    except Exception as exc:
        logger.warning("Failed to save exchange symbols cache: %s", exc)

    return result


def _sync_cache_symbols() -> None:
    """Keep discovery authoritative even when legacy integrations call this helper."""
    from hyperliquid_universe import apply_universe
    apply_universe(cache)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Discover Hyperliquid markets and start periodic refresh."""
    # asyncio's default pool sizes itself from the host's core count (up to 32
    # threads on a large Railway host); DNS lookups and blocking calls need a few.
    import concurrent.futures
    asyncio.get_running_loop().set_default_executor(
        concurrent.futures.ThreadPoolExecutor(max_workers=int(os.environ.get("IO_WORKERS", "8")), thread_name_prefix="io"))
    # Records stored under tickers Hyperliquid renamed (FTM, MATIC, RNDR) move to the current
    # names before anything reads them; once per store, see ticker_renames.py.
    try:
        import ticker_renames
        await asyncio.to_thread(ticker_renames.migrate_stores)
    except Exception as e:
        logger.warning("Ticker rename migration failed (non-fatal): %s", e)
    from hyperliquid_universe import refresh, run_refresh
    await refresh(cache)
    asyncio.create_task(run_refresh(cache))
    # Stored candles checked against Hyperliquid in the background, weekly first (data_fetcher.verify_store).
    from data_fetcher import run_store_verification
    asyncio.create_task(run_store_verification())

    # Initialize signal log DB
    try:
        from signal_log import SignalLog
        sig_log = SignalLog.get()
        await sig_log.init()

        # Seed scanner signal-age map from persisted signal_events so
        # "fired Nago" survives Railway redeploys instead of resetting to fresh.
        try:
            first_seen_map = await sig_log.get_signal_first_seen_map()
            restored = 0
            for (sym, tf), (sig, ts) in first_seen_map.items():
                cache.signal_first_seen_at[(sym, tf)] = ts
                cache.signal_first_seen_label[(sym, tf)] = sig
                restored += 1
            logger.info("Signal-age seed: restored %d (symbol, tf) entries from DB", restored)
        except Exception as seed_exc:
            logger.warning("Signal-age seed failed (non-fatal): %s", seed_exc)
    except Exception as e:
        logger.warning("Signal log init failed (non-fatal): %s", e)

    # Start Telegram bot (if configured)
    try:
        from telegram_bot import get_telegram_bot
        bot = get_telegram_bot()
        await bot.start()
        if bot.app is not None:
            # The daily brief (tg_brief): 08:00 Europe/Rome by default, the Radar from memory
            import tg_brief
            tg_brief.set_map_provider(_setup_map_cached)
            asyncio.create_task(tg_brief.run_scheduler())
        accounts_api.start_background(_setup_map_cached)     # per-account alerts (REFLEX_ACCOUNTS)
    except Exception as e:
        logger.warning("Telegram bot init failed (non-fatal): %s", e)

    # Initialize position monitor (loads registry from disk)
    try:
        from position_monitor import PositionMonitor
        monitor = PositionMonitor.get()
        logger.info("Position monitor loaded (%d watchers)", len(monitor.watchers))
    except Exception as e:
        logger.warning("Position monitor init failed (non-fatal): %s", e)

    # Start drip scan loop (1 symbol/1s continuous) + synthesis pass (every 60s)
    asyncio.create_task(run_drip_scan(cache))
    asyncio.create_task(_periodic_scan())

    # On-chain whale tracker — runtime-toggleable via /api/admin/features.
    # Task always spawned; the loop checks the feature flag each cycle.
    logger.info("Whale tracker: task spawned (runtime-toggleable)")

    # Start CoinGlass drip loop (1 coin every 1.5s instead of 150 calls at once)
    try:
        from coinglass_data import run_coinglass_drip
        asyncio.create_task(run_coinglass_drip())
    except Exception as e:
        logger.warning("CoinGlass drip loop init failed (non-fatal): %s", e)

    # Shadow derivatives loop intentionally removed — it was a duplicate
    # fetcher whose only output was comparison logging. Scanner already uses
    # exchange_derivatives_data as a CoinGlass fallback in the main flow.

    # HyperLens "Sentiment Mode" — slim sentiment aggregator (50 wallets,
    # 10-min polling, latest-snapshot only, no trade reconstruction).
    # Always on; cost is now small enough to keep running by default.
    try:
        from hl_intelligence import run_hyperlens_loop
        asyncio.create_task(run_hyperlens_loop())
        logger.info("HyperLens: ENABLED (sentiment mode)")
    except Exception as e:
        logger.warning("HyperLens init failed (non-fatal): %s", e)

    # Wallet cohorts: whales and proven traders swept within a fixed share of the
    # Hyperliquid rate budget (COHORTS_WEIGHT_PER_MIN); COHORTS_ENABLED=0 turns it off.
    try:
        from cohorts.sweeper import enabled as cohorts_enabled, run_forever as run_cohorts
        if cohorts_enabled():
            asyncio.create_task(run_cohorts())
            logger.info("Cohorts: ENABLED")
    except Exception as e:
        logger.warning("Cohorts init failed (non-fatal): %s", e)

    # Proven traders: a steady list of large accounts, read once an hour; PROVEN_TRADERS_ENABLED=0 turns it off.
    try:
        import proven_service
        if proven_service.enabled():
            asyncio.create_task(proven_service.run_forever())
    except Exception as e:
        logger.warning("Proven traders init failed (non-fatal): %s", e)

    # Stored fills of the tracked wallets (trader profiles read them); FILLS_STORE_ENABLED=0 turns it off.
    try:
        import hl_fills
        if hl_fills.enabled():
            asyncio.create_task(hl_fills.run_forever())
            logger.info("Fills store: ENABLED")
    except Exception as e:
        logger.warning("Fills store init failed (non-fatal): %s", e)

    # Memory log line every 10 min, and the volume files' page cache (billed as RAM)
    # dropped every minute (memlog.py); MEMLOG=0 / CACHE_RELEASE=0 turn either off.
    import memlog
    asyncio.create_task(memlog.run_forever())
    # Names the line that stops the event loop for a second or more (loop_watch.py).
    from loop_watch import LoopWatch
    asyncio.create_task(LoopWatch().run())

    # Market history for the scanner's history drawer: one breadth row per closed day
    try:
        from market_history import run_forever as run_market_history
        asyncio.create_task(run_market_history())
    except Exception as e:
        logger.warning("Market history init failed (non-fatal): %s", e)

    # Smart money and whales long/short at each daily close, kept past the sweep's retention (market history page)
    try:
        from wallet_history import run_forever as run_wallet_history
        asyncio.create_task(run_wallet_history())
    except Exception as e:
        logger.warning("Wallet history init failed (non-fatal): %s", e)

    # Derive's Smart options wallets after the drawer's seed: Cowboy's daily file, read every few hours
    try:
        from derive_wallets import run_forever as run_derive_counts
        asyncio.create_task(run_derive_counts())
    except Exception as e:
        logger.warning("Derive counts init failed (non-fatal): %s", e)

    # Forward shadow log for RCCE exits (research; reads 1D results once a day, never trades)
    try:
        from exit_shadow import run_exit_shadow
        asyncio.create_task(run_exit_shadow(cache))
    except Exception as e:
        logger.warning("Exit shadow log init failed (non-fatal): %s", e)

    # Start WebSocket heartbeat (keeps Railway proxy from dropping idle connections)
    asyncio.create_task(run_setup_watch())
    # Unusual moves (unusual.py): one metaAndAssetCtxs read a minute, idle or not, for the bell and Telegram
    try:
        import unusual
        asyncio.create_task(unusual.run())
    except Exception as e:
        logger.warning("Unusual moves monitor init failed (non-fatal): %s", e)
    # The spike log (spike_log.py): 20% hours and what a trade against each returned; nothing is traded
    try:
        import spike_log
        asyncio.create_task(spike_log.run())
    except Exception as e:
        logger.warning("Spike log init failed (non-fatal): %s", e)
    # The Radar's forward record: one 1D reading per coin per daily close (docs/reviews/radar-forward-test.md)
    try:
        import radar_log
        asyncio.create_task(radar_log.run(lambda: _setup_map_build("1d"), _radar_day_ago, _radar_candles))
    except Exception as e:
        logger.warning("Radar log init failed (non-fatal): %s", e)
    asyncio.create_task(WebSocketHub.get().run_heartbeat())

    # Start Binance price ticker relay (sub-second price updates)
    try:
        from price_ticker import PriceTicker
        asyncio.create_task(PriceTicker.get().run())
    except Exception as e:
        logger.warning("Price ticker init failed (non-fatal): %s", e)

    # Initialize assistant memory + market monitor — runtime-toggleable.
    # The monitor diffs scanner state every 5 min and pushes WebSocket
    # insight events. Template-based (no LLM call). Task always spawned;
    # the loop checks the feature flag each cycle.
    try:
        from assistant_memory import ConversationMemory, run_market_monitor
        await ConversationMemory.get().init()
        asyncio.create_task(run_market_monitor(interval=300))
        logger.info("Market monitor: task spawned (runtime-toggleable)")
    except Exception as e:
        logger.warning("Assistant memory init failed (non-fatal): %s", e)

    yield

    # First, since it is quick: save the latest wallet readings, so the next start restores
    # fresh positions instead of waiting 20-30 minutes for the sweep (hourly saves are too old).
    try:
        from hl_intelligence import _snapshots
        from hl_persistence import save_snapshots
        save_snapshots(_snapshots)
    except Exception:
        logger.debug("HyperLens snapshot shutdown save failed")

    from setup_research_service import stop_setup_research
    await stop_setup_research(cache)

    # Force-save OHLCV cache on shutdown (survives redeploys)
    try:
        from data_fetcher import _ohlcv_store
        _ohlcv_store.save_to_disk(force=True)
    except Exception:
        logger.debug("OHLCV cache shutdown save failed")


    # Shutdown Telegram bot
    try:
        from telegram_bot import get_telegram_bot
        bot = get_telegram_bot()
        await bot.stop()
    except Exception:
        pass


_backtest_running = False  # Flag to pause scans during backtest


def _set_backtest_running(val: bool):
    """Set backtest flag + mirror on cache for drip loop access."""
    global _backtest_running
    _backtest_running = val
    cache._backtest_running = val


async def _periodic_scan():
    """Synthesis pass every 60s + TradFi + housekeeping.

    The drip loop (run_drip_scan) continuously populates _results_by_sym
    with raw engine results. This loop runs every 60s to:
    1. Synthesize signals (positioning, consensus, divergence, agent layer)
    2. Run TradFi scans (every 15th cycle)
    3. Update signal outcomes, position monitor, OHLCV cache
    """
    global _backtest_running
    _executor_auto_started = False
    _backtest_defer_count = 0
    _cycle = 0
    _TRADFI_EVERY = 15

    # Wait for drip loop to populate some results
    await asyncio.sleep(15)

    while True:
        if _backtest_running:
            _backtest_defer_count += 1
            if _backtest_defer_count > 40:
                from backtest.runner import list_backtests
                active = any(
                    bt["status"] in ("pending", "fetching", "replaying")
                    for bt in list_backtests()
                )
                if not active:
                    logger.warning("_backtest_running stuck (no active backtest) — force resetting")
                    _set_backtest_running(False)
                    _backtest_defer_count = 0
                    continue
            logger.info("Scan deferred — backtest in progress (defer #%d)", _backtest_defer_count)
            await asyncio.sleep(30)
            continue
        _backtest_defer_count = 0
        _cycle += 1

        try:
            # Synthesis pass — cross-symbol signals from drip results
            logger.info("Synthesis pass #%d ...", _cycle)
            await _run_synthesis_pass(cache)

            # TradFi scan (first cycle + every 15th cycle)
            if _cycle == 1 or _cycle % _TRADFI_EVERY == 0:
                try:
                    await run_tradfi_scan(cache)
                except Exception:
                    logger.warning("TradFi scan failed (non-fatal)", exc_info=True)

            # Update signal outcomes with current prices
            try:
                from signal_log import SignalLog
                sig_log = SignalLog.get()
                current_prices = {
                    r["symbol"]: r["price"]
                    for r in cache.results.get("4h", [])
                    if r.get("price")
                }
                if current_prices and await sig_log.update_outcomes(current_prices):
                    from signal_analytics import shared as shared_analytics
                    shared_analytics(sig_log).invalidate_cache()     # win rates follow new outcomes
            except Exception:
                logger.debug("Signal outcome update failed (non-fatal)")

            # Notify position watchers about regime/signal changes
            try:
                from position_monitor import PositionMonitor
                monitor = PositionMonitor.get()
                await monitor.on_scan_complete(cache.results)
            except Exception:
                logger.debug("Position monitor notification failed (non-fatal)")

            # Auto-initialize executor after first successful scan
            if not _executor_auto_started:
                _executor_auto_started = True
                await _auto_init_executor()

            # Persist OHLCV cache to disk (debounced — saves at most every 2 min)
            try:
                from data_fetcher import _ohlcv_store
                _ohlcv_store.save_to_disk()
            except Exception:
                logger.debug("OHLCV cache save failed (non-fatal)")
        except Exception as e:
            logger.error("Synthesis pass #%d failed: %s", _cycle, e)

        # Idle throttle: synthesize every 60s when active; slow to ~5 min
        # when nobody is watching. Position monitor / outcomes still tick.
        try:
            from activity import is_active, idle_sleep
            if is_active():
                await asyncio.sleep(60)
            else:
                await idle_sleep(int(os.environ.get("IDLE_SYNTHESIS_S", "300")))
        except Exception:
            await asyncio.sleep(60)


async def _auto_init_executor():
    """Auto-initialize and enable the executor after first scan.

    This ensures the executor is always running after a Railway redeploy
    without requiring manual "Initialize" button clicks.
    """
    try:
        from executor import init_executor, get_executor

        executor = get_executor()
        if executor and executor.initialized:
            logger.info("Executor already initialized — skipping auto-init")
            return

        logger.info("Auto-initializing executor (paper mode)...")
        executor = await init_executor(
            mode="paper",
            balance=10000.0,
            scanner_symbols=cache.symbols,
        )
        executor.enabled = True
        logger.info(
            "Executor auto-initialized and enabled: %d pairs available",
            len(executor.pair_map),
        )
    except Exception as e:
        logger.warning("Failed to auto-initialize executor: %s (non-fatal)", e)


app = FastAPI(title="RCCE Scanner API", version="4.0", lifespan=lifespan)

# Wallet sign-in and per-account lists (accounts_api.py); off unless REFLEX_ACCOUNTS is set.
import accounts_api
from accounts_api import require_holder as _holder_only, require_owner_when_public as _owner_only
app.include_router(accounts_api.router)

# Usage beacon, invite codes and the owner's Intel page (usage_api.py).
import usage_api
app.include_router(usage_api.router)

# ETag + 304 for unchanged JSON GETs (egress.py). Added before GZip so it sits
# inside it and hashes the plain body.
import egress
import edge
# Shared CDN cache headers for the edge feeds (edge.py). Innermost, so the ETag
# middleware below keeps the browser Cache-Control it sets.
app.add_middleware(edge.EdgeCacheMiddleware)
app.add_middleware(egress.ConditionalGetMiddleware)

# GZip responses > 500 bytes — reduces network egress ~70-80% for JSON payloads
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=500)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    # The shared worker reads ETag to send If-None-Match itself; preflights are
    # cached for 2 hours (the browsers' cap) instead of 10 minutes.
    expose_headers=["ETag"],
    max_age=7200,
)

# Paths that must NOT count as user activity (health checks, uptime pingers,
# and the activity/memory diagnostics themselves) — otherwise the app would
# never idle.
_NO_ACTIVITY_PATHS = frozenset({
    "/health",
    "/api/status",
    "/api/net-stats",
    "/api/admin/activity",
    "/api/admin/memory-snapshot",
})


@app.middleware("http")
async def _activity_middleware(request, call_next):
    """Mark the app active on genuine API traffic so it wakes from idle."""
    path = request.url.path
    # Server-side access control (access.py): only when REFLEX_ACCESS_CODE is set.
    import access
    if request.method != "OPTIONS" and not access.allowed(path, request.headers, request.query_params) \
            and not edge.request_allowed(request.method, path, request.headers, request.query_params):
        # This middleware sits outside CORS, so the header is added here for the
        # browser to read the 401 and show the login screen.
        return JSONResponse({"detail": "Login required"}, status_code=401,
                            headers={"Access-Control-Allow-Origin": "*"})
    if not access.write_allowed(request.method, path, request.headers):
        return JSONResponse({"detail": "Admin key required for changes"}, status_code=403,
                            headers={"Access-Control-Allow-Origin": "*"})
    if path.startswith("/api/") and path not in _NO_ACTIVITY_PATHS:
        try:
            from activity import mark_active
            mark_active("http")
        except Exception:
            pass
    return await call_next(request)


# Per-client token buckets on the expensive endpoints (ratelimit.py); 429 + Retry-After.
import ratelimit as _ratelimit
app.add_middleware(_ratelimit.RateLimitMiddleware)

# Outermost: counts bytes as sent, after gzip (see /api/net-stats).
app.add_middleware(egress.EgressCounterMiddleware)


@app.get("/api/edge/key")
async def edge_key():
    """Whether pages should read the heavy feeds through the CDN, and the key for their URLs (edge.py)."""
    return JSONResponse(edge.key_response(), headers={"Cache-Control": "no-store"})


@app.get("/api/net-stats")
async def net_stats():
    """Approximate bytes sent per endpoint and over the WebSocket since start (read-only)."""
    snap = egress.snapshot(ws_clients=WebSocketHub.get().counts())
    snap["rate_limited"] = dict(_ratelimit.LIMITED)
    # Hyperliquid weight by consumer (scanner, positions, fills, cohorts, other) against the shared budget.
    import hl_calls
    snap["hyperliquid_budget"] = hl_calls.budget_status()
    return snap


# ---------------------------------------------------------------------------
# WebSocket — real-time scan event streaming
# ---------------------------------------------------------------------------

@app.websocket("/ws/scan")
async def websocket_scan(websocket: WebSocket):
    """Real-time scan data push. Runs alongside REST — additive, not a replacement.

    Events sent: see ws_hub.py. Client can send: {"type": "refresh"} to request
    immediate full state (protocol 1). Protocol 2 (``?v=2``, the current frontend)
    gets no scan state here (it fetches over HTTP) and sends {"type": "pause"} /
    {"type": "resume"} as its tab is hidden / shown.
    """
    import access
    if not access.allowed("/ws/scan", websocket.headers, websocket.query_params):
        await websocket.close(code=4401)
        return
    from price_ticker import PriceTicker
    hub = WebSocketHub.get()
    protocol = 2 if websocket.query_params.get("v") == "2" else 1
    await hub.connect(websocket, protocol)
    try:
        if protocol == 2:
            await hub.send_to(websocket, PriceTicker.get().snapshot_event())
        else:
            # Send current cached state immediately on connect
            await hub.send_to(websocket, {
                "type": "synthesis-complete",
                "data": {
                    "results_4h": cache.get_results("4h"),
                    "results_1d": cache.get_results("1d"),
                    "consensus_4h": cache.consensus.get("4h"),
                    "consensus_1d": cache.consensus.get("1d"),
                    "meta": {"cache_age": cache.get_cache_age(), "timestamp": time.time()},
                },
                "ts": time.time(),
            })
        last_refresh = time.time()          # the connect just sent the state
        while True:
            data = await websocket.receive_text()
            try:
                import json
                msg = json.loads(data)
                if msg.get("type") in ("pause", "resume"):
                    hub.set_paused(websocket, msg["type"] == "pause")
                    if msg["type"] == "resume":
                        await hub.send_to(websocket, PriceTicker.get().snapshot_event())
                elif msg.get("type") == "refresh" and protocol == 1:
                    # The full state is ~1 MB on the wire: at most one per connection a minute.
                    if time.time() - last_refresh < 60:
                        continue
                    last_refresh = time.time()
                    await hub.send_to(websocket, {
                        "type": "synthesis-complete",
                        "data": {
                            "results_4h": cache.get_results("4h"),
                            "results_1d": cache.get_results("1d"),
                            "consensus_4h": cache.consensus.get("4h"),
                            "consensus_1d": cache.consensus.get("1d"),
                            "meta": {"cache_age": cache.get_cache_age(), "timestamp": time.time()},
                        },
                        "ts": time.time(),
                    })
            except Exception:
                pass  # Ignore malformed messages
    except WebSocketDisconnect:
        hub.disconnect(websocket)
    except Exception:
        hub.disconnect(websocket)


# ---------------------------------------------------------------------------
# Scan endpoints
# ---------------------------------------------------------------------------

@app.get("/api/scan")
async def scan(
    timeframe: str = Query("4h", description="4h or 1d"),
    regime: Optional[str] = Query(None),
    signal: Optional[str] = Query(None),
    view: str = Query("full", pattern="^(full|list)$",
                      description="list: the fields the scanner pages read (scan_view.py)"),
):
    """Return cached scan results, filtered by regime/signal.

    Encoding ~200 rows through the response model was the largest steady CPU cost
    (every open tab polls both timeframes each minute), so the encoded body is kept
    until the next synthesis pass replaces the results, and at most 30 seconds.
    ``as_of`` is when the results were computed (the last completed scan pass); ``stale``
    says it is older than the scan limit in degrade.py (the results are the last good ones).
    """
    import json
    from fastapi.responses import Response
    body, etag = _scan_body(timeframe, regime, signal, view)
    import degrade
    head = json.dumps({"scan_running": cache.is_scanning, "cache_age_seconds": cache.get_cache_age(),
                       "as_of": cache.last_scan_time,
                       "stale": degrade.is_stale(cache.last_scan_time, degrade.scan_limit())})
    return Response(content=head[:-1] + "," + body[1:], media_type="application/json",
                    headers={"ETag": etag})


_SCAN_BODY_CACHE: Dict[tuple, tuple] = {}


def _scan_body(timeframe: str, regime: Optional[str], signal: Optional[str], view: str) -> tuple:
    """(encoded body without the per-request head, its ETag), kept per scan pass."""
    import json
    from fastapi.encoders import jsonable_encoder
    import scan_view
    source = cache.results.get(timeframe)
    consensus = cache.consensus.get(timeframe)
    key = (timeframe, regime, signal, view, id(source), id(consensus), int(time.time() // 30))
    hit = _SCAN_BODY_CACHE.get(key)
    if hit:
        return hit
    encoded = jsonable_encoder(ScanResponse(
        results=cache.get_results(timeframe, regime=regime, signal=signal),
        scan_running=False, cache_age_seconds=0.0, consensus=consensus,
    ))
    encoded.pop("scan_running", None)
    encoded.pop("cache_age_seconds", None)
    if view == "list":
        encoded["results"] = scan_view.list_rows(encoded["results"])
    elif view == "sparklines":
        encoded = {"sparklines": scan_view.sparklines(encoded["results"])}
    body = json.dumps(encoded, separators=(",", ":"))
    while len(_SCAN_BODY_CACHE) >= 10:   # both timeframes and views plus a few filters
        _SCAN_BODY_CACHE.pop(next(iter(_SCAN_BODY_CACHE)))
    # ETag from the results alone: the cache age in the head changes every call.
    out = (body, egress.etag_for(body.encode()))
    _SCAN_BODY_CACHE[key] = out
    return out


@app.get("/api/scan/sparklines")
async def scan_sparklines(timeframe: str = Query("4h", pattern="^(4h|1d)$")):
    """Symbol -> its last 24 closes: the part of the scan list that changes only when a candle
    closes, so its ETag holds between candles (the list view leaves it out)."""
    from fastapi.responses import Response
    body, etag = _scan_body(timeframe, None, None, "sparklines")
    return Response(content=body, media_type="application/json", headers={"ETag": etag})


@app.get("/api/scan/row")
async def scan_row(
    symbol: str = Query(..., min_length=1, max_length=40),
    timeframe: str = Query("4h", pattern="^(4h|1d)$"),
    market: Optional[str] = Query(None, pattern="^(perpetual|spot)$"),
):
    """One coin's full scan row (every field), for the coin page and the detail panel."""
    from fastapi.encoders import jsonable_encoder
    import scan_view
    row = scan_view.find_row(cache.get_results(timeframe), symbol, market)
    if row is None:
        raise HTTPException(status_code=404, detail="Not in the scan")
    return {"as_of": cache.last_scan_time, "row": jsonable_encoder(ScanResult(**row))}


@app.get("/api/tradfi")
async def tradfi_scan(
    timeframe: str = Query("4h", description="4h or 1d"),
    regime: Optional[str] = Query(None),
    signal: Optional[str] = Query(None),
):
    """Return cached TradFi (HIP-3) scan results."""
    items = cache.tradfi_results.get(timeframe, [])
    if regime is not None:
        regime_upper = regime.upper()
        items = [r for r in items if r.get("regime", "").upper() == regime_upper]
    if signal is not None:
        signal_upper = signal.upper()
        items = [r for r in items if r.get("signal", "").upper() == signal_upper]
    return {
        "results": items,
        "scan_running": cache.is_scanning,
        "cache_age_seconds": cache.get_cache_age(),
    }


# ── TradFi symbol management ──────────────────────────────────────────────

@app.get("/api/tradfi/symbols")
async def list_tradfi_symbols():
    """Return the current TradFi symbol list."""
    from data_fetcher import get_tradfi_symbols
    return {"symbols": get_tradfi_symbols()}


@app.post("/api/tradfi/symbols")
async def add_tradfi_sym(body: dict):
    """Add a TradFi symbol. Body: {coin, name, category, yf}"""
    from data_fetcher import add_tradfi_symbol
    coin = body.get("coin", "").strip()
    name = body.get("name", "").strip()
    category = body.get("category", "Equities").strip()
    yf = body.get("yf", "").strip()
    if not coin or not name or not yf:
        return JSONResponse({"error": "coin, name, and yf are required"}, status_code=400)
    try:
        entry = add_tradfi_symbol(coin, name, category, yf)
        return {"ok": True, "entry": entry}
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=409)


@app.delete("/api/tradfi/symbols/{coin}")
async def remove_tradfi_sym(coin: str):
    """Remove a TradFi symbol by coin ticker."""
    from data_fetcher import remove_tradfi_symbol
    removed = remove_tradfi_symbol(coin)
    if not removed:
        return JSONResponse({"error": f"{coin} not found"}, status_code=404)
    return {"ok": True}


@app.get("/api/consensus")
async def consensus(timeframe: str = Query("4h"), market: str = Query(None, pattern="^(perpetual|spot)$")):
    """Return market consensus for a timeframe."""
    from scanner import compute_consensus
    c = compute_consensus([r for r in cache.get_results(timeframe) if r.get("market_kind") == market]) if market else cache.consensus.get(timeframe, {"consensus": "MIXED", "strength": 0})
    return ConsensusResponse(consensus=c["consensus"], strength=c["strength"], timeframe=timeframe)


@app.get("/api/global-metrics")
async def global_metrics():
    """Return latest global market metrics (BTC dominance, market caps)."""
    gm = cache.global_metrics
    if gm is None:
        return GlobalMetricsResponse()
    return GlobalMetricsResponse(**gm)


@app.get("/api/alt-season")
async def alt_season(timeframe: str = Query("4h")):
    """Return alt-season gauge for a timeframe."""
    gauge = cache.alt_season.get(timeframe)
    if gauge is None:
        return {"score": 0.0, "label": "COLD", "alts_up": 0, "total_alts": 0, "btc_dominance": None}
    return gauge


@app.get("/api/status")
async def status():
    return get_scan_status()


# ---------------------------------------------------------------------------
# Feature flag admin (runtime toggles, persisted to /data/feature_flags.json)
# ---------------------------------------------------------------------------

@app.get("/api/admin/memory-snapshot")
async def admin_memory_snapshot():
    """Deep inventory of in-memory data structures + process RSS.

    Walks every known dict/deque/list across hl_intelligence, the scanner
    cache, OHLCV store, signal log, and the bridge cache; deep-sizes each
    (numpy.ndarray uses .nbytes for accuracy); reports process RSS via
    psutil; and returns the top 15 object types by aggregate size from
    a gc walk.

    Use this to find unexpected memory consumers before guessing what to cut.
    Walk takes ~1-3 seconds depending on heap size.
    """
    import memory_diag
    # Run the heavy walk off the event loop so we don't block other requests
    return await asyncio.to_thread(memory_diag.full_report)


@app.api_route("/api/admin/memory-cleanup", methods=["GET", "POST"])
async def admin_memory_cleanup():
    """Active memory cleanup. Returns before/after RSS + what was cleared.

    Steps:
      1. Clear regenerable caches (engine cache, OHLCV TTL, CCXT markets,
         per-exchange metric snapshots — all rebuilt on next scan)
      2. Run gc.collect() x3 (frees Python objects with cyclic refs)
      3. Call glibc malloc_trim(0) to release unused arena memory back to OS

    Doesn't touch:
      - OHLCV pickle store (the actual scan history)
      - HyperLens snapshots/consensus (the actual sentiment data)
      - Signal log SQLite handle
      - WebSocket connections

    Note: This frees process RSS, but Railway's CYCLE-AVERAGED billing for
    GB-minutes already accumulated is permanent. The cleanup helps the
    AVERAGE going forward (and shrinks the chart you see), not retroactively.
    """
    import memory_diag
    return await asyncio.to_thread(memory_diag.cleanup)


@app.get("/api/admin/features")
async def admin_get_features():
    """Return current feature flag state + available presets + activity mode."""
    import feature_flags as ff
    try:
        import activity
        act = activity.get_state()
    except Exception:
        act = None
    return {
        "flags": ff.get_all_flags(),
        "presets": list(ff.PRESETS.keys()),
        "defaults": ff.DEFAULTS,
        "activity": act,
    }


@app.get("/api/admin/activity")
async def admin_get_activity():
    """Live active/idle state — for the Settings badge (excluded from
    activity tracking so polling it never keeps the app awake)."""
    import activity
    return activity.get_state()


@app.post("/api/admin/features")
async def admin_set_features(payload: dict):
    """Update one or more feature flags. Payload shape:

        {"flags": {"hyperlens_enabled": false, ...}}
        OR
        {"preset": "idle" | "normal" | "power"}

    Returns the full flag state after the update.
    """
    import feature_flags as ff
    if not isinstance(payload, dict):
        return {"error": "expected JSON object", "flags": ff.get_all_flags()}

    preset = payload.get("preset")
    if preset is not None:
        try:
            updated = ff.apply_preset(preset)
        except ValueError as exc:
            return {"error": str(exc), "flags": ff.get_all_flags()}
        return {"flags": updated, "applied_preset": preset}

    updates = payload.get("flags", {})
    if not isinstance(updates, dict):
        return {"error": "flags must be an object", "flags": ff.get_all_flags()}
    updated = ff.update_flags(updates)
    return {"flags": updated}


@app.get("/api/ohlcv-cache/status")
async def ohlcv_cache_status():
    """Return OHLCVStore status: entries per timeframe, disk file info."""
    from data_fetcher import _ohlcv_store, _OHLCV_CACHE_PATH
    import os

    disk_info = {}
    if _OHLCV_CACHE_PATH.exists():
        stat = _OHLCV_CACHE_PATH.stat()
        disk_info = {
            "path": str(_OHLCV_CACHE_PATH),
            "size_kb": round(stat.st_size / 1024, 1),
            "age_min": round((time.time() - stat.st_mtime) / 60, 1),
        }

    tf_counts = {}
    for tf in ("4h", "1d", "1w"):
        syms = _ohlcv_store.symbols_cached(tf)
        if syms:
            # Sample bar counts
            bars = []
            for s in syms[:5]:
                cached = _ohlcv_store.get(s, tf)
                if cached:
                    bars.append(len(cached.get("close", [])))
            tf_counts[tf] = {
                "symbols": len(syms),
                "sample_bars": bars,
            }

    return {
        "total_entries": _ohlcv_store.count(),
        "timeframes": tf_counts,
        "disk": disk_info,
    }



@app.get("/api/debug/sm-test")
async def debug_sm_test():
    """Debug: test HyperLens consensus attachment."""
    try:
        from hl_intelligence import get_all_consensus
        hl = get_all_consensus()
        # Check BTC
        btc = hl.get("BTC")
        # Check what scan results have
        results_4h = cache.results.get("4h", [])
        btc_result = next((r for r in results_4h if r.get("symbol") == "BTC/USDT"), None)
        return {
            "consensus_count": len(hl),
            "consensus_keys_sample": list(hl.keys())[:10],
            "btc_consensus": {
                "trend": btc.trend if btc else None,
                "total_tracked": btc.total_tracked if btc else 0,
            } if btc else None,
            "btc_result_has_sm": "smart_money" in btc_result if btc_result else False,
            "btc_result_keys": sorted(btc_result.keys())[:10] if btc_result else [],
        }
    except Exception as e:
        return {"error": str(e)}


@app.post("/api/scan/refresh")
async def trigger_scan():
    """Trigger a manual scan."""
    if cache.is_scanning:
        return {"ok": False, "message": "Scan already in progress"}
    asyncio.create_task(run_scan(cache))
    return {"ok": True, "message": "Scan started"}


# ---------------------------------------------------------------------------
# Starred Favorites — TG alert filter (separate from scanner watchlist)
# ---------------------------------------------------------------------------

import favorites as fav_store  # noqa: E402 (after env/logging setup)


@app.get("/api/favorites")
async def get_favorites_endpoint():
    """Return the user's starred pairs (used to filter TG alerts)."""
    return {"symbols": sorted(fav_store.get())}


@app.post("/api/favorites/{symbol:path}")
async def add_favorite_endpoint(symbol: str):
    """Star a symbol — TG will alert on it even when not held."""
    fav_store.add(symbol)
    return {"ok": True, "symbols": sorted(fav_store.get())}


@app.delete("/api/favorites/{symbol:path}")
async def remove_favorite_endpoint(symbol: str):
    """Un-star a symbol."""
    fav_store.remove(symbol)
    return {"ok": True, "symbols": sorted(fav_store.get())}


# ---------------------------------------------------------------------------
# Watchlist / custom ticker endpoints
# ---------------------------------------------------------------------------

@app.get("/api/watchlist")
async def get_watchlist():
    return WatchlistResponse(symbols=cache.symbols)


@app.post("/api/watchlist")
async def update_watchlist(body: WatchlistUpdate):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.post("/api/watchlist/add")
async def add_to_watchlist(body: WatchlistAddRequest):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.delete("/api/watchlist/{symbol}")
async def remove_from_watchlist(symbol: str):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.get("/api/watchlist/search")
async def search_symbols(q: str = Query(..., min_length=1, description="Search query")):
    """Search the verified Hyperliquid universe."""
    from hyperliquid_universe import MARKETS
    available = [{**m, "exchanges": ["hyperliquid"]} for m in MARKETS.values()]
    query = q.upper()
    matches = [
        SymbolSearchResult(**s)
        for s in available
        if query in s["symbol"].upper() or query in s["base"].upper()
    ]
    return {"results": matches[:50]}  # Limit to 50 results


@app.post("/api/watchlist/reset")
async def reset_watchlist():
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.post("/api/watchlist/clear")
async def clear_watchlist():
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.post("/api/watchlist/full")
async def full_watchlist():
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.get("/api/groups")
async def list_groups():
    """Compatibility endpoint: one exchange-owned market collection."""
    return [{"id": "hyperliquid", "name": "Hyperliquid", "symbols": cache.symbols,
             "color": "#97FCE4", "order": 0, "pinned": True}]


@app.get("/api/universe")
async def market_universe(timeframe: str = Query("1d", pattern="^(4h|1d)$")):
    import hyperliquid_universe as universe
    from spot_quality import volume_reason, MIN_SPOT_VOLUME
    ready = {r["symbol"] for r in cache.get_results(timeframe)}
    markets = []
    for symbol, market in universe.MARKETS.items():
        reason = volume_reason(market) or getattr(cache, "spot_quality", {}).get((symbol, timeframe))
        markets.append({**market, "exclusion_reason": reason,
                        "analysis_status": "excluded" if reason else "ready" if symbol in ready else "pending",
                        "candles_checked_at": cache._results_by_sym.get(symbol, {}).get(timeframe, {}).get("candles_checked_at")})
    return {"updated_at": universe.UPDATED_AT, "stale": universe.STALE,
            "spot_min_volume_usd": MIN_SPOT_VOLUME, "markets": markets}



@app.post("/api/groups")
async def create_group(body: PortfolioGroupCreate):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.put("/api/groups/{group_id}")
async def update_group(group_id: str, body: PortfolioGroupUpdate):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.delete("/api/groups/{group_id}")
async def delete_group(group_id: str):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.post("/api/groups/{group_id}/symbols")
async def add_symbol_to_group(group_id: str, body: PortfolioGroupAddSymbol):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.post("/api/groups/{group_id}/symbols/batch")
async def add_symbols_batch(group_id: str, body: dict):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.delete("/api/groups/{group_id}/symbols/{symbol:path}")
async def remove_symbol_from_group(group_id: str, symbol: str):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.post("/api/groups/reorder")
async def reorder_groups(body: PortfolioGroupReorder):
    raise HTTPException(status_code=409, detail="Markets are managed automatically from Hyperliquid listings.")


@app.get("/api/sentiment")
async def sentiment():
    """Return Fear & Greed Index."""
    s = cache.sentiment
    if s is None:
        return SentimentResponse()
    return SentimentResponse(**s)


@app.get("/api/stablecoin")
async def stablecoin():
    """Return stablecoin supply data."""
    sc = cache.stablecoin
    if sc is None:
        return StablecoinResponse()
    return StablecoinResponse(**sc)


@app.get("/api/positioning/{symbol}")
async def positioning(symbol: str):
    """Return positioning data for a symbol (Binance / Hyperliquid)."""
    from hyperliquid_universe import MARKETS
    symbol = symbol.upper() if symbol.upper() in MARKETS else symbol.upper().replace("-", "/")
    # Find in latest scan results
    for tf in ("4h", "1d"):
        for r in cache.results.get(tf, []):
            if r.get("symbol") == symbol and r.get("positioning"):
                return PositioningResponse(**r["positioning"])
    return PositioningResponse()


# --- Cross-exchange funding / OI widget ------------------------------------

# In-memory TTL cache so repeated CoinPage opens don't spam exchange APIs.
_cross_exchange_cache: Dict[str, tuple] = {}  # symbol -> (expires_at, payload)
_CROSS_EXCHANGE_TTL_S = 60


@app.get("/api/positioning/cross-exchange/{symbol:path}")
async def cross_exchange_positioning(symbol: str):
    """Return funding rate + open interest for a symbol across Binance,
    Bybit, and Hyperliquid side-by-side. Cached 60s.

    Payload shape::

        {
          "symbol": "BTC/USDT",
          "exchanges": [
            {"name": "Binance", "available": true, "funding_rate_hourly": 0.0000125,
             "funding_rate_8h_pct": 0.01, "open_interest_usd": 12500000000.0,
             "mark_price": 69123.4},
            ...
          ],
          "funding_spread_bp": 2.4,   // max-min across exchanges, in basis points (8h)
          "dominant_oi": "Binance"
        }
    """
    from hyperliquid_universe import MARKETS
    symbol = symbol.upper() if symbol.upper() in MARKETS else symbol.upper().replace("-", "/")
    if "/" not in symbol:
        symbol = f"{symbol}/USDT"

    now = time.time()
    cached = _cross_exchange_cache.get(symbol)
    if cached and cached[0] > now:
        return cached[1]

    # Prefer data already sitting in the scan cache — it's usually fresh.
    bn = cache._last_binance_metrics.get(symbol) if cache._last_binance_metrics else None
    hl = cache._last_hl_metrics.get(symbol) if cache._last_hl_metrics else None
    by = cache._last_bybit_metrics.get(symbol) if getattr(cache, "_last_bybit_metrics", None) else None

    # Fill the gaps on-demand (Bybit + HL aren't always populated for this symbol).
    from binance_futures_data import fetch_binance_futures_metrics
    from hyperliquid_data import fetch_hyperliquid_metrics
    from bybit_futures_data import fetch_bybit_futures_metrics

    async def _safe(coro):
        try:
            return await asyncio.wait_for(coro, timeout=6.0)
        except Exception:
            return None

    # Run the missing fetches in parallel
    tasks = {}
    if bn is None:
        tasks["bn"] = _safe(fetch_binance_futures_metrics([symbol]))
    if hl is None:
        tasks["hl"] = _safe(fetch_hyperliquid_metrics())
    if by is None:
        tasks["by"] = _safe(fetch_bybit_futures_metrics([symbol]))

    if tasks:
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        for key, res in zip(tasks.keys(), results):
            if isinstance(res, Exception) or not res:
                continue
            if key == "bn":
                bn = res.get(symbol)
            elif key == "hl":
                hl = res.get(symbol)
            elif key == "by":
                by = res.get(symbol)

    def _row(name: str, m):
        if m is None:
            return {"name": name, "available": False}
        fr_hourly = float(getattr(m, "funding_rate", 0.0) or 0.0)
        oi_usd = float(getattr(m, "open_interest", 0.0) or 0.0)
        mark = float(getattr(m, "mark_price", 0.0) or 0.0)
        return {
            "name": name,
            "available": oi_usd > 0 or fr_hourly != 0,
            "funding_rate_hourly": fr_hourly,
            "funding_rate_8h_pct": round(fr_hourly * 8 * 100, 4),
            "open_interest_usd": oi_usd,
            "mark_price": mark,
        }

    exchanges = [_row("Binance", bn), _row("Bybit", by), _row("Hyperliquid", hl)]
    live = [e for e in exchanges if e.get("available")]

    funding_spread_bp = 0.0
    dominant_oi = None
    if live:
        fundings_8h = [e["funding_rate_8h_pct"] for e in live]
        funding_spread_bp = round((max(fundings_8h) - min(fundings_8h)) * 100.0, 2)  # % → bp
        dominant = max(live, key=lambda e: e["open_interest_usd"])
        dominant_oi = dominant["name"]

    payload = {
        "symbol": symbol,
        "exchanges": exchanges,
        "funding_spread_bp": funding_spread_bp,
        "dominant_oi": dominant_oi,
        "fetched_at": now,
    }
    if len(_cross_exchange_cache) >= 256:      # keyed by the URL symbol: drop expired answers
        for k in [k for k, (exp, _) in _cross_exchange_cache.items() if exp <= now]:
            del _cross_exchange_cache[k]
    _cross_exchange_cache[symbol] = (now + _CROSS_EXCHANGE_TTL_S, payload)
    return payload


@app.get("/api/hyperliquid/bridge")
async def hyperliquid_bridge_flow():
    """Return Hyperliquid L1 bridge flow snapshot (USDC in/out on Arbitrum).

    Rolling windows: 1h / 6h / 24h / 7d. Cached 3 minutes on the backend.
    Returns ``{"available": false, ...}`` when ETHERSCAN_API_KEY is not set.
    """
    from hl_bridge import get_bridge_flow
    payload = await get_bridge_flow()
    if payload is None:
        return {
            "available": False,
            "reason": "ETHERSCAN_API_KEY not set",
        }
    return {"available": True, **payload}


@app.get("/api/hyperliquid/bridge/history")
async def hyperliquid_bridge_history(hours: int = 24):
    """Return the last ``hours`` of persisted bridge snapshots (oldest first).

    Source: SQLite snapshot table written on every successful bridge poll.
    Max 168 hours (7 days). Each row has ts + trend + the 1h/6h/24h window
    summaries, so the frontend can render a sparkline of ``w1h.net_usd`` or
    any other metric over time.
    """
    from hl_bridge import get_bridge_history, get_divergence_history
    hours = max(1, min(168, int(hours or 24)))
    history = get_bridge_history(hours=hours)
    # Divergence history is computed against a 7d trailing baseline, so it may
    # be empty when bridge history is shallow (e.g. first day after deploy).
    try:
        divergence_history = await get_divergence_history(hours=hours)
    except Exception:
        divergence_history = []
    return {
        "hours": hours,
        "count": len(history),
        "history": history,
        "divergence_history": divergence_history,
    }


@app.get("/api/hyperliquid/bridge/correlation")
async def hyperliquid_bridge_correlation(hours: int = 168):
    """Return paired BTC price + bridge flow + divergence series for charting.

    Designed to back a multi-pane TradingView-style chart. ``hours`` defaults
    to 168 (7 days) and is capped at the snapshot retention window (14 days).
    Returns one array of fully time-aligned rows plus the EXHAUSTION events
    that the frontend can mark on the price pane.
    """
    from hl_bridge import get_correlation_series
    return await get_correlation_series(hours=hours)


@app.get("/api/admin/cb_premium_analysis", response_class=PlainTextResponse)
async def admin_cb_premium_analysis(
    interval: str = "h4",
    limit: int = 1000,
    etf: bool = False,
    token: str = "",
):
    """One-off historical correlation analysis: Coinbase premium vs BTC.

    Token-gated so only the operator can trigger CoinGlass calls. Set the
    ``ADMIN_API_TOKEN`` env var on Railway, then hit:
        /api/admin/cb_premium_analysis?token=<value>

    Optional query params:
      - interval=h1|h4|d1   (default h4)
      - limit=50..1000      (default 1000 \u2014 CoinGlass max)
      - etf=true            (also run ETF flows vs BTC analysis)

    Returns plain text suitable for browser display or copy/paste.
    Disabled (503) if ADMIN_API_TOKEN is not set.
    """
    import secrets
    expected = os.environ.get("ADMIN_API_TOKEN", "")
    if not expected:
        raise HTTPException(503, "Admin endpoint disabled (set ADMIN_API_TOKEN to enable)")
    if not token or not secrets.compare_digest(token, expected):
        raise HTTPException(401, "Invalid or missing token")

    api_key = os.environ.get("COINGLASS_API_KEY") or os.environ.get("COINGLASS_KEY", "")
    if not api_key:
        raise HTTPException(500, "COINGLASS_API_KEY not set")
    if interval not in ("h1", "h4", "d1"):
        raise HTTPException(400, "interval must be h1, h4, or d1")
    limit = max(50, min(1000, int(limit)))

    # Add scripts/ to sys.path on first call so we can import the analysis module
    import sys
    from pathlib import Path
    scripts_dir = Path(__file__).parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        import cb_premium_correlation as cbc
        text = await cbc.analyze_to_string(
            api_key=api_key, interval=interval, limit=limit, include_etf=etf,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Analysis failed: {exc}")
    return text


@app.get("/api/coinglass/status")
async def coinglass_status():
    """Return current CoinGlass cache status (for debugging).

    Plan: Hobbyist v3.  Available: funding rates + OI for top coins.
    Unavailable: CVD, spot dominance, liquidations, long/short ratios.
    """
    from coinglass_data import get_cached_metrics
    metrics = get_cached_metrics()
    btc = metrics.get("BTC/USDT") if metrics else None
    return {
        "plan": "hobbyist_v3",
        "available": ["funding_rates", "open_interest", "oi_change_pct"],
        "unavailable": ["cvd", "spot_dominance", "liquidations", "long_short_ratio"],
        "funding_rates": {
            "cached": metrics is not None,
            "count": len(metrics) if metrics else 0,
            "btc_funding_8h_pct": round(btc.funding_rate * 100 * 8, 4) if btc else None,
            "btc_funding_regime": (
                "CROWDED_LONG"  if btc and btc.funding_rate > 0.0001 else
                "CROWDED_SHORT" if btc and btc.funding_rate < -0.0001 else
                "NEUTRAL"
            ) if btc else None,
        },
        "open_interest": {
            "btc_oi_usd_b": round(btc.open_interest_usd / 1e9, 2) if btc else None,
            "btc_oi_change_4h_pct": btc.oi_change_pct_4h if btc else None,
            "btc_oi_change_24h_pct": btc.oi_change_pct_24h if btc else None,
        },
        "api_key_set": bool(os.environ.get("COINGLASS_API_KEY")),
    }


@app.get("/api/coinglass/macro")
async def coinglass_macro():
    """Return global macro signals: BTC ETF flows + Coinbase premium index.

    Cached 1 hour.  Returns null values when CoinGlass key not set.
    """
    from coinglass_data import get_cached_macro, fetch_macro_signals
    macro = get_cached_macro()
    if macro is None:
        try:
            macro = await asyncio.wait_for(fetch_macro_signals(), timeout=10.0)
        except Exception:
            from coinglass_data import CoinglassMacro
            macro = CoinglassMacro()
    return {
        "coinbase_premium_rate": macro.coinbase_premium_rate,
        "coinbase_premium":      macro.coinbase_premium,
        "etf_flow_usd_7d":       macro.etf_flow_usd_7d,
        "etf_flow_usd_1d":       macro.etf_flow_usd_1d,
        "etf_signal":            macro.etf_signal,
        "timestamp":             macro.timestamp,
    }


@app.get("/api/market-pulse")
async def market_pulse(timeframe: str = Query("4h")):
    """One-glance market narrative: consensus + BTC regime + funding mood + ETF direction.

    Aggregates from scan cache, CoinGlass bulk metrics, and macro cache into
    a single object with a human-readable ``narrative`` string.
    """
    from coinglass_data import get_cached_macro, get_cached_metrics

    # Consensus
    cons = cache.consensus.get(timeframe, {"consensus": "MIXED", "strength": 0, "counts": {}})
    counts = cons.get("counts", {})
    total = counts.get("total", 0)
    bullish = counts.get("markup", 0) + counts.get("accum", 0)

    # BTC regime + z-score from scan results
    btc_regime, btc_zscore = "UNKNOWN", None
    for r in cache.results.get(timeframe, []):
        if r.get("symbol") in ("BTC/USDT", "BTC/USD"):
            btc_regime = r.get("regime", "UNKNOWN")
            btc_zscore = r.get("zscore")
            break

    # Funding mood: most common regime from CoinGlass bulk
    funding_mood = "UNKNOWN"
    cg_metrics = get_cached_metrics()
    if cg_metrics:
        regimes = {}
        for m in cg_metrics.values():
            fr = getattr(m, "funding_regime", None) or "NEUTRAL"
            regimes[fr] = regimes.get(fr, 0) + 1
        if regimes:
            funding_mood = max(regimes, key=regimes.get)

    # ETF + CB premium from macro cache
    macro = get_cached_macro()
    etf_7d = macro.etf_flow_usd_7d if macro else None
    cb_premium = macro.coinbase_premium_rate if macro else None

    # Build narrative parts
    parts = []
    if total > 0:
        parts.append(f"{bullish}/{total} bullish")
    if btc_regime != "UNKNOWN":
        z_str = f" z={btc_zscore:.1f}" if btc_zscore is not None else ""
        parts.append(f"BTC {btc_regime}{z_str}")
    if funding_mood != "UNKNOWN":
        parts.append(f"Funding {funding_mood.replace('_', ' ').lower()}")
    if etf_7d is not None:
        sign = "+" if etf_7d >= 0 else ""
        parts.append(f"ETF {sign}${abs(etf_7d) / 1e6:.0f}M 7d")

    return {
        "consensus": cons.get("consensus", "MIXED"),
        "strength": cons.get("strength", 0),
        "narrative": " · ".join(parts) if parts else "No data",
        "btc_regime": btc_regime,
        "btc_zscore": round(btc_zscore, 2) if btc_zscore is not None else None,
        "regime_counts": counts,
        "funding_mood": funding_mood,
        "etf_7d_net": etf_7d,
        "cb_premium": round(cb_premium, 4) if cb_premium is not None else None,
    }


@app.get("/api/signals/recent-unified")
async def signal_recent_unified(
    timeframe: str = Query("4h"),
    limit: int = Query(15, ge=1, le=50),
):
    """Unified recent changes: signal transitions + regime changes interleaved."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    events = await sig_log.get_recent_unified(timeframe=timeframe, limit=limit)
    return {"events": events, "timeframe": timeframe}


@app.get("/api/signals/heatmap")
async def signal_heatmap(
    timeframe: str = Query("4h"),
    days: int = Query(14, ge=1, le=30),
    limit: int = Query(30, ge=1, le=100),
):
    """14-day signal heatmap grid: signal state + conditions per symbol per day."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()

    # Get top N symbols by priority from current scan cache
    results = cache.results.get(timeframe, [])
    top_symbols = [
        r["symbol"]
        for r in sorted(results, key=lambda x: x.get("priority_score", 0), reverse=True)
        if r.get("symbol")
    ][:limit]

    data = await sig_log.get_signal_heatmap(
        timeframe=timeframe, days=days,
        symbols=top_symbols if top_symbols else None,
    )

    # Re-sort grid symbols by the priority order
    if top_symbols:
        ordered = [s for s in top_symbols if s in data["grid"]]
        data["symbols"] = ordered

    return data


@app.get("/api/confluence/{symbol}")
async def confluence_for_symbol(symbol: str):
    """Return multi-TF confluence for a symbol."""
    from hyperliquid_universe import MARKETS
    symbol = symbol.upper() if symbol.upper() in MARKETS else symbol.upper().replace("-", "/")
    c = cache.confluence.get(symbol)
    if c is None:
        return ConfluenceResponse()
    return ConfluenceResponse(**c)


# ---------------------------------------------------------------------------
# Chart data endpoints
# ---------------------------------------------------------------------------

@app.get("/api/auction/{symbol:path}")
async def auction_levels(
    symbol: str,
    timeframe: str = Query("4h", description="4h or 1d"),
):
    """The coin chart's Value layer: value areas, points of control and reference levels (display only)."""
    import auction
    if timeframe not in auction.auction_engine.PLANS:
        raise HTTPException(status_code=422, detail="Use 1h, 4h or 1d")
    from hyperliquid_universe import MARKETS
    symbol = symbol.upper() if symbol.upper() in MARKETS else symbol.upper().replace("-", "/")
    from spot_quality import volume_reason
    reason = volume_reason(MARKETS.get(symbol, {}))
    if reason:
        raise HTTPException(status_code=422, detail=f"Spot analysis unavailable: {reason}")
    # A pair quoted in another coin (ALT/BTC) is a ratio of two markets: it has no volume of its own.
    if symbol not in MARKETS and symbol.rsplit("/", 1)[-1] not in ("USDT", "USDC", "USD"):
        raise HTTPException(status_code=422, detail="Value areas need a market with its own volume")
    try:
        return await auction.levels(symbol, timeframe)
    except auction.Busy:
        raise HTTPException(status_code=503, detail="Busy: try again in a minute", headers={"Retry-After": "30"})
    except auction.NoData as exc:
        raise HTTPException(status_code=404, detail=str(exc))


async def _chart_hourly(symbol: str, limit: int) -> dict:
    """The 1-hour chart: candles and volume read on demand (auction.hour_candles) and the weekly band.
    The scan's analysis runs on 4h and 1d candles only, so the trend, ribbon and pattern fields are empty."""
    import auction
    import numpy as np
    from data_fetcher import fetch_for_view
    from engines.heatmap_engine import compute_bmsb_series, bmsb_implausible
    from candle_snapshot import consistent_weekly
    try:
        ohlcv, weekly_read, daily_read = await asyncio.gather(
            auction.hour_candles(symbol), fetch_for_view(symbol, "1w", limit=250), fetch_for_view(symbol, "1d"),
            return_exceptions=True)
        if isinstance(ohlcv, BaseException):
            raise ohlcv
    except (auction.Busy, asyncio.TimeoutError, aiohttp.ClientError):
        raise HTTPException(status_code=503, detail="Busy: try again in a minute", headers={"Retry-After": "30"})
    except auction.NoData as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    times = [int(t / 1000) for t in ohlcv["timestamp"]]
    o, h, l, c, v = (ohlcv[k] for k in ("open", "high", "low", "close", "volume"))
    candles = [{"time": times[i], "open": float(o[i]), "high": float(h[i]), "low": float(l[i]), "close": float(c[i])}
               for i in range(len(times))]
    volume = [{"time": times[i], "value": round(float(v[i]), 2),
               "color": "rgba(52,211,153,0.18)" if c[i] >= o[i] else "rgba(248,113,113,0.18)"} for i in range(len(times))]
    band = {"mid": [], "ema": [], "sma": []}
    try:
        for read in (weekly_read, daily_read):
            if isinstance(read, BaseException):
                raise read
        weekly = consistent_weekly(weekly_read, daily_read, "1d")
        if weekly is not None:
            series = compute_bmsb_series(np.asarray(weekly["close"], dtype=np.float64), np.asarray(weekly["timestamp"], dtype=np.float64))
            if series["mid"] and not bmsb_implausible(series["mid"][-1]["value"], c, ohlcv["timestamp"]):
                last = float(c[-1])
                prec = max(6, int(np.ceil(-np.log10(last))) + 3) if 0 < last < 0.01 else 6
                for key, pts in series.items():
                    if len(pts) >= 2:
                        st, sv = [p["time"] for p in pts], [p["value"] for p in pts]
                        band[key] = [{"time": t, "value": round(float(np.interp(t, st, sv)), prec)}
                                     for t in times[-limit:] if st[0] <= t <= st[-1]]
    except Exception:
        logger.warning("BMSB computation failed for %s (1h)", symbol)
    return {
        "symbol": symbol, "timeframe": "1h", "trend": None, "spike": None, "expected_range": None,
        "volume_unit": symbol.split("/")[0], "candles": candles[-limit:], "volume": volume[-limit:],
        "bmsb_mid": band["mid"], "bmsb_ema": band["ema"], "bmsb_sma": band["sma"],
        "cto_fast": [], "cto_slow": [], "cto_snapshot": None, "cto_preview": None, "cto_ribbon": None, "patterns": [],
    }


@app.get("/api/chart/{symbol:path}")
async def chart_data(
    symbol: str,
    timeframe: str = Query("1d", description="1h, 4h or 1d"),
    limit: int = Query(365, ge=50, le=600, description="Number of displayed candles"),
):
    """Return OHLCV + BMSB overlay data for charting."""
    from data_fetcher import fetch_for_view, _ohlcv_store, _cache
    from engines.heatmap_engine import compute_bmsb_series, bmsb_implausible
    from candle_snapshot import consistent_weekly
    from engines.cto_engine import compute_cto_chart, CTO_HISTORY_BARS
    import numpy as np

    if timeframe not in ("1h", "4h", "1d"):
        raise HTTPException(status_code=422, detail="Use 1h, 4h or 1d")

    from hyperliquid_universe import MARKETS
    symbol = symbol.upper() if symbol.upper() in MARKETS else symbol.upper().replace("-", "/")

    from spot_quality import volume_reason, candle_reason
    market = MARKETS.get(symbol, {})
    reason = volume_reason(market)
    if reason:
        raise HTTPException(status_code=422, detail=f"Spot analysis unavailable: {reason}")
    if timeframe == "1h":
        return await _chart_hourly(symbol, limit)

    # More history: 365 for 1d (~1yr), 500 for 4h (~83 days)
    effective_limit = CTO_HISTORY_BARS + 1  # identical CTO warmup to the scanner
    ohlcv, weekly_read = await asyncio.gather(
        fetch_for_view(symbol, timeframe, limit=effective_limit), fetch_for_view(symbol, "1w", limit=250),
        return_exceptions=True)
    if isinstance(ohlcv, BaseException):
        raise ohlcv

    # If cache returned too few candles (e.g. cold-start with sparse data),
    # invalidate both caches and force a full refetch
    min_chart_bars = 50  # Chart needs at least 50 candles to be useful
    if ohlcv is not None and len(ohlcv.get("timestamp", [])) < min_chart_bars:
        logger.warning(
            "Chart %s/%s: only %d candles (need %d), forcing full refetch",
            symbol, timeframe, len(ohlcv.get("timestamp", [])), min_chart_bars,
        )
        _ohlcv_store.invalidate(symbol, timeframe)
        _cache.invalidate(symbol, timeframe)
        ohlcv = await fetch_for_view(symbol, timeframe, limit=effective_limit)

    if ohlcv is None:
        raise HTTPException(status_code=404, detail=f"No data for {symbol}")

    if market.get("kind") == "spot":
        reason = candle_reason(ohlcv, timeframe)
        if reason:
            raise HTTPException(status_code=422, detail=f"Spot analysis unavailable: {reason}")

    # Candle timestamps in unix seconds
    candle_times = [int(ohlcv["timestamp"][i] / 1000) for i in range(len(ohlcv["timestamp"]))]

    # Build candle + volume arrays
    candles = [
        {
            "time": candle_times[i],
            "open": float(ohlcv["open"][i]),
            "high": float(ohlcv["high"][i]),
            "low": float(ohlcv["low"][i]),
            "close": float(ohlcv["close"][i]),
        }
        for i in range(len(ohlcv["timestamp"]))
    ]

    volume = [
        {
            "time": candle_times[i],
            "value": round(float(ohlcv["volume"][i]), 2),
            "color": "rgba(52,211,153,0.18)" if float(ohlcv["close"][i]) >= float(ohlcv["open"][i]) else "rgba(248,113,113,0.18)",
        }
        for i in range(len(ohlcv["timestamp"]))
    ]

    # Compute CTO Line overlay on chart-timeframe data
    cto = {"cto_fast": [], "cto_slow": []}
    try:
        cto = compute_cto_chart(ohlcv, timeframe, time.time() * 1000)
    except Exception:
        logger.warning("CTO computation failed for %s", symbol)

    # CTO ribbon and (1D only) chart patterns on closed candles: display only, never read by signals
    cto_ribbon, patterns = None, []
    try:
        from candle_snapshot import closed_candles
        from engines.larsson_engine import compute_larsson_chart
        closed = closed_candles(ohlcv, timeframe, time.time() * 1000)
        cto_ribbon = compute_larsson_chart(closed["close"], closed["timestamp"])
        cto_ribbon.pop("version", None)
        if timeframe == "1d":
            from engines.patterns_engine import chart_patterns
            patterns = chart_patterns(closed)
    except Exception:
        logger.warning("CTO ribbon / pattern computation failed for %s", symbol)

    # Compute BMSB series from weekly data
    bmsb = {"mid": [], "ema": [], "sma": []}
    try:
        if isinstance(weekly_read, BaseException):
            raise weekly_read
        weekly = consistent_weekly(weekly_read, ohlcv, timeframe)
        if weekly is not None:
            w_close = np.asarray(weekly["close"], dtype=np.float64)
            w_ts = np.asarray(weekly["timestamp"], dtype=np.float64)
            bmsb = compute_bmsb_series(w_close, w_ts)
            # A band far from recent price is corrupt data: show none rather than a misleading line.
            if bmsb["mid"] and bmsb_implausible(bmsb["mid"][-1]["value"], ohlcv["close"], ohlcv["timestamp"]):
                bmsb = {"mid": [], "ema": [], "sma": []}
    except Exception:
        logger.warning("BMSB computation failed for %s", symbol)

    # Dynamic precision for sub-penny assets (MOG, SHIB etc)
    sample_price = float(candles[-1]["close"]) if candles else 1.0
    if sample_price > 0 and sample_price < 0.01:
        interp_prec = max(6, int(np.ceil(-np.log10(sample_price))) + 3)
    else:
        interp_prec = 6

    # Interpolate weekly BMSB to match chart resolution for smooth lines
    def _interpolate(series):
        if not series or len(series) < 2:
            return series
        src_t = [p["time"] for p in series]
        src_v = [p["value"] for p in series]
        result = []
        for ts in candle_times:
            if ts < src_t[0] or ts > src_t[-1]:
                continue
            val = float(np.interp(ts, src_t, src_v))
            result.append({"time": ts, "value": round(val, interp_prec)})
        return result

    first_display_time = candles[-min(limit, len(candles))]["time"] if candles else 0
    def display(points):
        return [p for p in points if p["time"] >= first_display_time]

    if cto_ribbon and cto_ribbon["time"]:
        k = next((i for i, t in enumerate(cto_ribbon["time"]) if t >= first_display_time), len(cto_ribbon["time"]))
        for key in ("time", "e32", "e35", "e50", "e58", "state"):
            cto_ribbon[key] = cto_ribbon[key][k:]
    for p in patterns:
        p["anchors"] = [a for a in p["anchors"] if a["time"] >= first_display_time]
        p["start"] = max(p["start"], first_display_time)

    # Same magnitude-only model as the scanner, evaluated on this chart's timeframe.
    from engines.range_forecast import forecast as range_forecast
    # Closed candles only, like the scanner, so the chart and the coin page show the same forecast.
    from candle_snapshot import closed_candles as _closed
    closed_range = _closed(ohlcv, timeframe, time.time() * 1000)
    chart_range = range_forecast(closed_range["high"], closed_range["low"], closed_range["close"], timeframe)
    if chart_range is not None and len(closed_range["close"]):
        chart_range = {**chart_range, "reference_price": float(closed_range["close"][-1]),
                       "source_candle_time": int(closed_range["timestamp"][-1] / 1000), "as_of": int(time.time()),
                       "timeframe": timeframe}

    # The engine's trend line (the z-score's baseline) as prices, and after a spike where past spikes bottomed.
    # The 300-bar regression where the last bar has one, else the 200-bar average: one kind per line, no jump.
    trend, spike = None, None
    try:
        from engines.spike_zone import trend_level, last_spike, zone as spike_zone, HORIZON as SPIKE_HORIZON
        from engines.rcce_engine import _calc_zscore_hybrid, LEN_LONG, LEN_REGRESSION, Z_SMOOTH, Z_SCALE
        cc = np.asarray(closed_range["close"], dtype=np.float64)[-600:]
        ct = [int(t / 1000) for t in closed_range["timestamp"][-600:]]
        if len(cc) >= LEN_LONG:
            reg = len(cc) >= LEN_REGRESSION
            lv = trend_level(cc, fallback=not reg)
            trend = {"kind": "regression" if reg else "average", "bars": LEN_REGRESSION if reg else LEN_LONG,
                     "line": display([{"time": t, "value": round(float(v), interp_prec)}
                                      for t, v in zip(ct, lv) if np.isfinite(v)])}
            zz = _calc_zscore_hybrid(cc, LEN_LONG, LEN_REGRESSION, Z_SMOOTH, Z_SCALE)
            zz = zz * min(1.0, max(0.0, (len(cc) - LEN_LONG) / LEN_LONG))
            sp = last_spike(zz, cc)
            if sp and (sp["anchor_index"] is None or sp["bars_since_anchor"] <= SPIKE_HORIZON):
                spike = {"peak": sp["peak"], "peak_time": ct[sp["peak_index"]], "running": sp["anchor_index"] is None,
                         "superseded": sp["superseded"]}
                if sp["anchor_index"] is not None:
                    spike.update(anchor_time=ct[sp["anchor_index"]], anchor_close=sp["anchor_close"],
                                 bars_since=sp["bars_since_anchor"],
                                 zone=None if sp["superseded"] else spike_zone(timeframe, sp["anchor_close"]))
    except Exception:
        logger.warning("Spike zone computation failed for %s", symbol)

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "trend": trend,
        "spike": spike,
        "expected_range": chart_range,
        "volume_unit": symbol.split("/")[0],
        "candles": candles[-limit:],
        "volume": volume[-limit:],
        "bmsb_mid": display(_interpolate(bmsb["mid"])),
        "bmsb_ema": display(_interpolate(bmsb["ema"])),
        "bmsb_sma": display(_interpolate(bmsb["sma"])),
        "cto_fast": display(cto["cto_fast"]),
        "cto_slow": display(cto["cto_slow"]),
        "cto_snapshot": cto.get("cto_snapshot"),
        "cto_preview": cto.get("cto_preview"),
        "cto_ribbon": cto_ribbon,
        "patterns": patterns,
    }


# ---------------------------------------------------------------------------
# Backtest endpoints
# ---------------------------------------------------------------------------

@app.post("/api/backtest")
async def start_backtest(body: BacktestRequest):
    """Launch a backtest in the background. Returns backtest ID for polling."""
    from backtest.runner import run_backtest, get_backtest, BacktestConfig, DEFAULT_BACKTEST_SYMBOLS

    config = BacktestConfig(
        symbols=body.symbols if body.symbols else DEFAULT_BACKTEST_SYMBOLS.copy(),
        start_date=body.start_date,
        end_date=body.end_date,
        initial_capital=body.initial_capital,
        use_confluence=body.use_confluence,
        use_fear_greed=body.use_fear_greed,
        timeframe=body.timeframe,
        leverage=body.leverage,
    )

    # Pause live scanner during backtest to avoid event loop contention
    _set_backtest_running(True)

    # Wait for any in-progress scan to finish before starting
    wait_count = 0
    while cache.is_scanning and wait_count < 300:
        await asyncio.sleep(1)
        wait_count += 1

    try:
        bt_id = await run_backtest(config)
    except Exception as exc:
        _set_backtest_running(False)
        logger.error("Failed to start backtest: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))

    # Monitor and re-enable scanner when backtest finishes
    async def _wait_for_completion():
        try:
            timeout_count = 0
            while timeout_count < 720:  # 720 × 5s = 60 min max
                await asyncio.sleep(5)
                timeout_count += 1
                result = get_backtest(bt_id)
                if result is None or result.status in ("complete", "error"):
                    break
            else:
                logger.warning("Backtest %s: monitor timed out after 60 min", bt_id)
        except Exception as exc:
            logger.error("Backtest %s: monitor error: %s", bt_id, exc)
        finally:
            _set_backtest_running(False)
            logger.info("Backtest %s: scanner resumed", bt_id)

    asyncio.create_task(_wait_for_completion())
    return {"id": bt_id, "status": "started"}


@app.get("/api/backtest/{bt_id}")
async def get_backtest_status(bt_id: str):
    """Get backtest status and results."""
    from backtest.runner import get_backtest
    from dataclasses import asdict

    result = get_backtest(bt_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Backtest not found")

    # Build response
    resp = {
        "id": result.id,
        "status": result.status,
        "progress": result.progress,
        "error": result.error,
        "started_at": result.started_at,
        "completed_at": result.completed_at,
        "bar_count": result.bar_count,
        "symbols_loaded": result.symbols_loaded,
        "signal_distribution": result.signal_distribution,
    }

    if result.config:
        resp["config"] = {
            "symbols": result.config.symbols,
            "start_date": result.config.start_date,
            "end_date": result.config.end_date,
            "initial_capital": result.config.initial_capital,
        }

    if result.status == "complete" and result.metrics:
        m = result.metrics
        resp["metrics"] = {
            "total_return_pct": round(m.total_return_pct, 2),
            "btc_return_pct": round(m.btc_return_pct, 2),
            "alpha_pct": round(m.alpha_pct, 2),
            "annualized_return_pct": round(m.annualized_return_pct, 2),
            "max_drawdown_pct": round(m.max_drawdown_pct, 2),
            "sharpe_ratio": round(m.sharpe_ratio, 3),
            "sortino_ratio": round(m.sortino_ratio, 3),
            "calmar_ratio": round(m.calmar_ratio, 3),
            "win_rate": round(m.win_rate, 1),
            "profit_factor": round(m.profit_factor, 2) if m.profit_factor != float("inf") else 999.0,
            "total_trades": m.total_trades,
            "avg_bars_held": round(m.avg_bars_held, 1),
            "avg_trade_return_pct": round(m.avg_trade_return_pct, 2),
            "best_trade_pct": round(m.best_trade_pct, 2),
            "worst_trade_pct": round(m.worst_trade_pct, 2),
            "avg_win_pct": round(m.avg_win_pct, 2),
            "avg_loss_pct": round(m.avg_loss_pct, 2),
        }

        # Signal stats
        resp["signal_stats"] = {
            sig: {
                "count": s.count,
                "wins": s.wins,
                "losses": s.losses,
                "win_rate": round(s.win_rate, 1),
                "avg_return_pct": round(s.avg_return_pct, 2),
                "avg_bars_held": round(s.avg_bars_held, 1),
                "total_pnl_pct": round(s.total_pnl_pct, 2),
            }
            for sig, s in m.signal_stats.items()
        }

        # Condition analysis
        resp["condition_analysis"] = [
            {
                "name": ca.condition_name,
                "times_true": ca.times_true,
                "times_false": ca.times_false,
                "avg_return_true": ca.avg_return_when_true,
                "avg_return_false": ca.avg_return_when_false,
                "predictive_value": ca.predictive_value,
            }
            for ca in result.condition_analysis
        ]

        # Trades (limited to last 200 for payload size)
        resp["trades"] = [
            {
                "symbol": t.symbol,
                "entry_signal": t.entry_signal,
                "exit_signal": t.exit_signal,
                "entry_price": round(t.entry_price, 4),
                "exit_price": round(t.exit_price, 4) if t.exit_price else None,
                "entry_time": t.entry_time,
                "exit_time": t.exit_time,
                "pnl_pct": round(t.pnl_pct, 2) if t.pnl_pct is not None else None,
                "pnl_usd": round(t.pnl_usd, 2) if t.pnl_usd is not None else None,
                "bars_held": t.bars_held,
                "size_pct": round(t.size_pct * 100, 0),
                "confluence": t.confluence_at_entry,
            }
            for t in result.trades[-200:]
        ]

        # Equity curves (sample to max ~500 points for chart)
        resp["equity_curve"] = _sample_curve(result.equity_curve, 500)
        resp["btc_equity_curve"] = _sample_curve(result.btc_equity_curve, 500)

    return resp


@app.get("/api/backtests")
async def list_all_backtests():
    """List all backtests (running + completed)."""
    from backtest.runner import list_backtests
    return {"backtests": list_backtests()}


@app.get("/api/backtest/symbols")
async def backtested_symbols():
    """Return all symbols that appear in completed backtests."""
    from backtest.runner import get_backtested_symbols
    return {"symbols": get_backtested_symbols()}


# ---------------------------------------------------------------------------
# Hyperliquid Perpetuals discovery
# ---------------------------------------------------------------------------

_hl_perps: Optional[list] = None
_hl_perps_ts: float = 0.0


@app.get("/api/perpetuals/hyperliquid")
async def hyperliquid_perpetuals():
    """Discover all active Hyperliquid perpetual contracts.

    Returns every listed perp on Hyperliquid mapped to {BASE}/USDT format.
    Also flags which ones are scannable (have OHLCV data on Binance/Bybit).
    Results are cached for 24 hours.
    """
    global _hl_perps, _hl_perps_ts

    # Return cached if fresh (1h) and has a reasonable count (>100)
    if _hl_perps is not None and len(_hl_perps) > 100 and (time.time() - _hl_perps_ts) < 3600:
        return {"symbols": _hl_perps, "cached": True, "count": len(_hl_perps)}

    try:
        from hyperliquid_data import fetch_hyperliquid_metrics

        # Fetch ALL Hyperliquid perps (no API key needed)
        metrics = await fetch_hyperliquid_metrics()
        symbols = sorted(f"{m.coin}/USDT" for m in metrics.values())

        _hl_perps = symbols
        _hl_perps_ts = time.time()

        logger.info("Hyperliquid perps: %d listed", len(symbols))
        return {"symbols": symbols, "cached": False, "count": len(symbols)}

    except Exception as exc:
        logger.error("Hyperliquid perps discovery failed: %s", exc)
        return {"symbols": [], "error": str(exc), "count": 0}


@app.get("/api/perpetuals/hyperliquid/debug")
async def hyperliquid_perpetuals_debug():
    """Debug: bypass all caches, return raw HL perp count."""
    import aiohttp
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            import hl_calls
            hl_calls.record("metaAndAssetCtxs")
            async with session.post(
                "https://api.hyperliquid.xyz/info",
                json={"type": "metaAndAssetCtxs"},
                headers={"Content-Type": "application/json"},
            ) as resp:
                data = await resp.json()
                universe = data[0].get("universe", []) if isinstance(data, list) and len(data) >= 2 else []
                asset_ctxs = data[1] if isinstance(data, list) and len(data) >= 2 else []
                coins = [u.get("name", "") for u in universe]
                return {
                    "universe_count": len(universe),
                    "asset_ctxs_count": len(asset_ctxs),
                    "coins_sample": coins[:10],
                    "coins_total": len(coins),
                    "cached_perps_count": len(_hl_perps) if _hl_perps else 0,
                }
    except Exception as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------------------
# Walk-forward validation endpoints
# ---------------------------------------------------------------------------

@app.post("/api/walkforward")
async def start_walkforward(body: WalkForwardRequest):
    """Launch walk-forward validation. Returns ID for polling."""
    from backtest.walkforward import run_walkforward, WalkForwardConfig, get_walkforward
    from backtest.runner import DEFAULT_BACKTEST_SYMBOLS

    config = WalkForwardConfig(
        symbols=body.symbols if body.symbols else DEFAULT_BACKTEST_SYMBOLS.copy(),
        start_date=body.start_date,
        end_date=body.end_date,
        initial_capital=body.initial_capital,
        use_confluence=body.use_confluence,
        use_fear_greed=body.use_fear_greed,
        timeframe=body.timeframe,
        leverage=body.leverage,
        test_window_days=body.test_window_days,
        step_days=body.step_days,
        warmup_days=body.warmup_days,
    )

    # Pause live scanner
    _set_backtest_running(True)

    wait_count = 0
    while cache.is_scanning and wait_count < 300:
        await asyncio.sleep(1)
        wait_count += 1

    try:
        wf_id = await run_walkforward(config)
    except Exception as exc:
        _set_backtest_running(False)
        logger.error("Failed to start walk-forward: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))

    # Monitor and re-enable scanner when done
    async def _wait_for_completion():
        try:
            timeout_count = 0
            while timeout_count < 720:  # 60 min max
                await asyncio.sleep(5)
                timeout_count += 1
                result = get_walkforward(wf_id)
                if result is None or result.status in ("complete", "error"):
                    break
            else:
                logger.warning("Walk-forward %s: monitor timed out after 60 min", wf_id)
        except Exception as exc:
            logger.error("Walk-forward %s: monitor error: %s", wf_id, exc)
        finally:
            _set_backtest_running(False)
            logger.info("Walk-forward %s: scanner resumed", wf_id)

    asyncio.create_task(_wait_for_completion())
    return {"id": wf_id, "status": "started"}


@app.get("/api/walkforward/{wf_id}")
async def get_walkforward_status(wf_id: str):
    """Get walk-forward status and results."""
    from backtest.walkforward import get_walkforward

    result = get_walkforward(wf_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Walk-forward not found")

    resp = {
        "id": result.id,
        "status": result.status,
        "progress": result.progress,
        "current_window": result.current_window,
        "total_windows": result.total_windows,
        "error": result.error,
        "started_at": result.started_at,
        "completed_at": result.completed_at,
    }

    if result.config:
        resp["config"] = {
            "symbols": result.config.symbols,
            "start_date": result.config.start_date,
            "end_date": result.config.end_date,
            "initial_capital": result.config.initial_capital,
            "timeframe": result.config.timeframe,
            "leverage": result.config.leverage,
            "test_window_days": result.config.test_window_days,
            "step_days": result.config.step_days,
        }

    if result.status == "complete":
        # Per-window summaries
        resp["windows"] = []
        for wr in result.window_results:
            w_data = {
                "index": wr.window_index,
                "test_start": wr.test_start,
                "test_end": wr.test_end,
                "warmup_start": wr.warmup_start,
                "bar_count": wr.bar_count,
                "bmsb_blocked_pct": round(wr.bmsb_blocked_pct, 1),
                "signal_distribution": wr.signal_distribution,
            }
            if wr.metrics:
                w_data["metrics"] = _format_metrics(wr.metrics)
            resp["windows"].append(w_data)

        # Aggregate metrics
        if result.aggregate_metrics:
            resp["aggregate_metrics"] = _format_metrics(result.aggregate_metrics)

        # Full-period metrics
        if result.full_period_metrics:
            resp["full_period_metrics"] = _format_metrics(result.full_period_metrics)

        # Overfitting analysis
        resp["overfitting_analysis"] = {
            "overfitting_score": round(result.overfitting_score, 3) if result.overfitting_score is not None else None,
            "consistency_score": round(result.consistency_score, 3) if result.consistency_score is not None else None,
            "sharpe_stability": round(result.sharpe_stability, 3) if result.sharpe_stability is not None else None,
        }

        # Equity curves
        resp["stitched_equity_curve"] = _sample_curve(result.stitched_equity_curve, 500)
        resp["full_equity_curve"] = _sample_curve(result.full_equity_curve, 500)
        resp["btc_equity_curve"] = _sample_curve(result.btc_equity_curve, 500)

    return resp


@app.get("/api/walkforwards")
async def list_all_walkforwards():
    """List all walk-forward runs."""
    from backtest.walkforward import list_walkforwards
    return {"walkforwards": list_walkforwards()}


def _format_metrics(m) -> dict:
    """Format a BacktestMetrics object for JSON response."""
    return {
        "total_return_pct": round(m.total_return_pct, 2),
        "btc_return_pct": round(m.btc_return_pct, 2),
        "alpha_pct": round(m.alpha_pct, 2),
        "annualized_return_pct": round(m.annualized_return_pct, 2),
        "max_drawdown_pct": round(m.max_drawdown_pct, 2),
        "sharpe_ratio": round(m.sharpe_ratio, 3),
        "sortino_ratio": round(m.sortino_ratio, 3),
        "calmar_ratio": round(m.calmar_ratio, 3),
        "win_rate": round(m.win_rate, 1),
        "profit_factor": round(m.profit_factor, 2) if m.profit_factor != float("inf") else 999.0,
        "total_trades": m.total_trades,
        "avg_bars_held": round(m.avg_bars_held, 1),
        "avg_trade_return_pct": round(m.avg_trade_return_pct, 2),
        "best_trade_pct": round(m.best_trade_pct, 2),
        "worst_trade_pct": round(m.worst_trade_pct, 2),
        "avg_win_pct": round(m.avg_win_pct, 2),
        "avg_loss_pct": round(m.avg_loss_pct, 2),
    }


def _sample_curve(curve: list, max_points: int) -> list:
    """Downsample an equity curve to max_points for JSON payload."""
    if len(curve) <= max_points:
        return [[ts, round(eq, 2)] for ts, eq in curve]
    step = max(1, len(curve) // max_points)
    sampled = curve[::step]
    # Always include the last point
    if sampled[-1] != curve[-1]:
        sampled.append(curve[-1])
    return [[ts, round(eq, 2)] for ts, eq in sampled]


# ---------------------------------------------------------------------------
# Executor endpoints (Kraken paper/live trading)
# ---------------------------------------------------------------------------

@app.post("/api/executor/init")
async def executor_init(body: ExecutorInitRequest = ExecutorInitRequest()):
    """Initialize the executor (paper or live mode).

    Discovers available Kraken pairs from the current watchlist
    and initializes the paper trading account.
    """
    from executor import init_executor

    try:
        executor = await init_executor(
            mode=body.mode,
            balance=body.balance,
            scanner_symbols=cache.symbols,
        )
        return {
            "status": "initialized",
            "mode": body.mode,
            "balance": body.balance,
            "pairs_available": len(executor.pair_map),
            "pairs": sorted(executor.pair_map.keys()),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/executor/enable")
async def executor_enable():
    """Enable signal execution. Executor must be initialized first."""
    from executor import get_executor

    executor = get_executor()
    if not executor or not executor.initialized:
        raise HTTPException(
            status_code=400,
            detail="Executor not initialized. Call POST /api/executor/init first.",
        )
    executor.enabled = True
    executor._save_state()
    logger.info("Executor ENABLED — signals will be executed via Kraken (%s mode)", executor.mode)
    return {"status": "enabled", "mode": executor.mode}


@app.post("/api/executor/disable")
async def executor_disable():
    """Disable signal execution. Open positions remain."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")
    executor.enabled = False
    executor._save_state()
    logger.info("Executor DISABLED — signals will NOT be executed")
    return {"status": "disabled", "open_positions": len(executor.positions)}


@app.get("/api/executor/status")
async def executor_status():
    """Get executor status: mode, positions, PnL, last signals."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        return ExecutorStatusResponse()

    status = await executor.get_status()
    from executor_performance import performance
    from data_fetcher import _ohlcv_store
    from executor_marks import external_marks, converted_native_mark
    marks = {}
    for symbol in set(status.get("positions", {})) | {"KBONK/USDT", "KFLOKI/USDT"}:
        candidates = []
        for tf in ("4h", "1d"):
            data = _ohlcv_store.get(symbol, tf)
            observed = _ohlcv_store.observed_at(symbol, tf)
            if data is not None and len(data.get("close", [])) and observed is not None:
                candidates.append({"price": float(data["close"][-1]), "source": "Scanner cached candle",
                                   "observed_at": observed})
        if candidates:
            marks[symbol] = max(candidates, key=lambda m: m["observed_at"])
    for pos in status.get("positions", {}).values():
        converted = converted_native_mark(pos, marks)
        if converted:
            marks[pos["symbol"]] = converted
    missing = [symbol for symbol in status.get("positions", {}) if symbol not in marks or time.time()-marks[symbol]["observed_at"] > 21600]
    for symbol, mark in (await external_marks(missing)).items():
        if symbol in missing:
            marks[symbol] = mark
    status["performance"] = performance(list(status.get("positions", {}).values()),
                                        executor.get_trades(), marks, executor.initial_balance,
                                        portfolio=status.get("portfolio") if executor.mode == "paper" else None)
    return status


@app.get("/api/executor/trades")
async def executor_trades():
    """Get trade history from the executor."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        return {"trades": []}

    return {"trades": executor.get_trades()}


@app.get("/api/executor/portfolio")
async def executor_portfolio():
    """Get current portfolio from trading engine."""
    from executor import get_executor

    executor = get_executor()
    if not executor or not executor.initialized:
        return {"error": "Executor not initialized"}

    try:
        portfolio = executor.engine.get_portfolio() if executor.engine else {}
        recent_trades = executor.get_trades()[-20:]
        return {
            "portfolio": portfolio,
            "recent_trades": recent_trades,
            "mode": executor.mode,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/executor/reset")
async def executor_reset():
    """Reset paper trading account and clear all state."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")

    result = await executor.reset()
    return result


# ---------- Executor whitelist ----------

@app.get("/api/executor/whitelist")
async def executor_whitelist():
    """Get current executor whitelist and available pairs."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")

    return executor.get_whitelist()


@app.post("/api/executor/whitelist")
async def executor_set_whitelist(body: WhitelistUpdate):
    """Set the full executor whitelist."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")

    return executor.set_whitelist(body.symbols)


@app.post("/api/executor/whitelist/reset")
async def executor_reset_whitelist():
    """Replace the executor whitelist with the default majors."""
    from executor import get_executor, DEFAULT_WHITELIST

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")

    return executor.set_whitelist(DEFAULT_WHITELIST)


@app.post("/api/executor/whitelist/add")
async def executor_add_whitelist(body: WhitelistAddRequest):
    """Add a single symbol to the executor whitelist."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")

    return executor.add_to_whitelist(body.symbol)


@app.delete("/api/executor/whitelist/{symbol:path}")
async def executor_remove_whitelist(symbol: str):
    """Remove a symbol from the executor whitelist."""
    from executor import get_executor

    executor = get_executor()
    if not executor:
        raise HTTPException(status_code=400, detail="Executor not initialized")

    from hyperliquid_universe import MARKETS
    symbol = symbol.upper() if symbol.upper() in MARKETS else symbol.upper().replace("-", "/")
    return executor.remove_from_whitelist(symbol)


# ---------------------------------------------------------------------------
# Hyperliquid live-mode endpoints
# ---------------------------------------------------------------------------

@app.get("/api/executor/hl/account")
async def hl_account():
    """Get Hyperliquid account summary (equity, margin, positions count)."""
    from executor import get_executor
    import asyncio

    executor = get_executor()
    if not executor or not executor.initialized or executor.mode != "live":
        raise HTTPException(
            status_code=400,
            detail="Executor not in live mode. Init with mode='live' first.",
        )
    try:
        summary = await asyncio.to_thread(executor.engine.get_account_summary)
        return summary
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/executor/hl/positions")
async def hl_positions():
    """Get real-time Hyperliquid positions (bypasses executor state)."""
    from executor import get_executor
    import asyncio

    executor = get_executor()
    if not executor or not executor.initialized or executor.mode != "live":
        raise HTTPException(
            status_code=400,
            detail="Executor not in live mode.",
        )
    try:
        positions = await asyncio.to_thread(executor.engine.get_positions)
        return {"positions": positions, "count": len(positions)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/executor/hl/fills")
async def hl_fills(limit: int = Query(50, ge=1, le=500)):
    """Get recent Hyperliquid fill history."""
    from executor import get_executor
    import asyncio

    executor = get_executor()
    if not executor or not executor.initialized or executor.mode != "live":
        raise HTTPException(
            status_code=400,
            detail="Executor not in live mode.",
        )
    try:
        fills = await asyncio.to_thread(executor.engine.get_fills, limit)
        return {"fills": fills, "count": len(fills)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/executor/hl/leverage")
async def hl_set_leverage(body: HLLeverageRequest):
    """Set leverage for a specific coin on Hyperliquid."""
    from executor import get_executor
    import asyncio

    executor = get_executor()
    if not executor or not executor.initialized or executor.mode != "live":
        raise HTTPException(
            status_code=400,
            detail="Executor not in live mode.",
        )
    try:
        result = await asyncio.to_thread(
            executor.engine.set_leverage, body.coin, body.leverage, body.is_cross,
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# Manual Trading endpoints (wallet-signed — no private key on server)
# ---------------------------------------------------------------------------

# Standalone HL Info for read-only queries (no private key needed)
_hl_info = None

def _get_hl_info():
    global _hl_info
    if _hl_info is None:
        from hyperliquid.info import Info
        from hyperliquid.utils import constants
        _hl_info = Info(constants.MAINNET_API_URL, skip_ws=True)
    return _hl_info


@app.get("/api/trade/account")
async def trade_account(address: str = Query(..., min_length=10)):
    """Get Hyperliquid account summary for a wallet address."""
    try:
        info = _get_hl_info()
        state = await asyncio.to_thread(info.user_state, address)
        summary = state.get("marginSummary", {})
        positions = state.get("assetPositions", [])
        active = [p for p in positions if abs(float(p.get("position", {}).get("szi", 0))) > 1e-12]
        return {
            "address": address,
            "account_value": float(summary.get("accountValue", 0)),
            "total_margin_used": float(summary.get("totalMarginUsed", 0)),
            "total_ntl_pos": float(summary.get("totalNtlPos", 0)),
            "total_raw_usd": float(summary.get("totalRawUsd", 0)),
            "positions_count": len(active),
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/trade/positions")
async def trade_positions(address: str = Query(..., min_length=10)):
    """Get current Hyperliquid positions for a wallet address."""
    from ticker_renames import k_key
    try:
        info = _get_hl_info()
        state = await asyncio.to_thread(info.user_state, address)
        raw_positions = state.get("assetPositions", [])
        positions = []
        for ap in raw_positions:
            pos = ap.get("position", {})
            szi = float(pos.get("szi", 0))
            if abs(szi) < 1e-12:
                continue
            positions.append({
                "coin": k_key(pos.get("coin", "")),          # Hyperliquid's kPEPE is the app's KPEPE
                "side": "LONG" if szi > 0 else "SHORT",
                "size": abs(szi),
                "entry_price": float(pos.get("entryPx", 0)),
                "unrealized_pnl": float(pos.get("unrealizedPnl", 0)),
                "margin_used": float(pos.get("marginUsed", 0)),
                "liquidation_px": float(pos.get("liquidationPx", 0)) if pos.get("liquidationPx") else None,
                "leverage_type": pos.get("leverage", {}).get("type", "cross"),
                "leverage_value": int(pos.get("leverage", {}).get("value", 1)),
                "return_on_equity": float(pos.get("returnOnEquity", 0)),
            })
        return {"positions": positions, "count": len(positions)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/trade/fills")
async def trade_fills(
    address: str = Query(..., min_length=10),
    limit: int = Query(50, ge=1, le=500),
):
    """Get recent Hyperliquid fills for a wallet address."""
    from ticker_renames import k_key
    try:
        info = _get_hl_info()
        raw_fills = await asyncio.to_thread(info.user_fills, address)
        fills = []
        for f in raw_fills[:limit]:
            fills.append({
                "coin": k_key(f.get("coin", "")),
                "side": f.get("side", ""),
                "price": float(f.get("px", 0)),
                "size": float(f.get("sz", 0)),
                "time": f.get("time", 0),
                "fee": float(f.get("fee", 0)),
                "oid": f.get("oid", 0),
                "crossed": f.get("crossed", False),
            })
        return {"fills": fills, "count": len(fills)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/trade/history")
async def trade_history():
    """Get manual trade journal with stats."""
    from manual_trader import get_trade_journal
    journal = get_trade_journal()
    trades = journal.get_trade_history()
    stats = journal.get_stats()
    return {"trades": trades, "stats": stats}


@app.post("/api/trade/log")
async def trade_log(body: TradeLogRequest):
    """Log a completed trade reported by the frontend wallet."""
    from manual_trader import get_trade_journal
    from ticker_renames import k_key, k_symbol
    journal = get_trade_journal()
    # Journal under the app's key, whichever name the client sent (KPEPE, not kPEPE).
    body.symbol, body.coin = k_symbol(body.symbol), k_key(body.coin)

    # Capture scanner signal/regime at trade time
    signal_at_trade = ""
    regime_at_trade = ""
    for r in (cache.results.get("4h") or []):
        if r.get("symbol") == body.symbol:
            signal_at_trade = r.get("signal", "")
            regime_at_trade = r.get("regime", "")
            break

    trade = journal.log_trade(
        address=body.address,
        symbol=body.symbol,
        coin=body.coin,
        side=body.side,
        size_usd=body.size_usd,
        volume=body.volume,
        leverage=body.leverage,
        entry_price=body.entry_price,
        order_id=body.order_id,
        signal_at_trade=signal_at_trade,
        regime_at_trade=regime_at_trade,
    )
    return {"status": "ok", "trade": trade.to_dict()}


@app.post("/api/trade/log-close")
async def trade_log_close(body: TradeCloseLogRequest):
    """Log a position closure reported by the frontend wallet."""
    from manual_trader import get_trade_journal
    from ticker_renames import k_symbol
    journal = get_trade_journal()
    # A close is reported from Hyperliquid's position (kPEPE): match the open trade's KPEPE/USDT.
    body.symbol = k_symbol(body.symbol)

    trade = journal.log_close(
        symbol=body.symbol,
        exit_price=body.exit_price,
        close_order_id=body.close_order_id,
    )
    if not trade:
        raise HTTPException(status_code=404, detail=f"No open trade found for {body.symbol}")
    return {"status": "closed", "trade": trade.to_dict()}


# ---------------------------------------------------------------------------
# On-chain whale tracking
# ---------------------------------------------------------------------------

_whale_tracker = None


def _get_whale_tracker():
    global _whale_tracker
    if _whale_tracker is None:
        from onchain import WhaleTracker
        _whale_tracker = WhaleTracker()
        _whale_tracker.init_fetchers()
    return _whale_tracker


async def _ensure_whale_db():
    """Initialize snapshot DB (idempotent — safe to call multiple times)."""
    tracker = _get_whale_tracker()
    if tracker._snapshot_db is None:
        await tracker.init_db()


async def _periodic_whale_poll():
    """Poll on-chain whale data every 2 minutes (separate from main scan).

    Runtime-toggleable via /api/admin/features. When the flag is off, the
    loop sleeps and skips work — but the task stays alive so toggling back
    on takes effect within ~30s.
    """
    from feature_flags import get_flag
    await asyncio.sleep(30)  # let main scan start first
    tracker = None
    db_initialized = False
    while True:
        if not get_flag("whale_tracker"):
            await asyncio.sleep(30)
            continue
        # Lazy init — only when first enabled
        if tracker is None:
            tracker = _get_whale_tracker()
        if not db_initialized:
            await _ensure_whale_db()
            db_initialized = True
        try:
            if tracker.store.get_tracked_tokens():
                await tracker.poll_all()
                await tracker.poll_trending()
                # Solana holder lists less frequently (every 10 min)
                if time.time() - tracker._last_holder_poll > 600:
                    await tracker.poll_holders_solana()
                logger.info(
                    "Whale poll complete: %d tokens, %d transfers cached",
                    len(tracker.store.tracked_tokens),
                    sum(len(v) for v in tracker._transfer_cache.values()),
                )
        except Exception as e:
            logger.error("Whale poll failed: %s", e)
        await asyncio.sleep(120)  # 2 minutes


# ---------------------------------------------------------------------------
# Signal Log endpoints
# ---------------------------------------------------------------------------

@app.get("/api/signals/history")
async def signal_history(
    timeframe: str = Query("4h"),
    symbol: Optional[str] = Query(None),
    signal: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Paginated signal event history."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    events = await sig_log.get_history(
        timeframe=timeframe,
        symbol=symbol,
        signal_type=signal,
        limit=limit,
        offset=offset,
    )
    total = await sig_log.get_history_count(
        timeframe=timeframe,
        symbol=symbol,
        signal_type=signal,
    )
    return {"events": events, "total": total, "limit": limit, "offset": offset}


@app.get("/api/signals/scorecard")
async def signal_scorecard(
    timeframe: str = Query("4h"),
):
    """Per-signal-type win-rate scorecard (legacy — per-TF)."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    cards = await sig_log.get_scorecard(timeframe=timeframe)
    return {"cards": cards, "timeframe": timeframe}


@app.get("/api/signals/outcomes")
async def signal_outcomes(
    days: int = Query(30, ge=1, le=90, description="Days of history"),
):
    """Unified cross-TF signal outcome stats (MFE/MAE, R:R hit rates)."""
    from signal_outcomes import get_outcome_stats
    return get_outcome_stats(days=days)


@app.get("/api/signals/outcomes/recent")
async def signal_outcomes_recent(
    limit: int = Query(50, ge=1, le=200),
):
    """Recent resolved unified signal outcomes."""
    from signal_outcomes import get_recent_outcomes
    return {"outcomes": get_recent_outcomes(limit=limit)}


@app.get("/api/signals/recent")
async def signal_recent_changes(
    timeframe: str = Query("4h"),
    limit: int = Query(20, ge=1, le=100),
):
    """Latest signal transitions."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    changes = await sig_log.get_recent_changes(timeframe=timeframe, limit=limit)
    return {"changes": changes, "timeframe": timeframe}


@app.get("/api/signals/timeline")
async def signal_timeline(
    timeframe: str = Query("4h"),
    symbol: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Unified timeline: signal + regime events interleaved by timestamp."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    events = await sig_log.get_timeline(
        timeframe=timeframe, symbol=symbol,
        limit=limit, offset=offset,
    )
    total = await sig_log.get_timeline_count(
        timeframe=timeframe, symbol=symbol,
    )
    return {"events": events, "total": total, "limit": limit, "offset": offset}


@app.get("/api/signals/regime-history")
async def signal_regime_history(
    timeframe: str = Query("4h"),
    symbol: Optional[str] = Query(None),
    regime: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Paginated regime transition history."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    events = await sig_log.get_regime_history(
        timeframe=timeframe, symbol=symbol, regime=regime,
        limit=limit, offset=offset,
    )
    total = await sig_log.get_regime_history_count(
        timeframe=timeframe, symbol=symbol, regime=regime,
    )
    return {"events": events, "total": total, "limit": limit, "offset": offset}


@app.get("/api/signals/upgrade-scorecard")
async def signal_upgrade_scorecard(
    timeframe: str = Query("4h"),
):
    """Per-transition-type win-rate scorecard (UPGRADE/DOWNGRADE/ENTRY/EXIT)."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    data = await sig_log.get_upgrade_scorecard(timeframe=timeframe)
    return data


@app.get("/api/signals/regime-durations")
async def signal_regime_durations(
    timeframe: str = Query("4h"),
    symbol: Optional[str] = Query(None),
):
    """Average regime durations by regime type."""
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    durations = await sig_log.get_regime_durations(
        timeframe=timeframe, symbol=symbol,
    )
    return {"durations": durations, "timeframe": timeframe}


# ---------------------------------------------------------------------------
# Analytics — Performance Attribution
# ---------------------------------------------------------------------------

@app.get("/api/analytics/attribution")
async def analytics_attribution(timeframe: str = Query("4h")):
    """Combined performance attribution (all 6 sections)."""
    try:
        from signal_analytics import shared as shared_analytics
        from signal_log import SignalLog
        analytics = shared_analytics(SignalLog.get())
        return await analytics.get_full_attribution(timeframe=timeframe)
    except Exception as e:
        logger.exception("Analytics attribution error")
        raise HTTPException(status_code=500, detail=str(e))


async def _run_analytics(method_name: str, timeframe: str, **kwargs):
    """Shared helper for all analytics endpoints — catches and surfaces errors."""
    try:
        from signal_analytics import shared as shared_analytics
        from signal_log import SignalLog
        analytics_engine = shared_analytics(SignalLog.get())
        method = getattr(analytics_engine, method_name)
        return await method(timeframe=timeframe, **kwargs)
    except Exception as e:
        logger.exception("Analytics %s error", method_name)
        raise HTTPException(status_code=500, detail=f"{method_name}: {e}")


@app.get("/api/analytics/conditions")
async def analytics_conditions(timeframe: str = Query("4h")):
    return await _run_analytics("condition_predictive_value", timeframe)


@app.get("/api/analytics/combos")
async def analytics_combos(
    timeframe: str = Query("4h"),
    combo_size: int = Query(3, ge=2, le=4),
    min_samples: int = Query(5, ge=2),
):
    return await _run_analytics("condition_combo_attribution", timeframe,
                                combo_size=combo_size, min_samples=min_samples)


@app.get("/api/analytics/regime-scorecard")
async def analytics_regime_scorecard(timeframe: str = Query("4h")):
    return await _run_analytics("regime_stratified_scorecard", timeframe)


@app.get("/api/analytics/confluence-scorecard")
async def analytics_confluence_scorecard(timeframe: str = Query("4h")):
    return await _run_analytics("confluence_stratified_scorecard", timeframe)


@app.get("/api/analytics/edge-decay")
async def analytics_edge_decay(timeframe: str = Query("4h")):
    return await _run_analytics("signal_edge_decay", timeframe)


@app.get("/api/analytics/hyperlens")
async def analytics_hyperlens(timeframe: str = Query("4h")):
    return await _run_analytics("hyperlens_attribution", timeframe)


@app.get("/api/analytics/symbol/{symbol:path}")
async def analytics_symbol(symbol: str, timeframe: str = Query("4h")):
    """Per-symbol win rate and performance breakdown."""
    from signal_analytics import shared as shared_analytics
    from signal_log import SignalLog
    analytics = shared_analytics(SignalLog.get())
    return await analytics.symbol_win_rate(symbol=symbol, timeframe=timeframe)


# ---------------------------------------------------------------------------
# Notifications feed (frontend toast / bell)
# ---------------------------------------------------------------------------

@app.get("/api/notifications")
async def notifications_feed(
    since: Optional[int] = Query(None),
    limit: int = Query(30, ge=1, le=100),
):
    """Recent signal + regime transitions for the notification bell.

    Parameters
    ----------
    since : int, optional
        Unix timestamp (seconds).  Only return events newer than this.
    limit : int
        Max events to return (default 30).
    """
    from signal_log import SignalLog
    sig_log = SignalLog.get()
    db = sig_log._ensure_db()

    since_filter = ""
    params: list = []
    if since is not None:
        since_filter = " AND timestamp > ?"
        params.append(since)

    # Signal transitions (exclude INITIAL — first-ever scan noise). The newest `limit` of each
    # table, merged: the same rows as one UNION ALL sorted whole, read through the timestamp
    # indexes instead of both tables in full.
    sig_rows = await (await db.execute(
        f"""SELECT 'signal' AS event_type, symbol, signal AS label,
                   prev_signal AS prev_label, regime, price,
                   transition_type, timestamp
            FROM signal_events
            WHERE timeframe = ?{since_filter}
              AND transition_type IS NOT NULL
              AND transition_type != 'INITIAL'
              AND transition_type != 'LATERAL'
            ORDER BY timestamp DESC, id ASC
            LIMIT ?""",
        ["4h"] + params + [limit],
    )).fetchall()
    reg_rows = await (await db.execute(
        f"""SELECT 'regime' AS event_type, symbol, regime AS label,
                   prev_regime AS prev_label, regime, price,
                   NULL AS transition_type, timestamp
            FROM regime_events
            WHERE timeframe = ?{since_filter}
            ORDER BY timestamp DESC, id ASC
            LIMIT ?""",
        ["4h"] + params + [limit],
    )).fetchall()
    merged = [dict(r) for r in sig_rows] + [dict(r) for r in reg_rows]
    events = sorted(merged, key=lambda e: e["timestamp"], reverse=True)[:limit]

    # Enrich signal events with historical win rate data
    try:
        from signal_analytics import shared as shared_analytics
        analytics = shared_analytics(sig_log)
        scorecard = await sig_log.get_scorecard(timeframe="4h")
        regime_data = await analytics.regime_stratified_scorecard(timeframe="4h")
        confluence_data = await analytics.confluence_stratified_scorecard(timeframe="4h")

        # Build lookup maps
        wr_by_signal = {c["signal"]: c.get("win_rate") for c in scorecard}
        wr_by_sig_regime = {}
        for sig, entries in regime_data.items():
            for e in entries:
                wr_by_sig_regime[(sig, e["regime"])] = e.get("win_rate")
        wr_by_bucket = {b["bucket"]: b.get("win_rate") for b in confluence_data}

        for ev in events:
            if ev.get("event_type") == "signal":
                sig = ev.get("label")
                regime = ev.get("regime")
                ev["win_rate"] = wr_by_signal.get(sig)
                ev["regime_win_rate"] = wr_by_sig_regime.get((sig, regime))
    except Exception:
        pass  # Analytics enrichment is best-effort

    return {"events": events, "count": len(events)}


@app.get("/api/notifications/position-warnings")
async def position_warnings(address: Optional[str] = Query(None)):
    """Real-time position warnings for the notification bell.

    Cross-references the user's HL positions against scanner data and
    generates warnings for: heat, divergence, OI trend, crowded funding,
    liquidation proximity, exhaustion, and signal conflicts.
    """
    if not address:
        return {"warnings": [], "count": 0}

    try:
        from hyperliquid_data import fetch_clearinghouse_state, parse_open_positions

        state = await fetch_clearinghouse_state(address)
        if not state:
            return {"warnings": [], "count": 0}

        positions = parse_open_positions(state)
        if not positions:
            return {"warnings": [], "count": 0}

        # Build lookup from scan cache
        results_by_symbol = {}
        for tf in ("4h", "1d"):
            for r in cache.results.get(tf, []):
                sym = r.get("symbol", "")
                if sym not in results_by_symbol:
                    results_by_symbol[sym] = r

        warnings = []
        now = int(time.time())

        for pos in positions:
            sym = pos["symbol"]
            scan = results_by_symbol.get(sym)
            if not scan:
                continue

            coin = pos["coin"]
            side = pos["side"]
            pnl = pos["unrealized_pnl"]
            heat = scan.get("heat", 0)
            signal = scan.get("signal", "WAIT")
            regime = scan.get("regime", "?")
            divergence = scan.get("divergence")
            positioning = scan.get("positioning") or {}
            oi_trend = positioning.get("oi_trend", "")
            funding_regime = positioning.get("funding_regime", "")
            exh_state = scan.get("exhaustion_state", "")
            price = scan.get("price", 0)
            liq = pos.get("liq_px", 0)

            base_info = {
                "coin": coin, "side": side, "size_usd": pos["size_usd"],
                "leverage": pos["leverage"], "pnl": pnl,
                "signal": signal, "regime": regime,
            }

            # Signal conflict
            if side == "LONG" and signal in ("TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG"):
                warnings.append({
                    "type": "signal_conflict", "severity": "high",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: {signal} signal on your LONG",
                    "detail": f"Scanner says {signal} but you're LONG ${pos['size_usd']:,.0f} @ {pos['leverage']:.0f}x. PnL: ${pnl:+,.2f}",
                    **base_info,
                })

            # Heat danger
            if side == "LONG" and heat >= 85:
                warnings.append({
                    "type": "heat_danger", "severity": "high",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Heat {heat}/100 — blow-off risk",
                    "detail": f"Extreme heat on your LONG. Consider trimming. PnL: ${pnl:+,.2f}",
                    **base_info,
                })
            elif side == "LONG" and heat >= 70:
                warnings.append({
                    "type": "heat_warning", "severity": "medium",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Heat {heat}/100 — watch for trim",
                    "detail": f"Heat rising on your LONG position",
                    **base_info,
                })

            # OI adverse trend
            if side == "LONG" and oi_trend in ("SQUEEZE", "LIQUIDATING", "DECLINING"):
                sev = "high" if oi_trend in ("SQUEEZE", "LIQUIDATING") else "medium"
                warnings.append({
                    "type": "oi_warning", "severity": sev,
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: OI {oi_trend} — conviction weakening",
                    "detail": f"Open interest declining while you hold LONG. Possible reversal risk",
                    **base_info,
                })

            # Divergence
            if divergence and side == "LONG" and "BEAR" in str(divergence).upper():
                warnings.append({
                    "type": "divergence", "severity": "high",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Bear divergence from BTC",
                    "detail": f"{coin} in {regime} but BTC bearish. Your LONG is against the tide",
                    **base_info,
                })

            # Crowded funding
            if side == "LONG" and funding_regime == "CROWDED_LONG":
                warnings.append({
                    "type": "crowded", "severity": "medium",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Crowded long funding",
                    "detail": f"Extreme bullish funding = squeeze risk on your LONG",
                    **base_info,
                })

            # Liquidation proximity
            if liq > 0 and price > 0:
                liq_dist = abs(price - liq) / price * 100
                if liq_dist < 15:
                    warnings.append({
                        "type": "liquidation", "severity": "critical",
                        "symbol": sym, "timestamp": now,
                        "title": f"{coin}: Liquidation {liq_dist:.1f}% away!",
                        "detail": f"Price: ${price:.6g} | Liq: ${liq:.6g}. Add margin or reduce!",
                        **base_info,
                    })

            # Exhaustion climax (exit warning for LONG holders)
            if side == "LONG" and exh_state == "CLIMAX":
                warnings.append({
                    "type": "exhaustion", "severity": "high",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Exhaustion climax detected",
                    "detail": f"Volume climax on your LONG — consider taking profits",
                    **base_info,
                })

            # Floor confirmed on LONG → positive: your thesis is supported
            floor_conf = scan.get("floor_confirmed", False)
            if side == "LONG" and floor_conf:
                warnings.append({
                    "type": "floor_confirmed", "severity": "positive",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Exhaustion floor confirmed",
                    "detail": f"Absorption cluster + volume dry-up below BMSB. Sellers exhausted — LONG thesis supported",
                    **base_info,
                })

            # Absorption forming on LONG in bear zone → early positive signal
            is_absorb = scan.get("is_absorption", False)
            if side == "LONG" and is_absorb and exh_state == "BEAR_ZONE":
                warnings.append({
                    "type": "absorbing", "severity": "positive",
                    "symbol": sym, "timestamp": now,
                    "title": f"{coin}: Absorption forming",
                    "detail": f"Early absorption signals below BMSB. Not yet confirmed — watch for floor confirmation",
                    **base_info,
                })

        # Sort: critical > high > medium > low > positive
        sev_order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "positive": 4}
        warnings.sort(key=lambda w: sev_order.get(w.get("severity", "low"), 3))

        return {"warnings": warnings, "count": len(warnings)}

    except Exception as e:
        logger.warning("Position warnings failed: %s", e)
        return {"warnings": [], "count": 0}


@app.get("/api/notifications/exhaustion-opportunities")
async def exhaustion_opportunities(address: Optional[str] = Query(None)):
    """Return coins with exhaustion-based entry signals NOT currently held.

    Fires for:
    - EXHAUSTED_FLOOR (floor_confirmed): absorption cluster + volume dry-up
    - CLIMAX on coins NOT in markdown/cap regime (capitulation reversal)
    - ABSORBING when signal is also constructive (ACCUMULATE or better)
    """
    try:
        held_syms: set = set()
        if address:
            from hyperliquid_data import fetch_clearinghouse_state, parse_open_positions
            state = await fetch_clearinghouse_state(address)
            if state:
                positions = parse_open_positions(state)
                held_syms = {p["symbol"] for p in positions}

        results_by_symbol: dict = {}
        for tf in ("4h", "1d"):
            for r in cache.results.get(tf, []):
                sym = r.get("symbol", "")
                if sym not in results_by_symbol:
                    results_by_symbol[sym] = r

        opportunities = []
        now = int(time.time())

        for sym, scan in results_by_symbol.items():
            if sym in held_syms:
                continue  # already covered by position-warnings

            exh_state    = scan.get("exhaustion_state", "")
            floor_conf   = scan.get("floor_confirmed", False)
            is_climax    = scan.get("is_climax", False)
            is_absorb    = scan.get("is_absorption", False)
            signal       = scan.get("signal", "WAIT")
            regime       = scan.get("regime", "")
            heat         = scan.get("heat", 0)
            price        = scan.get("price", 0)
            met          = scan.get("conditions_met", 0)
            total        = scan.get("conditions_total", 10)
            base_coin    = sym.split("/")[0]

            adverse_signals = {"TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG"}

            if floor_conf and signal not in adverse_signals:
                opportunities.append({
                    "type": "exhaustion_floor",
                    "severity": "positive",
                    "symbol": sym, "coin": base_coin,
                    "timestamp": now,
                    "title": f"{base_coin}: Exhaustion floor confirmed",
                    "detail": (
                        f"Absorption cluster + volume dry-up below weekly BMSB. "
                        f"Signal: {signal} | Heat: {heat} | Conditions: {met}/{total}"
                    ),
                    "signal": signal, "regime": regime, "heat": heat, "price": price,
                })
            elif is_climax and regime not in ("MARKDOWN", "CAP"):
                opportunities.append({
                    "type": "climax_reversal",
                    "severity": "low",
                    "symbol": sym, "coin": base_coin,
                    "timestamp": now,
                    "title": f"{base_coin}: Downside climax bar",
                    "detail": (
                        f"Capitulation candle: wide range + long lower wick. "
                        f"Regime: {regime} | Signal: {signal} — wait for confirmation"
                    ),
                    "signal": signal, "regime": regime, "heat": heat, "price": price,
                })
            elif is_absorb and signal in ("ACCUMULATE", "REVIVAL_SEED", "LIGHT_LONG", "STRONG_LONG"):
                opportunities.append({
                    "type": "absorbing",
                    "severity": "low",
                    "symbol": sym, "coin": base_coin,
                    "timestamp": now,
                    "title": f"{base_coin}: Absorption forming",
                    "detail": (
                        f"Early exhaustion absorptions below BMSB. "
                        f"Signal: {signal} | Regime: {regime} | Not yet confirmed floor"
                    ),
                    "signal": signal, "regime": regime, "heat": heat, "price": price,
                })

        # Sort: floor_confirmed first (strongest), then climax, then absorbing
        type_order = {"exhaustion_floor": 0, "climax_reversal": 1, "absorbing": 2}
        opportunities.sort(key=lambda o: type_order.get(o["type"], 9))

        return {"opportunities": opportunities, "count": len(opportunities)}

    except Exception as e:
        logger.warning("Exhaustion opportunities failed: %s", e)
        return {"opportunities": [], "count": 0}


# ---------------------------------------------------------------------------
# Anomaly Detection — Statistical Outliers (funding, OI, LSR, CVD, volume)
# ---------------------------------------------------------------------------

@app.get("/api/notifications/convergence")
async def notifications_convergence(hours: int = Query(48, ge=1, le=168)):
    """Profitable traders converging on a coin (docs/reviews/trader-convergence-forward-test.md)."""
    from convergence import tracker
    items = []
    for c in tracker().convergences_since(time.time() - hours * 3600):
        fmt = lambda v: f"{v:.4g}" if v < 1000 else f"{v:,.0f}"
        span_h = max(1, round((c["wallets"][-1]["ts"] - c["first_ts"]) / 3600))
        detail = (f"{c['n']} profitable traders opened {c['side']} within {span_h}h at "
                  f"{fmt(min(c['first_px'], c['last_px']))} to {fmt(max(c['first_px'], c['last_px']))}")
        if c.get("mark_px"):
            detail += f"; price {fmt(c['mark_px'])} when detected"
        items.append({"type": "CONVERGENCE", "symbol": f"{c['coin']}/USDT", "title": "Traders converging",
                      "detail": detail, "severity": "medium", "timestamp": c["ts"], "side": c["side"], "n": c["n"],
                      "dedup_key": f"conv:{c['coin']}:{c['side']}:{int(c['first_ts'])}:{c['n']}"})
    return {"items": items}


@app.get("/api/notifications/unusual")
async def unusual_moves(hours: float = Query(24, ge=1, le=24)):
    """Price shocks, wide swings and extreme funding over the last hours (unusual.py),
    newest first."""
    import unusual
    items = unusual.recent(hours)
    return {"items": items, "count": len(items)}


@app.get("/api/spike-log")
def spike_log_status():
    """The spike shorts' forward test: tally so far, the verdict once 40 have settled, and the latest spikes."""
    import spike_log
    c = spike_log.connect()
    try:
        return spike_log.status(c)
    finally:
        c.close()


@app.get("/api/notifications/anomalies")
async def active_anomalies():
    """Return currently active market anomalies (statistical outliers).

    Detects extreme funding rates, OI surges, volume spikes, LSR extremes,
    and CVD imbalances using cross-sectional z-scores and time-series sigma.
    """
    return {"anomalies": cache.anomalies, "count": len(cache.anomalies)}


# ---------------------------------------------------------------------------
# OI / Price Divergence — Market Setups (coins NOT held)
# ---------------------------------------------------------------------------

@app.get("/api/notifications/market-setups")
async def market_setups(address: Optional[str] = Query(None), min_score: int = Query(2)):
    """Detect OI/price divergence setups on coins the user does NOT hold.

    OI trend semantics (from positioning engine):
      BUILDING   — OI ↑ + price ↑  (momentum confirmation)
      SQUEEZE    — OI ↓ + price ↑  (shorts forced out)
      LIQUIDATING— OI ↓ + price ↓  (long capitulation)
      SHORTING   — OI ↑ + price ↓  (shorts piling in / distribution)
      STABLE     — minimal movement

    Alpha patterns:
      1. SQUEEZE SETUP   — SHORTING + constructive regime → shorts piling against trend
      2. CROWDED_SHORT   — extreme negative funding + bullish signal → squeeze incoming
      3. OI FRONT-RUN    — BUILDING + pre-signal (WAIT/ACCUM, heat < 50) → smart money loading
      4. CAPITULATION    — LIQUIDATING + low heat + ACCUM/REACC regime → near washout bottom
      5. SHORTS INTO FLOOR — SHORTING + floor_confirmed → shorts loading into exhausted sellers
    """
    try:
        held_syms: set = set()
        if address:
            from hyperliquid_data import fetch_clearinghouse_state, parse_open_positions
            state = await fetch_clearinghouse_state(address)
            if state:
                positions = parse_open_positions(state)
                held_syms = {p["symbol"] for p in positions}

        results_by_symbol: dict = {}
        for tf in ("4h", "1d"):
            for r in cache.results.get(tf, []):
                sym = r.get("symbol", "")
                if sym not in results_by_symbol:
                    results_by_symbol[sym] = r

        setups = []
        now = int(time.time())

        _adverse   = {"TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG"}
        _entry     = {"STRONG_LONG", "LIGHT_LONG", "ACCUMULATE", "REVIVAL_SEED"}
        _pre_entry = {"ACCUMULATE", "REVIVAL_SEED", "WAIT"}
        _bullish_regimes = {"MARKUP", "REACC", "ACCUM"}

        for sym, scan in results_by_symbol.items():
            if sym in held_syms:
                continue

            positioning    = scan.get("positioning") or {}
            if not positioning:
                continue  # no OI data for this coin

            oi_trend       = positioning.get("oi_trend", "UNKNOWN")
            funding_regime = positioning.get("funding_regime", "NEUTRAL")
            funding_rate   = positioning.get("funding_rate", 0.0)
            oi_change_pct  = positioning.get("oi_change_pct", 0.0)

            signal         = scan.get("signal", "WAIT")
            regime         = scan.get("regime", "")
            heat           = scan.get("heat", 0)
            price          = scan.get("price", 0)
            met            = scan.get("conditions_met", 0)
            total          = scan.get("conditions_total", 10)
            floor_conf     = scan.get("floor_confirmed", False)
            is_climax      = scan.get("is_climax", False)
            base_coin      = sym.split("/")[0]

            # ── 1. SQUEEZE SETUP: shorts loading into a bullish regime ──────────
            # OI rising while price falls (SHORTING), but regime is still constructive
            # → crowd is wrong, the dip is being absorbed, potential squeeze
            if (oi_trend == "SHORTING"
                    and regime in _bullish_regimes
                    and signal not in _adverse
                    and heat < 70):
                intensity = "high" if funding_regime == "CROWDED_SHORT" else "medium"
                funding_str = f" | Funding: {funding_rate*100:.4f}%/8h" if funding_rate != 0 else ""
                setups.append({
                    "type": "squeeze_setup",
                    "severity": intensity,
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: Shorts piling into {regime} regime",
                    "detail": (
                        f"OI ↑ + price ↓ (SHORTING) but regime is {regime} and signal is {signal}. "
                        f"Crowd shorting against the trend{funding_str}. "
                        f"Any bounce = forced covering | Conditions: {met}/{total}"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "oi_trend": oi_trend, "funding_regime": funding_regime,
                })

            # ── 2. CROWDED SHORT + ENTRY SIGNAL: textbook squeeze ───────────────
            elif (funding_regime == "CROWDED_SHORT"
                      and signal in _entry
                      and regime not in ("MARKDOWN", "CAP")):
                setups.append({
                    "type": "crowded_short_entry",
                    "severity": "high",
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: Crowded short + entry signal",
                    "detail": (
                        f"Funding: {funding_rate*100:.4f}%/8h (shorts paying premium). "
                        f"Signal: {signal} | Regime: {regime}. "
                        f"Crowded shorts while the scanner shows an entry signal"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "oi_trend": oi_trend, "funding_regime": funding_regime,
                })

            # ── 3. OI FRONT-RUN: smart money building before signal confirms ────
            # OI confirming (BUILDING, decent change) but signal not at entry yet
            # Heat must be low — this is accumulation, not chase
            elif (oi_trend == "BUILDING"
                      and oi_change_pct >= 5.0
                      and signal in _pre_entry
                      and heat < 50
                      and regime not in ("MARKDOWN", "CAP")):
                setups.append({
                    "type": "oi_front_run",
                    "severity": "medium",
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: OI building before signal confirms",
                    "detail": (
                        f"OI +{oi_change_pct:.1f}% with price (BUILDING) but signal still {signal}. "
                        f"Regime: {regime} | Heat: {heat}/100. "
                        f"New positions building ahead of a signal upgrade — watch for entry"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "oi_trend": oi_trend, "oi_change_pct": oi_change_pct,
                })

            # ── 4. SHORTS INTO EXHAUSTION FLOOR: ultimate contrarian long setup ─
            # OI rising + price falling, but the exhaustion engine says floor is in
            # Crowd is shorting into exhausted sellers — extremely asymmetric setup
            elif (oi_trend == "SHORTING"
                      and (floor_conf or is_climax)
                      and signal not in _adverse):
                label = "floor confirmed" if floor_conf else "downside climax"
                setups.append({
                    "type": "shorts_into_floor",
                    "severity": "high",
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: Shorts into exhaustion {label}",
                    "detail": (
                        f"OI rising (shorts loading) while exhaustion engine shows {label}. "
                        f"Selling looks exhausted while shorts keep adding. "
                        f"Signal: {signal} | Regime: {regime} | Heat: {heat}"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "oi_trend": oi_trend, "floor_confirmed": floor_conf,
                })

            # ── 5. CAPITULATION WATCH: longs getting washed out, near bottom ───
            elif (oi_trend == "LIQUIDATING"
                      and heat < 35
                      and regime in ("MARKDOWN", "ACCUM", "CAP")):
                setups.append({
                    "type": "capitulation_watch",
                    "severity": "low",
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: Long liquidations underway",
                    "detail": (
                        f"OI ↓ + price ↓ (LIQUIDATING) | Regime: {regime} | Heat: {heat}/100. "
                        f"Forced selling in progress — watch for exhaustion floor + signal upgrade before entry. "
                        f"Do NOT catch falling knife"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "oi_trend": oi_trend,
                })

            # ── 6. CVD BULLISH DIVERGENCE: price falling but buyers dominating taker flow ──
            # = smart money absorbing — not showing in price yet
            elif (scan.get("cvd_trend") == "BULLISH"
                      and scan.get("cvd_divergence")       # price going DOWN but CVD BULLISH
                      and signal not in _adverse
                      and regime not in ("CAP",)
                      and heat < 65):
                bsr = scan.get("buy_sell_ratio", 1.0)
                setups.append({
                    "type": "cvd_bullish_div",
                    "severity": "high",
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: CVD/price bullish divergence",
                    "detail": (
                        f"Price falling but taker buy flow dominant (BSR: {bsr:.2f}x). "
                        f"Buyers absorbing into weakness. "
                        f"Signal: {signal} | Regime: {regime} | Heat: {heat}/100. "
                        f"Watch for reversal — buyers not visible in price yet"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "cvd_trend": "BULLISH", "buy_sell_ratio": bsr,
                })

            # ── 7. SPOT-LED DEMAND + constructive signal: organic buying ────────
            elif (positioning.get("spot_dominance") == "SPOT_LED"
                      and signal in _entry
                      and regime in _bullish_regimes
                      and heat < 70):
                ratio = positioning.get("spot_futures_ratio", 0)
                setups.append({
                    "type": "spot_led_breakout",
                    "severity": "medium",
                    "symbol": sym, "coin": base_coin, "timestamp": now,
                    "title": f"{base_coin}: Spot-led demand + entry signal",
                    "detail": (
                        f"Spot volume dominating ({ratio*100:.0f}% of total). "
                        f"Organic demand — not leverage-driven. "
                        f"Signal: {signal} | Regime: {regime}. "
                        f"Spot-led moves are more sustainable than futures-led"
                    ),
                    "signal": signal, "regime": regime, "heat": heat,
                    "spot_futures_ratio": ratio,
                })

        # Compute confluence score per setup (0–7)
        # Each independent confirming factor adds 1 point:
        #   1. RCCE conditions ≥ 60%  2. OI confirms  3. Heat zone correct
        #   4. Exhaustion confirms     5. Priority score ≥ 60
        #   6. CVD confirms direction  7. Spot dominance confirms
        def _confluence(s: dict, r: dict) -> int:
            pos    = r.get("positioning") or {}
            oi     = pos.get("oi_trend", "")
            fr     = pos.get("funding_regime", "NEUTRAL")
            met    = r.get("conditions_met", 0)
            total  = max(r.get("conditions_total", 10), 1)
            h      = r.get("heat", 50)
            score  = 0
            is_exit_setup = s.get("type") == "capitulation_watch"
            # 1. RCCE conditions strength
            if met / total >= 0.6: score += 1
            # 2. OI confirms
            if not is_exit_setup:
                if oi in ("BUILDING", "STABLE") or fr == "CROWDED_SHORT": score += 1
            else:
                if oi in ("LIQUIDATING", "SQUEEZE"): score += 1
            # 3. Heat zone
            if is_exit_setup:
                if h < 35: score += 1  # extremely depressed = near capitulation
            else:
                if h < 60: score += 1
            # 4. Exhaustion confirmation
            if r.get("floor_confirmed") or r.get("is_absorption"): score += 1
            # 5. Priority score
            if r.get("priority_score", 0) >= 60: score += 1
            # 6. CVD confirms direction
            cvd_t = r.get("cvd_trend", "NEUTRAL")
            if not is_exit_setup:
                if cvd_t == "BULLISH": score += 1
            else:
                if cvd_t == "BEARISH": score += 1
            # 7. Spot dominance confirms (organic demand)
            pos_r = r.get("positioning") or {}
            if pos_r.get("spot_dominance") == "SPOT_LED": score += 1
            return score

        # Attach confluence and apply min_score filter
        sym_map = {r.get("symbol", ""): r for tf in ("4h", "1d")
                   for r in cache.results.get(tf, [])}
        scored = []
        for s in setups:
            raw = sym_map.get(s["symbol"], {})
            c = _confluence(s, raw)
            s["confluence_score"] = c
            if c >= min_score:
                scored.append(s)

        # Sort: high severity first, then confluence desc
        sev_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        scored.sort(key=lambda s: (sev_order.get(s.get("severity", "low"), 3), -s.get("confluence_score", 0)))

        # Enrich with historical win rate data
        try:
            from signal_analytics import shared as shared_analytics
            from signal_log import SignalLog
            sig_log = SignalLog.get()
            analytics = shared_analytics(sig_log)
            scorecard = await sig_log.get_scorecard(timeframe="4h")
            regime_sc = await analytics.regime_stratified_scorecard(timeframe="4h")
            wr_by_signal = {c["signal"]: c.get("win_rate") for c in scorecard}
            wr_by_sig_regime = {}
            for sig, entries in regime_sc.items():
                for e in entries:
                    wr_by_sig_regime[(sig, e["regime"])] = e.get("win_rate")

            for s in scored:
                sig = s.get("signal")
                regime = s.get("regime")
                s["signal_win_rate"] = wr_by_signal.get(sig)
                s["regime_win_rate"] = wr_by_sig_regime.get((sig, regime))
                cond = s.get("conditions_met", 0) or 0
                s["conviction_bucket"] = (
                    "12+" if cond >= 12 else
                    "10-11" if cond >= 10 else
                    "8-9" if cond >= 8 else "<8"
                )
        except Exception:
            pass  # Best-effort enrichment

        return {"setups": scored, "count": len(scored), "filtered_out": len(setups) - len(scored)}

    except Exception as e:
        logger.warning("Market setups failed: %s", e)
        return {"setups": [], "count": 0}


# ---------------------------------------------------------------------------
# AIXBT Entry Confirmation
# ---------------------------------------------------------------------------

@app.get("/api/aixbt/status")
async def aixbt_status():
    """Check AIXBT integration status: key availability, wallet, expiry."""
    from aixbt_client import _get_api_key, _KEY_FILE
    import json as _json

    has_env_key = bool(os.environ.get("AIXBT_API_KEY", "").strip())
    has_wallet = bool(os.environ.get("AIXBT_WALLET_KEY", "").strip())

    key_file_info = None
    if _KEY_FILE.exists():
        try:
            data = _json.loads(_KEY_FILE.read_text())
            key_file_info = {
                "expires_at": data.get("expires_at"),
                "duration": data.get("duration"),
                "cost": data.get("cost"),
                "valid": data.get("expires_ts", 0) > time.time() * 1000,
            }
        except Exception:
            pass

    active_key = _get_api_key()

    # x402 diagnostics
    x402_diag = {}
    if has_wallet and not active_key:
        try:
            from eth_account import Account
            x402_diag["eth_account"] = "ok"
        except ImportError as e:
            x402_diag["eth_account"] = f"MISSING: {e}"
        try:
            from x402 import x402ClientSync
            x402_diag["x402_client"] = "ok"
        except ImportError as e:
            x402_diag["x402_client"] = f"MISSING: {e}"
        try:
            from x402.mechanisms.evm import EthAccountSigner
            from x402.mechanisms.evm.exact.register import register_exact_evm_client
            x402_diag["x402_evm"] = "ok"
        except ImportError as e:
            x402_diag["x402_evm"] = f"MISSING: {e}"
        try:
            from x402.http.clients import x402_requests
            x402_diag["x402_requests"] = "ok"
        except ImportError as e:
            x402_diag["x402_requests"] = f"MISSING: {e}"

    return {
        "connected": bool(active_key),
        "auth_method": "api_key" if has_env_key else ("x402" if has_wallet else "none"),
        "has_env_key": has_env_key,
        "has_wallet": has_wallet,
        "key_file": key_file_info,
        "x402_diagnostics": x402_diag or None,
        "setup_instructions": (
            "Set AIXBT_WALLET_KEY in .env with a Base wallet private key funded with USDC. "
            "Run: cd backend/x402 && node buy-key.js --generate-wallet"
        ) if not active_key else None,
    }


@app.get("/api/confirm/{symbol}")
async def confirm_entry(
    symbol: str,
    timeframe: str = Query("4h"),
):
    """
    Entry confirmation: combines scanner signal + AIXBT social intelligence.
    Returns a GO / LEAN_GO / WAIT / NO / EXIT verdict.
    Used by the rcce-entry-confirm Claude Skill.
    """
    from aixbt_client import build_confirmation_report

    # Find scanner data for this symbol
    scanner_data = None
    results = cache.results.get(timeframe, [])
    # Normalize input: "BTC" → match "BTC/USDT", "SOL" → "SOL/USDT"
    sym_upper = symbol.upper().replace("/USDT", "").replace("USDT", "")
    for r in results:
        r_base = r.get("symbol", "").replace("/USDT", "")
        if r_base == sym_upper:
            scanner_data = r
            break

    if not scanner_data:
        # Still run AIXBT even without scanner data
        report = await build_confirmation_report(symbol)
        report["scanner"] = None
        report["verdict"]["reason"] = (
            f"Symbol {symbol} not in current scan — AIXBT only. "
            + report["verdict"].get("reason", "")
        )
        return report

    return await build_confirmation_report(symbol, scanner_data=scanner_data)


@app.get("/api/confirm")
async def confirm_entry_list(
    timeframe: str = Query("4h"),
    signals_only: bool = Query(True),
):
    """
    Batch confirmation for all symbols with active entry signals.
    If signals_only=True, only confirms symbols with entry signals.
    """
    from aixbt_client import build_confirmation_report

    results = cache.results.get(timeframe, [])
    entry_signals = {"STRONG_LONG", "LIGHT_LONG", "ACCUMULATE", "REVIVAL_SEED", "REVIVAL_SEED_CONFIRMED"}

    targets = []
    for r in results:
        if signals_only and r.get("signal") not in entry_signals:
            continue
        targets.append(r)

    if not targets:
        return {"confirmations": [], "message": "No active entry signals"}

    # Run confirmations concurrently
    tasks = [
        build_confirmation_report(t["symbol"], scanner_data=t)
        for t in targets[:10]  # Cap at 10 to stay within rate limits
    ]
    reports = await asyncio.gather(*tasks, return_exceptions=True)

    confirmations = []
    for report in reports:
        if isinstance(report, Exception):
            continue
        confirmations.append(report)

    return {"confirmations": confirmations, "count": len(confirmations)}


# ---------------------------------------------------------------------------
# Whale tracker endpoints
# ---------------------------------------------------------------------------

@app.get("/api/whales/status")
async def whale_status():
    """Whale tracker health and chain availability."""
    return _get_whale_tracker().get_status()


@app.get("/api/whales/tokens")
async def whale_tokens():
    """List all tracked tokens."""
    from dataclasses import asdict
    tracker = _get_whale_tracker()
    return [asdict(t) for t in tracker.store.get_tracked_tokens()]


@app.post("/api/whales/tokens")
async def whale_add_token(body: WhaleTokenAddRequest):
    """Add a token to track by chain + contract address."""
    tracker = _get_whale_tracker()
    if body.chain not in tracker._active_chains:
        available = tracker._active_chains or ["none — set API keys"]
        raise HTTPException(
            status_code=400,
            detail=f"Chain '{body.chain}' not available. Active: {available}",
        )
    result = await tracker.add_token(body.chain, body.contract)
    if result is None:
        raise HTTPException(status_code=400, detail="Failed to resolve token metadata")
    return result


@app.delete("/api/whales/tokens/{chain}/{contract:path}")
async def whale_remove_token(chain: str, contract: str):
    """Stop tracking a token."""
    tracker = _get_whale_tracker()
    removed = tracker.remove_token(chain, contract)
    return {"removed": removed}


@app.get("/api/whales/transfers")
async def whale_transfers(
    chain: Optional[str] = Query(None),
    contract: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    """Get recent transfers, optionally filtered by chain/contract."""
    return _get_whale_tracker().get_transfers(chain, contract, limit)


@app.get("/api/whales/holders/{chain}/{contract:path}")
async def whale_holders(
    chain: str,
    contract: str,
    limit: int = Query(40, ge=1, le=100),
    min_pct: float = Query(0.0, ge=0.0, le=100.0),
):
    """Get holder data for a tracked token, enriched with balance changes."""
    await _ensure_whale_db()
    return await _get_whale_tracker().get_holders(chain, contract, limit, min_pct)


@app.get("/api/whales/alerts")
async def whale_alerts(
    chain: Optional[str] = Query(None),
    contract: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
):
    """Get recent whale alerts (accumulation, distribution, large txns)."""
    return _get_whale_tracker().get_alerts(chain, contract, limit)


@app.get("/api/whales/trending")
async def whale_trending():
    """Get auto-detected trending tokens with whale activity."""
    return _get_whale_tracker().get_trending()


@app.post("/api/whales/wallet/label")
async def whale_wallet_label(body: WhaleWalletLabelRequest):
    """Tag a wallet address with a custom label."""
    tracker = _get_whale_tracker()
    tracker.store.set_wallet_label(body.chain, body.address, body.label)
    return {"ok": True}


@app.get("/api/whales/wallet/{chain}/{address}")
async def whale_wallet_activity(
    chain: str,
    address: str,
    limit: int = Query(50, ge=1, le=200),
):
    """Get a wallet's cross-token activity across all tracked tokens."""
    tracker = _get_whale_tracker()
    return tracker.get_wallet_activity(chain, address, limit)


@app.post("/api/whales/tokens/{chain}/{contract:path}/refresh-supply")
async def whale_refresh_supply(chain: str, contract: str):
    """Re-fetch total_supply for a token (useful when initial fetch failed)."""
    tracker = _get_whale_tracker()
    new_supply = await tracker.refresh_token_supply(chain, contract)
    return {"total_supply": new_supply}


@app.get("/api/whales/labels")
async def whale_labels(chain: Optional[str] = Query(None)):
    """Get all wallet labels, optionally filtered by chain."""
    return _get_whale_tracker().store.get_all_labels(chain)


@app.get("/api/whales/history/{chain}/{contract}/{address}")
async def whale_address_history(
    chain: str,
    contract: str,
    address: str,
    days: int = Query(14, ge=1, le=90),
):
    """Balance history time series for a wallet on a specific token."""
    await _ensure_whale_db()
    tracker = _get_whale_tracker()
    return await tracker.get_address_history(chain, contract, address, days)


# ---------------------------------------------------------------------------
# LLM Assistant endpoints
# ---------------------------------------------------------------------------

# The assistant endpoints are public (no auth) and drive the only real
# outbound cost + CPU on the box, so throttle them per client. In-process,
# single-instance limiter — see ratelimit.py.
from ratelimit import SlidingWindowLimiter

_chat_limiter = SlidingWindowLimiter(max_requests=20, window_seconds=60)
_briefing_limiter = SlidingWindowLimiter(max_requests=6, window_seconds=60)
_explain_limiter = SlidingWindowLimiter(max_requests=30, window_seconds=60)


def _client_ip(request: Request) -> str:
    """Client IP behind the platform proxy (ratelimit.client_ip)."""
    from ratelimit import client_ip
    return client_ip(request.headers, request.client.host if request.client else None)


def _enforce_rate_limit(limiter: SlidingWindowLimiter, request: Request) -> None:
    allowed, retry_after = limiter.check(_client_ip(request))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please slow down and try again shortly.",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )


@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(req: ChatRequest, request: Request):
    """LLM-powered trading assistant chat."""
    _enforce_rate_limit(_chat_limiter, request)
    try:
        from assistant import get_assistant
        assistant = get_assistant()
        reply, detected = await assistant.chat(
            session_id=req.session_id,
            user_message=req.message,
            symbol=req.symbol,
            wallet_address=req.wallet_address,
            timeframe=req.timeframe,
        )
        return ChatResponse(
            reply=reply,
            session_id=req.session_id,
            detected_symbol=detected,
            model=assistant.get_current_model(),
        )
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        logger.error("Chat error:\n%s", tb)
        from assistant_errors import public_assistant_error
        status, message = public_assistant_error(e)
        raise HTTPException(status_code=status, detail=message)



@app.get("/api/models")
async def get_models():
    return {"managed_by": "server", "free_only": True}


@app.post("/api/models")
async def set_model(req: SetModelRequest):
    raise HTTPException(status_code=403, detail="Model selection is managed by the operator.")


@app.get("/api/briefing", response_model=BriefingResponse)
async def briefing_endpoint(request: Request):
    """Generate a daily market briefing."""
    _enforce_rate_limit(_briefing_limiter, request)
    try:
        from assistant import get_assistant
        assistant = get_assistant()
        briefing = await assistant.daily_briefing()
        return BriefingResponse(briefing=briefing, timestamp=time.time())
    except Exception as e:
        logger.error("Briefing error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/explain/{symbol:path}")
async def explain_endpoint(symbol: str, request: Request, timeframe: str = Query("4h")):
    """Explain the current signal for a symbol."""
    _enforce_rate_limit(_explain_limiter, request)
    try:
        from assistant import get_assistant
        assistant = get_assistant()
        explanation = await assistant.explain_signal(symbol, timeframe)
        return {"symbol": symbol, "timeframe": timeframe, "explanation": explanation}
    except Exception as e:
        logger.error("Explain error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/auth/login")
async def auth_login(payload: dict):
    """Exchange the access code for a signed token. When no code is configured the
    API is open and any login succeeds without a token (previous behaviour)."""
    import access
    if not access.enforced():
        return {"ok": True, "enforced": False, "token": None}
    # The shared code or a per-person invite code (invites.py); the token names which.
    token = access.login((payload or {}).get("code", ""))
    if not token:
        await asyncio.sleep(1.0)   # slow down guessing
        raise HTTPException(status_code=401, detail="Incorrect access code")
    return {"ok": True, "enforced": True, "token": token}


@app.get("/api/auth/status")
async def auth_status():
    """Whether an access code is required; the login screen is skipped when it is not."""
    import access
    return {"enforced": access.enforced()}


_SECTOR_SERIES_CACHE: Dict[tuple, dict] = {}


@app.get("/api/sectors")
async def sectors_view(days: int = Query(90, ge=7, le=180), history: str = Query("", description="sector, ecosystem or pocket")):
    """Sector / ecosystem / pocket price races against BTC and profitable-trader lean (display only)."""
    import sector_view
    from data_fetcher import _ohlcv_store
    rows = cache.get_results("1d")
    key = (int(time.time()) // 86_400, days, len(rows))
    body = _SECTOR_SERIES_CACHE.get(key)
    if body is None:
        body = sector_view.series(rows, _ohlcv_store, days)
        _SECTOR_SERIES_CACHE.clear()
        _SECTOR_SERIES_CACHE[key] = body
    out = {**body, "lean": sector_view.lean()}
    if history in ("sector", "ecosystem", "pocket"):
        out["lean_history"] = sector_view.lean_history(f"{history}:")
    return out


@app.get("/api/public/preview")
async def public_preview(timeframe: str = Query("1d", description="4h or 1d")):
    """The landing page's live preview: five large markets, the fields the landing shows, public by design."""
    from public_preview import preview_rows
    return {"results": preview_rows(cache.get_results(timeframe if timeframe in ("4h", "1d") else "1d"))}


_LANDING_CACHE: dict = {}


@app.get("/api/public/landing")
async def public_landing():
    """The landing page's live data, the same for every visitor (public_preview.landing): the 1D
    Radar map slimmed to what it draws, the read of one coin, breadth by week and the forward
    test's counter. Rebuilt at most every two minutes; the CDN keeps a copy (edge.PUBLIC_PATHS).
    With access tiers on, the map is the free tier's delayed one."""
    hit = _LANDING_CACHE.get("body")
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    import degrade
    import public_preview
    import tiers
    smap = await degrade.LAST_GOOD.serve(("setup-map", "1d"), lambda: _setup_map_cached("1d"))
    if tiers.enforced():
        import radar_delay
        delay = tiers.radar_delay_s()
        radar_delay.note("1d", smap, delay)
        smap = radar_delay.get("1d", delay)
    try:
        import market_history
        history = degrade.LAST_GOOD.serve_sync(("market-history",), market_history.view)
    except Exception:
        history = None
    try:
        forward = await radar_forward_test()
    except Exception:
        forward = None
    body = public_preview.landing(smap, cache.get_results("1d"), history, forward)
    _LANDING_CACHE["body"] = (time.time(), body)
    return body


@app.get("/health")
async def health():
    return {"ok": True, "build": "2026-03-17-multi-source"}


@app.get("/api/data-sources")
async def data_sources():
    """Diagnostic endpoint: shows data source routing info."""
    from data_fetcher import get_data_source_info
    info = get_data_source_info()

    # Positioning: Binance (primary) → Hyperliquid → Bybit (fallback)
    info["positioning_source"] = "binance+hyperliquid+bybit"

    try:
        from scanner import _scan_cache
        last_4h = _scan_cache.get("4h", {}).get("results", [])
        with_pos = sum(1 for r in last_4h if r.get("positioning"))
        info["positioning_count"] = with_pos
        info["total_symbols"] = len(last_4h)
    except Exception:
        pass

    return info


@app.get("/api/geo-test")
async def geo_test():
    """Test if Binance/Bybit/CoinGlass are reachable from current Railway region."""
    import httpx, asyncio

    async def test_binance():
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT")
                data = r.json()
                if "symbol" in data:
                    return {"status": "ok", "funding": data.get("lastFundingRate"), "code": r.status_code}
                else:
                    return {"status": "blocked", "response": data, "code": r.status_code}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    async def test_bybit():
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get("https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT")
                data = r.json()
                if data.get("retCode") == 0:
                    return {"status": "ok", "code": r.status_code}
                else:
                    return {"status": "blocked", "response": data, "code": r.status_code}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    async def test_coinglass():
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get("https://open-api-v3.coinglass.com/api/futures/openInterest/chart?symbol=BTC&range=4h",
                                headers={"accept": "application/json"})
                return {"status": "reachable", "code": r.status_code}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    b, by, cg = await asyncio.gather(test_binance(), test_bybit(), test_coinglass())
    return {"binance": b, "bybit": by, "coinglass": cg}


# ---------------------------------------------------------------------------
# Exchange Derivatives Shadow Module
# ---------------------------------------------------------------------------

@app.get("/api/test-binance-derivatives")
async def test_binance_derivatives():
    """Test if Binance /futures/data/ analytics endpoints are reachable."""
    from exchange_derivatives_data import test_binance_connectivity
    return await test_binance_connectivity()


@app.get("/api/derivatives-shadow")
async def derivatives_shadow():
    """Run the shadow exchange derivatives fetch and return results."""
    from exchange_derivatives_data import fetch_exchange_derivatives
    metrics, cvd, cb = await fetch_exchange_derivatives()
    # Return summary for top 20 coins
    summary = []
    for sym, m in sorted(metrics.items(), key=lambda x: x[1].oi_total_usd, reverse=True)[:20]:
        entry = {
            "symbol": sym,
            "oi_total": round(m.oi_total_usd / 1e6, 1),
            "oi_binance": round(m.oi_binance_usd / 1e6, 1),
            "oi_bybit": round(m.oi_bybit_usd / 1e6, 1),
            "oi_okx": round(m.oi_okx_usd / 1e6, 1),
            "oi_chg_4h": m.oi_change_pct_4h,
            "retail_lsr": m.long_short_ratio_4h,
            "top_lsr": m.top_trader_lsr,
            "spot_dominance": m.spot_dominance,
        }
        coin_cvd = cvd.get(m.coin)
        if coin_cvd:
            entry["cvd_trend"] = coin_cvd.cvd_trend
            entry["cvd_bsr"] = coin_cvd.buy_sell_ratio
        summary.append(entry)
    return {"count": len(metrics), "top_20": summary}


@app.get("/api/derivatives-comparison")
async def derivatives_comparison():
    """Compare exchange derivatives data with CoinGlass side-by-side."""
    from exchange_derivatives_data import fetch_exchange_derivatives, compare_with_coinglass
    from coinglass_data import fetch_coinglass_metrics, _cvd_store

    # Fetch both in parallel
    ex_task = fetch_exchange_derivatives()
    cg_task = fetch_coinglass_metrics()
    (ex_metrics, ex_cvd, _), cg_metrics = await asyncio.gather(ex_task, cg_task)

    comparisons = compare_with_coinglass(ex_metrics, ex_cvd, cg_metrics, _cvd_store)

    # Sort by OI for readability
    comparisons.sort(key=lambda x: x.get("oi_total_usd", 0), reverse=True)

    return {"count": len(comparisons), "comparisons": comparisons[:30]}


# ---------------------------------------------------------------------------
# HyperLens endpoints — smart-money wallet tracking
# ---------------------------------------------------------------------------

@app.get("/api/hyperlens/status")
async def hyperlens_status():
    """HyperLens module status."""
    from hl_intelligence import get_status
    return get_status()


@app.get("/api/hyperlens/roster")
async def hyperlens_roster(
    cohort: Optional[str] = Query(None),
    min_av: Optional[float] = Query(None, description="Min account value filter (default $50k, pass 0 for all)"),
):
    """Current tracked wallet roster with stats.
    Optional ?cohort=money_printers|smart_money|elite to filter by cohort.
    Optional ?min_av=0 to show all wallets (default filters to ≥$50k)."""
    from hl_intelligence import get_roster
    kwargs: dict = {"cohort": cohort}
    if min_av is not None:
        kwargs["min_av"] = min_av
    roster = get_roster(**kwargs)
    return {"count": len(roster), "wallets": roster}


@app.get("/api/hyperlens/consensus")
async def hyperlens_consensus(
    symbol: Optional[str] = Query(None),
    cohorts: bool = Query(False, description="Add wallet-cohort bias for the symbol (display; weighting unchanged)"),
):
    """Per-symbol smart-money consensus.

    Optional ?symbol=BTC filter, otherwise returns all symbols sorted by
    number of positioned wallets. Every row carries the per-cohort figures
    nested under "money_printer" and "smart_money"; there is no cohort filter.
    """
    from hl_intelligence import get_consensus, get_all_consensus

    def _consensus_to_dict(c):
        d = {
            "symbol": c.symbol,
            "trend": c.trend,
            "confidence": round(c.confidence, 3),
            "long_count": c.long_count,
            "short_count": c.short_count,
            "net_ratio": round(c.net_ratio, 3),
            # Size-weighted lean the trend is read from (+-0.15 thresholds)
            "size_lean": round(c.net_score, 3),
            "long_notional": round(c.long_notional, 2),
            "short_notional": round(c.short_notional, 2),
            "avg_leverage": round(c.avg_leverage, 2),
            "total_tracked": c.total_tracked,
            # Per-cohort consensus
            "money_printer": {
                "trend": c.money_printer_trend,
                "net_ratio": c.money_printer_net_ratio,
                "size_lean": c.money_printer_net_ratio,   # cohort net_ratio is already the size-weighted blend
                "long_count": c.money_printer_long_count,
                "short_count": c.money_printer_short_count,
                "long_notional": round(c.money_printer_long_notional, 2),
                "short_notional": round(c.money_printer_short_notional, 2),
            },
            "smart_money": {
                "trend": c.smart_money_trend,
                "net_ratio": c.smart_money_net_ratio,
                "size_lean": c.smart_money_net_ratio,
                "long_count": c.smart_money_long_count,
                "short_count": c.smart_money_short_count,
                "long_notional": round(c.smart_money_long_notional, 2),
                "short_notional": round(c.smart_money_short_notional, 2),
            },
        }
        return d

    if symbol:
        c = get_consensus(symbol.upper())
        if c is None:
            out = {"symbol": symbol.upper(), "trend": "NO_DATA", "wallets": 0}
        else:
            out = _consensus_to_dict(c)
        if cohorts:
            out["cohorts"] = await asyncio.to_thread(_cohort_view, symbol)
        return out

    def _all() -> dict:
        results = [_consensus_to_dict(c) for c in get_all_consensus().values()]
        # Sort by total positioned wallets
        results.sort(key=lambda x: x["long_count"] + x["short_count"], reverse=True)
        return {"count": len(results), "consensus": results}

    # The last good list, marked stale, if a rebuild fails or comes back empty (degrade.py).
    import degrade
    body = degrade.LAST_GOOD.serve_sync(("consensus",), _all)
    return degrade.stamp(body, (degrade.positions_as_of(), degrade.positions_limit()))


def _cohort_view(symbol: Optional[str], dimension: Optional[str] = None) -> dict:
    from cohorts.assign import POPULATION, divergence
    from cohorts.sweeper import store as cohort_store
    from hl_intelligence import _normalize_coin
    st = cohort_store()
    ts = st.latest_ts()
    if ts is None:
        return {"ts": None, "rows": [], "note": "No completed sweep yet."}
    sym = _normalize_coin(symbol) if symbol else None
    if sym:                       # per-symbol rows are written once per 4h candle
        ts = st.latest_symbol_snapshot_ts(sym)
        if ts is None:
            return {"ts": None, "symbol": sym, "rows": [], "note": "Symbol not among the 40 largest cohort positions yet."}
    rows = st.snapshot(ts, dimension=dimension, symbol=sym or "")
    last_sym = st.latest_symbol_ts()
    return {"ts": ts, "age_s": int(time.time()) - ts, "symbol": sym, "rows": rows,
            "symbols": st.symbols_at(last_sym) if last_sym else [], **st.coverage(),
            "divergence": divergence(st.snapshot(ts, dimension="pnl", symbol=sym or ""), sym),
            "population": POPULATION}


@app.get("/api/market-history")
async def market_history_view():
    """Share of coins in each regime on every day since 2019, today's percentile, past episodes.
    The last good view, marked stale, if a rebuild fails (degrade.py)."""
    import degrade
    import market_history
    try:
        return degrade.LAST_GOOD.serve_sync(("market-history",), market_history.view)
    except FileNotFoundError:
        return JSONResponse({"detail": "Market history seed missing from this deploy"}, status_code=503)


@app.get("/api/market-history/spark")
async def market_history_spark():
    """The scanner card's sparkline: the last 90 days of Uptrend share and the spread of past paths to +30 days."""
    import market_history
    try:
        return market_history.spark()
    except FileNotFoundError:
        return JSONResponse({"detail": "Market history seed missing from this deploy"}, status_code=503)


@app.get("/api/market-stretch")
async def market_stretch_view():
    """Every coin's stretch score by day, the average coin, and the share of coins under their trend line (market_stretch.py)."""
    import market_stretch
    v = market_stretch.view()
    return v if v else JSONResponse({"detail": "Not built yet"}, status_code=503)


@app.get("/api/market-stretch/coin/{coin}")
async def market_stretch_coin(coin: str):
    """One coin's daily closes over the same days, for its own trend line."""
    import market_stretch
    c = market_stretch.coin(coin[:20])
    if not c:
        raise HTTPException(status_code=404, detail="No such coin")
    return c


@app.get("/api/market-history/wallets")
async def market_history_positioning():
    """Smart money, whales and profitable traders: long and short at each daily close, rebuilt days then recorded
    ones. The last good view, marked stale, if a rebuild fails (degrade.py)."""
    import degrade
    import wallet_history
    return degrade.LAST_GOOD.serve_sync(("market-history-wallets",), wallet_history.view)


@app.get("/api/market-history/derive")
async def market_history_derive():
    """Derive's Smart options wallets at each daily close, as ranked then and as ranked today, and their new puts
    (the market history page's Derive drawer; a seed built by hand, no Derive reads here)."""
    import degrade
    import derive_wallets
    return degrade.LAST_GOOD.serve_sync(("market-history-derive",), derive_wallets.view)


@app.get("/api/cohorts")
async def cohorts_latest(dimension: Optional[str] = Query(None, pattern="^(equity|pnl)$"), symbol: Optional[str] = Query(None)):
    """Latest wallet-cohort positioning (all markets, or one symbol)."""
    return await asyncio.to_thread(_cohort_view, symbol, dimension)


@app.get("/api/cohorts/history")
async def cohorts_history(dimension: str = Query(..., pattern="^(equity|pnl)$"), cohort: Optional[str] = Query(None),
                          symbol: Optional[str] = Query(None), days: float = Query(30, gt=0, le=180)):
    """One cohort's points, or every cohort's (by cohort name) when none is given."""
    from cohorts.sweeper import store as cohort_store
    from hl_intelligence import _normalize_coin
    sym = _normalize_coin(symbol) if symbol else None
    since = time.time() - days * 86400
    if cohort is None:
        return {"dimension": dimension, "symbol": sym, "cohorts": await asyncio.to_thread(cohort_store().history_all, dimension, sym, since)}
    return {"dimension": dimension, "cohort": cohort, "symbol": sym,
            "points": await asyncio.to_thread(cohort_store().history, dimension, cohort, sym, since)}


@app.get("/api/cohorts/divergence")
async def cohorts_divergence(symbol: Optional[str] = Query(None)):
    """Winning traders (Smart Money, Money Printer) against losing ones (Rekt cohorts, Exit Liquidity)."""
    v = await asyncio.to_thread(_cohort_view, symbol, "pnl")
    return {"ts": v["ts"], **(v.get("divergence") or {})}


@app.get("/api/cohorts/status")
async def cohorts_status():
    from cohorts.sweeper import enabled, store as cohort_store
    st = cohort_store()
    return await asyncio.to_thread(lambda: {
        "enabled": enabled(), "registry": st.registry_size(), "focus": st.focus_size(),
        "latest_ts": st.latest_ts(), **st.coverage(), "runs": st.runs(10)})


_COIN_POS_CACHE: dict = {}                # (coin, days) -> (when, encoded body): a minute, at most 32
_COIN_POS_CACHE_MAX = 32
_COIN_POS_LIVE: list = [0.0, {}]          # [when, profitable_lean_by_coin()]: the live point, a minute
COIN_POS_REBUILD_MIN = 5                  # list changes smaller than this get no marker


def _lean_min_version() -> Optional[int]:
    """Day-ago changes and Radar trails compare stored closes with today's counts: once counting is
    by net exposure, only closes counted the same way (none for the first day: no change shown)."""
    import hl_intelligence as hl
    return hl.LEAN_VERSION if hl._hedges.ready() else None


def _profitable_live() -> Optional[dict]:
    """Profitable traders per coin from the latest readings, or None when the readings are stale."""
    import degrade
    import hl_intelligence as hl
    as_of = degrade.positions_as_of()
    if not as_of or degrade.is_stale(as_of, degrade.positions_limit()) or not hl.profitable_traders_positioned():
        return None
    if time.time() - _COIN_POS_LIVE[0] > 60:
        _COIN_POS_LIVE[:] = [time.time(), hl.profitable_lean_by_coin()]
    return _COIN_POS_LIVE[1]


def _coin_positioning_body(coin: str, days: int, now: float, record=None) -> dict:
    """record: cohorts store coin_history(), read in a thread by the route."""
    from cohorts.assign import COIN_GROUPS
    from cohorts.sweeper import live_coin_groups, store as cohort_store
    from hl_persistence import load_coin_lean, load_roster_rebuilds
    since = now - days * 86400
    groups: dict = {}

    def series():
        return {"t": [], "ln": [], "sn": [], "lu": [], "su": [], "live": False}

    def put(s, t, v):
        s["t"].append(int(t))
        for k, x in zip(("ln", "sn", "lu", "su"), v if v is not None else (None,) * 4):
            s[k].append(None if x is None else int(round(x)))

    # Profitable traders: the 4h record. A recorded close without the coin means none of them held it.
    p = groups["profitable"] = series()
    bars, vals = load_coin_lean(coin, since)
    for b in bars:
        put(p, b, vals.get(b, (0, 0, 0, 0)))
    live = _profitable_live()
    if live is not None and (not bars or now - bars[-1] > 60):
        r = live.get(coin)
        put(p, int(now // 60) * 60, (r["long"], r["short"], r["long_usd"], r["short_usd"]) if r else (0, 0, 0, 0))
        p["live"] = True

    # Wallet cohorts: the per-coin record. At times filled from the 40-coin rows (full = 0) a
    # missing coin was not recorded: null, a gap.
    times, cvals = record if record is not None else cohort_store().coin_history(coin, since)
    for i, g in enumerate(COIN_GROUPS):
        s = groups[g] = series()
        for ts, full in times:
            v = cvals.get(ts)
            put(s, ts, v[4 * i:4 * i + 4] if v is not None else ((0, 0, 0, 0) if full else None))
    lv = live_coin_groups()
    if lv and now - lv[0] < 3600 and (not times or lv[0] > times[-1][0]):
        by = lv[1].get(coin, {})
        for g in COIN_GROUPS:
            put(groups[g], lv[0], by.get(g) or (0, 0, 0, 0))
            groups[g]["live"] = True

    # Wallets with a position now in each group (all markets), for the definitions.
    held: dict = {}
    if live is not None:
        import hl_intelligence as hl
        held["profitable"] = hl.profitable_traders_positioned()
    if lv:
        for g in COIN_GROUPS:
            c = lv[1].get("", {}).get(g)
            if c:
                held[g] = int(c[0] + c[1])
    rebuilds = [{"t": int(t), "joined": j, "left": lft, "note": note} for t, _, j, lft, note in load_roster_rebuilds(since)
                if note or (j is not None and j + (lft or 0) >= COIN_POS_REBUILD_MIN)]
    return {"coin": coin, "days": days, "groups": groups, "rebuilds": rebuilds, "held": held}


@app.get("/api/btc-band")
async def btc_band_view():
    """The BTC weekly-band entry block (btc_band_block.py): blocked, weeks closed under the band's mid in a row,
    the mid and the last weekly close. The executor takes no new long while blocked."""
    import btc_band_block
    from executor import BAND_BLOCK
    st = btc_band_block.current()
    return {"on": BAND_BLOCK, "available": st is not None, **(st or {})}


@app.get("/api/coin-positioning")
async def coin_positioning(coin: str = Query(..., min_length=1, max_length=40), days: int = Query(30, ge=1, le=90)):
    """One coin's long and short over time for four groups of wallets: profitable traders
    (trader_lean, the 4h record) and three wallet-cohort groups (cohorts coin_positioning:
    winners $100K+ all-time PnL, losers below 0, whales $1M+ perp equity), each with its latest
    reading appended (``live``). Per group: t (unix s), wallets long and short (ln, sn) and USD
    long and short (lu, su), null where nothing was recorded for the coin. ``rebuilds``: when the
    profitable-trader list changed, since its counts step there without any trading.
    Builder-dex coins (xyz:) are in neither record: ``covered`` is false."""
    import json
    from fastapi.responses import Response
    from hl_intelligence import _normalize_coin
    c = _normalize_coin(coin.strip())
    now = time.time()
    key = (c, days)
    hit = _COIN_POS_CACHE.get(key)
    if hit and now - hit[0] < 60:
        return Response(content=hit[1], media_type="application/json")
    if not c or c.startswith("xyz:"):
        body = {"coin": c, "days": days, "covered": False, "groups": {}, "rebuilds": [], "held": {}}
    else:
        from cohorts.sweeper import store as cohort_store
        record = await asyncio.to_thread(cohort_store().coin_history, c, now - days * 86400)
        body = {**_coin_positioning_body(c, days, now, record), "covered": True}
    raw = json.dumps(body, separators=(",", ":")).encode()
    for k in [k for k, v in _COIN_POS_CACHE.items() if now - v[0] >= 60]:
        del _COIN_POS_CACHE[k]
    while len(_COIN_POS_CACHE) >= _COIN_POS_CACHE_MAX:
        del _COIN_POS_CACHE[min(_COIN_POS_CACHE, key=lambda k: _COIN_POS_CACHE[k][0])]
    _COIN_POS_CACHE[key] = (now, raw)
    return Response(content=raw, media_type="application/json")


def _coin_recent_body(coin: str, hours: int, now: float, record=None) -> dict:
    """record: cohorts store recent_history(), read in a thread by the route."""
    from cohorts.store import RECENT_GROUPS
    from cohorts.sweeper import live_coin_groups, store as cohort_store
    since = now - hours * 3600
    groups: dict = {}

    def put(s, t, v):
        s["t"].append(int(t))
        for k, x in zip(("ln", "sn", "lu", "su"), v if v is not None else (None,) * 4):
            s[k].append(None if x is None else int(round(x)))

    times, vals = record if record is not None else cohort_store().recent_history(coin, since)
    for i, g in enumerate(RECENT_GROUPS):
        s = groups[g] = {"t": [], "ln": [], "sn": [], "lu": [], "su": [], "live": False}
        for ts, prof_ok in times:
            v = vals.get(ts)
            if g == "profitable" and not prof_ok:
                put(s, ts, None)
            else:
                put(s, ts, v[4 * i:4 * i + 4] if v is not None else (0, 0, 0, 0))
    last = times[-1][0] if times else 0
    live = _profitable_live()
    if live is not None and now - last > 60:
        r = live.get(coin)
        put(groups["profitable"], int(now // 60) * 60,
            (r["long"], r["short"], r["long_usd"], r["short_usd"]) if r else (0, 0, 0, 0))
        groups["profitable"]["live"] = True
    lv = live_coin_groups()
    if lv and lv[0] > last and now - lv[0] < 3600:
        by = lv[1].get(coin, {})
        for g in RECENT_GROUPS[1:]:
            put(groups[g], lv[0], by.get(g) or (0, 0, 0, 0))
            groups[g]["live"] = True
    return {"coin": coin, "hours": hours, "slot_s": 1800, "groups": groups}


@app.get("/api/proven-traders")
async def proven_traders_view():
    """How the steady list of large, proven traders leans: the whole market and each coin, 30 days (proven_service)."""
    import proven_service
    body = proven_service.body()
    if body is None:
        raise HTTPException(503, "No readings yet")
    return body


@app.get("/api/coin-positioning/recent")
async def coin_positioning_recent(coin: str = Query(..., min_length=1, max_length=40), hours: int = Query(24, ge=1, le=72)):
    """The last hours of one coin's long and short, one reading per 30 minutes, for profitable
    traders and the three wallet-cohort groups (cohorts coin_recent, kept 3 days), with each
    group's latest reading appended (``live``). Same shape as /api/coin-positioning."""
    import json
    from fastapi.responses import Response
    from hl_intelligence import _normalize_coin
    c = _normalize_coin(coin.strip())
    now = time.time()
    key = ("recent", c, hours)
    hit = _COIN_POS_CACHE.get(key)
    if hit and now - hit[0] < 60:
        return Response(content=hit[1], media_type="application/json")
    if not c or c.startswith("xyz:"):
        body = {"coin": c, "hours": hours, "covered": False, "groups": {}}
    else:
        from cohorts.sweeper import store as cohort_store
        record = await asyncio.to_thread(cohort_store().recent_history, c, now - hours * 3600)
        body = {**_coin_recent_body(c, hours, now, record), "covered": True}
    raw = json.dumps(body, separators=(",", ":")).encode()
    for k in [k for k, v in _COIN_POS_CACHE.items() if now - v[0] >= 60]:
        del _COIN_POS_CACHE[k]
    while len(_COIN_POS_CACHE) >= _COIN_POS_CACHE_MAX:
        del _COIN_POS_CACHE[min(_COIN_POS_CACHE, key=lambda k: _COIN_POS_CACHE[k][0])]
    _COIN_POS_CACHE[key] = (now, raw)
    return Response(content=raw, media_type="application/json")


@app.get("/api/hyperlens/positions/{symbol}")
async def hyperlens_symbol_positions(symbol: str):
    """Per-wallet position breakdown for a symbol."""
    from hl_intelligence import get_symbol_positions
    positions = get_symbol_positions(symbol.upper())
    return {"symbol": symbol.upper(), "count": len(positions), "positions": positions}


@app.get("/api/hyperlens/entries/{symbol}")
async def hyperlens_entries(symbol: str):
    """When and where the profitable traders holding this coin got in (fills fetched on demand, cached)."""
    from trader_entries import entries_for
    return await entries_for(symbol.upper())


@app.get("/api/hyperlens/opens/{symbol}")
async def hyperlens_opens(symbol: str, days: int = Query(30, ge=1, le=180)):
    """Positions opened by tracked wallets on this coin (seen between sweep readings), and
    profitable-trader convergences (docs/reviews/trader-convergence-forward-test.md)."""
    from convergence import tracker
    from hl_intelligence import _normalize_coin
    coin = _normalize_coin(symbol.upper())
    tr = tracker()
    since = time.time() - days * 86400
    opens = [{"t": o["ts"], "prev_t": o["prev_ts"], "cohort": o["cohort"], "side": o["side"],
              "px": o["entry_px"], "usd": round(o["size_usd"])} for o in tr.opens_for(coin, since)]
    return {"symbol": coin, "tracking_since": tr.tracking_since(), "opens": opens,
            "convergences": tr.convergences_since(since, coin), "opens_24h_all_coins": len(tr.opens)}


_POSITIONING_CACHE: dict = {}


def _positioning_map_cached(cohort: str) -> dict:
    """hl_intelligence.positioning_map, cached for a minute (it walks every wallet's reading)."""
    from hl_intelligence import positioning_map
    key = f"map:{cohort}"
    hit = _POSITIONING_CACHE.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    pm = positioning_map(cohort)
    _POSITIONING_CACHE[key] = (time.time(), pm)
    return pm


@app.get("/api/hyperlens/positioning")
async def hyperlens_positioning(cohort: str = Query("profitable", pattern="^(profitable|large)$")):
    """Per coin: where tracked wallets are positioned (counts, dollars, median entry per side),
    new positions in the last 24h, recent convergences, and the engine's 4H and 1D reading.
    Built from data already in memory; cached for a minute. ``as_of`` is the newest wallet
    reading; a failed rebuild serves the last good body marked stale (degrade.py)."""
    import degrade
    body = degrade.LAST_GOOD.serve_sync(("positioning", cohort), lambda: _positioning_body(cohort))
    return degrade.stamp(body, (degrade.positions_as_of(), degrade.positions_limit()))


def _positioning_body(cohort: str) -> dict:
    hit = _POSITIONING_CACHE.get(cohort)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    from convergence import tracker
    from hl_intelligence import _normalize_coin
    pm = _positioning_map_cached(cohort)
    tr = tracker()
    now = time.time()
    opens: dict = {}
    for o in tr.opens:
        if o["cohort"] == cohort and now - o["ts"] <= 86400:
            opens.setdefault(o["coin"], {"long": 0, "short": 0})[o["side"]] += 1
    convs: dict = {}
    for c in tr.convergences_since(now - 48 * 3600):
        convs.setdefault(c["coin"], {"side": c["side"], "n": c["n"], "ts": c["ts"]})
    engine: dict = {}
    for tf in ("4h", "1d"):
        for r in cache.get_results(tf) or []:
            sym = r.get("symbol") if isinstance(r, dict) else getattr(r, "symbol", None)
            if not sym:
                continue
            get = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
            coin = _normalize_coin(sym)
            if coin in engine and tf in engine[coin]:
                continue
            engine.setdefault(coin, {})[tf] = {"symbol": sym, "signal": get("signal"), "regime": get("regime"),
                                               "zscore": get("zscore"), "heat": get("heat"), "price": get("price")}
    # Profitable traders only: the same coin's long and short counts a day ago, from the stored
    # 4H record (the Traders page's 24h change). None when the record has no close near 24h ago.
    before: dict = {}
    if cohort == "profitable":
        import setup_map
        from hl_persistence import load_trader_lean
        lean: dict = {}
        try:
            for bar, grp, lo, sh, _, _ in load_trader_lean("coin:", now - 30 * 3600, _lean_min_version()):
                lean.setdefault(grp[5:], {})[int(bar)] = (lo, sh)
        except Exception as exc:
            logger.debug("positioning: no trader record: %s", exc)
        before = setup_map.day_ago(lean, pm["coins"], now)
    rows = []
    for coin, d in pm["coins"].items():
        rows.append({"coin": coin, **d, "opens_24h": opens.get(coin, {"long": 0, "short": 0}),
                     "day_ago": before.get(coin),
                     "convergence": convs.get(coin), "engine": engine.get(coin)})
    rows.sort(key=lambda r: -(r["long"]["n"] + r["short"]["n"]))
    body = {"cohort": cohort, "wallets": pm["wallets"], "updated_at": now, "rows": rows}
    _POSITIONING_CACHE[cohort] = (now, body)
    return body


@app.get("/api/hyperlens/intel")
async def hyperlens_intel(coins: str = Query(..., max_length=200)):
    """For a few coins (the scanner's best and forming setups): where profitable traders and
    large accounts are positioned, who opened in the last 24h and 6h, and any convergence;
    plus what profitable traders did overall in the last 6h. Data already in memory."""
    from convergence import tracker
    from hl_intelligence import _normalize_coin
    from intel import coin_intel, pulse
    wanted = []
    for c in coins.split(","):
        c = _normalize_coin(c.strip().upper().split("/")[0])
        if c and c not in wanted:
            wanted.append(c)
    wanted = wanted[:10]
    prof, large = _positioning_map_cached("profitable"), _positioning_map_cached("large")
    tr = tracker()
    now = time.time()
    opens = [o for o in tr.opens if now - o["ts"] <= 86400]
    convs: dict = {}
    for c in tr.convergences_since(now - 48 * 3600):          # newest first
        convs.setdefault(c["coin"], c)
    return {"updated_at": now,
            "pulse": pulse(prof["wallets"], prof.get("holding", 0), opens, now),
            "large_wallets": large["wallets"],
            "coins": {c: coin_intel(c, prof["coins"].get(c), large["coins"].get(c), opens, convs.get(c), now)
                      for c in wanted}}


# ── Portfolio page context and events (portfolio_context.py). Keyed by coin only, from memory
# and the signal log (read-only); no Hyperliquid call, no address. On unless PORTFOLIO_CONTEXT=0.
# Each answer is kept a minute per scan and coin set, and goes through the edge cache.
import portfolio_context as _pfctx  # noqa: E402

# The coin set a page asks about stays out of the access log (only the path is logged).
logging.getLogger("uvicorn.access").addFilter(_pfctx.DropPortfolioQuery())

_PF_MEMO = _pfctx.Memo()
_PF_EVENTS_MEMO = _pfctx.Memo()
_PF_BODIES = _pfctx.BodyCache(ttl=60, max_items=512)


def _pf_scan_id() -> str:
    """Changes when a scan pass, a TradFi pass or a tracked-wallet reading lands."""
    import degrade
    tradfi = cache.tradfi_results.get("4h")
    return f"s_{int(degrade.scan_as_of() or 0)}_{int(degrade.positions_as_of() or 0)}_{id(tradfi) % 100000}"


def _pf_sources() -> "_pfctx.Sources":
    import numpy as np
    import setup_map
    from convergence import tracker
    from data_fetcher import _ohlcv_store
    from hl_intelligence import _normalize_coin, entity_of
    now = time.time()

    def by_key(results, normalize=True):
        out: dict = {}
        for r in results or []:
            if not isinstance(r, dict) or (r.get("market_kind") or "perpetual") != "perpetual" or not r.get("symbol"):
                continue
            key = _normalize_coin(r["symbol"]) if normalize else r["symbol"].split("/")[0].upper()
            out.setdefault(key, r)
        return out

    def trend(symbol: str):
        from engines.rcce_engine import LEN_LONG
        from engines.spike_zone import trend_level
        _, cs = setup_map.closes(_ohlcv_store.get(symbol, "1d"), "1d", now)
        if len(cs) < LEN_LONG:
            return None
        v = float(trend_level(np.asarray(cs[-600:], dtype=np.float64))[-1])
        return v if np.isfinite(v) else None

    prof = _positioning_map_cached("profitable")
    day_ago = {r["coin"]: r["day_ago"] for r in _positioning_body("profitable")["rows"] if r.get("day_ago")}
    return _pfctx.Sources(
        rows={tf: by_key(cache.get_results(tf)) for tf in ("4h", "1d")},
        tradfi={tf: by_key(cache.tradfi_results.get(tf), normalize=False) for tf in ("4h", "1d")},
        candles=_ohlcv_store.get,
        band=lambda symbol, price: setup_map.weekly_band(_ohlcv_store.get(symbol, "1d"), price, now),
        trend=trend, prof=prof["coins"], day_ago=day_ago,
        opens=[o for o in tracker().opens if now - o["ts"] <= _pfctx.OPENS_WINDOW_S], entity=entity_of)


def _pf_respond(request: Request, body: dict, tag: str, keep: bool = True):
    """keep=False (no scan has finished yet, e.g. just after a deploy): no browser or edge copy."""
    from fastapi.responses import Response
    headers = {"ETag": tag, "Cache-Control": _pfctx.CACHE_CONTROL if keep else "no-store"}
    if _pfctx.not_modified(request.headers.get("if-none-match"), tag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(body, headers=headers)


def _pf_coins(coins: str) -> list:
    if not _pfctx.enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    wanted = _pfctx.parse_coins(coins)
    if not wanted:
        raise HTTPException(status_code=400, detail="coins is required")
    return wanted


@app.get("/api/portfolio/context")
async def portfolio_context_view(request: Request, coins: str = Query("", max_length=400)):
    """Per coin (at most 20, raw Hyperliquid names): the scanner's 4H and 1D reading, the weekly band,
    trend line, swing, daily ATR and profitable traders' counts and median entries. Same answer for
    every visitor; memoised per scan, the whole answer kept a minute; ETag and max-age=60."""
    wanted = _pf_coins(coins)
    import degrade
    scan_id = _pf_scan_id()
    key = ("context", scan_id, tuple(wanted))
    hit = _PF_BODIES.get(key)
    if hit is None:
        def build():
            body = _pfctx.context_body(wanted, _pf_sources, scan_id, degrade.scan_as_of(), _PF_MEMO)
            return body, _pfctx.etag(body)
        hit = await asyncio.to_thread(build)
        _PF_BODIES.put(key, hit)
    return _pf_respond(request, *hit, keep=hit[0].get("as_of") is not None)


@app.get("/api/portfolio/events")
async def portfolio_events_view(request: Request, coins: str = Query("", max_length=400)):
    """Per coin: the scanner's 4H and 1D signal and regime changes over a fixed 30-day window (at most
    60 per coin) and what it read at the window's start. Same answer for every visitor; ETag = the
    newest event id."""
    wanted = _pf_coins(coins)
    from signal_log import _DB_PATH as signal_db
    scan_id = _pf_scan_id()
    key = ("events", scan_id, _pfctx.window_start(time.time()), tuple(wanted))
    hit = _PF_BODIES.get(key)
    if hit is None:
        def build():
            body = _pfctx.events_body(wanted, str(signal_db), None, _PF_EVENTS_MEMO, scan_id)
            return body, _pfctx.events_etag(body)
        hit = await asyncio.to_thread(build)
        _PF_BODIES.put(key, hit)
    return _pf_respond(request, *hit)


_SETUP_MAP_CACHE: dict = {}


def _setup_map_build(tf: str) -> dict:
    """setup_map.build from memory: scan results, candles, positioning, opens, 4H trader record."""
    import setup_map
    from convergence import tracker
    from data_fetcher import _ohlcv_store
    from hl_persistence import load_trader_lean
    now = time.time()
    lean: dict = {}
    try:
        for bar, grp, lo, sh, _, _ in load_trader_lean("coin:", now - 8 * 86400, _lean_min_version()):
            lean.setdefault(grp[5:], {})[int(bar)] = (lo, sh)
    except Exception as exc:
        logger.debug("setup map: no trader record: %s", exc)
    prof, large = _positioning_map_cached("profitable"), _positioning_map_cached("large")
    opens = [o for o in tracker().opens if now - o["ts"] <= 86400]
    return setup_map.build(cache.get_results(tf) or [], tf, _ohlcv_store, prof["coins"], large["coins"], opens, lean, now)


async def _setup_map_cached(tf: str) -> dict:
    hit = _SETUP_MAP_CACHE.get(tf)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    body = await asyncio.to_thread(_setup_map_build, tf)
    _SETUP_MAP_CACHE[tf] = (time.time(), body)
    return body


@app.get("/api/setup-map")
async def setup_map_view(request: Request, tf: str = Query("1d", pattern="^(4h|1d)$")):
    """Every coin by stretch (z-score) and profitable-trader lean, with trails of the last
    closes (docs in setup_map.py). Built from data in memory; cached for two minutes.
    With access tiers on, the free tier gets the map from at least an hour ago.
    If a rebuild fails, the last good map goes out marked stale (degrade.py)."""
    import degrade

    async def build(tf: str) -> dict:
        body = await degrade.LAST_GOOD.serve(("setup-map", tf), lambda: _setup_map_cached(tf))
        return degrade.stamp(body, (degrade.scan_as_of(), degrade.scan_limit()),
                             (degrade.positions_as_of(), degrade.positions_limit()))
    return await accounts_api.setup_map_for(request, tf, build)


_LADDER_CACHE: dict = {}


def _ladder_build(tf: str, item: dict) -> dict:
    """setup_map.ladder from memory: the profitable cohort's positions in the coin and the engine's trend line."""
    import numpy as np
    import setup_map
    from data_fetcher import _ohlcv_store
    from hl_intelligence import cohort_positions
    now = time.time()
    trend = None
    try:
        from engines.rcce_engine import LEN_LONG
        from engines.spike_zone import trend_level
        _, cs = setup_map.closes(_ohlcv_store.get(item["symbol"], tf), tf, now)
        if len(cs) >= LEN_LONG:
            v = float(trend_level(np.asarray(cs[-600:], dtype=np.float64))[-1])
            trend = v if np.isfinite(v) else None
    except Exception as exc:
        logger.debug("ladder: no trend for %s: %s", item["coin"], exc)
    return setup_map.ladder(item, cohort_positions(item["coin"], "profitable"), trend, now)


@app.get("/api/setup-map/ladder", dependencies=[Depends(_holder_only)])
async def setup_map_ladder(coin: str = Query(..., min_length=1, max_length=40),
                           tf: str = Query("1d", pattern="^(4h|1d)$")):
    """One coin's profitable wallets at their entry prices (the Radar's price ladder), with the weekly band,
    the engine's trend line and the median entry per side. Data in memory; cached for 30 seconds."""
    smap = await _setup_map_cached(tf)
    item = next((c for c in smap["coins"] if c["coin"] == coin), None) \
        or next((c for c in smap["coins"] if c["coin"].upper() == coin.upper()), None)
    if item is None:
        raise HTTPException(status_code=404, detail="coin not on the map")
    key = (tf, item["coin"])
    hit = _LADDER_CACHE.get(key)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    body = await asyncio.to_thread(_ladder_build, tf, item)
    if len(_LADDER_CACHE) > 400:
        _LADDER_CACHE.clear()
    _LADDER_CACHE[key] = (time.time(), body)
    return body


@app.get("/api/setup-map/watch", dependencies=[Depends(_owner_only)])
async def setup_map_watched():
    import setup_map
    import followed_traders as ft
    return {"coins": [{"coin": c, **w} for c, w in setup_map.watched().items()], "telegram": ft.telegram_status("watched")}


@app.post("/api/setup-map/watch", dependencies=[Depends(_owner_only)])
async def setup_map_watch(body: dict):
    """Watch a coin. With "Watched coins" on in the bot's /alerts, a Telegram alert when it gets an exit
    signal (tg_alerts), and a line in the daily brief when that or its Uptrend changed. Body: {coin, tf}.
    Needs the admin key once set."""
    import setup_map
    from hl_intelligence import _normalize_coin
    coin = _normalize_coin(str(body.get("coin", "")).strip().upper())
    if not coin or len(coin) > 20:
        raise HTTPException(status_code=400, detail="coin is required")
    if not setup_map.watch(coin, str(body.get("tf", "1d"))):
        raise HTTPException(status_code=400, detail=f"at most {setup_map.MAX_WATCHED} coins can be watched")
    return {"watching": coin}


@app.delete("/api/setup-map/watch/{coin}", dependencies=[Depends(_owner_only)])
async def setup_map_unwatch(coin: str):
    import setup_map
    from hl_intelligence import _normalize_coin
    setup_map.unwatch(_normalize_coin(coin.upper()))
    return {"removed": coin.upper()}


@app.get("/api/setup-map/mine")
async def setup_map_mine(address: Optional[str] = Query(None, pattern="^0x[0-9a-fA-F]{40}$")):
    """Open positions to mark on the map: a Hyperliquid address's (read-only, public data),
    or the executor's when no address is given."""
    out = []
    if address:
        from hyperliquid_data import fetch_clearinghouse_state, parse_open_positions
        from hl_intelligence import _normalize_coin
        state = await fetch_clearinghouse_state(address)
        for p in parse_open_positions(state or {}):
            if ":" in p["coin"]:
                continue
            out.append({"coin": _normalize_coin(p["coin"]), "side": p["side"].lower(), "entry": p["entry_px"],
                        "usd": round(p["size_usd"])})
        return {"source": "address", "positions": out}
    from executor import get_executor
    from hl_intelligence import _normalize_coin
    from ticker_renames import current_coin
    ex = get_executor()
    if ex:
        status = await ex.get_status()
        for sym, p in (status.get("positions") or {}).items():
            if not sym.endswith("/USDT"):
                continue
            # Display only: a position the executor opened under a since-renamed ticker marks the
            # coin under its current name; the executor's record is left as it is.
            out.append({"coin": current_coin(_normalize_coin(sym)), "side": str(p.get("side", "")).lower(), "entry": p.get("entry_price"),
                        "usd": round(p.get("cost_usd") or 0)})
    return {"source": "executor", "positions": out}


def _radar_day_ago(smap: dict, now: float) -> dict:
    """Profitable traders long and short per coin about 24 hours before now (setup_map.day_ago)."""
    import setup_map
    from hl_persistence import load_trader_lean
    lean: dict = {}
    for bar, grp, lo, sh, _, _ in load_trader_lean("coin:", now - 30 * 3600, _lean_min_version()):
        lean.setdefault(grp[5:], {})[int(bar)] = (lo, sh)
    return setup_map.day_ago(lean, [c["coin"] for c in smap.get("coins") or []], now)


def _radar_candles(symbol: str):
    from data_fetcher import _ohlcv_store
    return _ohlcv_store.get(symbol, "1d")


_RADAR_FT_CACHE: dict = {}


def _radar_forward_status() -> dict:
    """The forward test so far: logged readings scored with the declared rules (research/radar_forward.py);
    closes the log misses come from the stored daily candles."""
    import radar_log
    import setup_map
    from research import radar_forward
    rows = radar_log.load(radar_log.conn())
    now = time.time()
    symbols = {}
    for c in (_SETUP_MAP_CACHE.get("1d") or (0, {}))[1].get("coins", []):
        symbols[c["coin"]] = c["symbol"]
    candles = {}
    for coin in {r["coin"] for r in rows}:
        sym = symbols.get(coin) or f"{coin}/USDT"
        ts, cs = setup_map.closes(_radar_candles(sym), "1d", now)
        if ts:
            candles[coin] = dict(zip(ts, cs))
    return radar_forward.status(radar_forward.report(rows, candles, now))


@app.get("/api/radar/forward-test")
async def radar_forward_test():
    """Status of the declared Radar forward test: days logged, events per hypothesis, verdict so far
    ("too few" under the minimum). Read-only; cached for ten minutes."""
    hit = _RADAR_FT_CACHE.get("s")
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    body = await asyncio.to_thread(_radar_forward_status)
    _RADAR_FT_CACHE["s"] = (time.time(), body)
    return body


async def run_setup_watch(interval: int = 300):
    """Every five minutes, while any coin is watched: compare with its last reading and send
    what matters through the Telegram alert gate (tg_alerts.check_watched: entered Early
    setups, entered the entry zone, exit signal; once per coin and kind a day). setup_map.check
    still runs to keep the watch list's own last reading; its texts are not sent."""
    import setup_map
    import tg_alerts
    await asyncio.sleep(120)
    while True:
        try:
            tfs = {w["tf"] for w in setup_map.watched().values()}
            if tfs:
                maps = {tf: await _setup_map_cached(tf) for tf in tfs}
                await tg_alerts.check_watched(maps)
                setup_map.check(maps)
        except Exception as exc:
            logger.warning("setup watch: %s", exc)
        await asyncio.sleep(interval)


@app.get("/api/hyperlens/followed", dependencies=[Depends(_owner_only)])
async def followed_list():
    """Followed traders with their current positions and recent changes."""
    import followed_traders as ft
    from hl_intelligence import _wallet_cohorts, wallet_positions
    traders = []
    for addr, meta in sorted(ft.items().items(), key=lambda kv: -kv[1]["added"]):
        w = wallet_positions(addr)
        cohorts = sorted(_wallet_cohorts.get(addr, set()))
        traders.append({"address": addr, **meta, "cohorts": cohorts, "tracked": bool(cohorts), **w,
                        "events": ft.events(addr, 10)})
    return {"traders": traders, "events": ft.events(None, 50), "telegram": ft.telegram_status("followed")}


@app.post("/api/hyperlens/followed", dependencies=[Depends(_owner_only)])
async def followed_add(body: dict):
    """Follow a trader. Body: {address, note?}. Needs the admin key once it is set."""
    import followed_traders as ft
    address = str(body.get("address", "")).strip()
    if not (address.startswith("0x") and len(address) == 42):
        raise HTTPException(status_code=400, detail="address must be a 0x wallet address")
    return {"added": ft.add(address, str(body.get("note", ""))), "address": address.lower()}


@app.delete("/api/hyperlens/followed/{address}", dependencies=[Depends(_owner_only)])
async def followed_remove(address: str):
    import followed_traders as ft
    return {"removed": ft.remove(address), "address": address.lower()}


# ── Trader leaderboard and profiles (trader_profile.py) ─────────────────────
# /leaderboard is declared before /{address}: the address pattern would reject it with a 422.
from hl_fills import Busy as _FillsBusy  # noqa: E402


@app.exception_handler(_FillsBusy)
async def _fills_busy(request: Request, exc: _FillsBusy):
    """Too many live reads of untracked wallets this minute (hl_fills.LIVE_LOADS_PER_MIN)."""
    return JSONResponse(status_code=503, content={"detail": "Busy, try again shortly", "retry_after": exc.retry_after},
                        headers={"Retry-After": str(exc.retry_after)})


@app.get("/api/traders/leaderboard")
async def traders_leaderboard(
    window: str = Query("30d", pattern="^(7d|30d|all)$"),
    cohort: str = Query("profitable", pattern="^(profitable|large)$"),
    offset: int = Query(0, ge=0, le=1000),
    limit: int = Query(50, ge=1, le=300),
):
    """A tracked group ranked by PnL over 7 days, 30 days or all time (Hyperliquid leaderboard
    windows, from the daily download). Win rate: positions closed in the last 30 days, computed
    from each wallet's fills in the background and filled in as it arrives."""
    import degrade
    import trader_profile as tp
    # The last good page, marked stale, if building it fails (degrade.py). Only the pages the app
    # opens (offset 0 or 300, limits in steps of 50) are remembered: arbitrary offset/limit pairs
    # would push other feeds' fallbacks out of the 64 shared slots.
    if offset in (0, 300) and limit % 50 == 0:
        return degrade.LAST_GOOD.serve_sync(("leaderboard", window, cohort, offset, limit),
                                            lambda: tp.leaderboard(window, cohort, offset, limit))
    return tp.leaderboard(window, cohort, offset, limit)


@app.get("/api/traders/{address}", dependencies=[Depends(_holder_only)])
async def trader_profile_summary(address: str = PathParam(..., pattern=r"^0x[0-9a-fA-F]{40}$")):
    """A trader's account value, PnL/ROI per window, win rate, equity history and open positions."""
    import trader_profile as tp
    res = await tp.profile(address)
    if res is None:
        raise HTTPException(status_code=404, detail="No Hyperliquid activity for this address")
    return res


@app.get("/api/traders/{address}/fills", dependencies=[Depends(_holder_only)])
async def trader_fills(
    address: str = PathParam(..., pattern=r"^0x[0-9a-fA-F]{40}$"),
    coin: Optional[str] = Query(None, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    since: Optional[float] = Query(None, ge=0),
    until: Optional[float] = Query(None, ge=0),
    limit: int = Query(500, ge=1, le=2000),
):
    """The trader's perp fills, most recent first, each classified against the running position:
    open, add, trim, close or flip."""
    import trader_profile as tp
    try:
        return await tp.fills(address, coin, since, until, limit)
    except _FillsBusy:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Fills unavailable: {exc}")


@app.get("/api/traders/{address}/history", dependencies=[Depends(_holder_only)])
async def trader_history(
    address: str = PathParam(..., pattern=r"^0x[0-9a-fA-F]{40}$"),
    coin: Optional[str] = Query(None, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """Closed positions (open to flat), most recent first, from the trader's latest fills."""
    import trader_profile as tp
    try:
        return await tp.history(address, coin, offset, limit)
    except _FillsBusy:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"History unavailable: {exc}")


@app.get("/api/hyperlens/wallet/{address}")
async def hyperlens_wallet(address: str):
    """Get comprehensive wallet profile with positions, trades, and stats."""
    from hl_intelligence import get_wallet_profile
    result = get_wallet_profile(address)
    if result is None:
        raise HTTPException(status_code=404, detail="Wallet not tracked or no data yet")
    return result


@app.get("/api/hyperlens/wallet/{address}/trades")
async def hyperlens_wallet_trades(
    address: str,
    limit: int = Query(50, ge=1, le=200),
):
    """Get reconstructed trade history for a wallet."""
    from hl_intelligence import get_wallet_trades
    trades = get_wallet_trades(address, limit=limit)
    return {"address": address.lower(), "count": len(trades), "trades": trades}


@app.get("/api/hyperlens/changes/{symbol}")
async def hyperlens_changes(
    symbol: str,
    window: int = Query(30, ge=5, le=1440, description="Window in minutes"),
):
    """Detect position changes for a symbol over recent window."""
    from hl_intelligence import get_position_changes
    return get_position_changes(symbol.upper(), window_minutes=window)


@app.get("/api/hyperlens/pressure")
async def hyperlens_pressure(symbol: Optional[str] = Query(None)):
    """Get pressure map — stops, TPs, limits, book walls, liq clusters.
    Pass ?symbol=BTC for a specific coin, or omit for all with significant smart money activity."""
    try:
        from hl_intelligence import get_pressure
        sym = symbol.upper() if symbol else None
        return get_pressure(sym)
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/hyperlens/orderbook/{symbol}")
async def hyperlens_orderbook(symbol: str):
    """Get order book walls for a symbol."""
    try:
        from hl_intelligence import get_order_book_walls
        return get_order_book_walls(symbol.upper())
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/hyperlens/smart-orders")
async def hyperlens_smart_orders(symbol: Optional[str] = Query(None)):
    """Get aggregated smart money orders (stops/TPs/limits).
    Pass ?symbol=BTC to filter by coin, or omit for all."""
    try:
        from hl_intelligence import get_smart_money_orders
        sym = symbol.upper() if symbol else None
        return {"orders": get_smart_money_orders(sym)}
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/hyperlens/wallet/{address}/equity")
async def hyperlens_wallet_equity(
    address: str,
    days: int = Query(7, ge=1, le=30, description="Days of equity history"),
):
    """Get extended equity curve from DB (up to 30 days)."""
    from hl_persistence import load_equity_history
    history = load_equity_history(address.lower(), days=days)
    return {"address": address.lower(), "days": days, "points": len(history), "history": history}


# ── Whale Wallet Follow / Watchlist ──────────────────────────────────────────

@app.get("/api/hyperlens/follows")
async def get_follows(user: str = Query(..., description="Connected wallet address")):
    """List followed whale wallets for a user."""
    import whale_follows as wf
    from hl_intelligence import get_wallet_profile
    addresses = wf.get_follows(user)
    wallets = []
    for addr in addresses:
        try:
            profile = get_wallet_profile(addr)
            wallets.append({
                "address": addr,
                "account_value": profile.get("account_value", 0),
                "roi": profile.get("monthly_roi"),
                "cohorts": profile.get("cohorts", []),
                "positions_count": len(profile.get("current_positions", [])),
            })
        except Exception:
            wallets.append({"address": addr, "account_value": 0, "roi": None, "cohorts": [], "positions_count": 0})
    return {"user": user.lower(), "count": len(wallets), "wallets": wallets}


@app.post("/api/hyperlens/follows")
async def add_follow(body: dict):
    """Follow a whale wallet. Body: {user, address}. Auto-links TG if user has /watch registered."""
    import whale_follows as wf
    user = body.get("user", "")
    address = body.get("address", "")
    if not user or not address:
        raise HTTPException(status_code=400, detail="user and address required")
    added = wf.add_follow(user, address)

    # Auto-link TG: find chat_id from position_monitor if user has /watch registered
    if added:
        try:
            from position_monitor import PositionMonitor
            monitor = PositionMonitor.get()
            for w in monitor.watchers:
                if w.address.lower() == user.lower():
                    wf.link_tg(user, w.chat_id)
                    logger.info("Auto-linked TG chat %d for whale follows (user %s)", w.chat_id, user[:10])
                    break
        except Exception:
            pass

    return {"ok": True, "added": added, "count": len(wf.get_follows(user))}


@app.delete("/api/hyperlens/follows/{address}")
async def remove_follow(address: str, user: str = Query(...)):
    """Unfollow a whale wallet."""
    import whale_follows as wf
    removed = wf.remove_follow(user, address)
    return {"ok": True, "removed": removed, "count": len(wf.get_follows(user))}


@app.get("/api/hyperlens/follows/events")
async def get_follow_events(
    user: str = Query(..., description="Connected wallet address"),
    since: float = Query(0, description="Unix timestamp — only return events after this"),
):
    """Get recent trade events from followed wallets."""
    import whale_follows as wf
    addresses = set(wf.get_follows(user))
    events = wf.get_events(addresses, since=since)
    return {"user": user.lower(), "count": len(events), "events": events}


@app.get("/api/hyperlens/follows/check/{address}")
async def check_follow(address: str, user: str = Query(...)):
    """Check if a user follows a specific wallet."""
    import whale_follows as wf
    return {"following": wf.is_following(user, address)}


@app.get("/api/research/exit-shadow")
async def exit_shadow_summary(recent: int = Query(20, ge=0, le=200)):
    """Forward shadow comparison of RCCE exit policies (research only; see exit_shadow.py)."""
    import exit_shadow
    return exit_shadow.get().summary(recent=recent)


@app.get("/api/opportunities/transitions")
async def opportunity_transitions(limit: int = Query(100, ge=1, le=500)):
    """Persisted lifecycle changes; repeated scans do not create repeat alerts."""
    import json
    from scanner import cache
    journal = getattr(cache, "opportunity_journal", None)
    if journal is None:
        return {"events": [], "available": False}
    events = journal.recent(limit)
    for event in events:
        event["opportunity"] = json.loads(event.pop("payload"))
    return {"events": events, "available": True}


@app.get("/api/research/setups")
async def research_setups():
    """Read-only forward paper outcomes, explicitly separate from live positions."""
    from scanner import cache
    ledger = getattr(cache, "paper_ledger", None)
    if ledger is None:
        return dict(mode="paper", validation_status="unvalidated", available=False,
                    strategies={}, records=[], error=getattr(cache, "paper_research_error", None))
    return dict(ledger.report(), available=True,
                updated_at=getattr(cache, "paper_research_updated_at", None),
                error=getattr(cache, "paper_research_error", None))


@app.get("/api/research/setups/{setup_id}/events")
async def research_setup_events(setup_id: str):
    import json
    from scanner import cache
    ledger = getattr(cache, "paper_ledger", None)
    events = ledger.events(setup_id) if ledger else []
    for event in events:
        event["state"] = json.loads(event.pop("payload"))
    return dict(mode="paper", events=events)
