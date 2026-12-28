#!/usr/bin/env python3
"""
BankNifty Swing Reversal Strategy

After seller activation we pick the Call (CE) strike and trade it — betting price goes further UP
(pullback buy / continuation of the up move), not a reversal down.

Setup works for either CE or PE, one at a time. We do not look for the other strike until the setup is invalid.
Steps:
1. Futures move: find recent swing low (or swing high), then 2 consecutive candles with higher high (or lower low). Move = from close of first of those 2 candles: move_up > 100 (CE) or move_down > 100 (PE). Direction is fixed by the pattern. Then wait for seller (CE) or buyer (PE) activation; strike = floor(close at activation).
2. Phase 1 (options): CE protects a running low, PE a running high — anchor is setup-specific
   (Setup1: from futures swing_time; Setup2: session day-to-current bar). If broken → full reset.
3. Phase 2 (options): Higher highs from noted time; first candle must be hammer; protect/zone and 15min rule.
4. Once upper level reached, setup is protected.

Core logic lives in swing_reversal_engine.SwingReversalEngine (feed-based, same for backtest and live).
This module wraps the engine with print/logging and file-based analysis helpers.
"""

import os
from datetime import date, datetime, timedelta
from typing import Optional, List
from calendar import monthrange

import pandas as pd

from .swing_reversal_engine import (
    Candle,
    SetupState,
    SwingReversalEngine,
    FuturesEvent,
)


def _last_tuesday(year: int, month: int) -> date:
    """Return the last Tuesday for a given (year, month)."""
    last_day = monthrange(year, month)[1]
    d = date(year, month, last_day)
    # Python weekday: Monday=0, Tuesday=1, ..., Sunday=6.
    offset = (d.weekday() - 1) % 7
    return d - timedelta(days=offset)

def higher_timeframe_aggregation(df: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Aggregate the dataframe to a higher timeframe"""

    rule = "5min" if timeframe == "5min" else "15min"
    df_res = df.copy()
    df_res["timestamp"] = pd.to_datetime(df_res["timestamp"])
    df_res = df_res.set_index("timestamp")
    ohlc = (
        df_res[["open", "high", "low", "close"]]
        .resample(rule)
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
        .reset_index()
    )
    return ohlc

def _expiry_token_for_date(d: datetime) -> str:
    """
    Map a trade date to its monthly expiry token (e.g. FEB2026).

    We choose the first month whose *last Tuesday* is >= the trade date.
    Example: 28 Jan 2026 falls into the Feb 2026 expiry (last Tuesday of Feb).
    """
    trade_d = d.date() if isinstance(d, datetime) else d
    year = trade_d.year
    month = trade_d.month

    # Look at current month and the next two months as a safety margin.
    for k in range(0, 3):
        m = month + k
        y = year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        lt = _last_tuesday(y, m)
        if lt >= trade_d:
            month_abbr = lt.strftime("%b").upper()
            return f"{month_abbr}{y}"

    # Fallback: use the trade date's own month/year.
    month_abbr = trade_d.strftime("%b").upper()
    return f"{month_abbr}{trade_d.year}"


class BankNiftySwingReversalStrategy:
    """
    BankNifty Swing Reversal Strategy — wraps SwingReversalEngine with logging.
    For backtest: use process_futures_candle / process_option_candle as before.
    For live: use engine directly (engine.feed_futures_candle, engine.state, engine.evaluate_current_futures).
    """

    def __init__(self, min_move_points: float = 100.0):
        self.min_move_points = min_move_points
        self.engine = SwingReversalEngine(min_move_points=min_move_points)

    @property
    def setup(self) -> SetupState:
        """Current setup state (from engine)."""
        return self.engine.setup

    @property
    def futures_candles(self) -> List[Candle]:
        return self.engine.futures_candles

    @property
    def option_candles(self) -> List[Candle]:
        return self.engine.option_candles

    def reset_setup(self) -> None:
        """Reset setup state."""
        self.engine.reset_setup()

    def process_futures_candle(self, candle: Candle) -> Optional[dict]:
        """
        Process a futures candle (delegates to engine). Returns None; use setup for state.
        """
        ev = self.engine.feed_futures_candle(candle)
        if ev is None:
            return None
        if ev.kind == "move_detected":
            print(f"\n{'='*80}")
            print(f"STEP 1: Move detected! {ev.move_points:.1f} pts ({ev.direction})")
            print(f"  Base = close[-2]: {ev.move_start:.2f}  |  Extreme: {ev.move_end:.2f}  (20% pullback/bounce for activation)")
            print(f"{'='*80}\n")
        elif ev.kind == "seller_activated":
            print(f"{'='*80}")
            print(f"STEP 2: CE side — Seller activated! (time noted: {ev.activation_time})")
            print(f"  Move: {ev.move_points:.1f} pts  |  Topmost: {ev.topmost_point:.2f}")
            print(f"  Close at activation: {ev.activation_price:.2f}  |  Strike CE: {ev.strike}")
            print(f"{'='*80}\n")
        elif ev.kind == "buyer_activated":
            print(f"{'='*80}")
            print(f"STEP 2: PE side — Buyer activated! (time noted: {ev.activation_time})")
            print(f"  Move: {ev.move_points:.1f} pts  |  Bottom most: {ev.bottom_most_point:.2f}")
            print(f"  Close at activation: {ev.activation_price:.2f}  |  Strike PE: {ev.strike}")
            print(f"{'='*80}\n")
        return None
    
    def process_option_candle(self, candle: Candle) -> Optional[dict]:
        """
        Process an option candle (delegates to engine). Returns signal dict if setup complete, None otherwise.
        """
        had_activation = self.setup.active_side is not None
        had_options_setup = self.setup.options_setup_active
        protected_open_before = self.setup.protected_open
        zone_upper_before = self.setup.zone_upper

        signal = self.engine.feed_option_candle(candle)

        # Phase 1 breach: engine resets → we lost activation
        if had_activation and self.setup.active_side is None:
            print(f"\n⚠️ Phase 1 BREACHED: option bar at {candle.time} (L={candle.low:.2f} H={candle.high:.2f}) — full reset")
            return None
        # Phase 2 invalidated: options_setup was active, now cleared, no signal
        if had_options_setup and not self.setup.options_setup_active and signal is None and protected_open_before is not None:
            print(f"\n⚠️ Phase 2 INVALIDATED: Protected level ({protected_open_before:.2f}) broken at {candle.time}")
            print(f"   Price: {candle.low:.2f} < Protected level. Upper ({zone_upper_before}) was NOT reached. Searching for new higher high...")
        if signal:
            print(f"\n✅ Upper level reached! {candle.high:.2f} >= {self.setup.zone_upper:.2f}")
            print(f"   Phase 2 is now protected.")
            print(f"\n🎯 SIGNAL GENERATED!")
            print(f"  Time: {signal['entry_time']}")
            print(f"  Strike: {signal['strike']} {signal['active_side']}")
            print(f"  Entry Price: {signal['entry_price']:.2f}")
            print(f"  Zone: [{signal['zone_lower']:.2f}, {signal['zone_upper']:.2f}]")
        return signal


def load_futures_data(filepath: str, date_filter: Optional[str] = None) -> pd.DataFrame:
    """Load BankNifty futures data. Uses Postgres 1m store if DATABASE_URL is set, else CSV."""
    try:
        from options_strategy.swing_reversal_system.data.postgres_store import (
            postgres_is_available,
            read_futures,
            TF_5M,
        )
        if postgres_is_available():
            start = end = None
            if date_filter:
                target = pd.to_datetime(date_filter)
                start = target.normalize()
                end = start + timedelta(days=1)
            df = read_futures("BANKNIFTY", start=start, end=end, timeframe=TF_5M)
            if df is not None and not df.empty:
                if date_filter:
                    target_date = pd.to_datetime(date_filter).date()
                    df = df[df["timestamp"].dt.date == target_date]
                df = df.sort_values("timestamp").drop_duplicates(subset="timestamp").reset_index(drop=True)
                return df
    except Exception:
        pass
    df = pd.read_csv(filepath)
    if "timestamp" not in df.columns and "time" in df.columns:
        df = df.rename(columns={"time": "timestamp"})
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    for col in ("open", "high", "low", "close"):
        if col not in df.columns and col.capitalize() in df.columns:
            df[col] = df[col.capitalize()]
    if date_filter:
        target_date = pd.to_datetime(date_filter).date()
        df = df[df['timestamp'].dt.date == target_date]
    
    df = df.sort_values('timestamp').drop_duplicates(subset='timestamp').reset_index(drop=True)
    return df


def load_option_data(
    strike: int,
    option_type: str,
    options_dir: str,
    date_filter: Optional[str] = None,
    timeframe: str = "5min",
    extra_calendar_days_before: int = 0,
) -> Optional[pd.DataFrame]:
    """
    Load option data for a specific strike.

    Storage convention:
      - We **prefer** raw 1-minute data in files named:
        BANKNIFTY_{strike}_{option_type}_1min.csv
      - We also support legacy/expiry-coded names such as:
        BANKNIFTY_{strike}_{option_type}_FEB2026_1min.csv
      - For higher timeframes (e.g. 5min, 15min), we aggregate in-memory
        from the 1-minute file each time we need it.
    """
    # Prefer Postgres 1m store if available (read + resample in-memory).
    try:
        from options_strategy.swing_reversal_system.data.postgres_store import (
            postgres_is_available,
            read_options,
        )
        if postgres_is_available():
            start = end = None
            expiry_hint = None
            if date_filter:
                target = pd.to_datetime(date_filter)
                start = target.normalize() - timedelta(days=int(extra_calendar_days_before))
                end = target.normalize() + timedelta(days=2)
                # Use expiry matching the trade date so we don't pick a different month (e.g. no FEB for March backtest).
                expiry_hint = _expiry_token_for_date(target)
            df = read_options(
                "BANKNIFTY", strike, option_type,
                expiry=expiry_hint, start=start, end=end, timeframe=timeframe or "5min",
            )
            if df is not None and not df.empty:
                if date_filter:
                    target_date = pd.to_datetime(date_filter).date()
                    allowed_dates = {target_date, target_date + timedelta(days=1)}
                    for k in range(1, int(extra_calendar_days_before) + 1):
                        allowed_dates.add(target_date - timedelta(days=k))
                    df = df[df["timestamp"].dt.date.isin(allowed_dates)]
                df = df.sort_values("timestamp").drop_duplicates(subset="timestamp").reset_index(drop=True)
                return df
    except Exception:
        pass

    # Fallback: look for 1min file on disk.
    base_path: Optional[str] = None

    # 1) Preferred modern naming: BANKNIFTY_{strike}_{option_type}_1min.csv
    filename_1m = f"BANKNIFTY_{strike}_{option_type}_1min.csv"
    filepath_1m = os.path.join(options_dir, filename_1m)
    if os.path.exists(filepath_1m):
        base_path = filepath_1m
    else:
        # 2) Legacy / expiry-coded naming: BANKNIFTY_{strike}_{option_type}_FEB2026_1min.csv
        prefix = f"BANKNIFTY_{strike}_{option_type}_"
        suffix = "_1min.csv"
        candidates = [
            f
            for f in os.listdir(options_dir)
            if f.startswith(prefix) and f.endswith(suffix)
        ]

        # If we have a date_filter, prefer a file whose expiry token matches that expiry month.
        if candidates and date_filter:
            target = pd.to_datetime(date_filter)
            wanted_token = _expiry_token_for_date(target)  # e.g. FEB2026

            def _token_for(fname: str) -> Optional[str]:
                stem = os.path.splitext(fname)[0]
                parts = stem.split("_")
                return parts[3] if len(parts) >= 4 else None

            for fname in candidates:
                token = _token_for(fname)
                if token and token.upper() == wanted_token:
                    base_path = os.path.join(options_dir, fname)
                    break

        # Fallback: if still not resolved but we have some candidates and no
        # date_filter was specified, just pick the first.  When a date_filter IS
        # present we must NOT fall back to a different expiry (e.g. FEB when MAR
        # is needed) — return None so the caller can try downloading the right one.
        if base_path is None and candidates and not date_filter:
            base_path = os.path.join(options_dir, sorted(candidates)[0])

        # 3) Backwards-compatibility: if an old 5min file exists, we can still use it.
        if base_path is None:
            filename_5m = f"BANKNIFTY_{strike}_{option_type}_5min.csv"
            filepath_5m = os.path.join(options_dir, filename_5m)
            if not os.path.exists(filepath_5m):
                return None
            base_path = filepath_5m

    df = pd.read_csv(base_path)

    # Handle different column names
    if 'datetime' in df.columns:
        df['timestamp'] = pd.to_datetime(df['datetime'])
    elif 'timestamp' in df.columns:
        df['timestamp'] = pd.to_datetime(df['timestamp'])
    else:
        # Try first column
        df['timestamp'] = pd.to_datetime(df.iloc[:, 0])

    # Handle different price column names (case-insensitive)
    col_map = {
        'close': ['close', 'Close', 'CLOSE'],
        'open': ['open', 'Open', 'OPEN'],
        'high': ['high', 'High', 'HIGH'],
        'low': ['low', 'Low', 'LOW'],
    }

    for target_col, possible_cols in col_map.items():
        if target_col not in df.columns:
            for col in possible_cols:
                if col in df.columns:
                    df[target_col] = df[col]
                    break

    if date_filter:
        target_date = pd.to_datetime(date_filter).date()
        allowed_dates = {target_date, target_date + timedelta(days=1)}
        for k in range(1, int(extra_calendar_days_before) + 1):
            allowed_dates.add(target_date - timedelta(days=k))
        df = df[df["timestamp"].dt.date.isin(allowed_dates)]

    df = df.sort_values('timestamp').drop_duplicates(subset='timestamp').reset_index(drop=True)

    # Aggregate on the fly for higher timeframes.
    if timeframe == "1min" or not timeframe:
        return df
    if timeframe in ("5min", "15min"):
        df_res = higher_timeframe_aggregation(df, timeframe)
        return df_res

    return df

def analyze_day(futures_file: str, options_dir: str, date: str):
    """Analyze a specific day"""
    print(f"\n{'='*80}")
    print(f"ANALYZING: {date}")
    print(f"{'='*80}\n")
    
    # Load futures data
    futures_df = load_futures_data(futures_file, date)
    if futures_df.empty:
        print(f"⚠️ No futures data for {date}")
        return
    
    print(f"Loaded {len(futures_df)} futures candles")
    
    # Initialize strategy
    strategy = BankNiftySwingReversalStrategy(min_move_points=100.0)
    
    # Process futures candles first to detect move and seller activation
    for _, row in futures_df.iterrows():
        candle = Candle(
            time=row['timestamp'],
            open=float(row['open']),
            high=float(row['high']),
            low=float(row['low']),
            close=float(row['close']),
            volume=float(row.get('volume', 0))
        )
        
        strategy.process_futures_candle(candle)
    
    signals = []
    
    # Once CE or PE is activated, switch to option monitoring for that side
    if strategy.setup.active_side and strategy.setup.selected_strike:
        option_type = strategy.setup.active_side
        print(f"\n→ Loading option data for strike {strategy.setup.selected_strike} {option_type}...")
        option_df = load_option_data(
            strategy.setup.selected_strike,
            option_type,
            options_dir,
            date
        )
        if option_df is not None and not option_df.empty:
            print(f"  ✓ Loaded {len(option_df)} {option_type} candles")
            for _, opt_row in option_df.iterrows():
                opt_candle = Candle(
                    time=opt_row['timestamp'],
                    open=float(opt_row['open']),
                    high=float(opt_row['high']),
                    low=float(opt_row['low']),
                    close=float(opt_row['close']),
                    volume=float(opt_row.get('volume', 0))
                )
                signal = strategy.process_option_candle(opt_candle)
                if signal:
                    signal['option_type'] = option_type
                    signals.append(signal)
                    print(f"\n🎯 SIGNAL GENERATED!")
                    print(f"  Time: {signal['entry_time']}")
                    print(f"  Strike: {strategy.setup.selected_strike} {option_type}")
                    print(f"  Entry Price: {signal['entry_price']:.2f}")
                    print(f"  Zone: [{signal['zone_lower']:.2f}, {signal['zone_upper']:.2f}]")
                    print()
        else:
            print(f"  ✗ No {option_type} data available")
    
    return signals


def analyze_week(futures_file: str, options_dir: str, start_date: str):
    """Analyze a full week starting from start_date"""
    start = pd.to_datetime(start_date)
    dates = [start + timedelta(days=i) for i in range(7)]
    
    all_signals = []
    for date_obj in dates:
        date_str = date_obj.strftime("%Y-%m-%d")
        signals = analyze_day(futures_file, options_dir, date_str)
        if signals:
            all_signals.extend(signals)
    
    print(f"\n{'='*80}")
    print(f"WEEK ANALYSIS SUMMARY")
    print(f"{'='*80}")
    print(f"Total signals: {len(all_signals)}")
    for i, signal in enumerate(all_signals, 1):
        print(f"\nSignal {i}:")
        print(f"  Date: {signal['entry_time'].date()}")
        print(f"  Time: {signal['entry_time'].time()}")
        print(f"  Strike: {signal['strike']}")
        print(f"  Entry: {signal['entry_price']:.2f}")
        print(f"  Zone: [{signal['zone_lower']:.2f}, {signal['zone_upper']:.2f}]")
    
    return all_signals


if __name__ == "__main__":
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    futures_file = os.path.join(base, "NSE_BANKNIFTY1!, 5 (1).csv")
    options_dir = os.path.join(base, "data", "historical", "options_banknifty_2025_2026", "2026-02")
    
    # Test with Feb 3, 2026
    print("Testing with Feb 3, 2026 data...")
    signals = analyze_day(futures_file, options_dir, "2026-02-03")
    
    # Analyze full week
    print("\n\nAnalyzing full week (Feb 3-9, 2026)...")
    week_signals = analyze_week(futures_file, options_dir, "2026-02-03")

