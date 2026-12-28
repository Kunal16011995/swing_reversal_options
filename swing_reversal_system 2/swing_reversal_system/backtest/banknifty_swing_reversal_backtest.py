#!/usr/bin/env python3
"""
BankNifty swing reversal backtest runner.

Usage (example):

    from datetime import date
    from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import (
        BacktestConfig,
        run_backtest,
    )

    cfg = BacktestConfig(
        start_date=date(2021, 2, 1),
        end_date=date(2026, 2, 28),
        broker="dhan",
        instrument="BANKNIFTY",
    )
    run_backtest(cfg)

This module focuses on:
- scanning BankNifty futures for activations using the swing reversal engine
- writing CSV rows with the agreed schema:
  index, swing_time, activation_time, strike, option_type,
  phase1_*, phase2_*, phase3_*, event_exit_reason, event_exit_time, ...

Phase calculations that require options data (from Dhan) are wired via a
`BrokerDataProvider` abstraction so we can plug in live download logic later.

**Setup1:** each futures activation yields **two** CSV rows with ``phase2_pattern_chart`` ``5m`` and ``15m``;
Phase2 structure is detected only on that chart (no fallback or cross-upgrade between them).

Setup3 config (``BACKTEST_CONFIG_SETUP3``) sets ``simple_ldp_udp=True``: futures-only path
entry at LDP / target UDP / SL session low (CE) or session high at entry (PE); no phase1–3
option-engine walk. Other setups keep the full phase pipeline unless you set the flag.

CLI (from repo root): ``python3 swing_reversal_system/backtest/banknifty_swing_reversal_backtest.py setup3``
uses Breeze if ``BREEZE_SESSION_TOKEN`` is set (repo-root ``.env`` is loaded automatically; export overrides).
Append ``noop`` to skip Breeze and use only
local option CSVs; Setup3 output is then written to ``*_setup3_noop.csv``.

After each run, ``run_backtest`` writes ``<output_stem>_completed_trades.csv`` (target/SL exits
only) next to the main CSV. Set env ``SWING_BACKTEST_COMPARE_COMPLETED`` to the path of a baseline
completed-trades file to print a key-based diff (``swing_time``, ``activation_time``, ``strike``,
``option_type``) on stdout.
"""

from __future__ import annotations

import calendar
import csv
import logging
import math
import os
import sys
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Iterable, List, Optional, Tuple

import pandas as pd

# Ensure repo root is on sys.path so that `swing_reversal_system` is importable.
# File layout: <repo_root>/swing_reversal_system/backtest/banknifty_....py
# Also: <repo_root>/options_strategy/swing_reversal_system/backtest/...
_here = os.path.abspath(__file__)
repo_root = os.path.dirname(os.path.dirname(os.path.dirname(_here)))
if os.path.basename(repo_root) == "options_strategy":
    repo_root = os.path.dirname(repo_root)
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

# Running as `python .../backtest/banknifty_....py` puts this directory on sys.path.
# breeze_connect does `import config` and would wrongly load backtest/config.py.
_backtest_dir = os.path.dirname(_here)
while _backtest_dir in sys.path:
    sys.path.remove(_backtest_dir)

# Use the unified SwingReversalEngine for both futures and options.
from swing_reversal_system.strategy import Candle, SwingReversalEngine
from swing_reversal_system.strategy import phase3 as phase3_mod
from swing_reversal_system.strategy import price_levels
from swing_reversal_system.strategy import setup_for_regime
from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import (
    load_option_data,
    _expiry_token_for_date,
)
from swing_reversal_system.backtest.config import (
    BacktestConfig,
    BACKTEST_CONFIG,
    BACKTEST_CONFIG_RH,
    BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG,
    BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG_BREEZE,
    BACKTEST_CONFIG_SETUP1_LONG,
    BACKTEST_CONFIG_SETUP1_LONG_PARAMETER_OFF,
    BACKTEST_CONFIG_SETUP1_PARAMETER_OFF,
    BACKTEST_CONFIG_SETUP3,
)
from swing_reversal_system.backtest.providers import (
    BrokerDataProvider,
    NoopBrokerDataProvider,
    BreezeBrokerDataProvider,
    DhanBrokerDataProvider,
)
from swing_reversal_system.backtest.export_banknifty_completed_trades import (
    print_completed_trades_comparison,
    summarize_completed_trades,
    write_banknifty_completed_trades,
)

BACKTEST_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "backtests",
)

HIST_FUTURES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "historical",
    "futures",
)


# Module-level logger for long backtest runs. Logs go to a file under
# `data/backtests/` so we can inspect progress and stuck points.
logger = logging.getLogger("swing_reversal_backtest")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    os.makedirs(BACKTEST_DIR, exist_ok=True)
    log_path = os.path.join(BACKTEST_DIR, "banknifty_swing_reversal_backtest.log")
    file_handler = logging.FileHandler(log_path, mode="a", encoding="utf-8")
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    # Phase3 / Setup2 manipulation logs (swing_reversal_system.strategy.*)
    _strategy_pkg_logger = logging.getLogger("swing_reversal_system.strategy")
    _strategy_pkg_logger.setLevel(logging.INFO)
    if not _strategy_pkg_logger.handlers:
        _strategy_pkg_logger.addHandler(file_handler)

OPTIONS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "historical",
    "options",
)


def _load_futures_df(path: str) -> pd.DataFrame:
    """Load BankNifty futures. Uses Postgres 1m store if available (resampled to 5m), else CSV."""
    try:
        from swing_reversal_system.data.postgres_store import (
            postgres_is_available,
            read_futures,
        )
        if postgres_is_available():
            df = read_futures("BANKNIFTY", timeframe="5min")
            if df is not None and not df.empty:
                # Normalise timestamps to IST-naive so the engine's intraday
                # rules (9:15/9:20 windows) operate on the expected clock.
                if "timestamp" in df.columns:
                    ts = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
                    ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
                    df = df.copy()
                    df["timestamp"] = ts
                return df.sort_values("timestamp").reset_index(drop=True)
    except Exception:
        pass
    if not os.path.exists(path):
        raise FileNotFoundError(f"Futures file not found: {path}")
    from swing_reversal_system.data.futures_csv_loader import load_futures_ohlc_csv

    df, report = load_futures_ohlc_csv(
        path,
        tz="Asia/Kolkata",
        expected_freq="5min",
        keep_timezone_aware=False,  # engine uses IST-naive timestamps for intraday rules
        duplicate_policy="aggregate",
        validate=True,
    )
    if report.missing_bars_in_session or report.duplicate_timestamps or report.ohlc_violations:
        logger.info(
            "Futures CSV validation: rows_in=%s rows_out=%s dupes=%s missing=%s ohlc_violations=%s",
            report.rows_in,
            report.rows_out,
            report.duplicate_timestamps,
            report.missing_bars_in_session,
            report.ohlc_violations,
        )
    return df.sort_values("timestamp").reset_index(drop=True)


def _iter_days(df: pd.DataFrame) -> Iterable[Tuple[date, pd.DataFrame]]:
    """Yield (trade_date, intraday_df) for each session in the range."""
    if df.empty:
        return
    df = df.copy()
    df["trade_date"] = df["timestamp"].dt.date
    for d, day_df in df.groupby("trade_date"):
        yield d, day_df.reset_index(drop=True)


def _default_futures_file() -> str:
    """
    Resolve the futures CSV. Prefer options_strategy copy when it exists so that
    runs from this folder use the same data as BacktestV2; otherwise use local.
    """
    opt_root = os.path.join(repo_root, "options_strategy", "swing_reversal_system")
    fallback = os.path.join(
        opt_root,
        "data",
        "historical",
        "futures",
        "BANKNIFTY_FUTURES.csv",
    )
    if os.path.exists(fallback):
        return fallback
    local_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidate = os.path.join(
        local_root,
        "data",
        "historical",
        "futures",
        "BANKNIFTY_FUTURES.csv",
    )
    if os.path.exists(candidate):
        return candidate
    # No file yet: prefer local path so broker fetch can create it.
    return candidate


def _postgres_futures_nonempty() -> bool:
    try:
        from swing_reversal_system.data.postgres_store import (
            postgres_is_available,
            read_futures,
        )

        if postgres_is_available():
            df = read_futures("BANKNIFTY", timeframe="5min")
            return df is not None and not df.empty
    except Exception:
        pass
    return False


def _missing_business_days_in_range(
    existing: pd.DataFrame, start: date, end: date
) -> List[date]:
    have: set = set()
    if not existing.empty and "timestamp" in existing.columns:
        ts = pd.to_datetime(existing["timestamp"], errors="coerce")
        have = set(ts.dt.date.dropna().unique())
    missing: List[date] = []
    for b in pd.bdate_range(start, end):
        d0 = b.date()
        if d0 not in have:
            missing.append(d0)
    return missing


def _futures_df_to_ist_naive(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    ts = pd.to_datetime(out["timestamp"], errors="coerce")
    if getattr(ts.dt, "tz", None) is not None:
        out["timestamp"] = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    else:
        out["timestamp"] = ts
    return out


def _merge_futures_frames(existing: pd.DataFrame, fetched: pd.DataFrame) -> pd.DataFrame:
    fetched = _futures_df_to_ist_naive(fetched)
    if existing.empty:
        return fetched.sort_values("timestamp").reset_index(drop=True)
    if fetched.empty:
        return existing.sort_values("timestamp").reset_index(drop=True)
    combined = pd.concat([existing, fetched], ignore_index=True)
    combined = combined.drop_duplicates(subset=["timestamp"], keep="last")
    return combined.sort_values("timestamp").reset_index(drop=True)


def _write_futures_csv_atomic(path: str, df: pd.DataFrame) -> None:
    """Persist 5m futures using a `time` column (+0530) compatible with combined CSVs."""
    df = df.sort_values("timestamp").reset_index(drop=True)
    ts = pd.to_datetime(df["timestamp"], errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        ts = ts.dt.tz_localize("Asia/Kolkata")
    else:
        ts = ts.dt.tz_convert("Asia/Kolkata")
    out = pd.DataFrame(
        {
            "time": ts.map(lambda t: t.strftime("%Y-%m-%dT%H:%M:%S") + "+0530"),
            "open": df["open"],
            "high": df["high"],
            "low": df["low"],
            "close": df["close"],
        }
    )
    if "volume" in df.columns:
        out["volume"] = df["volume"]
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    out.to_csv(tmp, index=False)
    os.replace(tmp, path)


def _ensure_futures_csv_for_range(
    futures_file: str,
    start: date,
    end: date,
    broker_provider: BrokerDataProvider,
    fetch_missing_futures: bool,
) -> None:
    if not fetch_missing_futures:
        return
    if _postgres_futures_nonempty():
        logger.info("Postgres has BANKNIFTY futures; skipping CSV download.")
        return
    existing = pd.DataFrame()
    if os.path.isfile(futures_file) and os.path.getsize(futures_file) > 0:
        from swing_reversal_system.data.futures_csv_loader import load_futures_ohlc_csv

        existing, _ = load_futures_ohlc_csv(
            futures_file,
            tz="Asia/Kolkata",
            expected_freq="5min",
            keep_timezone_aware=False,
            validate=False,
        )
    missing = _missing_business_days_in_range(existing, start, end)
    if not missing:
        logger.info(
            "Futures CSV already covers business days in %s–%s.",
            start,
            end,
        )
        return
    m0, m1 = min(missing), max(missing)
    start_dt = datetime.combine(m0, time(9, 15))
    end_dt = datetime.combine(m1, time(15, 29))
    logger.info(
        "Fetching missing futures for %d business day(s) via broker (~%s .. %s).",
        len(missing),
        m0,
        m1,
    )
    fetched = broker_provider.get_futures_ohlc(start_dt, end_dt)
    if fetched is None or fetched.empty:
        logger.warning(
            "Broker returned no futures data for the missing range. "
            "Use broker=dhan with DHAN_ACCESS_TOKEN, or place a CSV at %s.",
            futures_file,
        )
        return
    merged = _merge_futures_frames(existing, fetched)
    _write_futures_csv_atomic(futures_file, merged)
    logger.info("Merged futures CSV written: %d rows -> %s", len(merged), futures_file)


def _lookup_futures_swing_extreme(
    swing_time: datetime,
    futures_day_df: pd.DataFrame,
    side: str,
) -> Optional[float]:
    """
    Return the swing candle **extreme** of the futures 5m bar whose timestamp matches
    ``swing_time`` (naive IST wall clock, same as the engine).

    - For **PE** (down move, anchored on day-high candle): use the swing candle **HIGH**
      and consider breach as a rally above that high.
    - For **CE** (up move, anchored on day-low candle): use the swing candle **LOW**
      and consider breach as a selloff below that low.
    """
    st = _naive(swing_time)
    if st is None or futures_day_df is None or futures_day_df.empty:
        return None
    for _, row in futures_day_df.iterrows():
        ts = row["timestamp"]
        if hasattr(ts, "to_pydatetime"):
            ts_dt = ts.to_pydatetime()
        else:
            ts_dt = pd.to_datetime(ts).to_pydatetime()
        if _naive(ts_dt) == st:
            if side == "PE":
                return float(row["high"])
            return float(row["low"])
    return None


def _first_futures_swing_extreme_breach_time(
    futures_day_df: pd.DataFrame,
    activation_time: datetime,
    until_time: datetime,
    swing_extreme: float,
    side: str,
) -> Optional[datetime]:
    """
    First 5m futures bar in [activation_time, until_time] that breaks the swing candle extreme:

    - **PE** (down move): ``high > swing_high`` (rally above the swing/day-high candle's high).
    - **CE** (up move): ``low < swing_low`` (sell-off below the swing/day-low candle's low).
    """
    act = _naive(activation_time)
    ut = _naive(until_time)
    if act is None or ut is None or futures_day_df is None or futures_day_df.empty:
        return None
    for _, row in futures_day_df.iterrows():
        ts = row["timestamp"]
        if hasattr(ts, "to_pydatetime"):
            ft = ts.to_pydatetime()
        else:
            ft = pd.to_datetime(ts).to_pydatetime()
        ft = _naive(ft)
        if ft is None or ft < act or ft > ut:
            continue
        hi = float(row["high"])
        lo = float(row["low"])
        if side == "PE" and hi > swing_extreme:
            return ft
        if side == "CE" and lo < swing_extreme:
            return ft
    return None


def _seed_futures_915_through_925_for_first_15m_odr_str(
    engine: SwingReversalEngine,
    futures_day_df: pd.DataFrame,
    trade_date: date,
) -> None:
    """
    Load 9:15 / 9:20 / 9:25 futures 5m bars into ``engine.futures_candles`` and run
    ``maybe_record_futures_first_15m_odr_str`` so the **09:25** futures ODR/STR freeze exists
    during option-only replay in ``_analyze_activation_with_options`` (the main scan does not
    use this path).
    """
    if not getattr(engine.rules, "setup1_odr_str_from_first_15m_at_925", False):
        return
    if futures_day_df is None or futures_day_df.empty:
        return
    want_mins = (15, 20, 25)
    day = futures_day_df.sort_values("timestamp").reset_index(drop=True)
    for _, row in day.iterrows():
        ts = row["timestamp"]
        if hasattr(ts, "to_pydatetime"):
            t = ts.to_pydatetime()
        else:
            t = pd.to_datetime(ts).to_pydatetime()
        t = _naive(t)
        if t is None or t.date() != trade_date:
            continue
        if t.hour != 9 or t.minute not in want_mins:
            continue
        engine.futures_candles.append(
            Candle(
                time=t,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row.get("volume", 0.0)),
            )
        )
    if engine.futures_candles:
        engine.maybe_record_futures_first_15m_odr_str(engine.futures_candles[-1])


def _extreme_time_till_event_exit(
    futures_day_df: pd.DataFrame,
    event_exit_time: datetime,
    next_expected_direction: Optional[str],
) -> Optional[datetime]:
    """
    Pick the futures extreme time from session start (09:15) to event_exit_time.

    - next_expected_direction == "up"   -> use day LOW time (seed next CE/seller leg)
    - next_expected_direction == "down" -> use day HIGH time (seed next PE/buyer leg)
    - None / other -> return None (caller uses plain session open 09:15 for lookback)
    """
    if (
        futures_day_df is None
        or futures_day_df.empty
        or event_exit_time is None
        or next_expected_direction not in ("up", "down")
    ):
        return None

    ev = _naive(event_exit_time)
    if ev is None:
        return None
    day_start = datetime.combine(ev.date(), time(9, 15))

    work = futures_day_df.copy()
    ts = pd.to_datetime(work["timestamp"], errors="coerce")
    work = work.assign(_ts=ts)
    work = work[(work["_ts"] >= day_start) & (work["_ts"] <= ev)]
    if work.empty:
        return None

    if next_expected_direction == "up":
        # Seed from the day low till event exit.
        idx = work["low"].idxmin()
    else:
        # Seed from the day high till event exit.
        idx = work["high"].idxmax()
    tsv = work.loc[idx, "_ts"]
    if pd.isna(tsv):
        return None
    return tsv.to_pydatetime() if hasattr(tsv, "to_pydatetime") else pd.to_datetime(tsv).to_pydatetime()


def _derive_udp_ldp(
    phase2_close: float,
    ref_date: Optional[datetime] = None,
    setup_name: str = "setup1",
) -> Tuple[float, float]:
    """
    Compute UDP/LDP from the phase2_close using centralised price_levels.
    ``setup_name`` should match the backtest regime (setup1/setup2/setup3).
    When omitted, ref_date + env fallbacks apply inside price_levels.
    """
    udp = price_levels.udp_from_pattern_close(phase2_close, ref_date, setup_name=setup_name)
    ldp = price_levels.ldp_from_pattern_close(phase2_close, ref_date, setup_name=setup_name)
    return udp, ldp


def _dedupe_rows(rows: List[dict]) -> List[dict]:
    """
    Remove obvious duplicates that represent the *same* options position.

    We consider two rows duplicates iff, for the same day, they have:
      - same strike and option_type
      - same phase2_pattern_chart (when present — separates Setup1 5m vs 15m legs)
      - same phase2_protected, phase2_close, pattern_type, phase2_status
      - same event_exit_time

    In that case we keep the earliest activation (first row in time order)
    and drop the rest. This preserves genuinely distinct trades (different
    exits, strikes, or sides) while avoiding double-counting the same move.
    """
    seen_keys = set()
    deduped: List[dict] = []

    for row in rows:
        swing_ts = row.get("swing_time") or ""
        day = swing_ts.split("T", 1)[0] if swing_ts else ""
        key = (
            day,
            row.get("strike"),
            row.get("option_type"),
            row.get("phase2_pattern_chart"),
            row.get("phase2_protected"),
            row.get("phase2_close"),
            row.get("pattern_type"),
            row.get("phase2_status"),
            row.get("event_exit_time"),
            row.get("event_exit_reason"),
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(row)

    # Re-number indices to stay sequential and 1-based.
    for i, r in enumerate(deduped, start=1):
        r["index"] = i
    return deduped


def _parse_row_iso_datetime(val) -> Optional[datetime]:
    """Parse CSV/row ISO timestamp to naive datetime, or None if missing."""
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = pd.to_datetime(s).to_pydatetime()
    except (ValueError, TypeError):
        return None
    return _naive(dt)


def _dedupe_overlapping_trade_rows(rows: List[dict]) -> List[dict]:
    """
    Drop later rows whose **trade** ``entry_time`` falls inside an earlier kept row's
    open interval ``[entry_time, exit_time]`` (inclusive on both ends).

    Uses ``exit_time`` when present; otherwise ``event_exit_time`` closes the window.
    Rows without ``entry_time`` are always kept (no trade interval to test).

    Processing order is the existing row list order (first row wins).
    """
    kept: List[dict] = []
    for row in rows:
        ent = _parse_row_iso_datetime(row.get("entry_time"))
        if ent is None:
            kept.append(row)
            continue
        drop = False
        for prev in kept:
            p_ent = _parse_row_iso_datetime(prev.get("entry_time"))
            if p_ent is None:
                continue
            p_ext = _parse_row_iso_datetime(prev.get("exit_time")) or _parse_row_iso_datetime(
                prev.get("event_exit_time")
            )
            if p_ext is None:
                continue
            if p_ent <= ent <= p_ext:
                drop = True
                break
        if not drop:
            kept.append(row)
    for i, r in enumerate(kept, start=1):
        r["index"] = i
    return kept


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    """Return a timezone-naive copy of dt for comparison (or dt if already naive)."""
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) else dt


def _is_last_wednesday_of_month(d: date) -> bool:
    """True if ``d`` is the last Wednesday on the calendar month (date.weekday() Monday=0)."""
    _, last_dom = calendar.monthrange(d.year, d.month)
    probe = date(d.year, d.month, last_dom)
    while probe.weekday() != 2:
        probe -= timedelta(days=1)
    return d == probe


def _setup_rules_for_regime(
    setup_name: str,
    *,
    min_move_points: float = 100.0,
    swing_lookback_candles: Optional[int] = None,
    phase3_enable_reverse_hammer_trigger: bool = False,
    phase3_use_15min_close_for_levels: Optional[bool] = None,
    phase3_parameter_wick_cross_without_close: Optional[bool] = None,
    setup1_futures_move_detector: Optional[str] = None,
    setup1_odr_str_from_first_15m_at_925: Optional[bool] = None,
    setup1_futures_require_higher_high_leg: Optional[bool] = None,
    setup1_phase2_pattern_source: Optional[str] = None,
):
    kwargs: dict = {"min_move_points": min_move_points}
    if swing_lookback_candles is not None:
        kwargs["swing_lookback_candles"] = swing_lookback_candles
    if phase3_enable_reverse_hammer_trigger:
        kwargs["phase3_enable_reverse_hammer_trigger"] = True
    if phase3_use_15min_close_for_levels is not None:
        kwargs["phase3_use_15min_close_for_levels"] = phase3_use_15min_close_for_levels
    if phase3_parameter_wick_cross_without_close is not None:
        kwargs["phase3_parameter_wick_cross_without_close"] = phase3_parameter_wick_cross_without_close
    sk = (setup_name or "").strip().lower()
    if sk in ("1", "setup1", "bull", "trend"):
        if setup1_futures_move_detector is not None:
            kwargs["setup1_futures_move_detector"] = setup1_futures_move_detector
        if setup1_odr_str_from_first_15m_at_925 is not None:
            kwargs["setup1_odr_str_from_first_15m_at_925"] = setup1_odr_str_from_first_15m_at_925
        if setup1_futures_require_higher_high_leg is not None:
            kwargs["setup1_futures_require_higher_high_leg"] = setup1_futures_require_higher_high_leg
        if setup1_phase2_pattern_source is not None:
            kwargs["setup1_phase2_pattern_source"] = setup1_phase2_pattern_source
    return setup_for_regime(setup_name, **kwargs)


def _load_option_dataframe_for_activation(
    trade_date: date,
    strike: int,
    side: str,
    broker_provider: Optional[BrokerDataProvider],
    option_extra_calendar_days_before: int,
) -> Optional[pd.DataFrame]:
    """Load or fetch 5m option OHLC for the strike/side and dates around trade_date."""
    print(
        f"[option-data] load local trade_date={trade_date} strike={strike} side={side} "
        f"extra_days_before={option_extra_calendar_days_before}"
    )
    date_str = trade_date.isoformat()
    df_option = load_option_data(
        strike=strike,
        option_type=side,
        options_dir=OPTIONS_DIR,
        date_filter=date_str,
        timeframe="5min",
        extra_calendar_days_before=option_extra_calendar_days_before,
    )
    EXPECTED_5M_BARS_PER_DAY = 75
    if df_option is None or df_option.empty:
        print(
            f"[option-data] local miss trade_date={trade_date} strike={strike} side={side}"
        )
    else:
        print(
            f"[option-data] local hit rows={len(df_option)} trade_date={trade_date} "
            f"strike={strike} side={side}"
        )
    if df_option is not None and not df_option.empty and broker_provider is not None:
        df_option = df_option.copy()
        df_option["_date"] = pd.to_datetime(df_option["timestamp"]).dt.date
        count_trade_date = (df_option["_date"] == trade_date).sum()
        df_option = df_option.drop(columns=["_date"], errors="ignore")
        if count_trade_date < EXPECTED_5M_BARS_PER_DAY:
            print(
                f"[option-data] local insufficient 5m bars={count_trade_date} "
                f"(expected {EXPECTED_5M_BARS_PER_DAY}) trade_date={trade_date} "
                f"strike={strike} side={side}; fetching via broker"
            )
            df_option = None
    if (df_option is None or df_option.empty) and broker_provider is not None:
        from calendar import monthrange

        last_dom = monthrange(trade_date.year, trade_date.month)[1]
        month_end = date(trade_date.year, trade_date.month, last_dom)

        start_dt = datetime.combine(trade_date, time(9, 15))
        end_dt = datetime.combine(month_end, time(15, 30)) + timedelta(days=2)

        fetched = broker_provider.get_option_ohlc(
            strike=strike,
            option_type=side,
            start=start_dt,
            end=end_dt,
        )
        if fetched is not None and not fetched.empty:
            print(
                f"[option-data] broker hit rows={len(fetched)} trade_date={trade_date} "
                f"strike={strike} side={side}"
            )
            df_fetch = fetched.copy()
            if "timestamp" not in df_fetch.columns:
                if "time" in df_fetch.columns:
                    df_fetch["timestamp"] = pd.to_datetime(df_fetch["time"])
                else:
                    df_fetch["timestamp"] = pd.to_datetime(df_fetch.iloc[:, 0])
            for col in ("open", "high", "low", "close"):
                if col not in df_fetch.columns and col.capitalize() in df_fetch.columns:
                    df_fetch[col] = df_fetch[col.capitalize()]
            df_fetch = df_fetch.sort_values("timestamp").reset_index(drop=True)

            os.makedirs(OPTIONS_DIR, exist_ok=True)
            expiry_token = _expiry_token_for_date(
                datetime.combine(trade_date, time(0, 0))
            )
            try:
                from swing_reversal_system.data.postgres_store import (
                    postgres_is_available,
                    write_options_1m,
                )
                if postgres_is_available():
                    write_options_1m("BANKNIFTY", strike, side, expiry_token, df_fetch)
            except Exception:
                pass
            out_path = os.path.join(
                OPTIONS_DIR,
                f"BANKNIFTY_{strike}_{side}_{expiry_token}_1min.csv",
            )
            if os.path.exists(out_path):
                try:
                    existing = pd.read_csv(out_path)
                    if "timestamp" not in existing.columns:
                        if "time" in existing.columns:
                            existing["timestamp"] = pd.to_datetime(existing["time"])
                        else:
                            existing["timestamp"] = pd.to_datetime(existing.iloc[:, 0])
                    for col in ("open", "high", "low", "close"):
                        if col not in existing.columns and col.capitalize() in existing.columns:
                            existing[col] = existing[col.capitalize()]
                    existing = existing[
                        ["timestamp", "open", "high", "low", "close"]
                        + (
                            [
                                c
                                for c in existing.columns
                                if c not in {"timestamp", "open", "high", "low", "close"}
                            ]
                        )
                    ]
                    existing["timestamp"] = pd.to_datetime(existing["timestamp"])
                    merged = (
                        pd.concat([existing, df_fetch], ignore_index=True)
                        .drop_duplicates(subset=["timestamp"])
                        .sort_values("timestamp")
                        .reset_index(drop=True)
                    )
                    merged.to_csv(out_path, index=False)
                    df_fetch = merged
                except Exception:
                    df_fetch.to_csv(out_path, index=False)
            else:
                df_fetch.to_csv(out_path, index=False)

            from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import (
                higher_timeframe_aggregation,
            )
            df_fetch["timestamp"] = pd.to_datetime(df_fetch["timestamp"])
            target_date = trade_date
            next_date = trade_date + timedelta(days=1)
            allowed_dates = {target_date, next_date}
            for k in range(1, int(option_extra_calendar_days_before) + 1):
                allowed_dates.add(trade_date - timedelta(days=k))
            df_option = df_fetch[
                df_fetch["timestamp"].dt.date.isin(allowed_dates)
            ].copy()
            if not df_option.empty:
                df_option = higher_timeframe_aggregation(df_option, "5min")
                print(
                    f"[option-data] prepared 5m rows={len(df_option)} trade_date={trade_date} "
                    f"strike={strike} side={side}"
                )
        else:
            print(
                f"[option-data] broker miss trade_date={trade_date} strike={strike} side={side}"
            )

    if df_option is None or df_option.empty:
        print(
            f"[option-data] final miss trade_date={trade_date} strike={strike} side={side}"
        )
        return None
    print(
        f"[option-data] final ready rows={len(df_option)} trade_date={trade_date} "
        f"strike={strike} side={side}"
    )
    return df_option


def _futures_ref_close_at_activation(
    futures_day_df: Optional[pd.DataFrame], activation_time: datetime
) -> Optional[float]:
    if futures_day_df is None or futures_day_df.empty:
        return None
    ts_act = pd.Timestamp(_naive(activation_time))
    sub = futures_day_df[futures_day_df["timestamp"] <= ts_act]
    if sub.empty:
        return None
    return float(sub.iloc[-1]["close"])


def _option_close_at_or_after(
    df_option: pd.DataFrame, t: datetime
) -> Tuple[Optional[datetime], Optional[float]]:
    """First 5m option bar at or after t — use close as fill price."""
    t_n = _naive(t)
    if t_n is None:
        return None, None
    for _, row in df_option.iterrows():
        ts = row["timestamp"]
        if hasattr(ts, "to_pydatetime"):
            ts_dt = ts.to_pydatetime()
        else:
            ts_dt = pd.to_datetime(ts).to_pydatetime()
        if _naive(ts_dt) >= t_n:
            return ts_dt, float(row["close"])
    return None, None


def _simulate_simple_ldp_udp_futures(
    futures_day_df: pd.DataFrame,
    activation_time: datetime,
    ldp: float,
    udp: float,
    ref_close: float,
    side: str,
) -> Tuple[Optional[datetime], Optional[datetime], str, float]:
    """
    Simple index path (5m futures, same session):
    - CE: enter when high > LDP; SL = session low (09:15→entry bar); target when high > UDP.
    - PE: mirror levels below ref (ldp_d, udp_d); enter when low < ldp_d; SL = session high
      through entry; target when low < udp_d.
    Same bar: stop checked before target (conservative).
    """
    day = futures_day_df.sort_values("timestamp").reset_index(drop=True)
    ts_act = pd.Timestamp(_naive(activation_time))
    after_act = day[day["timestamp"] > ts_act]

    if side == "CE":
        entry_t = None
        for _, row in after_act.iterrows():
            if float(row["high"]) > ldp:
                entry_t = row["timestamp"]
                if hasattr(entry_t, "to_pydatetime"):
                    entry_t = entry_t.to_pydatetime()
                break
        if entry_t is None:
            return None, None, "simple_no_entry_high_above_ldp", float("nan")

        ts_ent = pd.Timestamp(_naive(entry_t))
        sess = day[day["timestamp"] <= ts_ent]
        sl_level = float(sess["low"].min())
        rest = day[day["timestamp"] > ts_ent]
        for _, row in rest.iterrows():
            lo, hi = float(row["low"]), float(row["high"])
            xt = row["timestamp"]
            if hasattr(xt, "to_pydatetime"):
                xt = xt.to_pydatetime()
            if lo <= sl_level:
                return entry_t, xt, "simple_sl_day_low", sl_level
            if hi > udp:
                return entry_t, xt, "simple_target_udp", sl_level
        return entry_t, None, "simple_eod_no_udp_exit", sl_level

    ldp_d = 2.0 * ref_close - ldp
    udp_d = 2.0 * ref_close - udp
    entry_t = None
    for _, row in after_act.iterrows():
        if float(row["low"]) < ldp_d:
            entry_t = row["timestamp"]
            if hasattr(entry_t, "to_pydatetime"):
                entry_t = entry_t.to_pydatetime()
            break
    if entry_t is None:
        return None, None, "simple_no_entry_low_below_mirror_ldp", float("nan")

    ts_ent = pd.Timestamp(_naive(entry_t))
    sess = day[day["timestamp"] <= ts_ent]
    sl_level = float(sess["high"].max())
    rest = day[day["timestamp"] > ts_ent]
    for _, row in rest.iterrows():
        lo, hi = float(row["low"]), float(row["high"])
        xt = row["timestamp"]
        if hasattr(xt, "to_pydatetime"):
            xt = xt.to_pydatetime()
        if hi > sl_level:
            return entry_t, xt, "simple_sl_day_high", sl_level
        if lo < udp_d:
            return entry_t, xt, "simple_target_udp_mirror", sl_level
    return entry_t, None, "simple_eod_no_target_pe", sl_level


def _analyze_activation_simple_ldp_udp(
    trade_date: date,
    swing_time: Optional[datetime],
    activation_time: Optional[datetime],
    strike: Optional[int],
    side: str,
    broker_provider: Optional[BrokerDataProvider],
    setup_name: str,
    option_extra_calendar_days_before: int,
    futures_day_df: Optional[pd.DataFrame],
) -> dict:
    """Futures LDP/UDP + session SL; option fills from 5m close. No phase1/2/3 walk."""
    base_na = {
        "phase1_protected": "",
        "phase1_protected_low": "",
        "phase1_protected_high": "",
        "phase1_status": "n/a",
        "phase2_protected": "",
        "phase2_close": "",
        "phase2_reference_time": "",
        "option_swing_candle_time": "",
        "hammer_candle_time": "",
        "higher_high_second_candle_time": "",
        "phase2_recovery_15m_zone": False,
        "pattern_type": "",
        "pattern_label": "",
        "udp": "",
        "ldp": "",
        "phase2_status": "n/a",
        "phase3_used": False,
        "phase3_parameter_level": "",
        "phase3_signal_type": "",
        "phase3_hh_is_15min": "",
        "phase3_protection_level": "",
        "phase3_protection_held": "",
        "phase3_target_level": "",
        "behaviour_candle_time": None,
        "behaviour_candle_close": "",
        "phase3_manipulation_candle_time": "",
        "phase3_manipulation_prev_candle_time": "",
        "phase3_manipulation_initial_check_candle_time": "",
        "phase3_exit_stage": "",
        "phase3_exit_reason": "",
        "entry_time": None,
        "entry_price": "",
        "exit_time": None,
        "exit_price": "",
        "position_close_time": None,
        "event_exit_time": None,
        "event_exit_reason": "",
    }
    if swing_time is None or activation_time is None or strike is None:
        return base_na

    df_option = _load_option_dataframe_for_activation(
        trade_date,
        int(strike),
        side,
        broker_provider,
        option_extra_calendar_days_before,
    )
    if df_option is None or df_option.empty:
        act_naive = _naive(activation_time)
        return {
            **base_na,
            "position_close_time": act_naive,
            "event_exit_time": act_naive,
            "event_exit_reason": "no_option_data",
        }

    ref_close = _futures_ref_close_at_activation(futures_day_df, activation_time)
    if ref_close is None:
        act_naive = _naive(activation_time)
        return {
            **base_na,
            "position_close_time": act_naive,
            "event_exit_time": act_naive,
            "event_exit_reason": "simple_no_futures_ref_close",
        }

    udp, ldp = _derive_udp_ldp(ref_close, activation_time, setup_name=setup_name)

    if futures_day_df is None or futures_day_df.empty:
        act_naive = _naive(activation_time)
        return {
            **base_na,
            "phase2_close": float(ref_close),
            "pattern_type": "simple_ldp_udp",
            "udp": float(udp),
            "ldp": float(ldp),
            "position_close_time": act_naive,
            "event_exit_time": act_naive,
            "event_exit_reason": "simple_no_futures_day_df",
        }

    day = futures_day_df.sort_values("timestamp").reset_index(drop=True)
    last_bar = day.iloc[-1]["timestamp"]
    if hasattr(last_bar, "to_pydatetime"):
        fut_day_end = last_bar.to_pydatetime()
    else:
        fut_day_end = pd.to_datetime(last_bar).to_pydatetime()

    entry_t, exit_t, fut_reason, sl_level = _simulate_simple_ldp_udp_futures(
        day, activation_time, ldp, udp, ref_close, side
    )

    def _merge(extra: dict) -> dict:
        return {**base_na, **extra}

    if entry_t is None:
        act_naive = _naive(activation_time)
        return _merge(
            {
                "phase2_close": float(ref_close),
                "pattern_type": "simple_ldp_udp",
                "udp": float(udp),
                "ldp": float(ldp),
                "position_close_time": act_naive,
                "event_exit_time": act_naive,
                "event_exit_reason": fut_reason,
            }
        )

    _, entry_px = _option_close_at_or_after(df_option, entry_t)
    exit_px_val: Optional[float] = None
    if exit_t is not None:
        _, exit_px_val = _option_close_at_or_after(df_option, exit_t)

    event_exit = exit_t if exit_t is not None else fut_day_end
    p1l = float(sl_level) if side == "CE" else ""
    p1h = float(sl_level) if side == "PE" else ""

    return _merge(
        {
            "phase1_protected": float(sl_level),
            "phase1_protected_low": p1l,
            "phase1_protected_high": p1h,
            "phase1_status": "n/a",
            "phase2_protected": "",
            "phase2_close": float(ref_close),
            "pattern_type": "simple_ldp_udp",
            "pattern_label": side,
            "udp": float(udp),
            "ldp": float(ldp),
            "phase2_status": "n/a",
            "entry_time": entry_t,
            "entry_price": "" if entry_px is None else float(entry_px),
            "exit_time": exit_t,
            "exit_price": "" if exit_px_val is None else float(exit_px_val),
            "position_close_time": event_exit,
            "event_exit_time": event_exit,
            "event_exit_reason": fut_reason,
        }
    )


def _analyze_activation_with_options(
    trade_date: date,
    swing_time: Optional[datetime],
    activation_time: Optional[datetime],
    strike: Optional[int],
    side: str,
    direction: Optional[str],
    broker_provider: Optional[BrokerDataProvider],
    setup_name: str = "setup1",
    option_extra_calendar_days_before: int = 0,
    futures_day_df: Optional[pd.DataFrame] = None,
    phase3_enable_reverse_hammer_trigger: bool = False,
    phase3_use_15min_close_for_levels: Optional[bool] = None,
    phase3_parameter_wick_cross_without_close: Optional[bool] = None,
    max_hold_minutes_exit_if_loss: Optional[float] = None,
    trade_max_hold_minutes: Optional[float] = None,
    setup1_futures_move_detector: Optional[str] = None,
    setup1_odr_str_from_first_15m_at_925: Optional[bool] = None,
    setup1_futures_require_higher_high_leg: Optional[bool] = None,
    setup1_phase2_pattern_source: Optional[str] = None,
) -> dict:
    """
    Mirror the phase-analysis logic from `analyze_phases_28jan_8feb.py` for a single activation.

    Returns a dict ready to merge into the backtest CSV row with keys:
      phase1_protected (legacy single level), phase1_protected_low, phase1_protected_high,
      phase1_status, phase2_protected, phase2_close,
      pattern_type, udp, ldp, phase2_status, position_close_time,
      event_exit_time, event_exit_reason

    ``event_exit_time`` = timestamp when the options leg actually ends (phase1 breach,
    futures swing-extreme break (Setup2/Setup3 only), target/SL, max-hold time cap, buy signal,
    phase2/3 stall, or end of option data) — **not** activation time. ``event_exit_reason`` labels
    which case fired. Next futures segment starts **after** ``event_exit_time``.
    **Setup1** does not use the futures swing-extreme exit; invalidation follows option Phase1 only.

    If ``trade_max_hold_minutes`` is set, from ``entry_time`` the walk exits at the first
    option bar at or after that many minutes at bar close (with exit slippage), unless
    target or SL already fired on that bar (checked first).

    If ``futures_day_df`` is provided and ``setup_name`` is not ``"setup1"``, from **activation_time**
    onward we also end the event when futures breaks the swing candle **extreme**
    (PE: rally above the swing bar high; CE: sell-off below the swing bar low).
    """
    # Basic validation – without these we cannot meaningfully analyse phases.
    if swing_time is None or activation_time is None or strike is None:
        return {
            "phase1_protected": "",
            "phase1_protected_low": "",
            "phase1_protected_high": "",
            "phase1_status": "n/a",
            "phase2_protected": "",
            "phase2_close": "",
            "phase2_recovery_15m_zone": False,
            "pattern_type": "",
            "pattern_label": "",
            "udp": "",
            "ldp": "",
            "phase2_status": "n/a",
            "position_close_time": None,
            "event_exit_time": None,
            "event_exit_reason": "",
            "phase3_manipulation_candle_time": "",
            "phase3_manipulation_prev_candle_time": "",
            "phase3_manipulation_initial_check_candle_time": "",
        }

    df_option = _load_option_dataframe_for_activation(
        trade_date,
        int(strike),
        side,
        broker_provider,
        option_extra_calendar_days_before,
    )

    if df_option is None or df_option.empty:
        act_naive = _naive(activation_time)
        return {
            "phase1_protected": "",
            "phase1_protected_low": "",
            "phase1_protected_high": "",
            "phase1_status": "n/a",
            "phase2_protected": "",
            "phase2_close": "",
            "phase2_recovery_15m_zone": False,
            "pattern_type": "",
            "pattern_label": "",
            "udp": "",
            "ldp": "",
            "phase2_status": "n/a",
            "position_close_time": act_naive,
            "event_exit_time": act_naive,
            "event_exit_reason": "no_option_data",
            "phase3_manipulation_candle_time": "",
            "phase3_manipulation_prev_candle_time": "",
            "phase3_manipulation_initial_check_candle_time": "",
        }

    engine = SwingReversalEngine(
        setup_rules=_setup_rules_for_regime(
            setup_name,
            min_move_points=100.0,
            phase3_enable_reverse_hammer_trigger=phase3_enable_reverse_hammer_trigger,
            phase3_use_15min_close_for_levels=phase3_use_15min_close_for_levels,
            phase3_parameter_wick_cross_without_close=phase3_parameter_wick_cross_without_close,
            setup1_futures_move_detector=setup1_futures_move_detector,
            setup1_odr_str_from_first_15m_at_925=setup1_odr_str_from_first_15m_at_925,
            setup1_futures_require_higher_high_leg=setup1_futures_require_higher_high_leg,
            setup1_phase2_pattern_source=setup1_phase2_pattern_source,
        )
    )
    # Seed engine state with known activation details (same idea as analyze_activation_direct).
    # Normalize times: if option data is tz-aware, make swing/activation tz-aware too.
    first_ts = df_option.iloc[0]["timestamp"]
    if hasattr(first_ts, "to_pydatetime"):
        first_dt = first_ts.to_pydatetime()
        if getattr(first_dt, "tzinfo", None) is not None:
            # Option data is timezone-aware.
            if swing_time.tzinfo is None:
                swing_time = first_dt.tzinfo.localize(swing_time.replace(tzinfo=None)) if hasattr(first_dt.tzinfo, "localize") else swing_time.replace(tzinfo=first_dt.tzinfo)
            if activation_time.tzinfo is None:
                activation_time = first_dt.tzinfo.localize(activation_time.replace(tzinfo=None)) if hasattr(first_dt.tzinfo, "localize") else activation_time.replace(tzinfo=first_dt.tzinfo)
        else:
            # Option data is naive; strip tz from swing/activation if present.
            if swing_time.tzinfo is not None:
                swing_time = swing_time.replace(tzinfo=None)
            if activation_time.tzinfo is not None:
                activation_time = activation_time.replace(tzinfo=None)

    engine.setup.active_side = side
    engine.setup.selected_strike = strike
    engine.setup.activation_time = activation_time
    engine.setup.swing_time = swing_time
    engine.setup.move_direction = (direction or ("up" if side == "CE" else "down")).lower()
    engine.setup.seller_activated = side == "CE"
    engine.setup.buyer_activated = side == "PE"

    phase1_protected_low: Optional[float] = None
    phase1_protected_high: Optional[float] = None
    phase1_breached = False
    phase1_breach_time: Optional[datetime] = None
    phase2_protected: Optional[float] = None
    phase2_close_val: Optional[float] = None
    phase2_reference_time_val: Optional[datetime] = None
    option_swing_candle_time_val: Optional[datetime] = None
    hammer_candle_time_val: Optional[datetime] = None
    higher_high_second_candle_time_val: Optional[datetime] = None
    phase2_recovery_15m_zone: bool = False
    phase2_zone_ref_date: Optional[datetime] = None
    phase2_invalidated = False
    phase3_activated = False  # True once UDP is touched (Phase 3 starts), regardless of Phase 3 outcome
    signal_generated = False
    signal_time: Optional[datetime] = None
    # For explicit entry/exit prices on the option leg
    signal_entry_time: Optional[datetime] = None
    signal_entry_price: Optional[float] = None
    signal_target_level: Optional[float] = None
    signal_protection_level: Optional[float] = None
    behaviour_candle_time: Optional[datetime] = None
    behaviour_candle_close: Optional[float] = None
    # Actual trade exit (target or SL hit after parameter breach)
    trade_exit_time: Optional[datetime] = None
    trade_exit_price: Optional[float] = None
    pattern_type_val: Optional[int] = None
    pattern_label_val: Optional[str] = None  # SLODR or SLSTR
    # Phase 3 metrics (optional; populated only when Phase 3 is used and a BUY is generated).
    phase3_used: bool = False
    phase3_parameter_level: Optional[float] = None
    phase3_signal_type: Optional[str] = None  # Setup2: behaviour_both | behaviour_15m_both | hh_both | hh_udp_param
    phase3_hh_is_15min: Optional[bool] = None
    phase3_protection_level: Optional[float] = None
    phase3_protection_held: Optional[bool] = None
    phase3_manipulation_candle_time: Optional[datetime] = None
    phase3_manipulation_prev_candle_time: Optional[datetime] = None
    phase3_manipulation_initial_check_candle_time: Optional[datetime] = None
    phase3_exit_stage: Optional[str] = None  # Stage Phase 3 was at when event ended (if activated but not completed)
    phase3_exit_reason: Optional[str] = None  # Why Phase 3 didn't complete
    trade_exit_reason: str = ""  # trade_target_hit | trade_sl_hit | trade_time_cap | ...
    last_option_time: Optional[datetime] = None  # last option bar at/after swing_time processed
    phase2_invalidated_time: Optional[datetime] = None  # first phase2 invalidation bar time
    trade_walk_end_time: Optional[datetime] = None  # last bar visited in post-signal target/SL walk
    futures_swing_open_breach_time: Optional[datetime] = None

    swing_extreme_level: Optional[float] = None
    # Use futures swing-extreme breach as structural invalidation for all setups.
    if (
        futures_day_df is not None
        and not futures_day_df.empty
        and swing_time is not None
    ):
        swing_extreme_level = _lookup_futures_swing_extreme(swing_time, futures_day_df, side)

    # Freeze 09:25 futures-bar ODR/STR once that bar is seeded (same as live ``feed_futures_candle``).
    frozen_925_pattern: Optional[int] = None
    if setup_name == "setup1":
        _seed_futures_915_through_925_for_first_15m_odr_str(engine, futures_day_df, trade_date)
        frozen_925_pattern = engine.setup.futures_925_15m_pattern_type

    option_candles = []

    for _, row in df_option.iterrows():
        ts = row["timestamp"]
        if hasattr(ts, "to_pydatetime"):
            ts_dt = ts.to_pydatetime()
        else:
            ts_dt = pd.to_datetime(ts).to_pydatetime()
        opt_candle = Candle(
            time=ts_dt,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )

        if opt_candle.time < swing_time:
            option_candles.append(opt_candle)
            continue

        # Futures invalidation: swing candle **extreme** broken (from activation onward).
        if (
            swing_extreme_level is not None
            and futures_day_df is not None
            and not futures_day_df.empty
            and opt_candle.time >= activation_time
        ):
            bt = _first_futures_swing_extreme_breach_time(
                futures_day_df,
                activation_time,
                opt_candle.time,
                swing_extreme_level,
                side,
            )
            if bt is not None:
                futures_swing_open_breach_time = bt
                last_option_time = opt_candle.time
                break

        before_pl = engine.setup.phase1_protected_low
        before_ph = engine.setup.phase1_protected_high
        before_phase2 = engine.setup.options_setup_active
        before_protected = engine.setup.protected_open
        before_hh_first = engine.setup.higher_high_first_candle

        signal = engine.feed_option_candle(opt_candle, option_candles)
        if frozen_925_pattern is not None:
            engine.setup.futures_925_15m_pattern_type = frozen_925_pattern
        last_option_time = opt_candle.time

        # Detect UDP touch: engine activates Phase 3 (phase3_active becomes True).
        if engine.setup.phase3_active and not phase3_activated:
            phase3_activated = True

        # Track Phase 1 levels (last values on activation day — running swing / day window).
        if opt_candle.time.date() == activation_time.date():
            if engine.setup.phase1_protected_low is not None:
                phase1_protected_low = engine.setup.phase1_protected_low
            if engine.setup.phase1_protected_high is not None:
                phase1_protected_high = engine.setup.phase1_protected_high

        # Phase 1 breach hard-exit remains only for non-Setup1 flows.
        if (
            setup_name != "setup1"
            and (before_pl is not None or before_ph is not None)
            and engine.setup.active_side is None
        ):
            phase1_breached = True
            phase1_breach_time = opt_candle.time
            break

        # Phase 2: new higher-high + hammer pattern just activated.
        if (not before_phase2) and engine.setup.options_setup_active:
            hh_first = engine.setup.higher_high_first_candle
            # IMPORTANT: if Phase 2 was previously invalidated and later a new
            # higher-high pattern is found, we want phase2_close / protected /
            # pattern_type to reflect the *latest* valid pattern, not the very
            # first one. So we always overwrite these on each fresh activation.
            if hh_first is not None:
                phase2_recovery_15m_zone = bool(
                    engine._use_15min_zone_for_higher_high(hh_first)
                )
                phase2_close_val = float(hh_first.close)
                phase2_zone_ref_date = None
                hammer_candle_time_val = hh_first.time
                phase2_reference_time_val = hh_first.time
                if phase2_recovery_15m_zone:
                    sc2 = engine.setup.higher_high_second_candle
                    if (
                        sc2 is not None
                        and engine.setup.zone_upper is not None
                    ):
                        agg = engine._build_15min_candle_for(sc2.time)
                        if agg is not None:
                            phase2_close_val = float(agg.close)
                            phase2_zone_ref_date = sc2.time
                            phase2_reference_time_val = sc2.time
                sc2 = engine.setup.higher_high_second_candle
                if sc2 is not None:
                    higher_high_second_candle_time_val = sc2.time
            if engine.setup.option_swing_candle is not None:
                option_swing_candle_time_val = engine.setup.option_swing_candle.time
            phase2_protected = engine.setup.protected_open
            pattern_type_val = engine.setup.higher_high_pattern_type
            if pattern_type_val is not None:
                if pattern_type_val == 2:
                    pattern_label_val = "SLSTR"
                elif pattern_type_val == 3:
                    pattern_label_val = "SLSTER"
                else:
                    pattern_label_val = "SLODR"

        # When 55% recovery chose the 15m zone path, refresh CSV phase2_close once
        # the engine has filled zone_upper (immediate or after pending_15min_close_time).
        if (
            phase2_recovery_15m_zone
            and phase2_zone_ref_date is None
            and engine.setup.options_setup_active
            and engine.setup.pending_15min_close_time is None
            and engine.setup.zone_upper is not None
            and engine.setup.higher_high_second_candle is not None
        ):
            sc2 = engine.setup.higher_high_second_candle
            agg = engine._build_15min_candle_for(sc2.time)
            if agg is not None:
                phase2_close_val = float(agg.close)
                phase2_zone_ref_date = sc2.time
                phase2_reference_time_val = sc2.time

        # Phase 2: protected level updated (e.g. via 15-minute rule).
        if engine.setup.protected_open is not None and before_protected != engine.setup.protected_open:
            phase2_protected = engine.setup.protected_open
        # Phase2 close can be reseeded without a fresh options_setup_active flip
        # (e.g., Setup3 phase1 low-recovery re-anchor).
        if (
            engine.setup.higher_high_first_candle is not None
            and before_hh_first != engine.setup.higher_high_first_candle
        ):
            phase2_close_val = float(engine.setup.higher_high_first_candle.close)
            hammer_candle_time_val = engine.setup.higher_high_first_candle.time
            if phase2_reference_time_val is None:
                phase2_reference_time_val = engine.setup.higher_high_first_candle.time
        if engine.setup.option_swing_candle is not None and option_swing_candle_time_val is None:
            option_swing_candle_time_val = engine.setup.option_swing_candle.time
        if (
            engine.setup.higher_high_second_candle is not None
            and higher_high_second_candle_time_val is None
        ):
            higher_high_second_candle_time_val = engine.setup.higher_high_second_candle.time

        # Phase 2: invalidated (protected broken before upper zone reached).
        if before_phase2 and not engine.setup.options_setup_active and signal is None and before_protected is not None:
            phase2_invalidated = True
            if phase2_invalidated_time is None:
                phase2_invalidated_time = opt_candle.time

        # Signal generated – upper zone reached (and, if Phase 3 is enabled, Phase 3 rules satisfied).
        if signal:
            signal_generated = True
            signal_time = opt_candle.time
            # Keep the Phase 2 pattern captured at activation time; only fall back to
            # signal payload if we somehow missed it.
            if pattern_type_val is None:
                pattern_type_val = signal.get("higher_high_pattern_type")
            if pattern_label_val is None:
                pattern_label_val = signal.get("higher_high_pattern_label")  # SLODR or SLSTR
            # Entry time/price: parameter breach candle open
            et = signal.get("entry_time")
            if et is not None:
                signal_entry_time = et if isinstance(et, datetime) else pd.to_datetime(et).to_pydatetime()
            if "entry_price" in signal:
                try:
                    signal_entry_price = float(signal["entry_price"])
                except (TypeError, ValueError):
                    signal_entry_price = None
            # Phase 3 metrics from engine signal (if present)
            if signal.get("phase3_used"):
                phase3_used = True
                phase3_parameter_level = signal.get("phase3_parameter_level")
                phase3_signal_type = signal.get("phase3_signal_type")
                phase3_hh_is_15min = signal.get("phase3_hh_is_15min")
                phase3_protection_level = signal.get("phase3_protection_level")
                phase3_protection_held = signal.get("phase3_protection_held")
                phase3_manipulation_candle_time = signal.get("phase3_manipulation_candle_time")
                phase3_manipulation_prev_candle_time = signal.get(
                    "phase3_manipulation_prev_candle_time"
                )
                phase3_manipulation_initial_check_candle_time = signal.get(
                    "phase3_manipulation_initial_check_candle_time"
                )
                tl = signal.get("phase3_target_level")
                if tl is not None:
                    try:
                        signal_target_level = float(tl)
                    except (TypeError, ValueError):
                        signal_target_level = None
                pl = signal.get("phase3_protection_level")
                if pl is not None:
                    try:
                        signal_protection_level = float(pl)
                    except (TypeError, ValueError):
                        signal_protection_level = None
                bt = signal.get("behaviour_candle_time")
                bc = signal.get("behaviour_candle_close")
                if bt is not None:
                    try:
                        behaviour_candle_time = bt if isinstance(bt, datetime) else pd.to_datetime(bt).to_pydatetime()
                    except Exception:
                        behaviour_candle_time = None
                if bc is not None:
                    try:
                        behaviour_candle_close = float(bc)
                    except (TypeError, ValueError):
                        behaviour_candle_close = None
            if phase2_close_val is None:
                phase2_close_val = float(signal["entry_price"])
            # After parameter breach, walk option bars from the signal candle onward for
            # Phase 3 target or SL (behaviour protection). Include the signal bar: entry is
            # modeled after the high break (mid-bar), so the same bar's high can still tag target.
            if phase3_used and signal_target_level is not None:
                sl_level = signal_protection_level
                target_buf = 1.0
                target_touch = float(signal_target_level) - target_buf
                entry_day = _naive(signal_entry_time).date() if signal_entry_time is not None else None
                last_entry_day_ts: Optional[datetime] = None
                last_entry_day_close: Optional[float] = None
                for _, exit_row in df_option.iterrows():
                    exit_ts = exit_row["timestamp"]
                    if hasattr(exit_ts, "to_pydatetime"):
                        exit_ts_dt = exit_ts.to_pydatetime()
                    else:
                        exit_ts_dt = pd.to_datetime(exit_ts).to_pydatetime()
                    if exit_ts_dt < opt_candle.time:
                        continue
                    trade_walk_end_time = exit_ts_dt
                    exit_day = _naive(exit_ts_dt).date() if exit_ts_dt is not None else None
                    if entry_day is not None and exit_day == entry_day:
                        last_entry_day_ts = exit_ts_dt
                        last_entry_day_close = float(exit_row["close"])
                    # If we moved past the entry day with no target/SL exit, force-close
                    # at the last available candle close of the entry day.
                    if (
                        entry_day is not None
                        and exit_day is not None
                        and exit_day > entry_day
                        and last_entry_day_ts is not None
                    ):
                        trade_exit_time = last_entry_day_ts
                        trade_exit_price = phase3_mod.apply_exit_slippage(
                            float(last_entry_day_close)
                        )
                        trade_exit_reason = "trade_eod_close"
                        break
                    # Target hit: high clears (target - buffer); exit fill at buffered level + slippage
                    if float(exit_row["high"]) > target_touch:
                        trade_exit_time = exit_ts_dt
                        trade_exit_price = phase3_mod.apply_exit_slippage(target_touch)
                        trade_exit_reason = "trade_target_hit"
                        break
                    # SL hit: option low breaks below behaviour protection
                    if sl_level is not None and float(exit_row["low"]) < sl_level:
                        trade_exit_time = exit_ts_dt
                        trade_exit_price = sl_level
                        trade_exit_reason = "trade_sl_hit"
                        break
                    if (
                        trade_max_hold_minutes is not None
                        and trade_max_hold_minutes > 0
                        and signal_entry_time is not None
                    ):
                        ent_n = _naive(signal_entry_time)
                        bar_n = _naive(exit_ts_dt)
                        if ent_n is not None and bar_n is not None:
                            held_min = (bar_n - ent_n).total_seconds() / 60.0
                            if held_min >= trade_max_hold_minutes:
                                trade_exit_time = exit_ts_dt
                                trade_exit_price = phase3_mod.apply_exit_slippage(
                                    float(exit_row["close"])
                                )
                                trade_exit_reason = "trade_time_cap"
                                break
                if (
                    trade_exit_time is None
                    and entry_day is not None
                    and last_entry_day_ts is not None
                ):
                    trade_exit_time = last_entry_day_ts
                    trade_exit_price = phase3_mod.apply_exit_slippage(
                        float(last_entry_day_close)
                    )
                    trade_exit_reason = "trade_eod_close"
                # Futures swing-extreme breach after the buy signal can exit before target/SL.
                sig_n = _naive(signal_time)
                if (
                    swing_extreme_level is not None
                    and futures_day_df is not None
                    and not futures_day_df.empty
                    and sig_n is not None
                ):
                    last_ts = df_option["timestamp"].iloc[-1]
                    if hasattr(last_ts, "to_pydatetime"):
                        last_opt_dt = last_ts.to_pydatetime()
                    else:
                        last_opt_dt = pd.to_datetime(last_ts).to_pydatetime()
                    last_opt_dt = _naive(last_opt_dt)
                    fb = _first_futures_swing_extreme_breach_time(
                        futures_day_df,
                        activation_time,
                        last_opt_dt,
                        swing_extreme_level,
                        side,
                    )
                    if fb is not None and _naive(fb) > sig_n:
                        te = _naive(trade_exit_time)
                        if trade_exit_time is None or _naive(fb) < te:
                            trade_exit_time = fb
                            trade_exit_reason = "futures_swing_open_breach"
                            trade_exit_price = swing_extreme_level
            break

    # Capture Phase 3 diagnostic info when Phase 3 was activated but didn't complete.
    if phase3_activated and not signal_generated:
        p3st = engine._phase3_state
        if p3st is not None:
            phase3_exit_stage = p3st.stage
            if p3st.parameter_level is not None:
                phase3_parameter_level = p3st.parameter_level
            if p3st.signal_type is not None:
                phase3_signal_type = p3st.signal_type
            if p3st.hh_is_15min:
                phase3_hh_is_15min = True
            if p3st.behaviour_protection_level is not None:
                phase3_protection_level = p3st.behaviour_protection_level
            if p3st.target_level is not None:
                signal_target_level = p3st.target_level
            if p3st.behaviour_candle is not None:
                behaviour_candle_time = p3st.behaviour_candle.time
                behaviour_candle_close = p3st.behaviour_candle_close
            phase3_manipulation_candle_time = p3st.manipulation_candle_time
            phase3_manipulation_prev_candle_time = p3st.manipulation_prev_candle_time
            phase3_manipulation_initial_check_candle_time = (
                p3st.manipulation_initial_check_candle_time
            )
        else:
            phase3_exit_stage = "cleared"
        if phase1_breached:
            phase3_exit_reason = "phase1_breach"
        elif phase2_invalidated:
            phase3_exit_reason = "phase2_invalidated"
        else:
            phase3_exit_reason = "timeout"

    # Decide statuses (needed for event_exit_reason fallbacks).
    if phase1_breached:
        phase1_status = "breached"
    elif phase1_protected_low is not None or phase1_protected_high is not None:
        phase1_status = "held"
    else:
        phase1_status = "n/a"

    if signal_generated or phase3_activated:
        phase2_status = "reached"
    elif phase2_invalidated:
        phase2_status = "invalidated"
    elif phase2_protected is not None:
        phase2_status = "timeout"
    else:
        phase2_status = "n/a"

    # --- event_exit_time / event_exit_reason (actual options-leg exit; drives segment restart) ---
    event_exit_time: Optional[datetime] = None
    event_exit_reason: str = ""

    exit_candidates: List[Tuple[datetime, str]] = []
    if phase1_breached and phase1_breach_time is not None:
        exit_candidates.append((phase1_breach_time, "phase1_breach"))
    if futures_swing_open_breach_time is not None:
        exit_candidates.append(
            (futures_swing_open_breach_time, "futures_swing_open_breach")
        )
    if trade_exit_time is not None and trade_exit_reason:
        exit_candidates.append((trade_exit_time, trade_exit_reason))
    elif trade_exit_time is not None:
        exit_candidates.append((trade_exit_time, "trade_exit"))

    if exit_candidates:
        def _sort_key(item: Tuple[datetime, str]) -> datetime:
            k = _naive(item[0])
            return k if k is not None else datetime.max

        event_exit_time, event_exit_reason = min(exit_candidates, key=_sort_key)
    elif (
        signal_generated
        and phase3_used
        and signal_target_level is not None
        and trade_exit_time is None
        and trade_walk_end_time is not None
    ):
        event_exit_time = trade_walk_end_time
        event_exit_reason = "trade_open_end_of_data"
    elif signal_generated and signal_time is not None:
        event_exit_time = signal_time
        event_exit_reason = "buy_signal"
    elif phase3_activated and not signal_generated and last_option_time is not None:
        event_exit_time = last_option_time
        if phase3_exit_reason:
            event_exit_reason = f"phase3_{phase3_exit_reason}"
        else:
            event_exit_reason = "phase3_incomplete"
    elif phase2_status == "invalidated" and phase2_invalidated_time is not None:
        event_exit_time = phase2_invalidated_time
        event_exit_reason = "phase2_invalidated"
    elif phase2_status == "timeout" and last_option_time is not None:
        event_exit_time = last_option_time
        event_exit_reason = "phase2_timeout_no_signal"
    elif last_option_time is not None:
        event_exit_time = last_option_time
        event_exit_reason = "options_scan_complete"

    # Never leave event_exit_time unset when we had a real activation: the futures
    # scanner needs an anchor to continue past missing Breeze data or edge cases.
    if event_exit_time is None and activation_time is not None:
        event_exit_time = _naive(activation_time)
        event_exit_reason = event_exit_reason or "activation_fallback_no_event_exit"

    # Legacy alias for callers: same instant as event_exit_time (no activation fallback).
    position_close_time: Optional[datetime] = event_exit_time

    ref_for_udp = (
        phase2_zone_ref_date
        if phase2_zone_ref_date is not None
        else activation_time
    )
    if phase2_close_val is not None:
        udp_val, ldp_val = _derive_udp_ldp(
            phase2_close_val, ref_for_udp, setup_name=setup_name
        )
    else:
        udp_val = ldp_val = None

    # Entry/exit for the actual trade (parameter breach → target/SL):
    # - entry_time: candle time when parameter level is breached
    # - entry_price: OPEN of that candle
    # - exit_time: when Phase 3 target or behaviour SL is hit
    # - exit_price: the target or SL level that was hit
    entry_time_val: Optional[datetime] = signal_entry_time
    entry_price_val: Optional[float] = signal_entry_price
    exit_time_val: Optional[datetime] = trade_exit_time
    exit_price_val: Optional[float] = trade_exit_price

    def _legacy_phase1_single():
        if side == "CE" and phase1_protected_low is not None:
            return float(phase1_protected_low)
        if side == "PE":
            if phase1_protected_low is not None:
                return float(phase1_protected_low)
            if phase1_protected_high is not None:
                return float(phase1_protected_high)
        return ""

    return {
        "phase1_protected": _legacy_phase1_single(),
        "phase1_protected_low": (
            "" if phase1_protected_low is None else float(phase1_protected_low)
        ),
        "phase1_protected_high": (
            "" if phase1_protected_high is None else float(phase1_protected_high)
        ),
        "phase1_status": phase1_status,
        "phase2_protected": "" if phase2_protected is None else float(phase2_protected),
        "phase2_close": "" if phase2_close_val is None else float(phase2_close_val),
        "phase2_reference_time": (
            ""
            if phase2_reference_time_val is None
            else phase2_reference_time_val.isoformat()
        ),
        "option_swing_candle_time": (
            ""
            if option_swing_candle_time_val is None
            else option_swing_candle_time_val.isoformat()
        ),
        "hammer_candle_time": (
            ""
            if hammer_candle_time_val is None
            else hammer_candle_time_val.isoformat()
        ),
        "higher_high_second_candle_time": (
            ""
            if higher_high_second_candle_time_val is None
            else higher_high_second_candle_time_val.isoformat()
        ),
        "phase2_recovery_15m_zone": bool(phase2_recovery_15m_zone),
        "pattern_type": "" if pattern_type_val is None else pattern_type_val,
        "pattern_label": "" if pattern_label_val is None else str(pattern_label_val),
        # Setup1: frozen ODR/STR int from first futures 15m (9:15 slot) via 9:25 bars; empty if off/unavailable.
        "futures_925_pattern_type": ""
        if frozen_925_pattern is None
        else int(frozen_925_pattern),
        # Phase 3 metrics (may be empty if Phase 3 not used or no signal).
        "phase3_used": phase3_used,
        "phase3_parameter_level": "" if phase3_parameter_level is None else float(phase3_parameter_level),
        "phase3_signal_type": "" if phase3_signal_type is None else str(phase3_signal_type),
        "phase3_hh_is_15min": "" if phase3_hh_is_15min is None else bool(phase3_hh_is_15min),
        "phase3_protection_level": "" if phase3_protection_level is None else float(phase3_protection_level),
        "phase3_protection_held": "" if phase3_protection_held is None else bool(phase3_protection_held),
        "phase3_target_level": "" if signal_target_level is None else float(signal_target_level),
        "udp": "" if udp_val is None else float(udp_val),
        "ldp": "" if ldp_val is None else float(ldp_val),
        "phase2_status": phase2_status,
        "entry_time": entry_time_val,
        "entry_price": "" if entry_price_val is None else float(entry_price_val),
        "exit_time": exit_time_val,
        "exit_price": "" if exit_price_val is None else float(exit_price_val),
        "position_close_time": position_close_time,
        "event_exit_time": event_exit_time,
        "event_exit_reason": event_exit_reason,
        "behaviour_candle_time": behaviour_candle_time,
        "behaviour_candle_close": "" if behaviour_candle_close is None else float(behaviour_candle_close),
        "phase3_manipulation_candle_time": (
            ""
            if phase3_manipulation_candle_time is None
            else phase3_manipulation_candle_time.isoformat()
        ),
        "phase3_manipulation_prev_candle_time": (
            ""
            if phase3_manipulation_prev_candle_time is None
            else phase3_manipulation_prev_candle_time.isoformat()
        ),
        "phase3_manipulation_initial_check_candle_time": (
            ""
            if phase3_manipulation_initial_check_candle_time is None
            else phase3_manipulation_initial_check_candle_time.isoformat()
        ),
        "phase3_exit_stage": "" if phase3_exit_stage is None else str(phase3_exit_stage),
        "phase3_exit_reason": "" if phase3_exit_reason is None else str(phase3_exit_reason),
    }


def run_backtest(
    config: BacktestConfig,
    broker_provider: Optional[BrokerDataProvider] = None,
) -> str:
    """
    Run a backtest over the given date range and emit a CSV with the agreed schema.

    Returns the path to the written CSV.

    If option data is available under `data/historical/options`, the phase fields
    (phase1_*, phase2_*, udp/ldp) are populated using the same logic as in
    `analyze_phases_28jan_8feb.py`. If no option data is found for a given
    activation, those fields fall back to "n/a"/empty.
    """
    if broker_provider is None:
        broker_provider = NoopBrokerDataProvider()

    futures_file = config.futures_file or _default_futures_file()
    logger.info(
        "Starting backtest: start_date=%s end_date=%s futures_file=%s",
        config.start_date,
        config.end_date,
        futures_file,
    )
    _ensure_futures_csv_for_range(
        futures_file,
        config.start_date,
        config.end_date,
        broker_provider,
        getattr(config, "fetch_missing_futures", True),
    )
    df = _load_futures_df(futures_file)
    logger.info("Loaded futures data: %d rows total", len(df))

    # Restrict by date range.
    start = config.start_date
    end = config.end_date
    df = df[(df["timestamp"].dt.date >= start) & (df["timestamp"].dt.date <= end)]
    if df.empty:
        logger.error("No futures data in the requested backtest range.")
        raise ValueError("No futures data in the requested backtest range.")
    logger.info(
        "Filtered futures data to range: %d rows between %s and %s",
        len(df),
        start,
        end,
    )

    os.makedirs(BACKTEST_DIR, exist_ok=True)
    if config.output_csv:
        output_csv = config.output_csv
    else:
        setup_suffix = f"_{config.setup_name}" if config.setup_name and config.setup_name != "setup1" else ""
        output_csv = os.path.join(
            BACKTEST_DIR,
            f"banknifty_swing_reversal_{start.isoformat()}_{end.isoformat()}{setup_suffix}_bc_change.csv",
        )
    logger.info("Output CSV path: %s", output_csv)

    rows: List[dict] = []
    idx = 0

    # Single continuous loop over the full futures range.
    # Per-day first-leg reuse + global (swing_time, direction) dedupe; no CE/PE alternation.
    all_df = df.reset_index(drop=True)
    day_frames = {d: ddf for d, ddf in _iter_days(df)}
    activated_first_legs_by_day: dict = {}  # {date: set(datetime)}
    # Global dedupe: same swing_time may appear for both CE (up) and PE (down); only
    # skip when (time, direction) repeats.
    seen_swing_time_direction: set = set()
    day_first_index: dict = {}  # {date: first_index_in_all_df}
    for j in range(len(all_df)):
        d = all_df.iloc[j]["timestamp"].to_pydatetime().date() if hasattr(all_df.iloc[j]["timestamp"], "to_pydatetime") else pd.to_datetime(all_df.iloc[j]["timestamp"]).to_pydatetime().date()
        if d not in day_first_index:
            day_first_index[d] = j

    engine = SwingReversalEngine(
        setup_rules=_setup_rules_for_regime(
            config.setup_name,
            min_move_points=100.0,
            swing_lookback_candles=10,
            phase3_enable_reverse_hammer_trigger=getattr(
                config, "phase3_enable_reverse_hammer_trigger", False
            ),
            phase3_use_15min_close_for_levels=getattr(
                config, "phase3_use_15min_close_for_levels", None
            ),
            phase3_parameter_wick_cross_without_close=getattr(
                config, "phase3_parameter_wick_cross_without_close", None
            ),
            setup1_futures_move_detector=getattr(
                config, "setup1_futures_move_detector", None
            ),
            setup1_odr_str_from_first_15m_at_925=getattr(
                config, "setup1_odr_str_from_first_15m_at_925", None
            ),
            setup1_futures_require_higher_high_leg=getattr(
                config, "setup1_futures_require_higher_high_leg", None
            ),
        )
    )
    CandleCls = Candle
    engine_day = None

    for i in range(len(all_df)):
            row = all_df.iloc[i]
            if i % 200 == 0:
                logger.info(
                    "Scanning futures candle: i=%d/%d",
                    i,
                    len(all_df),
                )
            candle = CandleCls(
                time=row["timestamp"].to_pydatetime(),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row.get("volume", 0.0)),
            )
            trade_date = candle.time.date()
            day_str = trade_date.isoformat()

            # Day boundary refresh:
            # Setup2 relies on session day highs/lows (from 09:15+). When we cross into a
            # new calendar day inside the same global scan segment, we must reset the
            # engine and preload futures candles from 09:15 of that day up to i.
            if engine_day != trade_date:
                engine.reset_setup()
                engine.futures_candles.clear()
                engine_day = trade_date
                first_i = day_first_index.get(trade_date)
                if first_i is not None:
                    for j in range(first_i, i):
                        rseed = all_df.iloc[j]
                        ts = rseed["timestamp"]
                        t0 = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else pd.to_datetime(ts).to_pydatetime()
                        if t0.hour < 9 or (t0.hour == 9 and t0.minute < 15):
                            continue
                        engine.futures_candles.append(
                            CandleCls(
                                time=t0,
                                open=float(rseed["open"]),
                                high=float(rseed["high"]),
                                low=float(rseed["low"]),
                                close=float(rseed["close"]),
                                volume=float(rseed.get("volume", 0.0)),
                            )
                        )
            if trade_date not in activated_first_legs_by_day:
                activated_first_legs_by_day[trade_date] = set()

            ev = engine.feed_futures_candle(candle)
            if ev is None or ev.kind not in ("seller_activated", "buyer_activated"):
                continue

            swing_time = getattr(ev, "swing_time", None)
            first_leg_time = getattr(ev, "first_leg_time", None)
            key = first_leg_time or swing_time
            activation_direction = "up" if ev.kind == "seller_activated" else "down"
            # Only first activation per first-leg candle for that trade date.
            if key and key in activated_first_legs_by_day[trade_date]:
                engine.reset_setup()
                continue
            # Skip duplicate (swing_time, direction) globally; reset so scanning continues.
            if swing_time is not None:
                st_naive = _naive(swing_time)
                swing_dir_key = (st_naive, activation_direction)
                if swing_dir_key in seen_swing_time_direction:
                    engine.reset_setup()
                    continue

            if getattr(config, "skip_last_wednesday_of_month", False) and _is_last_wednesday_of_month(
                trade_date
            ):
                logger.info(
                    "Skipping activation: last Wednesday of month trade_date=%s swing=%s",
                    day_str,
                    swing_time,
                )
                engine.reset_setup()
                continue

            option_type = "CE" if ev.kind == "seller_activated" else "PE"
            setup_nm = (config.setup_name or "").strip().lower()

            # Determine dual timeframe mode based on config
            pattern_src = getattr(config, "setup1_phase2_pattern_source", None) or "auto"
            dual_setup1_tf = (
                setup_nm in ("1", "setup1", "bull", "trend")
                and not getattr(config, "simple_ldp_udp", False)
                and pattern_src == "dual_5m_15m"  # Only dual if explicitly set to "dual_5m_15m"
            )
            # Note: "auto" mode uses sequential detection (5m first, fallback to 15m or upgrade)

            if key:
                activated_first_legs_by_day[trade_date].add(key)
            if swing_time is not None:
                seen_swing_time_direction.add((_naive(swing_time), activation_direction))

            logger.info(
                "Starting option analysis: date=%s swing_time=%s first_leg_time=%s activation_time=%s strike=%s side=%s dual_setup1_tf=%s",
                day_str,
                ev.swing_time,
                getattr(ev, "first_leg_time", None),
                ev.activation_time,
                ev.strike,
                option_type,
                dual_setup1_tf,
            )
            print(
                "[backtest] processing swing "
                f"date={day_str} swing_time={ev.swing_time} activation_time={ev.activation_time} "
                f"first_leg_time={getattr(ev, 'first_leg_time', None)} strike={ev.strike} side={option_type}"
                f" dual_tf={dual_setup1_tf}"
            )

            # Setup1 full engine: emit one CSV row per Phase2 chart (5m vs 15m), independent scans.
            chart_tf_runs: List[Tuple[str, Optional[str]]]
            if getattr(config, "simple_ldp_udp", False):
                chart_tf_runs = [("", None)]
            elif dual_setup1_tf:
                chart_tf_runs = [("5m", "5m"), ("15m", "15m")]
            else:
                chart_tf_runs = [("", None)]

            pe_swing_breach_discard = False
            for phase2_pattern_chart, setup1_phase2_src in chart_tf_runs:
                idx += 1
                logger.info(
                    "Activation: date=%s idx=%d kind=%s option_type=%s swing_time=%s activation_time=%s strike=%s phase2_pattern_chart=%s",
                    day_str,
                    idx,
                    ev.kind,
                    option_type,
                    getattr(ev, "swing_time", None),
                    getattr(ev, "activation_time", None),
                    getattr(ev, "strike", None),
                    phase2_pattern_chart or "",
                )

                if getattr(config, "simple_ldp_udp", False):
                    phase_summary = _analyze_activation_simple_ldp_udp(
                        trade_date=trade_date,
                        swing_time=ev.swing_time,
                        activation_time=ev.activation_time,
                        strike=ev.strike,
                        side=option_type,
                        broker_provider=broker_provider,
                        setup_name=config.setup_name,
                        option_extra_calendar_days_before=config.option_extra_calendar_days_before,
                        futures_day_df=day_frames.get(trade_date),
                    )
                else:
                    phase_summary = _analyze_activation_with_options(
                        trade_date=trade_date,
                        swing_time=ev.swing_time,
                        activation_time=ev.activation_time,
                        strike=ev.strike,
                        side=option_type,
                        direction=ev.direction,
                        broker_provider=broker_provider,
                        setup_name=config.setup_name,
                        option_extra_calendar_days_before=config.option_extra_calendar_days_before,
                        futures_day_df=day_frames.get(trade_date),
                        phase3_enable_reverse_hammer_trigger=getattr(
                            config, "phase3_enable_reverse_hammer_trigger", False
                        ),
                        phase3_use_15min_close_for_levels=getattr(
                            config, "phase3_use_15min_close_for_levels", None
                        ),
                        phase3_parameter_wick_cross_without_close=getattr(
                            config, "phase3_parameter_wick_cross_without_close", None
                        ),
                        trade_max_hold_minutes=getattr(
                            config, "trade_max_hold_minutes", None
                        ),
                        setup1_futures_move_detector=getattr(
                            config, "setup1_futures_move_detector", None
                        ),
                        setup1_odr_str_from_first_15m_at_925=getattr(
                            config, "setup1_odr_str_from_first_15m_at_925", None
                        ),
                        setup1_futures_require_higher_high_leg=getattr(
                            config, "setup1_futures_require_higher_high_leg", None
                        ),
                        setup1_phase2_pattern_source=setup1_phase2_src,
                    )

                position_close = phase_summary.get("event_exit_time") or phase_summary.get(
                    "position_close_time"
                )
                logger.info(
                    "Completed option analysis: date=%s idx=%s swing_time=%s activation_time=%s chart=%s event_exit=%s reason=%s phase1_status=%s phase2_status=%s phase3_used=%s",
                    day_str,
                    idx,
                    ev.swing_time,
                    ev.activation_time,
                    phase2_pattern_chart or "auto",
                    position_close,
                    phase_summary.get("event_exit_reason"),
                    phase_summary.get("phase1_status"),
                    phase_summary.get("phase2_status"),
                    phase_summary.get("phase3_used"),
                )

                print(
                    "swing_time",
                    ev.swing_time,
                    "activation_time",
                    ev.activation_time,
                    "phase2_pattern_chart",
                    phase2_pattern_chart,
                    "position_close",
                    position_close,
                    "option_type",
                    option_type,
                    "strike",
                    ev.strike,
                )
                # entry_time/exit_time: actual trade (parameter breach → target/SL)
                ps_entry_time = phase_summary.get("entry_time")
                ps_exit_time = phase_summary.get("exit_time")
                ep = phase_summary.get("entry_price", "")
                xp = phase_summary.get("exit_price", "")
                if ep != "" and xp != "":
                    gain_points = float(xp) - float(ep)
                    gain_pct = (gain_points / float(ep)) * 100.0
                else:
                    gain_points = ""
                    gain_pct = ""
                expiry_token = (
                    _expiry_token_for_date(datetime.combine(ev.activation_time.date(), time(0, 0)))
                    if ev.activation_time
                    else ""
                )
                rows.append(
                    {
                        "index": idx,
                        "swing_time": ev.swing_time.isoformat() if ev.swing_time else "",
                        "activation_time": ev.activation_time.isoformat()
                        if ev.activation_time
                        else "",
                        "first_leg_time": (
                            ev.first_leg_time.isoformat()
                            if getattr(ev, "first_leg_time", None)
                            else ""
                        ),
                        "entry_time": ps_entry_time.isoformat() if ps_entry_time else "",
                        "exit_time": ps_exit_time.isoformat() if ps_exit_time else "",
                        "strike": ev.strike or "",
                        "option_type": option_type,
                        "expiry": expiry_token,
                        "entry_price": ep,
                        "exit_price": xp,
                        "gain_points": "" if gain_points == "" else round(float(gain_points), 2),
                        "gain_pct": "" if gain_pct == "" else round(float(gain_pct), 2),
                        "phase1_protected": phase_summary["phase1_protected"],
                        "phase1_protected_low": phase_summary.get("phase1_protected_low", ""),
                        "phase1_protected_high": phase_summary.get("phase1_protected_high", ""),
                        "phase1_status": phase_summary["phase1_status"],
                        "phase2_protected": phase_summary["phase2_protected"],
                        "phase2_close": phase_summary["phase2_close"],
                        "phase2_recovery_15m_zone": phase_summary.get(
                            "phase2_recovery_15m_zone", False
                        ),
                        "pattern_type": phase_summary["pattern_type"],
                        "pattern_label": phase_summary.get("pattern_label", ""),
                        "futures_925_pattern_type": phase_summary.get(
                            "futures_925_pattern_type", ""
                        ),
                        "phase3_used": phase_summary.get("phase3_used", False),
                        "phase3_parameter_level": phase_summary.get("phase3_parameter_level", ""),
                        "phase3_signal_type": phase_summary.get("phase3_signal_type", ""),
                        "phase3_hh_is_15min": phase_summary.get("phase3_hh_is_15min", ""),
                        "phase3_protection_level": phase_summary.get("phase3_protection_level", ""),
                        "phase3_protection_held": phase_summary.get("phase3_protection_held", ""),
                        "phase3_target_level": phase_summary.get("phase3_target_level", ""),
                        "behaviour_candle_time": phase_summary.get("behaviour_candle_time", ""),
                        "behaviour_candle_close": phase_summary.get("behaviour_candle_close", ""),
                        "phase3_manipulation_candle_time": phase_summary.get(
                            "phase3_manipulation_candle_time", ""
                        ),
                        "phase3_manipulation_prev_candle_time": phase_summary.get(
                            "phase3_manipulation_prev_candle_time", ""
                        ),
                        "phase3_manipulation_initial_check_candle_time": phase_summary.get(
                            "phase3_manipulation_initial_check_candle_time", ""
                        ),
                        "phase3_exit_stage": phase_summary.get("phase3_exit_stage", ""),
                        "phase3_exit_reason": phase_summary.get("phase3_exit_reason", ""),
                        "udp": phase_summary["udp"],
                        "ldp": phase_summary["ldp"],
                        "phase2_status": phase_summary["phase2_status"],
                        "phase2_pattern_chart": phase2_pattern_chart,
                        "event_exit_reason": phase_summary.get("event_exit_reason", ""),
                        "event_exit_time": position_close.isoformat() if position_close else "",
                    }
                )
                if (
                    option_type == "PE"
                    and phase_summary.get("event_exit_reason") == "futures_swing_open_breach"
                    and ev.swing_time is not None
                ):
                    pe_swing_breach_discard = True

            # PE invalidated by swing-open breach: allow another PE on the same swing anchor later.
            if pe_swing_breach_discard:
                seen_swing_time_direction.discard((_naive(ev.swing_time), "down"))
            # Continuous scan mode: remove single-active-trade segmentation and
            # continue evaluating subsequent candles for fresh activations.
            engine.reset_setup()

    # Final pass: drop obvious duplicate rows (same day/strike/side,
    # same phase outcome and same event_exit_time).
    rows = _dedupe_rows(rows)

    # Column order: core IDs → entry/exit times & prices → Phase 1 metrics → Phase 2 metrics → Phase 3 metrics → behaviour candle → exit time.
    fieldnames = [
        # Core identifiers
        "index",
        "swing_time",
        "activation_time",
        "first_leg_time",
        # Explicit trade times
        "entry_time",
        "exit_time",
        "strike",
        "option_type",
        "expiry",
        # Prices
        "entry_price",
        "exit_price",
        # P&L
        "gain_points",
        "gain_pct",
        # Phase 1
        "phase1_protected",
        "phase1_protected_low",
        "phase1_protected_high",
        "phase1_status",
        # Phase 2
        "phase2_protected",
        "phase2_close",
        "phase2_reference_time",
        "option_swing_candle_time",
        "hammer_candle_time",
        "higher_high_second_candle_time",
        "phase2_recovery_15m_zone",
        "pattern_type",
        "pattern_label",
        "futures_925_pattern_type",
        "udp",
        "ldp",
        "phase2_status",
        "phase2_pattern_chart",
        # Phase 3
        "phase3_used",
        "phase3_parameter_level",
        "phase3_signal_type",
        "phase3_hh_is_15min",
        "phase3_protection_level",
        "phase3_protection_held",
        "phase3_target_level",
        # Behaviour candle (Phase 3)
        "behaviour_candle_time",
        "behaviour_candle_close",
        "phase3_manipulation_candle_time",
        "phase3_manipulation_prev_candle_time",
        "phase3_manipulation_initial_check_candle_time",
        # Phase 3 diagnostics (when activated but didn't complete)
        "phase3_exit_stage",
        "phase3_exit_reason",
        # Exit (options leg — actual exit instant + reason; futures restarts after this)
        "event_exit_reason",
        "event_exit_time",
    ]

    with open(output_csv, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, restval="")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    print(f"Backtest complete. Wrote {len(rows)} rows to {output_csv}")

    completed_path = None
    try:
        completed_path = write_banknifty_completed_trades(output_csv)
        cdf = pd.read_csv(completed_path)
        s = summarize_completed_trades(cdf)
        print(
            f"Completed trades: {s['n']} total ({s['wins']} wins, {s['losses']} losses) "
            f"-> {completed_path}"
        )
    except Exception as exc:
        logger.warning("Completed trades export failed: %s", exc)

    compare_base = os.environ.get("SWING_BACKTEST_COMPARE_COMPLETED", "").strip()
    if compare_base and completed_path is not None:
        try:
            print_completed_trades_comparison(completed_path, compare_base)
        except Exception as exc:
            logger.warning("Completed trades comparison failed: %s", exc)

    return output_csv


if __name__ == "__main__":
    from swing_reversal_system.backtest.load_repo_env import load_repo_dotenv

    load_repo_dotenv()
    # CLI: default `BACKTEST_CONFIG`; `rh` → Setup2 RH (paramwick ON); `rh_pw_on_long` / `rh-long`
    # → long-range Setup2 RH paramwick ON (noop); `rh-long-breeze` → same with Breeze; `setup3` → Setup3;
    # `setup1_parameter_off` / `parameter-off` → Setup1 with close>parameter only (paramwick off).
    # `setup1-long` → Setup1 Mar 2023–Mar 2026 (noop); `setup1-long-parameter-off` → same + paramwick off.
    cfg: BacktestConfig = BACKTEST_CONFIG
    if len(sys.argv) > 1:
        arg = sys.argv[1].strip().lower()
        if arg in ("rh", "--rh", "setup2_rh"):
            cfg = BACKTEST_CONFIG_RH
        elif arg in (
            "rh_pw_on_long",
            "rh-long",
            "rh_long_pw_on",
            "setup2_rh_paramwick_on_long",
        ):
            cfg = BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG
        elif arg in (
            "rh-long-breeze",
            "rh_long_breeze",
            "setup2_rh_paramwick_on_long_breeze",
        ):
            cfg = BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG_BREEZE
        elif arg in (
            "setup1_parameter_off",
            "setup1-parameter-off",
            "parameter-off",
            "parameter_off",
        ):
            cfg = BACKTEST_CONFIG_SETUP1_PARAMETER_OFF
        elif arg in ("setup1-long", "setup1_long", "setup1-long-default"):
            cfg = BACKTEST_CONFIG_SETUP1_LONG
        elif arg in (
            "setup1-long-parameter-off",
            "setup1_long_parameter_off",
            "setup1-long-param-off",
        ):
            cfg = BACKTEST_CONFIG_SETUP1_LONG_PARAMETER_OFF
        elif arg in ("setup3", "--setup3", "3"):
            cfg = BACKTEST_CONFIG_SETUP3

    broker_name = getattr(cfg, "broker", "dhan")
    force_noop = os.environ.get("SWING_BACKTEST_NOOP", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ) or (
        len(sys.argv) > 2 and sys.argv[2].strip().lower() in ("noop", "--noop")
    )

    if force_noop and cfg.output_csv and cfg.setup_name == "setup3":
        root, ext = os.path.splitext(cfg.output_csv)
        if not root.endswith("_noop"):
            cfg = replace(cfg, output_csv=f"{root}_noop{ext}")

    if force_noop:
        provider = NoopBrokerDataProvider()
    elif broker_name == "breeze":
        # Prefer environment variable; fall back to the user's provided token
        # so the script can be run directly without extra shell wiring.
        session_token = (os.environ.get("BREEZE_SESSION_TOKEN") or "").strip()
        if not session_token:
            raise RuntimeError(
                "BREEZE_SESSION_TOKEN environment variable is required for breeze broker."
            )
        provider = BreezeBrokerDataProvider(session_token=session_token)
    elif broker_name == "dhan":
        access_token = os.environ.get("DHAN_ACCESS_TOKEN")
        client_id = os.environ.get("DHAN_CLIENT_ID")
        if not access_token:
            raise RuntimeError(
                "DHAN_ACCESS_TOKEN environment variable is required for dhan broker."
            )
        provider = DhanBrokerDataProvider(access_token=access_token, client_id=client_id)
    else:
        provider = NoopBrokerDataProvider()

    path = run_backtest(cfg, broker_provider=provider)
    print(f"Backtest CSV written to: {path}")
