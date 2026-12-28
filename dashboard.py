#!/usr/bin/env python3
r"""
Swing Reversal Dashboard Backend
================================

Serves the repurposed `dashboard.html` (a Spread Engine UI) with data from the
swing-reversal strategy.

Run from the parent of `swing_reversal_system`:

    cd C:\Algos\NSE\FnO\Swing_Reversal_Harry
    python dashboard.py

Then open http://127.0.0.1:8050 in a browser.

Data sources
------------
- Backtest CSVs inside `swing_reversal_system/data/backtests/`
- Historical option 1m CSVs inside `swing_reversal_system/data/historical/options/`
- Optional live state from `swing_reversal_system/trade_setups.db` (SetupDB)
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
DASHBOARD_HTML = HERE / "dashboard.html"

# The strategy code/data lives inside a nested `swing_reversal_system` folder.
# In the deployed VPS layout the source is bundled in the binary, so fall back
# gracefully when the local source folder is not present.
_nested = HERE / "swing_reversal_system 2"
if _nested.is_dir():
    _candidates = [d for d in _nested.iterdir() if d.is_dir() and d.name == "swing_reversal_system"]
else:
    _candidates = []
if not _candidates and (HERE / "swing_reversal_system").is_dir():
    _candidates.append(HERE / "swing_reversal_system")
PROJECT_DIR = _candidates[0] if _candidates else HERE
BACKTEST_DIR = PROJECT_DIR / "data" / "backtests"
OPTIONS_DIR = PROJECT_DIR / "data" / "historical" / "options"
FUTURES_FILE = PROJECT_DIR / "data" / "historical" / "futures" / "BANKNIFTY_FUTURES.csv"
LIVE_DB = Path(os.environ.get("TRADE_SETUPS_DB") or HERE / "trade_setups.db")

IST = timezone(timedelta(hours=5, minutes=30))

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(title="Swing Reversal Dashboard")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory "live trading" symbol selection.
_state: Dict[str, Any] = {
    "live_symbols": set(),
    "trade_flag": False,
    "last_refresh": None,
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_ist() -> datetime:
    return datetime.now(IST)


def _discover_backtest_files() -> List[Path]:
    """Return backtest CSVs, most recently modified first."""
    if not BACKTEST_DIR.is_dir():
        return []
    files = [p for p in BACKTEST_DIR.glob("*.csv") if p.stat().st_size > 1]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def _pick_default_backtest() -> Optional[Path]:
    files = _discover_backtest_files()
    # Prefer non-empty completed_trades files, largest first.
    completed = [p for p in files if "_completed_trades" in p.name]
    for p in completed:
        try:
            df = pd.read_csv(p)
            if len(df) > 0:
                return p
        except Exception:
            continue
    # Fallback to any non-empty CSV.
    for p in files:
        try:
            df = pd.read_csv(p)
            if len(df) > 0:
                return p
        except Exception:
            continue
    return files[0] if files else None


def _parse_iso(s: Any) -> Optional[datetime]:
    if pd.isna(s) or s is None or str(s).strip() == "":
        return None
    try:
        return pd.to_datetime(s)
    except Exception:
        return None


def _read_backtest_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    return df


def _symbol_from_row(row: pd.Series) -> str:
    """Build a dashboard symbol from a backtest row."""
    strike = int(row.get("strike", 0)) if pd.notna(row.get("strike")) else 0
    ot = str(row.get("option_type", "")).upper() or "CE"
    expiry = str(row.get("expiry", "")).upper()
    return f"BANKNIFTY_{strike}_{ot}_{expiry}" if expiry else f"BANKNIFTY_{strike}_{ot}"


def _is_open(row: pd.Series) -> bool:
    return pd.isna(row.get("exit_time")) or str(row.get("exit_time")).strip() == ""


def _pnl_points(row: pd.Series) -> Optional[float]:
    gp = row.get("gain_points")
    if pd.notna(gp):
        try:
            return float(gp)
        except Exception:
            pass
    ep = row.get("entry_price")
    xp = row.get("exit_price")
    if pd.notna(ep) and pd.notna(xp):
        try:
            return float(xp) - float(ep)
        except Exception:
            pass
    return None


def _pnl_pct(row: pd.Series) -> Optional[float]:
    gp = row.get("gain_pct")
    if pd.notna(gp):
        try:
            return float(gp)
        except Exception:
            pass
    ep = row.get("entry_price")
    xp = row.get("exit_price")
    if pd.notna(ep) and pd.notna(xp) and float(ep) != 0:
        try:
            return 100.0 * (float(xp) - float(ep)) / float(ep)
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# Mapping swing-reversal data -> spread-engine dashboard schema
# ---------------------------------------------------------------------------


def _row_to_spread(row: pd.Series, live_symbols: set) -> Dict[str, Any]:
    """Convert a backtest/live row into the dashboard's spread object."""
    sym = _symbol_from_row(row)
    is_open = _is_open(row)
    pnl = _pnl_points(row)
    pnl_pct = _pnl_pct(row)
    side = str(row.get("option_type", "CE")).upper()

    entry_price = row.get("entry_price")
    exit_price = row.get("exit_price")
    phase2_close = row.get("phase2_close")
    udp = row.get("udp")
    ldp = row.get("ldp")
    target = row.get("phase3_target_level")

    long_px = float(entry_price) if pd.notna(entry_price) else None
    short_px = float(exit_price) if pd.notna(exit_price) else long_px

    # If still open, mark the current "short" side as the entry price as well
    # so the chart band still renders; for closed trades short_px = exit price.
    if short_px is None:
        short_px = long_px

    # Decision-box bands: use UDP/LDP if present, otherwise derive from close.
    upper = float(udp) if pd.notna(udp) else None
    lower = float(ldp) if pd.notna(ldp) else None
    mean = ((upper + lower) / 2.0) if upper is not None and lower is not None else None
    std = ((upper - lower) / 4.0) if upper is not None and lower is not None else None

    # Dashboard signal semantics: for an open setup the side is the live signal;
    # for a closed row we convert outcome to a historical signal tag.
    if is_open:
        signal = "LONG" if side == "CE" else "SHORT"
    else:
        outcome = str(row.get("outcome", "")).lower()
        signal = "LONG" if outcome == "win" else "SHORT" if outcome == "loss" else None

    in_live = sym in live_symbols

    return {
        "symbol": sym,
        "kind": "OPTION",
        "signal": signal,
        "long_spread": long_px,
        "short_spread": short_px,
        "mean": mean,
        "upper": upper,
        "lower": lower,
        "std": std,
        "has_stats": True,
        "has_quote": long_px is not None,
        "stale": False,
        "in_position": is_open,
        "position_side": side if is_open else None,
        "open_pnl": pnl if is_open else 0.0,
        "pnl_mult": 1,
        # Margin fields are placeholders; the dashboard renders them if present.
        "margin": 0.0,
        "margin_src": "estimate",
        "margin_add_long": 0.0,
        "margin_add_short": 0.0,
        # Labels shown in the symbol sub-line.
        "front_label": f"{int(row.get('strike', 0))}",
        "back_label": side,
        "front_base": "BANKNIFTY",
        "back_base": side,
        "leg_lots": [1, 1],
        # Extra swing-reversal metadata (dashboard ignores unknown keys).
        "_swing_time": row.get("swing_time"),
        "_activation_time": row.get("activation_time"),
        "_entry_time": row.get("entry_time"),
        "_exit_time": row.get("exit_time"),
        "_pattern_label": row.get("pattern_label"),
        "_phase3_signal_type": row.get("phase3_signal_type"),
        "_in_live": in_live,
    }


def _row_to_position(sym: str, row: pd.Series) -> Dict[str, Any]:
    side = str(row.get("option_type", "CE")).upper()
    entry_price = float(row.get("entry_price")) if pd.notna(row.get("entry_price")) else 0.0
    pnl = _pnl_points(row) or 0.0
    return {
        "side": side,
        "entry_time": str(row.get("entry_time", "")),
        "entry_spread": entry_price,
        "frozen_mean": float(row.get("phase2_close")) if pd.notna(row.get("phase2_close")) else 0.0,
        "mean": float(row.get("phase2_close")) if pd.notna(row.get("phase2_close")) else 0.0,
        "current_spread": entry_price,
        "open_pnl": pnl,
        "exp_exit_pnl": pnl,
        "margin": 0.0,
        "entry_prices": {"front": entry_price, "back": 0.0},
        "pnl_mult": 1,
    }


def _row_to_closed_trade(row: pd.Series) -> Dict[str, Any]:
    sym = _symbol_from_row(row)
    side = str(row.get("option_type", "CE")).upper()
    pnl = _pnl_points(row) or 0.0
    pct = _pnl_pct(row) or 0.0
    return {
        "Symbol": sym,
        "Side": side,
        "Mode": "BACKTEST",
        "Exit Reason": str(row.get("event_exit_reason", "")) or str(row.get("outcome", "")),
        "Entry Time": str(row.get("entry_time", "")),
        "Exit Time": str(row.get("exit_time", "")),
        "Entry Spread": float(row.get("entry_price")) if pd.notna(row.get("entry_price")) else 0.0,
        "Exit Spread": float(row.get("exit_price")) if pd.notna(row.get("exit_price")) else 0.0,
        "Front PnL": pnl,
        "Back PnL": 0.0,
        "Rs per Spread Pt": 1,
        "Total PnL": pnl,
        "Exec Status": "OK",
        # Extra
        "GainPct": pct,
    }


# ---------------------------------------------------------------------------
# Live state (optional)
# ---------------------------------------------------------------------------


def _expiry_token_for_date(d: date) -> str:
    """Map a trade date to its BankNifty monthly expiry token (e.g. JAN2026)."""
    from calendar import monthrange

    trade_d = d
    year = trade_d.year
    month = trade_d.month
    for k in range(0, 3):
        m = month + k
        y = year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        last_day = monthrange(y, m)[1]
        dt = date(y, m, last_day)
        offset = (dt.weekday() - 1) % 7
        lt = dt - timedelta(days=offset)
        if lt >= trade_d:
            return lt.strftime("%b").upper() + str(y)
    return trade_d.strftime("%b").upper() + str(trade_d.year)


def _load_live_setups() -> pd.DataFrame:
    """Load live setups from all setup-specific DBs and merge."""
    db_paths = [LIVE_DB]
    if not os.environ.get("TRADE_SETUPS_DB"):
        # Production: three setup-specific DBs next to dashboard.py.
        db_paths = [
            HERE / "trade_setups_setup1.db",
            HERE / "trade_setups_setup2.db",
            HERE / "trade_setups_setup3.db",
        ]

    frames: List[pd.DataFrame] = []
    for db_path in db_paths:
        if not db_path.is_file():
            continue
        try:
            with sqlite3.connect(str(db_path)) as conn:
                df = pd.read_sql_query(
                    "SELECT * FROM setups ORDER BY updated_at DESC LIMIT 500", conn
                )
            if not df.empty:
                setup_name = db_path.stem.replace("trade_setups_", "")
                df["_dashboard_setup"] = setup_name
                frames.append(df)
        except Exception:
            continue

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True).sort_values(
        "updated_at", ascending=False
    ).head(500)


def _parse_json_cell(cell: Any) -> Optional[Dict[str, Any]]:
    if pd.isna(cell) or cell is None or str(cell).strip() == "":
        return None
    try:
        return json.loads(str(cell))
    except Exception:
        return None


def _symbol_from_live_setup(row: pd.Series) -> str:
    """Build dashboard symbol from a live setup DB row."""
    strike = int(row.get("selected_strike", 0)) if pd.notna(row.get("selected_strike")) else 0
    side = str(row.get("active_side", "CE")).upper() or "CE"
    act_t = _parse_iso(row.get("activation_time"))
    if act_t is not None:
        expiry = _expiry_token_for_date(act_t.date())
    else:
        swing_t = _parse_iso(row.get("swing_time"))
        expiry = _expiry_token_for_date(swing_t.date()) if swing_t is not None else ""
    return f"BANKNIFTY_{strike}_{side}_{expiry}" if expiry else f"BANKNIFTY_{strike}_{side}"


def _live_setup_to_spread(row: pd.Series, live_symbols: set) -> Dict[str, Any]:
    """Convert a live setup DB row into the dashboard's spread object."""
    sym = _symbol_from_live_setup(row)
    status = str(row.get("status", "")).lower()
    side = str(row.get("active_side", "CE")).upper() or "CE"
    signal_json = _parse_json_cell(row.get("signal"))
    calc_json = _parse_json_cell(row.get("calculations"))

    is_open = status in ("swing_detected", "activated", "signaled")
    entry_price = signal_json.get("entry_price") if signal_json else None
    exit_price = signal_json.get("exit_price") if signal_json else None

    long_px = float(entry_price) if entry_price is not None else None
    short_px = float(exit_price) if exit_price is not None else long_px
    if short_px is None:
        short_px = long_px

    calc = calc_json or {}
    udp = calc.get("zone_upper")
    ldp = calc.get("zone_lower")
    upper = float(udp) if udp is not None else None
    lower = float(ldp) if ldp is not None else None
    mean = ((upper + lower) / 2.0) if upper is not None and lower is not None else None
    std = ((upper - lower) / 4.0) if upper is not None and lower is not None else None

    # P&L: if we have entry+exit, use difference; otherwise open P&L is unknown (0 placeholder).
    pnl = None
    if long_px is not None and short_px is not None:
        pnl = short_px - long_px
    elif long_px is not None and status == "signaled":
        # Live paper position still open; dashboard will show open P&L once exit is recorded.
        pnl = 0.0

    signal = None
    if is_open:
        signal = "LONG" if side == "CE" else "SHORT"
    elif status == "closed":
        signal = "LONG" if (pnl is not None and pnl >= 0) else "SHORT" if (pnl is not None and pnl < 0) else None

    return {
        "symbol": sym,
        "kind": "OPTION",
        "signal": signal,
        "long_spread": long_px,
        "short_spread": short_px,
        "mean": mean,
        "upper": upper,
        "lower": lower,
        "std": std,
        "has_stats": True,
        "has_quote": long_px is not None,
        "stale": False,
        "in_position": is_open,
        "position_side": side if is_open else None,
        "open_pnl": pnl if is_open else 0.0,
        "pnl_mult": 1,
        "margin": 0.0,
        "margin_src": "estimate",
        "margin_add_long": 0.0,
        "margin_add_short": 0.0,
        "front_label": f"{int(row.get('selected_strike', 0))}",
        "back_label": f"{side} | {row.get('_dashboard_setup', 'setup')}",
        "front_base": "BANKNIFTY",
        "back_base": side,
        "leg_lots": [1, 1],
        "_swing_time": row.get("swing_time"),
        "_activation_time": row.get("activation_time"),
        "_entry_time": signal_json.get("entry_time") if signal_json else None,
        "_exit_time": None,
        "_pattern_label": calc.get("structure_pattern_label"),
        "_phase3_signal_type": signal_json.get("phase3_signal_type") if signal_json else None,
        "_in_live": sym in live_symbols,
        "_mode": "LIVE",
    }


def _live_setup_to_position(sym: str, row: pd.Series) -> Dict[str, Any]:
    side = str(row.get("active_side", "CE")).upper()
    signal_json = _parse_json_cell(row.get("signal"))
    calc_json = _parse_json_cell(row.get("calculations"))
    calc = calc_json or {}
    entry_price = float(signal_json["entry_price"]) if signal_json and "entry_price" in signal_json else 0.0
    return {
        "side": side,
        "entry_time": signal_json.get("entry_time") if signal_json else "",
        "entry_spread": entry_price,
        "frozen_mean": float(calc.get("phase2_close", 0)) if calc.get("phase2_close") else 0.0,
        "mean": float(calc.get("phase2_close", 0)) if calc.get("phase2_close") else 0.0,
        "current_spread": entry_price,
        "open_pnl": 0.0,
        "exp_exit_pnl": 0.0,
        "margin": 0.0,
        "entry_prices": {"front": entry_price, "back": 0.0},
        "pnl_mult": 1,
    }


def _live_setup_to_closed_trade(row: pd.Series) -> Dict[str, Any]:
    sym = _symbol_from_live_setup(row)
    side = str(row.get("active_side", "CE")).upper()
    signal_json = _parse_json_cell(row.get("signal"))
    entry_price = float(signal_json["entry_price"]) if signal_json and "entry_price" in signal_json else 0.0
    exit_price = float(signal_json["exit_price"]) if signal_json and "exit_price" in signal_json else 0.0
    pnl = exit_price - entry_price if signal_json and "exit_price" in signal_json else 0.0
    return {
        "Symbol": sym,
        "Side": side,
        "Mode": "LIVE PAPER",
        "Exit Reason": str(row.get("end_reason", "")),
        "Entry Time": signal_json.get("entry_time") if signal_json else "",
        "Exit Time": "",
        "Entry Spread": entry_price,
        "Exit Spread": exit_price,
        "Front PnL": pnl,
        "Back PnL": 0.0,
        "Rs per Spread Pt": 1,
        "Total PnL": pnl,
        "Exec Status": "OK",
    }


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


@app.get("/")
def serve_dashboard():
    if not DASHBOARD_HTML.is_file():
        raise HTTPException(status_code=404, detail="dashboard.html not found")
    return FileResponse(str(DASHBOARD_HTML))


@app.get("/api/state")
def api_state(backtest: Optional[str] = None, live: bool = False) -> Dict[str, Any]:
    """Main dashboard data endpoint.

    - If `live=true` or trade_setups.db has recent setups, live data is used.
    - Otherwise falls back to the selected backtest CSV.
    """
    _state["last_refresh"] = _now_ist()

    live_df = _load_live_setups()
    use_live = live or (
        not live_df.empty
        and not backtest
        and _has_today_live_setups(live_df)
    )

    spreads: List[Dict[str, Any]] = []
    positions: Dict[str, Any] = {}
    closed_trades: List[Dict[str, Any]] = []
    total_pnl = 0.0
    open_pnl = 0.0
    open_count = 0
    source_file = ""

    if use_live:
        # Live paper-trading mode.
        for _, row in live_df.iterrows():
            spread = _live_setup_to_spread(row, _state["live_symbols"])
            spreads.append(spread)
            pnl = spread.get("open_pnl") or 0.0
            if spread["in_position"]:
                open_count += 1
                open_pnl += pnl
                positions[spread["symbol"]] = _live_setup_to_position(spread["symbol"], row)
            elif str(row.get("status", "")).lower() == "closed":
                total_pnl += pnl
                closed_trades.append(_live_setup_to_closed_trade(row))
        source_file = str(LIVE_DB.name)
    else:
        # Backtest mode.
        if backtest:
            path = BACKTEST_DIR / backtest
            if not path.is_file():
                raise HTTPException(status_code=404, detail="Backtest file not found")
        else:
            path = _pick_default_backtest()

        if path is None:
            return {
                "total_pnl": 0,
                "open_positions": 0,
                "available_capital": 0,
                "margin_in_use": 0,
                "margin_standalone_sum": 0,
                "stats_age_secs": 0,
                "trade_flag": _state["trade_flag"],
                "live_bases": [],
                "live_symbols": sorted(_state["live_symbols"]),
                "ts": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
                "spreads": [],
                "positions": {},
                "closed_pnl": 0,
                "open_pnl": 0,
                "closed_trades": [],
            }

        df = _read_backtest_csv(path)
        source_file = path.name
        for _, row in df.iterrows():
            spread = _row_to_spread(row, _state["live_symbols"])
            spreads.append(spread)
            pnl = _pnl_points(row)
            if pnl is not None:
                total_pnl += pnl
            if spread["in_position"]:
                open_count += 1
                open_pnl += pnl or 0.0
                sym = spread["symbol"]
                positions[sym] = _row_to_position(sym, row)
            else:
                closed_trades.append(_row_to_closed_trade(row))

    live_bases = sorted({"BANKNIFTY"})

    return {
        "total_pnl": round(total_pnl + open_pnl, 2),
        "open_positions": open_count,
        "available_capital": 1_000_000,  # placeholder capital in INR
        "margin_in_use": 0.0,
        "margin_standalone_sum": 0.0,
        "stats_age_secs": 0,
        "trade_flag": _state["trade_flag"],
        "live_bases": live_bases,
        "live_symbols": sorted(_state["live_symbols"]),
        "ts": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "spreads": spreads,
        "positions": positions,
        "closed_pnl": round(total_pnl, 2),
        "open_pnl": round(open_pnl, 2),
        "closed_trades": closed_trades,
        "_source_file": source_file,
        "_mode": "live" if use_live else "backtest",
    }


def _has_today_live_setups(live_df: pd.DataFrame) -> bool:
    """Return True if any setup was updated today."""
    if live_df.empty or "updated_at" not in live_df.columns:
        return False
    today = _now_ist().date().isoformat()
    for val in live_df["updated_at"]:
        try:
            if str(val).startswith(today):
                return True
        except Exception:
            pass
    return False


@app.post("/api/live_filter")
def api_live_filter(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Update which symbols are marked as LIVE."""
    live = set(payload.get("live", []))
    _state["live_symbols"] = live
    _state["trade_flag"] = len(live) > 0
    return {"ok": True, "live": sorted(live), "trade_flag": _state["trade_flag"]}


@app.get("/api/download/positions")
def download_positions(backtest: Optional[str] = None):
    """Return open positions as CSV."""
    data = api_state(backtest=backtest)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Symbol", "Side", "Entry Time", "Entry Spread", "Frozen Mean",
        "Current Spread", "Open PnL", "Exp Exit PnL", "Margin", "Front Entry", "Back Entry", "Rs/Pt"
    ])
    for sym, p in data.get("positions", {}).items():
        ep = p.get("entry_prices", {})
        writer.writerow([
            sym, p.get("side"), p.get("entry_time"), p.get("entry_spread"),
            p.get("frozen_mean"), p.get("current_spread"), p.get("open_pnl"),
            p.get("exp_exit_pnl"), p.get("margin"), ep.get("front"), ep.get("back"), p.get("pnl_mult")
        ])
    output.seek(0)
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode()),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=positions.csv"},
    )


@app.get("/api/download/trades")
def download_trades(range: Optional[str] = None, backtest: Optional[str] = None):
    """Return closed trades as CSV."""
    data = api_state(backtest=backtest)
    trades = data.get("closed_trades", [])
    output = io.StringIO()
    if trades:
        writer = csv.DictWriter(output, fieldnames=trades[0].keys())
        writer.writeheader()
        writer.writerows(trades)
    output.seek(0)
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode()),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=trades.csv"},
    )


@app.get("/api/download/orders")
def download_orders():
    """Stub: swing-reversal backtest output does not contain individual orders."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["time", "symbol", "side", "qty", "price", "status"])
    output.seek(0)
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode()),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=orders.csv"},
    )


@app.get("/api/journal/summary")
def journal_summary(backtest: Optional[str] = None) -> Dict[str, Any]:
    data = api_state(backtest=backtest)
    trades = data.get("closed_trades", [])
    if not trades:
        return {"trades": 0, "days": 0, "first": "", "last": ""}
    times = [t["Exit Time"] for t in trades if t.get("Exit Time")]
    # Parse just the date portion.
    dates = set()
    for t in times:
        try:
            dates.add(pd.to_datetime(t).date().isoformat())
        except Exception:
            pass
    sorted_times = sorted(times)
    return {
        "trades": len(trades),
        "days": len(dates),
        "first": sorted_times[0] if sorted_times else "",
        "last": sorted_times[-1] if sorted_times else "",
    }


def _find_option_csv(strike: int, option_type: str, expiry: str) -> Optional[Path]:
    """Locate a 1m option CSV matching strike/side/expiry."""
    if not OPTIONS_DIR.is_dir():
        return None
    option_type = option_type.upper()
    expiry = expiry.upper()
    candidates = [
        OPTIONS_DIR / f"BANKNIFTY_{strike}_{option_type}_{expiry}_1min.csv",
        OPTIONS_DIR / f"BANKNIFTY_{strike}_{option_type}_1min.csv",
    ]
    for c in candidates:
        if c.is_file():
            return c
    # Fallback: any file containing strike and side.
    for c in OPTIONS_DIR.glob("*.csv"):
        name = c.name.upper()
        if f"_{strike}_" in name and f"_{option_type}_" in name:
            return c
    return None


def _resample_to_5min(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.set_index("timestamp").sort_index()
    return (
        df[["open", "high", "low", "close"]]
        .resample("5min")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
        .reset_index()
    )


@app.get("/api/history/{sym}")
def api_history(sym: str):
    """Return 5m OHLC history for an option strike symbol.

    Symbol format: BANKNIFTY_<strike>_<CE|PE>_<expiry>
    """
    parts = sym.upper().split("_")
    if len(parts) < 4:
        return {"error": "Symbol must be BANKNIFTY_<strike>_<CE|PE>_<expiry>"}
    try:
        strike = int(parts[1])
        option_type = parts[2]
        expiry = parts[3]
    except Exception:
        return {"error": "Invalid symbol format"}

    csv_path = _find_option_csv(strike, option_type, expiry)
    if not csv_path:
        return {"error": f"No historical data found for {sym}"}

    try:
        df = pd.read_csv(csv_path)
        df5 = _resample_to_5min(df)
    except Exception as e:
        return {"error": f"Failed to load data: {e}"}

    if df5.empty:
        return {"error": "No resampled data"}

    # Use close price as the "spread" series; bands come from the matching backtest row.
    backtest = _read_backtest_csv(_pick_default_backtest()) if _pick_default_backtest() else pd.DataFrame()
    row_match = backtest[
        (backtest["strike"] == strike)
        & (backtest["option_type"].str.upper() == option_type)
    ]
    row = row_match.iloc[0] if not row_match.empty else None

    if row is not None and pd.notna(row.get("udp")) and pd.notna(row.get("ldp")):
        upper = float(row["udp"])
        lower = float(row["ldp"])
        mean = (upper + lower) / 2.0
        std = (upper - lower) / 4.0
    else:
        mean = df5["close"].mean()
        std = df5["close"].std()
        upper = mean + std
        lower = mean - std

    return {
        "timestamps": df5["timestamp"].dt.strftime("%Y-%m-%d %H:%M").tolist(),
        "spread": df5["close"].tolist(),
        "mean": round(mean, 2),
        "upper": round(upper, 2),
        "lower": round(lower, 2),
        "std": round(std, 2) if pd.notna(std) else 0.0,
        "candles": len(df5),
        "source": "csv",
    }


@app.get("/api/backtests")
def api_backtests() -> List[Dict[str, str]]:
    return [{"id": p.name, "filename": p.name} for p in _discover_backtest_files()]


# ---------------------------------------------------------------------------
# Stubs for dashboard.html actions not meaningful in backtest mode
# ---------------------------------------------------------------------------


@app.post("/api/config")
def save_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": False, "message": "Config editing not implemented for backtest dashboard"}


@app.get("/api/config")
def load_config() -> Dict[str, Any]:
    return {"sections": []}


@app.post("/api/upload/{name}")
def upload_file(name: str) -> Dict[str, Any]:
    return {"ok": False, "message": "Upload not implemented"}


@app.post("/api/disc_action")
def disc_action(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": False, "message": "Discretionary trading not implemented in backtest dashboard"}


@app.post("/api/squareoff")
def squareoff() -> Dict[str, Any]:
    return {"ok": False, "message": "Square-off not implemented in backtest dashboard"}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("DASHBOARD_PORT", "8050"))
    print(f"Swing Reversal Dashboard: http://127.0.0.1:{port}")
    print(f"Project dir: {PROJECT_DIR}")
    print(f"Backtests:   {BACKTEST_DIR}")
    uvicorn.run(app, host="0.0.0.0", port=port)
