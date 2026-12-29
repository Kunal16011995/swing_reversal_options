#!/usr/bin/env python3
"""
Dhan live market-feed streamer for the BankNifty swing reversal strategy.

Replaces the Angel One streamer for users who trade only through Dhan.

Flow:
  1. Download Dhan instrument master and resolve BANKNIFTY futures security_id.
  2. Connect to Dhan MarketFeed v2 and subscribe to the futures Quote/Full feed.
  3. Aggregate ticks into 5-minute candles and feed them into MultiSwingPaperTrader.
  4. On activation, resolve the selected option strike, fetch today's intraday
     history via Dhan REST for context, feed it to the new leg, then subscribe
     to live option ticks.
  5. Persist every setup lifecycle change to `trade_setups.db` so the dashboard
     can display live paper-trading P&L.

Credentials (never commit these):
    $env:DHAN_CLIENT_ID = "..."
    $env:DHAN_ACCESS_TOKEN = "..."
"""

from __future__ import annotations

import csv
import json
import logging
import os
import queue
import signal
import sys
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import pandas as pd
import pytz

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_SCRIPT_DIR = Path(__file__).resolve().parent


def _resolve_work_dir() -> Path:
    """Return the runtime working directory for data/DB files.

    Order of preference:
      1. SWING_WORK_DIR environment variable (set by systemd)
      2. Parent-of-parent of sys.argv[0] (PyInstaller onefile binary path)
      3. Current working directory
    """
    env_dir = os.environ.get("SWING_WORK_DIR")
    if env_dir:
        return Path(env_dir)
    # For a PyInstaller onefile binary, sys.argv[0] is the original binary path.
    binary_path = Path(sys.argv[0]).resolve()
    if binary_path.name == "run_dhan_paper_stream" and binary_path.parent.name == "dist":
        return binary_path.parent.parent
    return Path.cwd()


_WORK_DIR = _resolve_work_dir()
_STREAM_DATA_DIR = _WORK_DIR / "data" / "stream"
_EVENTS_DATA_DIR = _WORK_DIR / "data" / "events"

# ---------------------------------------------------------------------------
# CSV recorders (mirrors angel_one_stream.py)
# ---------------------------------------------------------------------------


class StreamRecorder:
    """Writes streamed 5-min candles to date-rotated CSVs."""

    FUTURES_HEADER = ["time", "open", "high", "low", "close", "volume"]
    OPTION_HEADER = ["time", "strike", "option_type", "open", "high", "low", "close", "volume"]

    def __init__(self, base_dir: Path = _STREAM_DATA_DIR) -> None:
        self.base_dir = base_dir
        self._lock = threading.Lock()
        self._futures_files: Dict[date, Any] = {}
        self._option_files: Dict[Tuple[date, int, str], Any] = {}

    def _ensure_futures_csv(self, d: date) -> Tuple[Any, bool]:
        with self._lock:
            if d in self._futures_files:
                return self._futures_files[d], False
            self.base_dir.mkdir(parents=True, exist_ok=True)
            path = self.base_dir / f"futures_{d.isoformat()}.csv"
            exists = path.exists()
            f = open(path, "a", newline="", encoding="utf-8")
            writer = csv.writer(f)
            if not exists:
                writer.writerow(self.FUTURES_HEADER)
                f.flush()
            self._futures_files[d] = (f, writer)
            return (f, writer), not exists

    def _ensure_option_csv(self, d: date, strike: int, option_type: str) -> Tuple[Any, bool]:
        key = (d, strike, option_type)
        with self._lock:
            if key in self._option_files:
                return self._option_files[key], False
            self.base_dir.mkdir(parents=True, exist_ok=True)
            path = self.base_dir / f"option_{strike}_{option_type}_{d.isoformat()}.csv"
            exists = path.exists()
            f = open(path, "a", newline="", encoding="utf-8")
            writer = csv.writer(f)
            if not exists:
                writer.writerow(self.OPTION_HEADER)
                f.flush()
            self._option_files[key] = (f, writer)
            return (f, writer), not exists

    def write_futures_candle(
        self,
        ts: datetime,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: float = 0.0,
    ) -> None:
        try:
            (f, writer), _ = self._ensure_futures_csv(ts.date())
            writer.writerow([ts.isoformat(), open_price, high, low, close, volume])
            f.flush()
        except Exception as e:
            logger.warning("StreamRecorder write_futures_candle: %s", e)

    def write_option_candle(
        self,
        ts: datetime,
        strike: int,
        option_type: str,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: float = 0.0,
    ) -> None:
        try:
            (f, writer), _ = self._ensure_option_csv(ts.date(), strike, option_type)
            writer.writerow([ts.isoformat(), strike, option_type, open_price, high, low, close, volume])
            f.flush()
        except Exception as e:
            logger.warning("StreamRecorder write_option_candle: %s", e)

    def close(self) -> None:
        with self._lock:
            for (f, _) in self._futures_files.values():
                try:
                    f.close()
                except Exception:
                    pass
            self._futures_files.clear()
            for (f, _) in self._option_files.values():
                try:
                    f.close()
                except Exception:
                    pass
            self._option_files.clear()


# ---------------------------------------------------------------------------
# Instrument resolver
# ---------------------------------------------------------------------------


class DhanInstrumentResolver:
    """Resolve BANKNIFTY futures/options to Dhan security_ids."""

    EXCHANGE_FNO = "NSE_FNO"

    def __init__(self, dhan_context) -> None:
        self._ctx = dhan_context
        self._df: Optional[pd.DataFrame] = None
        self._last_load: Optional[datetime] = None

    def _load(self) -> pd.DataFrame:
        now = datetime.now(IST)
        if self._df is not None and self._last_load is not None and (now - self._last_load) < timedelta(hours=6):
            return self._df

        # The compact Dhan master (api-scrip-master.csv) is often missing NSE F&O
        # index symbols such as BANKNIFTY. We therefore prefer the detailed master
        # and keep a compact-format copy in the working directory.
        work_dir = _resolve_work_dir()
        local_compact = work_dir / "security_id_list.csv"

        # Use local copy if it exists and is recent.
        if local_compact.is_file():
            mtime = datetime.fromtimestamp(local_compact.stat().st_mtime, tz=IST)
            if now - mtime < timedelta(hours=6):
                df = pd.read_csv(local_compact, low_memory=False)
                df.columns = [str(c).strip() for c in df.columns]
                self._df = df
                self._last_load = now
                logger.info("Loaded local instrument master: %d rows", len(df))
                return self._df

        # Download detailed master and convert to compact column layout.
        detailed_url = "https://images.dhan.co/api-data/api-scrip-master-detailed.csv"
        logger.info("Downloading detailed instrument master from %s", detailed_url)
        detailed = pd.read_csv(detailed_url, low_memory=False)
        if detailed is None or detailed.empty:
            raise RuntimeError("Dhan instrument master is empty")

        column_map = {
            "EXCH_ID": "SEM_EXM_EXCH_ID",
            "SEGMENT": "SEM_SEGMENT",
            "SECURITY_ID": "SEM_SMST_SECURITY_ID",
            "INSTRUMENT": "SEM_INSTRUMENT_NAME",
            "SYMBOL_NAME": "SEM_TRADING_SYMBOL",
            "LOT_SIZE": "SEM_LOT_UNITS",
            "DISPLAY_NAME": "SEM_CUSTOM_SYMBOL",
            "SM_EXPIRY_DATE": "SEM_EXPIRY_DATE",
            "STRIKE_PRICE": "SEM_STRIKE_PRICE",
            "OPTION_TYPE": "SEM_OPTION_TYPE",
            "TICK_SIZE": "SEM_TICK_SIZE",
            "EXPIRY_FLAG": "SEM_EXPIRY_FLAG",
            "INSTRUMENT_TYPE": "SEM_EXCH_INSTRUMENT_TYPE",
            "SERIES": "SEM_SERIES",
            "UNDERLYING_SYMBOL": "SM_SYMBOL_NAME",
        }
        compact = detailed[list(column_map.keys())].rename(columns=column_map)
        compact["SEM_EXPIRY_CODE"] = 0
        compact = compact[[
            "SEM_EXM_EXCH_ID", "SEM_SEGMENT", "SEM_SMST_SECURITY_ID", "SEM_INSTRUMENT_NAME",
            "SEM_EXPIRY_CODE", "SEM_TRADING_SYMBOL", "SEM_LOT_UNITS", "SEM_CUSTOM_SYMBOL",
            "SEM_EXPIRY_DATE", "SEM_STRIKE_PRICE", "SEM_OPTION_TYPE", "SEM_TICK_SIZE",
            "SEM_EXPIRY_FLAG", "SEM_EXCH_INSTRUMENT_TYPE", "SEM_SERIES", "SM_SYMBOL_NAME",
        ]]
        compact.to_csv(local_compact, index=False)

        df = compact
        df.columns = [str(c).strip() for c in df.columns]
        self._df = df
        self._last_load = now
        logger.info("Loaded Dhan instrument master: %d rows", len(df))
        return self._df

    @staticmethod
    def _expiry_date_for_trade(trade_date: date) -> date:
        """BankNifty monthly expiry = last Tuesday of the month (same as strategy)."""
        from calendar import monthrange

        last_day = monthrange(trade_date.year, trade_date.month)[1]
        d = date(trade_date.year, trade_date.month, last_day)
        offset = (d.weekday() - 1) % 7
        return d - timedelta(days=offset)

    def _banknifty_fut(self, expiry: date) -> Optional[Tuple[str, str]]:
        df = self._load()
        sym_mask = df["SM_SYMBOL_NAME"].astype(str).str.upper() == "BANKNIFTY"
        inst_mask = df["SEM_INSTRUMENT_NAME"].astype(str).str.upper().isin(["FUTIDX", "FUTSTK"])
        fut = df[sym_mask & inst_mask].copy()
        logger.info("BANKNIFTY futures candidates: %d rows", len(fut))
        if fut.empty:
            return None
        exp_series = pd.to_datetime(fut["SEM_EXPIRY_DATE"], errors="coerce").dt.date
        mask = exp_series == expiry
        if not mask.any():
            # Try same month fallback.
            mask = (
                pd.to_datetime(fut["SEM_EXPIRY_DATE"], errors="coerce").dt.year == expiry.year
            ) & (
                pd.to_datetime(fut["SEM_EXPIRY_DATE"], errors="coerce").dt.month == expiry.month
            )
        if not mask.any():
            return None
        row = fut[mask].iloc[0]
        logger.info("Selected BANKNIFTY future: %s expiry %s", row["SEM_TRADING_SYMBOL"], expiry)
        return str(row["SEM_SMST_SECURITY_ID"]), str(row["SEM_TRADING_SYMBOL"])

    def _banknifty_opt(self, strike: int, option_type: str, expiry: date) -> Optional[Tuple[str, str]]:
        df = self._load()
        opt_type = option_type.upper()
        opts = df[
            (df["SM_SYMBOL_NAME"].astype(str).str.upper() == "BANKNIFTY")
            & (df["SEM_INSTRUMENT_NAME"].astype(str).str.upper().isin(["OPTIDX", "OPTSTK"]))
            & (df["SEM_OPTION_TYPE"].astype(str).str.upper() == opt_type)
        ].copy()
        if opts.empty:
            return None
        opts["_strike"] = pd.to_numeric(opts["SEM_STRIKE_PRICE"], errors="coerce")
        opts = opts[opts["_strike"].notna()]
        opts = opts[opts["_strike"].round().astype(int) == int(strike)]
        if opts.empty:
            return None
        exp_series = pd.to_datetime(opts["SEM_EXPIRY_DATE"], errors="coerce").dt.date
        mask = exp_series == expiry
        if not mask.any():
            mask = (
                pd.to_datetime(opts["SEM_EXPIRY_DATE"], errors="coerce").dt.year == expiry.year
            ) & (
                pd.to_datetime(opts["SEM_EXPIRY_DATE"], errors="coerce").dt.month == expiry.month
            )
        if not mask.any():
            return None
        row = opts[mask].iloc[0]
        return str(row["SEM_SMST_SECURITY_ID"]), str(row["SEM_TRADING_SYMBOL"])

    def _candidate_expiries(self, trade_date: date, months_ahead: int = 3) -> List[date]:
        """Return monthly expiry dates starting from trade_date's month."""
        from calendar import monthrange

        candidates = []
        year, month = trade_date.year, trade_date.month
        for _ in range(months_ahead):
            last_day = monthrange(year, month)[1]
            d = date(year, month, last_day)
            offset = (d.weekday() - 1) % 7
            exp = d - timedelta(days=offset)
            if exp not in candidates:
                candidates.append(exp)
            month += 1
            if month > 12:
                month = 1
                year += 1
        return candidates

    def futures_security_id(self, trade_date: Optional[date] = None) -> Tuple[str, str]:
        d = trade_date or datetime.now(IST).date()
        now = datetime.now(IST)
        expiry_cutoff = dt_time(15, 30)  # BANKNIFTY F&O expires at 3:30 PM IST
        for exp in self._candidate_expiries(d):
            # Skip contracts that have already expired.
            if exp < d or (exp == d and now.time() >= expiry_cutoff):
                logger.info("Skipping expired BANKNIFTY future expiry %s", exp)
                continue
            result = self._banknifty_fut(exp)
            if result is not None:
                logger.info("Resolved BANKNIFTY futures for expiry %s: %s", exp, result[1])
                return result
        raise RuntimeError(f"Could not resolve BANKNIFTY futures for any expiry near {d}")

    def option_security_id(
        self,
        strike: int,
        option_type: str,
        trade_date: Optional[date] = None,
    ) -> Tuple[str, str]:
        d = trade_date or datetime.now(IST).date()
        now = datetime.now(IST)
        expiry_cutoff = dt_time(15, 30)
        for exp in self._candidate_expiries(d):
            if exp < d or (exp == d and now.time() >= expiry_cutoff):
                logger.info("Skipping expired BANKNIFTY option expiry %s", exp)
                continue
            result = self._banknifty_opt(strike, option_type, exp)
            if result is not None:
                logger.info(
                    "Resolved BANKNIFTY option %s %s for expiry %s: %s",
                    strike, option_type, exp, result[1]
                )
                return result
        raise RuntimeError(
            f"Could not resolve BANKNIFTY option {strike} {option_type} for any expiry near {d}"
        )


# ---------------------------------------------------------------------------
# Candle builder
# ---------------------------------------------------------------------------


@dataclass
class _CandleBucket:
    open_price: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    tick_count: int = 0


class CandleBuilder:
    """Aggregate LTP ticks into 5-minute OHLC candles."""

    def __init__(self, interval_minutes: int = 5) -> None:
        self.interval = timedelta(minutes=interval_minutes)
        self.current_bucket: Optional[datetime] = None
        self.current: Optional[_CandleBucket] = None
        self.completed: queue.Queue = queue.Queue()

    @staticmethod
    def _bucket_start(t: datetime) -> datetime:
        # Floor to 5-minute bucket in IST wall time.
        minutes = t.hour * 60 + t.minute
        bucket_min = (minutes // 5) * 5
        return t.replace(hour=bucket_min // 60, minute=bucket_min % 60, second=0, microsecond=0)

    def add_tick(self, ts: datetime, price: float, volume: float = 0.0) -> None:
        bucket = self._bucket_start(ts)
        if self.current_bucket is None or bucket != self.current_bucket:
            if self.current_bucket is not None and self.current is not None:
                self.completed.put((self.current_bucket, self.current))
            self.current_bucket = bucket
            self.current = _CandleBucket(
                open_price=price, high=price, low=price, close=price, volume=volume
            )
        else:
            self.current.high = max(self.current.high, price)
            self.current.low = min(self.current.low, price)
            self.current.close = price
            self.current.volume += volume
            self.current.tick_count += 1

    def flush(self) -> None:
        if self.current_bucket is not None and self.current is not None:
            self.completed.put((self.current_bucket, self.current))
            self.current_bucket = None
            self.current = None

    def drain(self) -> List[Tuple[datetime, _CandleBucket]]:
        out = []
        while not self.completed.empty():
            out.append(self.completed.get())
        return out


# ---------------------------------------------------------------------------
# Dhan paper streamer
# ---------------------------------------------------------------------------


@dataclass
class _SubscribedOption:
    leg_id: str
    strike: int
    option_type: str
    security_id: str
    trading_symbol: str
    builder: CandleBuilder = field(default_factory=CandleBuilder)


class DhanPaperStreamer:
    """
    Connects Dhan MarketFeed to MultiSwingPaperTrader for live paper trading.
    """

    def __init__(
        self,
        client_id: str,
        access_token: str,
        paper_trader: "MultiSwingPaperTrader",
        on_signal: Optional[Callable[[dict], None]] = None,
        on_exit: Optional[Callable[[dict], None]] = None,
        stream_recorder: Optional[StreamRecorder] = None,
    ) -> None:
        from dhanhq import DhanContext

        self.client_id = client_id
        self.access_token = access_token
        self.ctx = DhanContext(client_id=client_id, access_token=access_token)
        self.resolver = DhanInstrumentResolver(self.ctx)
        self.trader = paper_trader
        self.on_signal = on_signal or (lambda s: None)
        self.on_exit = on_exit or (lambda e: None)
        self.trader.on_exit = self.on_exit
        self.recorder = stream_recorder or StreamRecorder()

        self._fut_builder = CandleBuilder(interval_minutes=5)
        self._fut_security_id: Optional[str] = None
        self._fut_trading_symbol: Optional[str] = None
        self._options: Dict[str, _SubscribedOption] = {}
        self._lock = threading.Lock()
        self._tick_queue: queue.Queue = queue.Queue()
        self._running = False
        self._feed: Optional[Any] = None
        self._feed_thread: Optional[threading.Thread] = None
        self._processor_thread: Optional[threading.Thread] = None

        # State persistence: use SWING_WORK_DIR/TRADE_SETUPS_DB env vars.
        db_path = os.environ.get("TRADE_SETUPS_DB") or str(_WORK_DIR / "trade_setups.db")
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        logger.info("Swing work dir: %s", _WORK_DIR)
        logger.info("Setup DB path: %s", db_path)
        self._setup_db = SetupDB(db_path)
        self._persisted_ids: Set[str] = set()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._running = True

        # Resolve futures instrument.
        fut_sid, fut_sym = self.resolver.futures_security_id()
        self._fut_security_id = fut_sid
        self._fut_trading_symbol = fut_sym
        logger.info("Dhan futures: %s (%s)", fut_sym, fut_sid)

        # Start feed and processor threads.
        self._processor_thread = threading.Thread(target=self._process_loop, daemon=True)
        self._processor_thread.start()

        self._feed_thread = threading.Thread(target=self._run_feed, daemon=True)
        self._feed_thread.start()

    def stop(self) -> None:
        logger.info("Stopping Dhan streamer...")
        self._running = False
        if self._feed is not None:
            try:
                self._feed.close_connection()
            except Exception as e:
                logger.warning("Error closing feed: %s", e)
        self._fut_builder.flush()
        for opt in self._options.values():
            opt.builder.flush()
        self.recorder.close()

    # ------------------------------------------------------------------
    # MarketFeed wiring
    # ------------------------------------------------------------------

    def _run_feed(self) -> None:
        """Runs in daemon thread; owns the MarketFeed event loop."""
        from dhanhq import MarketFeed

        instruments = [(MarketFeed.NSE_FNO, self._fut_security_id, MarketFeed.Quote)]
        self._feed = MarketFeed(
            dhan_context=self.ctx,
            instruments=instruments,
            version="v2",
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        try:
            self._feed.run_forever()
        except Exception as e:
            logger.error("MarketFeed exited: %s", e)

    def _on_message(self, feed, data: dict) -> None:
        if not isinstance(data, dict):
            return
        self._tick_queue.put(data)

    def _on_error(self, feed, error: Exception) -> None:
        logger.error("Dhan feed error: %s", error)

    def _on_close(self, feed) -> None:
        logger.info("Dhan feed connection closed")

    # ------------------------------------------------------------------
    # Main processing loop
    # ------------------------------------------------------------------

    def _process_loop(self) -> None:
        """Runs in daemon thread; drains tick queue and builds candles."""
        while self._running:
            try:
                data = self._tick_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                self._handle_tick(data)
            except Exception as e:
                logger.exception("Error handling tick: %s", e)

    def _handle_tick(self, data: dict) -> None:
        msg_type = data.get("type", "")
        sec_id = str(data.get("security_id", ""))
        ltp = self._as_float(data.get("LTP"))
        volume = self._as_float(data.get("volume"), 0.0)
        if ltp is None or not sec_id:
            return

        # IST wall-clock time for the tick (Dhan LTT is UTC string like "09:15:00").
        now = datetime.now(IST)
        ts = self._parse_ltt(now, data.get("LTT"))

        with self._lock:
            if sec_id == self._fut_security_id:
                self._fut_builder.add_tick(ts, ltp, volume)
                self._drain_futures()
            elif sec_id in self._options:
                opt = self._options[sec_id]
                opt.builder.add_tick(ts, ltp, volume)
                self._drain_option(opt)

    def _drain_futures(self) -> None:
        for bucket, candle in self._fut_builder.drain():
            ev, new_leg_id = self.trader.on_futures_candle(
                bucket,
                candle.open_price,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )
            self.recorder.write_futures_candle(
                bucket,
                candle.open_price,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )
            self._persist_setups()
            if new_leg_id is not None:
                self._on_new_leg(new_leg_id)

    def _drain_option(self, opt: _SubscribedOption) -> None:
        for bucket, candle in opt.builder.drain():
            signal = self.trader.feed_option_candle_to_leg(
                opt.leg_id,
                bucket,
                candle.open_price,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )
            self.recorder.write_option_candle(
                bucket,
                opt.strike,
                opt.option_type,
                candle.open_price,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )
            self._persist_setups()
            if signal:
                self.on_signal(signal)

    def _on_new_leg(self, leg_id: str) -> None:
        """Called when MultiSwingPaperTrader spawns a new leg."""
        leg = self.trader.get_leg(leg_id)
        if leg is None:
            return
        strike = leg.strike
        side = leg.side.upper()
        try:
            opt_sid, opt_sym = self.resolver.option_security_id(strike, side)
        except Exception as e:
            logger.error("Failed to resolve option %s %s: %s", strike, side, e)
            return

        logger.info("Subscribing to option %s %s -> %s (%s)", strike, side, opt_sym, opt_sid)

        # Seed the leg with today's historical 1m/5m option data so day-low and
        # Phase 2/3 have full context.
        self._seed_option_history(leg_id, strike, side, opt_sid)

        opt = _SubscribedOption(
            leg_id=leg_id,
            strike=strike,
            option_type=side,
            security_id=opt_sid,
            trading_symbol=opt_sym,
        )
        self._options[opt_sid] = opt

        # Subscribe live feed to this option.
        if self._feed is not None:
            try:
                from dhanhq import MarketFeed

                self._feed.subscribe_symbols([(MarketFeed.NSE_FNO, opt_sid, MarketFeed.Quote)])
            except Exception as e:
                logger.error("Failed to subscribe option %s: %s", opt_sid, e)

    def _seed_option_history(
        self,
        leg_id: str,
        strike: int,
        option_type: str,
        security_id: str,
    ) -> None:
        """Fetch today's 5m option history and feed to the leg."""
        from dhanhq import HistoricalData

        hist = HistoricalData(self.ctx)
        today = datetime.now(IST).date()
        from_str = today.strftime("%Y-%m-%d")
        to_str = from_str
        try:
            resp = hist.intraday_minute_data(
                security_id=security_id,
                exchange_segment="NSE_FNO",
                instrument_type="OPTIDX",
                from_date=from_str,
                to_date=to_str,
                interval=5,
                oi=False,
            )
        except Exception as e:
            logger.warning("Failed to fetch option history: %s", e)
            return

        if not isinstance(resp, dict) or "data" not in resp or not resp["data"]:
            logger.warning("Empty option history response")
            return

        df = pd.DataFrame(resp["data"])
        if df.empty:
            return
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        # Convert to IST.
        if df["timestamp"].dt.tz is None:
            df["timestamp"] = df["timestamp"].dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
        df = df.sort_values("timestamp")
        for _, row in df.iterrows():
            ts = row["timestamp"]
            self.trader.feed_option_candle_to_leg(
                leg_id,
                ts,
                float(row["open"]),
                float(row["high"]),
                float(row["low"]),
                float(row["close"]),
                float(row.get("volume", 0)),
            )
        logger.info("Seeded leg %s with %d historical 5m option candles", leg_id, len(df))

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _persist_setups(self) -> None:
        """Persist all live setups to SQLite."""
        for setup in self.trader.setups.values():
            if setup.setup_id not in self._persisted_ids:
                self._setup_db.save(setup)
                self._persisted_ids.add(setup.setup_id)
            else:
                self._setup_db.save(setup)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _as_float(v, default: Optional[float] = None) -> Optional[float]:
        if v is None:
            return default
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _parse_ltt(now: datetime, ltt: Any) -> datetime:
        """Parse Dhan LTT (UTC HH:MM:SS string) into today's IST datetime."""
        if not ltt:
            return now
        try:
            t = datetime.strptime(str(ltt).split(".")[0], "%H:%M:%S").time()
            return datetime.combine(now.date(), t, tzinfo=IST)
        except Exception:
            return now


# ---------------------------------------------------------------------------
# Imports deferred to avoid circular import issues
# ---------------------------------------------------------------------------

from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.state_persistence import SetupDB
