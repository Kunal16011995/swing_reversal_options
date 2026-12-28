#!/usr/bin/env python3
"""
Angel One WebSocket stream for the BankNifty swing reversal strategy.

Flow:
  1. Subscribe to BankNifty futures (NSE_FO), aggregate LTP ticks into 5-min candles.
  2. Feed each completed futures candle into the trader (PaperTrader or MultiSwingPaperTrader).
  3. On activation: fetch option 5-min history from start of day (9:15) via REST,
     feed those candles so day-low and Phase 2/3 have full context; then subscribe
     to the option strike. Multi-swing mode forks a leg per activation, subscribes
     additional strikes as needed, and routes each option bar to all active legs
     on that strike/side.

Requires: smartapi-python, requests. Optional: pyotp for TOTP login.
Credentials: api_key, username, password, totp_token (or pass jwt_token + feed_token + client_code).
"""

from __future__ import annotations

import csv
import json
import logging
import os
import queue
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Rotating CSV recorder for stream verification (date-based: one file per day)
# ---------------------------------------------------------------------------

DEFAULT_STREAM_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "stream")
DEFAULT_EVENTS_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "events")


class StreamRecorder:
    """
    Writes streamed 5-min candles to date-rotated CSVs under base_dir so you can
    verify data (e.g. compare with broker historical). One file per day per series.
    """

    FUTURES_HEADER = ["time", "open", "high", "low", "close", "volume"]
    OPTION_HEADER = ["time", "strike", "option_type", "open", "high", "low", "close", "volume"]

    def __init__(self, base_dir: str = DEFAULT_STREAM_DATA_DIR) -> None:
        self.base_dir = base_dir
        self._lock = threading.Lock()
        self._futures_files: Dict[date, Any] = {}
        self._option_files: Dict[Tuple[date, int, str], Any] = {}

    def _ensure_futures_csv(self, d: date) -> Tuple[Any, bool]:
        with self._lock:
            if d in self._futures_files:
                return self._futures_files[d], False
            os.makedirs(self.base_dir, exist_ok=True)
            path = os.path.join(self.base_dir, f"futures_{d.isoformat()}.csv")
            exists = os.path.exists(path)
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
            os.makedirs(self.base_dir, exist_ok=True)
            path = os.path.join(self.base_dir, f"option_{strike}_{option_type}_{d.isoformat()}.csv")
            exists = os.path.exists(path)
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


class EventStateRecorder:
    """
    Persists live event lifecycle/state to per-date CSVs:
      - holdings_<date>.csv (append-only event state snapshots)
      - trades_<date>.csv (append-only closed events / exits)
    """

    HOLDINGS_HEADER = [
        "event_id",
        "status",
        "trade_date",
        "strike",
        "option_type",
        "swing_time",
        "activation_time",
        "last_update_time",
        "event_end_time",
        "event_end_reason",
    ]
    BASE_TRADES_HEADER = [
        "event_id",
        "swing_time",
        "activation_time",
        "first_leg_time",
        "entry_time",
        "exit_time",
        "strike",
        "option_type",
        "entry_price",
        "exit_price",
        "gain_points",
        "gain_pct",
        "event_exit_reason",
        "event_exit_time",
    ]
    UPDATE_HEADER = [
        "event_id",
        "time",
        "strike",
        "option_type",
        "swing_time",
        "activation_time",
        "phase1_protected_low",
        "phase1_protected_high",
        "phase2_protected",
        "phase2_close",
        "pattern_type",
        "pattern_label",
        "udp",
        "ldp",
        "options_setup_active",
        "phase3_active",
        "upper_level_reached",
        "signal_generated",
    ]
    HOLDINGS_TRACK_HEADER = list(dict.fromkeys(HOLDINGS_HEADER + UPDATE_HEADER))
    TRADES_HEADER = list(dict.fromkeys(BASE_TRADES_HEADER + HOLDINGS_TRACK_HEADER))

    def __init__(self, base_dir: str = DEFAULT_STREAM_DATA_DIR) -> None:
        self.base_dir = base_dir
        self._lock = threading.Lock()

    def _holdings_path(self) -> str:
        return os.path.join(self.base_dir, "holdings.csv")

    def _trades_path(self, d: date) -> str:
        return os.path.join(self.base_dir, f"trades_{d.isoformat()}.csv")

    def append_holding(self, trade_date: date, row: Dict[str, Any]) -> None:
        os.makedirs(self.base_dir, exist_ok=True)
        path = self._holdings_path()
        exists = os.path.exists(path)
        with self._lock, open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=self.HOLDINGS_TRACK_HEADER)
            if not exists:
                w.writeheader()
            w.writerow({k: row.get(k, "") for k in self.HOLDINGS_TRACK_HEADER})

    def append_update(self, trade_date: date, row: Dict[str, Any]) -> None:
        os.makedirs(self.base_dir, exist_ok=True)
        path = self._holdings_path()
        exists = os.path.exists(path)
        with self._lock, open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=self.HOLDINGS_TRACK_HEADER)
            if not exists:
                w.writeheader()
            w.writerow({k: row.get(k, "") for k in self.HOLDINGS_TRACK_HEADER})

    def append_trade(self, trade_date: date, row: Dict[str, Any]) -> None:
        os.makedirs(self.base_dir, exist_ok=True)
        path = self._trades_path(trade_date)
        exists = os.path.exists(path)
        with self._lock, open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=self.TRADES_HEADER)
            if not exists:
                w.writeheader()
            w.writerow({k: row.get(k, "") for k in self.TRADES_HEADER})

# Optional Angel One imports (install smartapi-python)
try:
    from SmartApi.smartConnect import SmartConnect
    from SmartApi.smartWebSocketV2 import SmartWebSocketV2
    _HAS_SMARTAPI = True
except ImportError:
    _HAS_SMARTAPI = False

try:
    import requests
except ImportError:
    requests = None

try:
    import pyotp
except ImportError:
    pyotp = None


MASTER_SCRIPT_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"


def _load_master_script(cache_dir: str = "data", cache_ttl_sec: int = 3600) -> List[Dict]:
    """
    Download Angel One OpenAPIScripMaster.json freshly on each call.

    We deliberately avoid using a local cache because some contracts
    (e.g. specific BankNifty strikes) may appear intraday and we want
    the most recent view from the API.
    """
    if not requests:
        raise RuntimeError("requests is required to download master script")
    os.makedirs(cache_dir, exist_ok=True)
    r = requests.get(MASTER_SCRIPT_URL, timeout=30)
    r.raise_for_status()
    return r.json()


def _find_token(
    master: List[Dict],
    exchange: str,
    symbol_substr: str,
    strike: Optional[int] = None,
    option_type: Optional[str] = None,
    expiry_substr: Optional[str] = None,
) -> Optional[Tuple[str, str]]:
    """Find (token, trading_symbol) in master. exchange e.g. 'NFO'."""
    for row in master:
        if row.get("exch_seg") != exchange:
            continue
        sym = (row.get("symbol") or "").upper()
        name = (row.get("name") or "").upper()
        if symbol_substr.upper() not in sym and symbol_substr.upper() not in name:
            continue
        if strike is not None:
            # Angel master uses strike in paise (e.g. 57100 index → 5710000)
            try:
                row_strike = int(float(row.get("strike", 0)))
                desired_strike = int(strike) * 100
                if row_strike != desired_strike:
                    continue
            except (TypeError, ValueError):
                continue
        if option_type:
            ot = (row.get("option_type") or row.get("name") or "")
            if option_type.upper() not in ot and option_type.upper() not in sym:
                continue
        if expiry_substr and expiry_substr.upper() not in sym:
            continue
        token = str(row.get("token", ""))
        if token:
            return (token, row.get("symbol", sym))
    return None


def _last_tuesday_of_month(y: int, m: int) -> date:
    """Last Tuesday of the month (Bank Nifty monthly/quarterly expiry as of 2026)."""
    import calendar
    last_day = calendar.monthrange(y, m)[1]
    d = date(y, m, last_day)
    # Tuesday = 1
    offset = (d.weekday() - 1) % 7
    return d - timedelta(days=offset)


# Symbol expiry in NFO: DDMMMYY e.g. 31MAR26, 28APR26
_EXPIRY_PATTERN = re.compile(r"(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d{2})", re.I)


def _parse_expiry_from_symbol(symbol: str) -> Optional[date]:
    """Parse expiry date from NFO-style symbol (e.g. BANKNIFTY31MAR26FUT -> 2026-03-31)."""
    if not symbol:
        return None
    m = _EXPIRY_PATTERN.search(symbol.upper())
    if not m:
        return None
    dd, mon, yy = m.group(1), m.group(2), m.group(3)
    month_map = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
                 "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}
    try:
        day = int(dd)
        month = month_map.get(mon)
        year = 2000 + int(yy) if int(yy) < 50 else 1900 + int(yy)
        if month is None or day < 1 or day > 31:
            return None
        return date(year, month, day)
    except (ValueError, KeyError):
        return None


def _banknifty_futures_token(master: List[Dict], trade_date: date) -> Optional[Tuple[str, str]]:
    """
    BankNifty futures: NFO, front-month contract (expiry >= trade_date, minimum expiry).
    Expiry in symbols is typically last Tuesday of month (e.g. 31MAR26 for March 2026).
    """
    candidates: List[Tuple[date, str, str]] = []
    for row in master:
        if row.get("exch_seg") != "NFO":
            continue
        sym = (row.get("symbol") or "").upper()
        if "BANKNIFTY" not in sym or "FUT" not in sym:
            continue
        exp = _parse_expiry_from_symbol(sym)
        if exp is None or exp < trade_date:
            continue
        token = str(row.get("token", ""))
        if token:
            candidates.append((exp, token, row.get("symbol", sym)))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return (candidates[0][1], candidates[0][2])


def _option_token(
    master: List[Dict],
    strike: int,
    option_type: str,
    expiry_date: date,
) -> Optional[Tuple[str, str]]:
    """BankNifty option token for strike and CE/PE; match the futures expiry date."""
    expiry_str = expiry_date.strftime("%d%b%y").upper()
    return _find_token(
        master, "NFO", "BANKNIFTY",
        strike=strike, option_type=option_type, expiry_substr=expiry_str[:5],
    )


@dataclass
class CandleAggregator:
    """Aggregate LTP ticks into 5-min OHLC candles (open=first, high=max, low=min, close=last)."""

    interval_minutes: int = 5
    _bars: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def _bucket_ts(self, ts: datetime) -> datetime:
        """Start of 5-min bucket in local time."""
        mins = ts.hour * 60 + ts.minute
        bucket_mins = (mins // self.interval_minutes) * self.interval_minutes
        return ts.replace(hour=bucket_mins // 60, minute=bucket_mins % 60, second=0, microsecond=0)

    def add(self, token: str, exchange_ts_ms: int, ltp: float, tz_offset_sec: int = 19800) -> Optional[Dict]:
        """
        Add a tick. ltp in rupees. exchange_ts from Angel is often in ms; if in seconds use 0 offset.
        Returns completed candle dict (time, open, high, low, close, volume) when a bar closes.
        """
        if exchange_ts_ms > 1e12:
            ts = datetime.utcfromtimestamp(exchange_ts_ms / 1000.0) + timedelta(seconds=tz_offset_sec)
        else:
            ts = datetime.utcfromtimestamp(exchange_ts_ms) + timedelta(seconds=tz_offset_sec)
        bucket = self._bucket_ts(ts)
        key = token
        if key not in self._bars:
            self._bars[key] = {
                "bucket": bucket,
                "open": ltp, "high": ltp, "low": ltp, "close": ltp,
                "volume": 0.0,
            }
        bar = self._bars[key]
        prev_bucket = bar["bucket"]
        if bucket > prev_bucket:
            completed = {
                "time": prev_bucket,
                "open": bar["open"], "high": bar["high"], "low": bar["low"], "close": bar["close"],
                "volume": bar["volume"],
            }
            bar["bucket"] = bucket
            bar["open"] = bar["high"] = bar["low"] = bar["close"] = ltp
            bar["volume"] = 0.0
            return completed
        bar["high"] = max(bar["high"], ltp)
        bar["low"] = min(bar["low"], ltp)
        bar["close"] = ltp
        return None

    def flush(self, token: str) -> Optional[Dict]:
        """Emit current bar if any (e.g. at end of day)."""
        if token not in self._bars:
            return None
        bar = self._bars[token]
        return {
            "time": bar["bucket"],
            "open": bar["open"], "high": bar["high"], "low": bar["low"], "close": bar["close"],
            "volume": bar["volume"],
        }


@dataclass
class AngelOneStreamConfig:
    api_key: str = ""
    username: str = ""
    password: str = ""
    totp_token: str = ""
    # Or pass session directly (e.g. from Indian Market broker):
    jwt_token: str = ""
    feed_token: str = ""
    client_code: str = ""
    master_cache_dir: str = "data"
    # Override futures symbol token if auto-detect fails
    futures_token: Optional[str] = None
    futures_symbol: Optional[str] = None


class AngelOneSwingStreamer:
    """
    Stream BankNifty futures then option via Angel One WebSocket; feed 5-min candles
    into PaperTrader or MultiSwingPaperTrader. Fetches option history from start of
    day on activation so day-low and phases are correct. Multi-swing mode keeps each
    activation as a separate leg with its own engine while discovery continues.
    """

    def __init__(
        self,
        config: AngelOneStreamConfig,
        paper_trader: Any,
        on_signal: Optional[Callable[[dict], None]] = None,
        stream_recorder: Optional["StreamRecorder"] = None,
    ) -> None:
        if not _HAS_SMARTAPI:
            raise RuntimeError("Install smartapi-python for Angel One streaming")
        self.config = config
        self.paper_trader = paper_trader
        self.on_signal = on_signal
        self.stream_recorder = stream_recorder
        self._master: List[Dict] = []
        self._smart_api: Any = None
        self._jwt_token = config.jwt_token
        self._feed_token = config.feed_token
        self._client_code = config.client_code
        self._ws: Any = None
        self._ws_thread: Optional[threading.Thread] = None
        self._candle_queue: queue.Queue = queue.Queue()
        self._futures_aggregator = CandleAggregator(interval_minutes=5)
        self._option_aggregator = CandleAggregator(interval_minutes=5)
        self._futures_token: Optional[str] = None
        self._futures_expiry: Optional[date] = None
        # Option WebSocket: one or more tokens (multi-swing may subscribe several strikes).
        self._subscribed_option_tokens: Set[str] = set()
        self._token_meta: Dict[str, Tuple[int, str]] = {}
        # Legacy single-leg PaperTrader: last subscribed option token (for queue routing checks).
        self._primary_option_token: Optional[str] = None
        # Per-leg live event bookkeeping (multi-swing); single PaperTrader uses _legacy_active_event.
        self._events_by_leg: Dict[str, Dict[str, Any]] = {}
        self._legacy_active_event: Optional[Dict[str, Any]] = None
        self._event_recorder = EventStateRecorder(base_dir=DEFAULT_EVENTS_DATA_DIR)
        self._seen_option_times: Set[datetime] = set()
        self._running = False
        self._connection_ready = threading.Event()

    @staticmethod
    def _is_multi_swing_trader(trader: Any) -> bool:
        from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader

        return isinstance(trader, MultiSwingPaperTrader)

    @staticmethod
    def _fmt_ts(ts: Optional[datetime]) -> str:
        return ts.isoformat() if isinstance(ts, datetime) else ""

    def _start_event_holding(
        self,
        trade_date: date,
        strike: int,
        side: str,
        swing_time: datetime,
        activation_time: datetime,
        leg_id: Optional[str] = None,
        first_leg_time: Optional[datetime] = None,
    ) -> None:
        base_id = f"{trade_date.isoformat()}_{strike}_{side}_{activation_time.strftime('%H%M%S')}"
        event_id = f"{leg_id}_{base_id}" if leg_id else base_id
        ev: Dict[str, Any] = {
            "leg_id": leg_id,
            "event_id": event_id,
            "trade_date": trade_date,
            "strike": int(strike),
            "option_type": side,
            "swing_time": swing_time,
            "activation_time": activation_time,
            "first_leg_time": self._fmt_ts(first_leg_time) if first_leg_time else "",
            "entry_time": None,
            "entry_price": None,
            "status": "active",
        }
        if leg_id:
            self._events_by_leg[leg_id] = ev
        else:
            self._legacy_active_event = ev
            self._seen_option_times.clear()
        self._event_recorder.append_holding(
            trade_date,
            {
                "event_id": event_id,
                "status": "active",
                "trade_date": trade_date.isoformat(),
                "strike": int(strike),
                "option_type": side,
                "swing_time": self._fmt_ts(swing_time),
                "activation_time": self._fmt_ts(activation_time),
                "last_update_time": self._fmt_ts(activation_time),
                "event_end_time": "",
                "event_end_reason": "",
            },
        )

    @staticmethod
    def _pattern_label_from_setup(st: Any) -> str:
        pt = st.higher_high_pattern_type
        if pt == 1:
            return "SLODR"
        if pt == 2:
            return "SLSTR"
        if pt == 3:
            return "SLSTER"
        return ""

    def _append_event_update(
        self,
        ev: Dict[str, Any],
        ts: datetime,
        st: Any,
        signal: Optional[Dict[str, Any]] = None,
    ) -> None:
        signal_generated = bool(signal)
        if signal:
            if ev.get("entry_time") is None:
                ev["entry_time"] = signal.get("entry_time") or ts
            if ev.get("entry_price") is None:
                try:
                    ep = signal.get("entry_price")
                    ev["entry_price"] = float(ep) if ep not in (None, "") else None
                except Exception:
                    ev["entry_price"] = None
        pattern_label = self._pattern_label_from_setup(st)
        pt = st.higher_high_pattern_type
        self._event_recorder.append_update(
            ev["trade_date"],
            {
                "event_id": ev["event_id"],
                "time": self._fmt_ts(ts),
                "strike": ev["strike"],
                "option_type": ev["option_type"],
                "swing_time": self._fmt_ts(ev["swing_time"]),
                "activation_time": self._fmt_ts(ev["activation_time"]),
                "phase1_protected_low": st.phase1_protected_low,
                "phase1_protected_high": st.phase1_protected_high,
                "phase2_protected": st.protected_open,
                "phase2_close": st.higher_high_first_candle.close if st.higher_high_first_candle else "",
                "pattern_type": pt if pt is not None else "",
                "pattern_label": pattern_label,
                "udp": st.zone_upper,
                "ldp": st.zone_lower,
                "options_setup_active": bool(st.options_setup_active),
                "phase3_active": bool(st.phase3_active),
                "upper_level_reached": bool(st.upper_level_reached),
                "signal_generated": bool(signal_generated),
            },
        )
        self._event_recorder.append_holding(
            ev["trade_date"],
            {
                "event_id": ev["event_id"],
                "status": "active",
                "trade_date": ev["trade_date"].isoformat(),
                "strike": ev["strike"],
                "option_type": ev["option_type"],
                "swing_time": self._fmt_ts(ev["swing_time"]),
                "activation_time": self._fmt_ts(ev["activation_time"]),
                "last_update_time": self._fmt_ts(ts),
                "event_end_time": "",
                "event_end_reason": "",
            },
        )

    def _close_event(self, ev: Dict[str, Any], ts: datetime, reason: str, st: Any) -> None:
        leg_id = ev.get("leg_id")
        self._event_recorder.append_holding(
            ev["trade_date"],
            {
                "event_id": ev["event_id"],
                "status": "closed",
                "trade_date": ev["trade_date"].isoformat(),
                "strike": ev["strike"],
                "option_type": ev["option_type"],
                "swing_time": self._fmt_ts(ev["swing_time"]),
                "activation_time": self._fmt_ts(ev["activation_time"]),
                "last_update_time": self._fmt_ts(ts),
                "event_end_time": self._fmt_ts(ts),
                "event_end_reason": reason,
            },
        )
        exit_price = None
        try:
            if st.phase3_active and st.zone_lower is not None:
                exit_price = float(st.zone_lower)
            elif st.zone_lower is not None:
                exit_price = float(st.zone_lower)
        except Exception:
            exit_price = None

        entry_price = ev.get("entry_price")
        gain_points = ""
        gain_pct = ""
        if entry_price is not None and exit_price is not None:
            try:
                gp = float(exit_price) - float(entry_price)
                gain_points = round(gp, 2)
                gain_pct = round((gp / float(entry_price)) * 100.0, 2) if float(entry_price) != 0 else ""
            except Exception:
                gain_points = ""
                gain_pct = ""

        pattern_label = self._pattern_label_from_setup(st)
        pt = st.higher_high_pattern_type

        self._event_recorder.append_trade(
            ev["trade_date"],
            {
                "event_id": ev["event_id"],
                "swing_time": self._fmt_ts(ev.get("swing_time")),
                "activation_time": self._fmt_ts(ev.get("activation_time")),
                "first_leg_time": ev.get("first_leg_time") or "",
                "strike": ev["strike"],
                "option_type": ev["option_type"],
                "entry_time": self._fmt_ts(ev.get("entry_time")),
                "exit_time": self._fmt_ts(ts),
                "entry_price": "" if entry_price is None else float(entry_price),
                "exit_price": "" if exit_price is None else float(exit_price),
                "gain_points": gain_points,
                "gain_pct": gain_pct,
                "event_exit_reason": reason,
                "event_exit_time": self._fmt_ts(ts),
                "status": "closed",
                "trade_date": ev["trade_date"].isoformat(),
                "last_update_time": self._fmt_ts(ts),
                "event_end_time": self._fmt_ts(ts),
                "event_end_reason": reason,
                "time": self._fmt_ts(ts),
                "phase1_protected_low": st.phase1_protected_low,
                "phase1_protected_high": st.phase1_protected_high,
                "phase2_protected": st.protected_open,
                "phase2_close": st.higher_high_first_candle.close if st.higher_high_first_candle else "",
                "pattern_type": pt if pt is not None else "",
                "pattern_label": pattern_label,
                "udp": st.zone_upper,
                "ldp": st.zone_lower,
                "options_setup_active": bool(st.options_setup_active),
                "phase3_active": bool(st.phase3_active),
                "upper_level_reached": bool(st.upper_level_reached),
                "signal_generated": bool(ev.get("entry_time")),
            },
        )
        if leg_id:
            self._events_by_leg.pop(leg_id, None)
        else:
            self._legacy_active_event = None
            self._primary_option_token = None
            self._seen_option_times.clear()

    def _login(self) -> bool:
        if self._jwt_token and self._feed_token and self._client_code:
            return True
        if not all([self.config.api_key, self.config.username, self.config.password, self.config.totp_token]):
            logger.error("Provide either (jwt_token, feed_token, client_code) or (api_key, username, password, totp_token)")
            return False
        if not pyotp:
            logger.error("pyotp required for login")
            return False
        self._smart_api = SmartConnect(self.config.api_key)
        totp = pyotp.TOTP(self.config.totp_token).now()
        data = self._smart_api.generateSession(
            self.config.username,
            self.config.password,
            totp,
        )
        if not data.get("status"):
            logger.error("Angel One login failed: %s", data)
            return False
        self._jwt_token = data["data"]["jwtToken"]
        self._feed_token = data["data"]["feedToken"]
        self._client_code = data["data"].get("clientcode") or self.config.username
        logger.info("Angel One session created")
        return True

    def _load_master(self) -> bool:
        try:
            self._master = _load_master_script(self.config.master_cache_dir)
            logger.info("Master script loaded: %d instruments", len(self._master))
            return True
        except Exception as e:
            logger.error("Failed to load master script: %s", e)
            return False

    def _resolve_futures_token(self) -> bool:
        if self.config.futures_token:
            self._futures_token = self.config.futures_token
            return True
        trade_date = date.today()
        res = _banknifty_futures_token(self._master, trade_date)
        if res:
            self._futures_token, self.config.futures_symbol = res[0], res[1]
            self._futures_expiry = _parse_expiry_from_symbol(self.config.futures_symbol or "")
            logger.info(
                "BankNifty futures: token=%s symbol=%s expiry=%s",
                self._futures_token,
                self.config.futures_symbol,
                self._futures_expiry,
            )
            return True
        logger.error("Could not find BankNifty futures token in master")
        return False

    def _on_ws_open(self, wsapp: Any) -> None:
        logger.info("WebSocket opened")
        self._connection_ready.set()
        # Subscribe to futures
        if self._futures_token:
            cid = f"fut_{int(time.time())}"
            token_list = [{"exchangeType": SmartWebSocketV2.NSE_FO, "tokens": [self._futures_token]}]
            try:
                self._ws.subscribe(cid, SmartWebSocketV2.LTP_MODE, token_list)
                logger.info("Subscribed to BankNifty futures")
            except Exception as e:
                logger.error("Subscribe futures failed: %s", e)

    def _on_ws_data(self, wsapp: Any, data: dict) -> None:
        try:
            token = data.get("token", "")
            ltp_raw = data.get("last_traded_price", 0)
            ltp = float(ltp_raw) / 100.0  # Angel One: price in paise
            exchange_ts = data.get("exchange_timestamp", 0) or int(time.time() * 1000)
            if not token or ltp <= 0:
                return
            agg = self._futures_aggregator if token == self._futures_token else self._option_aggregator
            completed = agg.add(token, exchange_ts, ltp)
            if completed:
                if token == self._futures_token:
                    self._candle_queue.put(("futures", completed))
                else:
                    self._candle_queue.put(("option", completed))
        except Exception as e:
            logger.exception("on_ws_data: %s", e)

    def _on_ws_error(self, err_type: str, err_msg: str) -> None:
        logger.error("WebSocket error %s: %s", err_type, err_msg)

    def _on_ws_close(self, wsapp: Any) -> None:
        logger.warning("WebSocket closed")

    def _start_websocket(self) -> None:
        self._ws = SmartWebSocketV2(
            auth_token=self._jwt_token,
            api_key=self.config.api_key,
            client_code=self._client_code,
            feed_token=self._feed_token,
            max_retry_attempt=3,
            retry_strategy=1,
            retry_delay=5,
            retry_multiplier=2,
            retry_duration=60,
        )
        self._ws.on_open = self._on_ws_open
        self._ws.on_data = self._on_ws_data
        self._ws.on_error = self._on_ws_error
        self._ws.on_close = self._on_ws_close

        def run_ws() -> None:
            try:
                self._ws.connect()
            except Exception as e:
                logger.error("WebSocket connect failed: %s", e)

        self._ws_thread = threading.Thread(target=run_ws, daemon=True)
        self._ws_thread.start()
        logger.info("WebSocket thread started")

    def _fetch_option_history(self, strike: int, option_type: str, from_time: datetime, to_time: datetime) -> List[Dict]:
        """Fetch 5-min candles for option from REST (from_time to to_time)."""
        expiry = self._futures_expiry or from_time.date()
        res = _option_token(self._master, strike, option_type, expiry)
        if not res:
            logger.error("Option token not found for %s %s %s", strike, option_type, from_time.date())
            return []
        token, _ = res
        if not self._smart_api:
            logger.error("No SmartConnect session for historical API")
            return []
        from_date_str = from_time.strftime("%Y-%m-%d 09:15")
        to_date_str = to_time.strftime("%Y-%m-%d %H:%M")
        if from_date_str >= to_date_str:
            to_time = from_time + timedelta(minutes=5)
            to_date_str = to_time.strftime("%Y-%m-%d %H:%M")
        params = {
            "exchange": "NFO",
            "symboltoken": token,
            "interval": "FIVE_MINUTE",
            "fromdate": from_date_str,
            "todate": to_date_str,
        }
        try:
            resp = self._smart_api.getCandleData(params)
            if not resp.get("status") or not resp.get("data"):
                logger.warning("getCandleData no data: %s", resp)
                return []
            candles = []
            for row in resp["data"]:
                # Angel One: [ "2023-11-16T09:15:00+05:30", open, high, low, close, volume ]
                raw_ts = row[0]
                if isinstance(raw_ts, str):
                    try:
                        dt = datetime.strptime(raw_ts[:19], "%Y-%m-%dT%H:%M:%S")
                    except ValueError:
                        try:
                            dt = datetime.strptime(raw_ts[:16], "%Y-%m-%d %H:%M")
                        except ValueError:
                            dt = datetime.strptime(raw_ts[:10], "%Y-%m-%d")
                else:
                    dt = datetime.utcfromtimestamp(raw_ts / 1000.0) + timedelta(seconds=19800)
                o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                v = float(row[5]) if len(row) > 5 else 0.0
                candles.append({"time": dt, "open": o, "high": h, "low": l, "close": c, "volume": v})
            return candles
        except Exception as e:
            logger.exception("getCandleData failed: %s", e)
            return []

    def _subscribe_option(self, strike: int, option_type: str) -> Optional[str]:
        """
        Subscribe to option LTP if not already. Returns WebSocket token string, or None on failure.
        """
        expiry = self._futures_expiry or date.today()
        res = _option_token(self._master, strike, option_type, expiry)
        if not res:
            return None
        opt_tok = str(res[0])
        self._token_meta[opt_tok] = (int(strike), str(option_type).upper())
        if opt_tok in self._subscribed_option_tokens:
            logger.info("Option %s %s already subscribed token=%s", strike, option_type, opt_tok)
            return opt_tok
        if not self._ws or not self._connection_ready.is_set():
            return None
        cid = f"opt_{opt_tok}_{int(time.time())}"
        token_list = [{"exchangeType": SmartWebSocketV2.NSE_FO, "tokens": [opt_tok]}]
        try:
            self._ws.subscribe(cid, SmartWebSocketV2.LTP_MODE, token_list)
            self._subscribed_option_tokens.add(opt_tok)
            logger.info("Subscribed to option %s %s token=%s", strike, option_type, opt_tok)
            return opt_tok
        except Exception as e:
            logger.error("Subscribe option failed: %s", e)
            return None

    def run(self, timeout_sec: Optional[float] = None) -> None:
        """
        Login, load master, resolve futures token, start WebSocket, then consume
        candle queue and feed PaperTrader. On activation, fetch option history
        from 9:15 and subscribe to option stream.
        """
        if not self._login() or not self._load_master() or not self._resolve_futures_token():
            return
        self._running = True
        self._start_websocket()
        self._connection_ready.wait(timeout=15)
        if not self._connection_ready.is_set():
            logger.error("WebSocket did not become ready")
            return
        multi = self._is_multi_swing_trader(self.paper_trader)
        deadline = (time.time() + timeout_sec) if timeout_sec else None
        while self._running:
            try:
                remaining = (deadline - time.time()) if deadline else None
                if remaining is not None and remaining <= 0:
                    break
                try:
                    item = self._candle_queue.get(timeout=min(1.0, remaining or 1.0))
                except queue.Empty:
                    continue
                if item[0] == "futures":
                    kind, candle = item[0], item[1]
                    opt_tok: Optional[str] = None
                else:
                    kind, candle, opt_tok = item[0], item[1], str(item[2])
                ts = candle["time"]
                if isinstance(ts, str):
                    ts = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S") if "T" in ts else datetime.strptime(ts[:16], "%Y-%m-%d %H:%M")
                o, h, l, c = candle["open"], candle["high"], candle["low"], candle["close"]
                vol = candle.get("volume", 0.0)
                duplicate_option_bar = kind == "option" and (not multi) and ts in self._seen_option_times
                if self.stream_recorder:
                    if kind == "futures":
                        self.stream_recorder.write_futures_candle(ts, o, h, l, c, vol)
                    elif kind == "option" and not duplicate_option_bar:
                        if multi and opt_tok:
                            meta = self._token_meta.get(opt_tok)
                            if meta:
                                sk, sd = meta
                                self.stream_recorder.write_option_candle(ts, int(sk), sd, o, h, l, c, vol)
                        elif not multi:
                            st = getattr(self.paper_trader.engine.setup, "selected_strike", None)
                            side = getattr(self.paper_trader.engine.setup, "active_side", "") or ""
                            if st is not None and side:
                                self.stream_recorder.write_option_candle(ts, int(st), side, o, h, l, c, vol)
                if kind == "futures":
                    if multi:
                        ev, new_leg_id = self.paper_trader.on_futures_candle(ts, o, h, l, c, vol)
                        if ev and getattr(ev, "kind", None) in ("seller_activated", "buyer_activated"):
                            strike = getattr(ev, "strike", None)
                            side = "CE" if getattr(ev, "kind", None) == "seller_activated" else "PE"
                            swing_time = getattr(ev, "swing_time", None)
                            first_leg_time = getattr(ev, "first_leg_time", None)
                            if strike and side and swing_time and new_leg_id:
                                self._start_event_holding(
                                    trade_date=ts.date(),
                                    strike=int(strike),
                                    side=side,
                                    swing_time=swing_time,
                                    activation_time=ts,
                                    leg_id=new_leg_id,
                                    first_leg_time=first_leg_time if isinstance(first_leg_time, datetime) else None,
                                )
                                from_dt = datetime.combine(ts.date(), dt_time(9, 15))
                                to_dt = ts
                                hist = self._fetch_option_history(strike, side, from_dt, to_dt)
                                evd = self._events_by_leg.get(new_leg_id)
                                for ch in hist:
                                    if new_leg_id not in self._events_by_leg:
                                        break
                                    t = ch["time"]
                                    if isinstance(t, str):
                                        t = datetime.strptime(t[:19], "%Y-%m-%dT%H:%M:%S") if "T" in t else datetime.strptime(t[:16], "%Y-%m-%d %H:%M")
                                    if self.stream_recorder:
                                        self.stream_recorder.write_option_candle(
                                            t, strike, side,
                                            ch["open"], ch["high"], ch["low"], ch["close"], ch.get("volume", 0.0),
                                        )
                                    sig = self.paper_trader.feed_option_candle_to_leg(
                                        new_leg_id,
                                        t,
                                        ch["open"], ch["high"], ch["low"], ch["close"], ch.get("volume", 0.0),
                                    )
                                    keeper = self.paper_trader.get_leg(new_leg_id)
                                    st = keeper.engine.setup if keeper else self.paper_trader.discovery.setup
                                    if evd and new_leg_id in self._events_by_leg:
                                        self._append_event_update(evd, t, st, signal=sig)
                                    if sig and self.on_signal:
                                        self.on_signal(sig)
                                    if keeper and keeper.status != "active":
                                        evd2 = self._events_by_leg.get(new_leg_id)
                                        if evd2:
                                            self._close_event(evd2, t, "engine_reset", keeper.engine.setup)
                                self._subscribe_option(strike, side)
                            elif strike and side and swing_time and not new_leg_id:
                                logger.warning("Activation fired but no leg spawned (e.g. max_open_legs)")
                    else:
                        ev = self.paper_trader.on_futures_candle(ts, o, h, l, c, vol)
                        if (
                            ev
                            and getattr(ev, "kind", None) in ("seller_activated", "buyer_activated")
                            and self._legacy_active_event is None
                        ):
                            strike = getattr(ev, "strike", None)
                            side = "CE" if getattr(ev, "kind", None) == "seller_activated" else "PE"
                            swing_time = getattr(ev, "swing_time", None)
                            first_leg_time = getattr(ev, "first_leg_time", None)
                            if strike and side and swing_time:
                                self._start_event_holding(
                                    trade_date=ts.date(),
                                    strike=int(strike),
                                    side=side,
                                    swing_time=swing_time,
                                    activation_time=ts,
                                    leg_id=None,
                                    first_leg_time=first_leg_time if isinstance(first_leg_time, datetime) else None,
                                )
                                from_dt = datetime.combine(ts.date(), dt_time(9, 15))
                                to_dt = ts
                                hist = self._fetch_option_history(strike, side, from_dt, to_dt)
                                lev = self._legacy_active_event
                                for ch in hist:
                                    t = ch["time"]
                                    if isinstance(t, str):
                                        t = datetime.strptime(t[:19], "%Y-%m-%dT%H:%M:%S") if "T" in t else datetime.strptime(t[:16], "%Y-%m-%d %H:%M")
                                    if self.stream_recorder:
                                        self.stream_recorder.write_option_candle(
                                            t, strike, side,
                                            ch["open"], ch["high"], ch["low"], ch["close"], ch.get("volume", 0.0),
                                        )
                                    self._seen_option_times.add(t)
                                    sig = self.paper_trader.on_option_candle(
                                        t, ch["open"], ch["high"], ch["low"], ch["close"], ch.get("volume", 0.0),
                                    )
                                    st = self.paper_trader.engine.setup
                                    if lev:
                                        self._append_event_update(lev, t, st, signal=sig)
                                    if sig and self.on_signal:
                                        self.on_signal(sig)
                                tok = self._subscribe_option(strike, side)
                                if tok:
                                    self._primary_option_token = tok
                elif kind == "option":
                    if opt_tok is None or opt_tok not in self._subscribed_option_tokens:
                        continue
                    if multi:
                        meta = self._token_meta.get(opt_tok)
                        if not meta:
                            continue
                        strike, side = meta
                        results = self.paper_trader.on_option_candle_for_strike(ts, int(strike), side, o, h, l, c, vol)
                        for leg_id, sig in results:
                            evd = self._events_by_leg.get(leg_id)
                            keeper = self.paper_trader.get_leg(leg_id)
                            if not evd or not keeper:
                                continue
                            st = keeper.engine.setup
                            self._append_event_update(evd, ts, st, signal=sig)
                            if sig and self.on_signal:
                                self.on_signal(sig)
                            if keeper.status != "active" or st.active_side is None:
                                self._close_event(evd, ts, "engine_reset", st)
                    else:
                        if self._primary_option_token and opt_tok != self._primary_option_token:
                            continue
                        if not self._legacy_active_event:
                            continue
                        if duplicate_option_bar:
                            continue
                        self._seen_option_times.add(ts)
                        sig = self.paper_trader.on_option_candle(ts, o, h, l, c, vol)
                        lev = self._legacy_active_event
                        st = self.paper_trader.engine.setup
                        if lev:
                            self._append_event_update(lev, ts, st, signal=sig)
                        if sig and self.on_signal:
                            self.on_signal(sig)
                        if st.active_side is None and lev:
                            self._close_event(lev, ts, "engine_reset", st)
            except Exception as e:
                logger.exception("Stream loop: %s", e)
        self._running = False
        if self._ws:
            self._ws.close_connection()
        if self.stream_recorder:
            self.stream_recorder.close()
        logger.info("Angel One stream stopped")

    def stop(self) -> None:
        self._running = False


def run_angel_one_paper(
    config: AngelOneStreamConfig,
    on_signal: Optional[Callable[[dict], None]] = None,
) -> None:
    """
    Convenience: create MultiSwingPaperTrader (paper mode) and run Angel One stream.
    Each activation spawns an independent leg; discovery resets so further swings can
    arm while earlier legs keep their own engine/state. Pass on_signal for each BUY.
    """
    from swing_reversal_system.live.paper_trader import PaperTraderConfig
    from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
    from swing_reversal_system.backtest.providers import NoopBrokerDataProvider

    pt_config = PaperTraderConfig(broker="dhan", mode="paper")
    trader = MultiSwingPaperTrader(config=pt_config, broker_provider=NoopBrokerDataProvider())
    streamer = AngelOneSwingStreamer(config=config, paper_trader=trader, on_signal=on_signal)
    streamer.run()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    import os
    cfg = AngelOneStreamConfig(
        api_key=os.environ.get("ANGEL_API_KEY", ""),
        username=os.environ.get("ANGEL_USERNAME", ""),
        password=os.environ.get("ANGEL_PASSWORD", ""),
        totp_token=os.environ.get("ANGEL_TOTP_TOKEN", ""),
    )
    if not cfg.api_key:
        print("Set ANGEL_API_KEY, ANGEL_USERNAME, ANGEL_PASSWORD, ANGEL_TOTP_TOKEN")
    else:
        def on_buy(sig: dict) -> None:
            print("BUY signal:", sig.get("entry_time"), sig.get("strike"), sig.get("active_side"), sig.get("entry_price"))
        run_angel_one_paper(cfg, on_signal=on_buy)
