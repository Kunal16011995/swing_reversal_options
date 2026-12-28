import os
import re
from datetime import datetime
from typing import List, Literal, Optional
from zoneinfo import ZoneInfo

# Naive timestamps in historical CSVs are NSE session wall time (Asia/Kolkata).
_CHART_DATA_TZ = ZoneInfo("Asia/Kolkata")

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from pydantic import BaseModel


APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(APP_DIR)  # swing_reversal_system

# Futures/options data
# Prefer the combined futures file used by the backtests (from options_strategy tree),
# but fall back to the local BANKNIFTY_FUTURES.csv if needed.
_COMBINED_FUTURES_FILE = os.path.join(
    os.path.dirname(ROOT_DIR),
    "options_strategy",
    "swing_reversal_system",
    "data",
    "historical",
    "futures",
    "BANKNIFTY_FUTURES_COMBINED.csv",
)
if os.path.exists(_COMBINED_FUTURES_FILE):
    FUTURES_FILE = _COMBINED_FUTURES_FILE
else:
    FUTURES_FILE = os.path.join(
        ROOT_DIR,
        "data",
        "historical",
        "futures",
        "BANKNIFTY_FUTURES.csv",
    )
OPTIONS_BASE_DIR = os.path.join(ROOT_DIR, "data", "historical", "options")
# Fallback options dir pointing to options_strategy tree (matches backtest logic)
OPTIONS_FALLBACK_DIR = os.path.join(
    os.path.dirname(ROOT_DIR),
    "options_strategy",
    "swing_reversal_system",
    "data",
    "historical",
    "options",
)
BACKTEST_DIR = os.path.join(ROOT_DIR, "data", "backtests")
# When chart server runs from options_strategy tree, also look in sibling swing_reversal_system for backtest CSVs (e.g. v3 March).
_REPO_ROOT = os.path.dirname(ROOT_DIR)
if "options_strategy" in ROOT_DIR:
    _FALLBACK_BACKTEST_DIR = os.path.normpath(os.path.join(ROOT_DIR, "..", "..", "swing_reversal_system", "data", "backtests"))
else:
    _FALLBACK_BACKTEST_DIR = os.path.join(_REPO_ROOT, "options_strategy", "swing_reversal_system", "data", "backtests")

STATIC_DIR = os.path.join(APP_DIR, "chart_app")


class Instrument(BaseModel):
    id: str
    symbol: str
    kind: Literal["futures", "option"]
    description: str


class BacktestFile(BaseModel):
    id: str
    filename: str


class BacktestMonthlyRow(BaseModel):
    """Aggregated completed-trade stats per calendar month (by exit time)."""

    month: str  # YYYY-MM
    trades: int
    wins: int
    losses: int
    total_gain_points: float
    win_rate_pct: float


class BacktestRow(BaseModel):
    index: int
    swing_time: str
    activation_time: str
    entry_time: Optional[str] = None
    exit_time: Optional[str] = None
    strike: int
    option_type: str
    expiry: Optional[str] = None  # e.g. MAR2026; used by frontend to load correct option data
    entry_price: Optional[float] = None
    exit_price: Optional[float] = None
    gain_points: Optional[float] = None
    gain_pct: Optional[float] = None
    # Phase 1
    phase1_protected: Optional[float] = None
    phase1_protected_low: Optional[float] = None
    phase1_protected_high: Optional[float] = None
    phase1_status: str
    # Phase 2
    phase2_protected: Optional[float] = None
    phase2_close: Optional[float] = None
    pattern_type: Optional[int] = None
    pattern_label: Optional[str] = None
    udp: Optional[float] = None
    ldp: Optional[float] = None
    phase2_status: str
    phase2_pattern_chart: Optional[str] = None
    # Phase 3 (optional metrics from engine backtest CSV)
    phase3_used: Optional[bool] = None
    phase3_parameter_level: Optional[float] = None
    phase3_signal_type: Optional[str] = None
    phase3_hh_is_15min: Optional[bool] = None
    phase3_protection_level: Optional[float] = None
    phase3_protection_held: Optional[bool] = None
    phase3_target_level: Optional[float] = None
    # Behaviour candle
    behaviour_candle_time: Optional[str] = None
    behaviour_candle_close: Optional[float] = None
    event_exit_reason: Optional[str] = None
    event_exit_time: Optional[str] = None
    # Rolling extremes / simple option LDP–UDP backtest (optional)
    sl_option_level: Optional[float] = None
    backtest_schema: Optional[str] = None
    session_day: Optional[str] = None


app = FastAPI(title="Traderbot12 Chart Server (Swing Reversal System)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve frontend under /app to keep /api paths working.
if os.path.isdir(STATIC_DIR):
    app.mount("/app", StaticFiles(directory=STATIC_DIR, html=True), name="static")


@app.get("/", include_in_schema=False)
def root_redirect():
    """Redirect bare root to the SPA at /app/."""
    return RedirectResponse(url="/app/")


_instruments_cache: List[Instrument] = []


def _discover_instruments() -> List[Instrument]:
    global _instruments_cache
    if _instruments_cache:
        return _instruments_cache

    instruments: List[Instrument] = []
    seen_ids: set = set()

    # Postgres: futures + options from 1m store
    try:
        from options_strategy.swing_reversal_system.data.postgres_store import (
            postgres_is_available,
            list_futures_symbols,
            list_option_instruments,
        )
        if postgres_is_available():
            for sym in list_futures_symbols():
                if "BANKNIFTY" in sym.upper():
                    iid = "futures:banknifty_5min"
                    if iid not in seen_ids:
                        seen_ids.add(iid)
                        instruments.append(
                            Instrument(
                                id=iid,
                                symbol="BANKNIFTY FUT 5min",
                                kind="futures",
                                description="BankNifty futures 5-minute OHLC",
                            )
                        )
            for (strike, option_type, expiry) in list_option_instruments("BANKNIFTY"):
                pretty = f"{expiry[:3]} {expiry[3:]}" if len(expiry) >= 5 else expiry
                iid = f"opt_pg:BANKNIFTY_{strike}_{option_type}_{expiry}"
                if iid not in seen_ids:
                    seen_ids.add(iid)
                    instruments.append(
                        Instrument(
                            id=iid,
                            symbol=f"BANKNIFTY {strike} {option_type} {pretty}",
                            kind="option",
                            description=f"Historical BANKNIFTY {strike} {option_type}",
                        )
                    )
    except Exception:
        pass

    # CSV fallback: BankNifty futures
    if "futures:banknifty_5min" not in seen_ids and os.path.exists(FUTURES_FILE):
        instruments.append(
            Instrument(
                id="futures:banknifty_5min",
                symbol="BANKNIFTY FUT 5min",
                kind="futures",
                description="BankNifty futures 5-minute OHLC",
            )
        )

    # Historical options under data/historical/options (CSV), with options_strategy fallback.
    def _walk_options_dir(base_dir: str):
        for root, _dirs, files in os.walk(base_dir):
            for filename in files:
                if not filename.startswith("BANKNIFTY_") or not filename.endswith(".csv"):
                    continue
                rel_path = os.path.relpath(os.path.join(root, filename), base_dir)
                stem = os.path.splitext(rel_path)[0]
                base = os.path.basename(stem)
                parts = base.split("_")
                if len(parts) < 3:
                    continue
                # BANKNIFTY_{strike}_{side}[_EXPIRY][_1min]
                _, strike, side, *rest = parts
                expiry_token = None
                for token in rest:
                    # Ignore timeframe tokens like 1min, 5min, etc.
                    if token.lower().endswith("min"):
                        continue
                    expiry_token = token
                    break

                # Pretty expiry for display: FEB2026 -> FEB 2026
                pretty_expiry = ""
                if expiry_token:
                    if len(expiry_token) >= 5:
                        pretty_expiry = f"{expiry_token[:3]} {expiry_token[3:]}"
                    else:
                        pretty_expiry = expiry_token

                symbol = f"BANKNIFTY {strike} {side}"
                if pretty_expiry:
                    symbol += f" {pretty_expiry}"

                inst_id = f"opt_hist:{stem}"
                if inst_id not in seen_ids:
                    seen_ids.add(inst_id)
                    instruments.append(
                        Instrument(
                            id=inst_id,
                            symbol=symbol,
                            kind="option",
                            description=f"Historical {symbol}",
                        )
                    )

    if os.path.isdir(OPTIONS_BASE_DIR):
        _walk_options_dir(OPTIONS_BASE_DIR)
    if os.path.isdir(OPTIONS_FALLBACK_DIR):
        _walk_options_dir(OPTIONS_FALLBACK_DIR)

    _instruments_cache = instruments
    return instruments


def _list_backtest_files() -> List[str]:
    seen: set = set()
    for dir_path in (BACKTEST_DIR, _FALLBACK_BACKTEST_DIR):
        if not os.path.isdir(dir_path):
            continue
        for f in os.listdir(dir_path):
            if f.lower().endswith(".csv"):
                seen.add(f)
    files = sorted(seen)
    return files


def _path_for_backtest_file(file_id: str) -> Optional[str]:
    """Return absolute path to backtest CSV, checking primary then fallback dir."""
    for dir_path in (BACKTEST_DIR, _FALLBACK_BACKTEST_DIR):
        path = os.path.join(dir_path, file_id)
        if os.path.isfile(path):
            return path
    return None


def _dedupe_df_by_column(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """Keep first row per distinct non-empty `col` value (stable order by `index` if present)."""
    if col not in df.columns:
        return df
    d = df.copy()
    ser = d[col].astype(str)
    valid = d[col].notna() & (ser.str.strip() != "") & (ser.str.lower() != "nan")
    with_val = d.loc[valid].copy()
    without = d.loc[~valid].copy()
    if "index" in with_val.columns:
        with_val = with_val.sort_values("index")
    else:
        with_val = with_val.sort_index()
    with_val = with_val.drop_duplicates(subset=[col], keep="first")
    out = pd.concat([with_val, without], ignore_index=True)
    if "index" in out.columns:
        out = out.sort_values("index").reset_index(drop=True)
    else:
        out = out.reset_index(drop=True)
    return out


def _monthly_rows_engine(df: pd.DataFrame, dedupe_entry_time: bool) -> List[BacktestMonthlyRow]:
    if dedupe_entry_time and "entry_time" in df.columns:
        df = _dedupe_df_by_column(df, "entry_time")
    if "exit_time" not in df.columns or "gain_points" not in df.columns:
        return []
    work = df.copy()
    gp = pd.to_numeric(work["gain_points"], errors="coerce")
    work["_gp"] = gp
    work = work[work["_gp"].notna()]
    work["_exit_dt"] = pd.to_datetime(work["exit_time"], errors="coerce")
    work = work[work["_exit_dt"].notna()]
    work["_ym"] = work["_exit_dt"].dt.strftime("%Y-%m")
    rows: List[BacktestMonthlyRow] = []
    for ym, grp in work.groupby("_ym", sort=True):
        g = grp["_gp"]
        wins = int((g > 0).sum())
        losses = int((g < 0).sum())
        n = int(len(grp))
        wr = (100.0 * wins / n) if n else 0.0
        rows.append(
            BacktestMonthlyRow(
                month=str(ym),
                trades=n,
                wins=wins,
                losses=losses,
                total_gain_points=float(g.sum()),
                win_rate_pct=round(wr, 2),
            )
        )
    return rows


def _monthly_rows_rolling(df: pd.DataFrame, dedupe_entry_time: bool) -> List[BacktestMonthlyRow]:
    if dedupe_entry_time and "entry_fut_time" in df.columns:
        df = _dedupe_df_by_column(df, "entry_fut_time")
    need = {"gain_points"}
    if not need.issubset(df.columns):
        return []
    work = df.copy()
    gp = pd.to_numeric(work["gain_points"], errors="coerce")
    work["_gp"] = gp
    work = work[work["_gp"].notna()]
    ex1 = (
        pd.to_datetime(work["exit_fut_time"], errors="coerce")
        if "exit_fut_time" in work.columns
        else pd.Series(pd.NaT, index=work.index)
    )
    if "event_exit_fut_time" in work.columns:
        ex2 = pd.to_datetime(work["event_exit_fut_time"], errors="coerce")
        work["_exit_dt"] = ex1.where(ex1.notna(), ex2)
    else:
        work["_exit_dt"] = ex1
    work = work[work["_exit_dt"].notna()]
    work["_ym"] = work["_exit_dt"].dt.strftime("%Y-%m")
    rows: List[BacktestMonthlyRow] = []
    for ym, grp in work.groupby("_ym", sort=True):
        g = grp["_gp"]
        wins = int((g > 0).sum())
        losses = int((g < 0).sum())
        n = int(len(grp))
        wr = (100.0 * wins / n) if n else 0.0
        rows.append(
            BacktestMonthlyRow(
                month=str(ym),
                trades=n,
                wins=wins,
                losses=losses,
                total_gain_points=float(g.sum()),
                win_rate_pct=round(wr, 2),
            )
        )
    return rows


def _cell_float(v) -> Optional[float]:
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except Exception:
        pass
    s = str(v).strip()
    if s == "" or s.lower() == "nan":
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _cell_str(v) -> Optional[str]:
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except Exception:
        pass
    s = str(v).strip()
    return None if s == "" or s.lower() == "nan" else s


def _rolling_extremes_backtest_rows(df: pd.DataFrame, omit_expiry: bool = False) -> List[BacktestRow]:
    """
    Map rolling_extremes_ldp_udp_backtest CSV rows to BacktestRow for the chart app.

    CSV columns: day, side, ref_time, ref_close, strike, ldp, udp, sl_index_level,
    entry_fut_time, exit_fut_time, event_exit_fut_time, exit_reason, entry_opt_px,
    exit_opt_px, gain_points, gain_pct, expiry
    """
    rows: List[BacktestRow] = []
    for _, row in df.iterrows():
        day_s = _cell_str(row.get("day"))
        if day_s is None:
            continue
        side = (_cell_str(row.get("side")) or "").upper()
        if side not in ("CE", "PE"):
            continue
        ref_t = _cell_str(row.get("ref_time"))
        swing_t = ref_t or f"{day_s}T09:15:00"
        act_t = ref_t or swing_t
        ent_t = _cell_str(row.get("entry_fut_time"))
        ex_t = _cell_str(row.get("exit_fut_time"))
        if not ex_t:
            ex_t = _cell_str(row.get("event_exit_fut_time"))
        exit_reason = _cell_str(row.get("exit_reason")) or ""
        sl_opt = _cell_float(row.get("sl_index_level"))
        ldp = _cell_float(row.get("ldp"))
        udp = _cell_float(row.get("udp"))
        ref_close = _cell_float(row.get("ref_close"))
        idx = len(rows)
        rows.append(
            BacktestRow(
                index=idx,
                swing_time=swing_t,
                activation_time=act_t,
                entry_time=ent_t,
                exit_time=ex_t,
                strike=int(row["strike"]),
                option_type=side,
                expiry=None if omit_expiry else _cell_str(row.get("expiry")),
                entry_price=_cell_float(row.get("entry_opt_px")),
                exit_price=_cell_float(row.get("exit_opt_px")),
                gain_points=_cell_float(row.get("gain_points")),
                gain_pct=_cell_float(row.get("gain_pct")),
                phase1_protected=None,
                phase1_protected_low=None,
                phase1_protected_high=None,
                phase1_status="n/a",
                phase2_protected=None,
                phase2_close=None,
                pattern_type=None,
                pattern_label="rolling_i-1_opt",
                udp=udp,
                ldp=ldp,
                phase2_status="setup3_opt",
                phase3_used=False,
                phase3_target_level=udp,
                behaviour_candle_time=ref_t,
                behaviour_candle_close=ref_close,
                event_exit_reason=exit_reason,
                event_exit_time=ex_t,
                sl_option_level=sl_opt,
                backtest_schema="rolling",
                session_day=day_s,
            )
        )
    return rows


def _expiry_token_for_backtest_file(file_id: str) -> Optional[str]:
    """
    Parse backtest filename (e.g. banknifty_swing_reversal_2026-03-01_2026-03-10_v3.csv)
    and return the expiry token for the backtest start date (e.g. MAR2026) so the watchlist
    can show only that expiry and avoid showing Feb when viewing a March backtest.
    """
    match = re.search(r"_(\d{4}-\d{2}-\d{2})_\d{4}-\d{2}-\d{2}", file_id)
    if not match:
        return None
    date_str = match.group(1)
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return None
    try:
        from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import (
            _expiry_token_for_date,
        )
        return _expiry_token_for_date(dt)
    except Exception:
        return None


@app.get("/api/instruments", response_model=List[Instrument])
def list_instruments(
    q: str = "",
    backtest: Optional[str] = "",
    expiry: Optional[str] = "",
) -> List[Instrument]:
    """
    Search instruments by free-text query.

    When `backtest` is set to a backtest filename, the list is filtered to that backtest's expiry.
    When `expiry` is set (e.g. MAR2026), the list is filtered to that expiry only — use with q=
    so the frontend can load the correct option for a backtest row.

    Examples:
      - "banknifty fut"
      - "60200 CE"
      - q=60500 CE&expiry=MAR2026
    """
    instruments = _discover_instruments()
    expiry_token = None
    if backtest and backtest.strip():
        expiry_token = _expiry_token_for_backtest_file(backtest.strip())
    if expiry and expiry.strip():
        expiry_token = expiry.strip().upper()
    if expiry_token:
        # Restrict to this expiry (and always include futures).
        filtered = []
        for i in instruments:
            if i.kind == "futures":
                filtered.append(i)
            else:
                # opt_pg:BANKNIFTY_60500_CE_MAR2026 or symbol "BANKNIFTY 60500 CE MAR 2026"
                if expiry_token.upper() in i.id.upper() or expiry_token.upper() in i.symbol.upper():
                    filtered.append(i)
        instruments = filtered
    if not q:
        return instruments[:100]
    q_lower = q.lower()
    filtered = [
        i
        for i in instruments
        if q_lower in i.symbol.lower() or q_lower in i.description.lower() or q_lower in i.id.lower()
    ]
    return filtered[:100]


@app.get("/api/backtests", response_model=List[BacktestFile])
def list_backtests() -> List[BacktestFile]:
    """List available backtest CSV files."""
    files = _list_backtest_files()
    return [BacktestFile(id=f, filename=f) for f in files]


@app.get("/api/backtests/{file_id}/monthly", response_model=List[BacktestMonthlyRow])
def get_backtest_monthly(
    file_id: str,
    dedupe_entry_time: bool = True,
) -> List[BacktestMonthlyRow]:
    """
    Monthly aggregates for completed trades (bucketed by exit month).
    When `dedupe_entry_time` is true, duplicate `entry_time` rows are dropped (first by index).
    """
    files = _list_backtest_files()
    if file_id not in files:
        raise HTTPException(status_code=404, detail="Backtest file not found")
    path = _path_for_backtest_file(file_id)
    if not path:
        raise HTTPException(status_code=404, detail="Backtest file not found")
    try:
        df = pd.read_csv(path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read backtest file: {e}")

    engine_cols = [
        "index",
        "swing_time",
        "activation_time",
        "strike",
        "option_type",
        "phase1_protected",
        "phase1_status",
        "phase2_protected",
        "phase2_close",
        "pattern_type",
        "udp",
        "ldp",
        "phase2_status",
    ]
    missing_engine = [c for c in engine_cols if c not in df.columns]
    if missing_engine:
        roll_need = {"day", "side", "ref_time", "strike"}
        if roll_need.issubset(set(df.columns)):
            return _monthly_rows_rolling(df, dedupe_entry_time)
        raise HTTPException(
            status_code=500,
            detail=f"Backtest file missing column: {missing_engine[0]}",
        )
    return _monthly_rows_engine(df, dedupe_entry_time)


@app.get("/api/backtests/{file_id}", response_model=List[BacktestRow])
def get_backtest_rows(
    file_id: str,
    dedupe_entry_time: bool = False,
    omit_expiry: bool = False,
) -> List[BacktestRow]:
    """
    Return all rows from a backtest CSV.

    `file_id` must be a filename present under BACKTEST_DIR.

    Optional:
    - dedupe_entry_time: keep one row per distinct entry_time (first by index).
    - omit_expiry: strip expiry from each row (default False; chart UI needs per-row expiry to resolve options).
    """
    files = _list_backtest_files()
    if file_id not in files:
        raise HTTPException(status_code=404, detail="Backtest file not found")

    path = _path_for_backtest_file(file_id)
    if not path:
        raise HTTPException(status_code=404, detail="Backtest file not found")
    try:
        df = pd.read_csv(path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read backtest file: {e}")

    required_cols = [
        "index",
        "swing_time",
        "activation_time",
        "strike",
        "option_type",
        "phase1_protected",
        "phase1_status",
        "phase2_protected",
        "phase2_close",
        "pattern_type",
        "udp",
        "ldp",
        "phase2_status",
    ]
    missing = [c for c in required_cols if c not in df.columns]
    if missing:
        # rolling_extremes_ldp_udp_backtest.py output
        roll_need = {"day", "side", "ref_time", "strike"}
        if roll_need.issubset(set(df.columns)):
            if dedupe_entry_time and "entry_fut_time" in df.columns:
                df = _dedupe_df_by_column(df, "entry_fut_time")
            try:
                return _rolling_extremes_backtest_rows(df, omit_expiry=omit_expiry)
            except Exception as e:
                raise HTTPException(
                    status_code=500,
                    detail=f"Rolling backtest parse failed: {e}",
                ) from e
        raise HTTPException(
            status_code=500,
            detail=f"Backtest file missing column: {missing[0]}",
        )

    if dedupe_entry_time and "entry_time" in df.columns:
        df = _dedupe_df_by_column(df, "entry_time")

    def _opt_str(v) -> Optional[str]:
        try:
            if v is None or pd.isna(v):
                return None
        except Exception:
            pass
        s = str(v).strip()
        return None if s == "" or s.lower() == "nan" else s

    def _parse_pattern_type(v) -> Optional[int]:
        """
        Backtest CSVs may store pattern_type as:
        - integer-like values: 1/2/3
        - enum-like strings: PatternType.SWING_IS_HAMMER, etc.
        """
        s = _opt_str(v)
        if s is None:
            return None
        try:
            return int(s)
        except (TypeError, ValueError):
            pass
        enum_map = {
            "PatternType.SWING_IS_HAMMER": 1,
            "PatternType.SWING_BEFORE_HAMMER": 2,
            "PatternType.SWING_IS_STER": 3,
            "SWING_IS_HAMMER": 1,
            "SWING_BEFORE_HAMMER": 2,
            "SWING_IS_STER": 3,
        }
        return enum_map.get(s)

    rows: List[BacktestRow] = []
    has_phase3 = "phase3_used" in df.columns
    for _, row in df.iterrows():
        kwargs = dict(
            index=int(row["index"]),
            swing_time=str(row["swing_time"]),
            activation_time=str(row["activation_time"]),
            entry_time=_opt_str(row["entry_time"]) if "entry_time" in df.columns else None,
            exit_time=_opt_str(row["exit_time"]) if "exit_time" in df.columns else None,
            strike=int(row["strike"]),
            option_type=str(row["option_type"]),
            expiry=(
                None
                if omit_expiry
                else (_opt_str(row["expiry"]) if "expiry" in df.columns else None)
            ),
            entry_price=(
                float(row["entry_price"])
                if "entry_price" in df.columns
                and pd.notna(row["entry_price"])
                and str(row["entry_price"]) != ""
                else None
            ),
            exit_price=(
                float(row["exit_price"])
                if "exit_price" in df.columns
                and pd.notna(row["exit_price"])
                and str(row["exit_price"]) != ""
                else None
            ),
            gain_points=(
                float(row["gain_points"])
                if "gain_points" in df.columns
                and pd.notna(row["gain_points"])
                and str(row["gain_points"]) != ""
                else None
            ),
            gain_pct=(
                float(row["gain_pct"])
                if "gain_pct" in df.columns
                and pd.notna(row["gain_pct"])
                and str(row["gain_pct"]) != ""
                else None
            ),
            phase1_protected=(
                float(row["phase1_protected"])
                if pd.notna(row["phase1_protected"]) and str(row["phase1_protected"]) != ""
                else None
            ),
            phase1_protected_low=(
                float(row["phase1_protected_low"])
                if "phase1_protected_low" in df.columns
                and pd.notna(row["phase1_protected_low"])
                and str(row["phase1_protected_low"]) != ""
                else None
            ),
            phase1_protected_high=(
                float(row["phase1_protected_high"])
                if "phase1_protected_high" in df.columns
                and pd.notna(row["phase1_protected_high"])
                and str(row["phase1_protected_high"]) != ""
                else None
            ),
            phase1_status=str(row["phase1_status"]),
            phase2_protected=(
                float(row["phase2_protected"])
                if pd.notna(row["phase2_protected"]) and str(row["phase2_protected"]) != ""
                else None
            ),
            phase2_close=(
                float(row["phase2_close"])
                if pd.notna(row["phase2_close"]) and str(row["phase2_close"]) != ""
                else None
            ),
            pattern_type=_parse_pattern_type(row["pattern_type"]),
            udp=(
                float(row["udp"])
                if pd.notna(row["udp"]) and str(row["udp"]) != ""
                else None
            ),
            ldp=(
                float(row["ldp"])
                if pd.notna(row["ldp"]) and str(row["ldp"]) != ""
                else None
            ),
            pattern_label=(
                str(row["pattern_label"])
                if "pattern_label" in df.columns
                and pd.notna(row["pattern_label"])
                and str(row["pattern_label"]) != ""
                else None
            ),
            phase2_status=str(row["phase2_status"]),
            phase2_pattern_chart=(
                str(row["phase2_pattern_chart"])
                if "phase2_pattern_chart" in df.columns
                and pd.notna(row["phase2_pattern_chart"])
                and str(row["phase2_pattern_chart"]) != ""
                else None
            ),
        )
        if has_phase3:
            kwargs.update(
                phase3_used=bool(row["phase3_used"])
                if pd.notna(row["phase3_used"]) and str(row["phase3_used"]) != ""
                else None,
                phase3_parameter_level=(
                    float(row["phase3_parameter_level"])
                    if pd.notna(row["phase3_parameter_level"]) and str(row["phase3_parameter_level"]) != ""
                    else None
                ),
                phase3_signal_type=(
                    str(row["phase3_signal_type"])
                    if "phase3_signal_type" in row.index and pd.notna(row["phase3_signal_type"])
                    and str(row["phase3_signal_type"]) != ""
                    else None
                ),
                phase3_hh_is_15min=(
                    bool(row["phase3_hh_is_15min"])
                    if "phase3_hh_is_15min" in row.index and pd.notna(row["phase3_hh_is_15min"])
                    and str(row["phase3_hh_is_15min"]) != ""
                    else None
                ),
                phase3_protection_level=(
                    float(row["phase3_protection_level"])
                    if pd.notna(row["phase3_protection_level"]) and str(row["phase3_protection_level"]) != ""
                    else None
                ),
                phase3_protection_held=(
                    bool(row["phase3_protection_held"])
                    if pd.notna(row["phase3_protection_held"]) and str(row["phase3_protection_held"]) != ""
                    else None
                ),
                phase3_target_level=(
                    float(row["phase3_target_level"])
                    if "phase3_target_level" in df.columns
                    and pd.notna(row["phase3_target_level"])
                    and str(row["phase3_target_level"]) != ""
                    else None
                ),
            )
        if "behaviour_candle_time" in df.columns:
            val = row["behaviour_candle_time"]
            kwargs["behaviour_candle_time"] = (
                str(val) if pd.notna(val) and str(val) != "" else None
            )
        if "behaviour_candle_close" in df.columns:
            val = row["behaviour_candle_close"]
            kwargs["behaviour_candle_close"] = (
                float(val) if pd.notna(val) and str(val) != "" else None
            )
        if "event_exit_reason" in df.columns:
            val = row["event_exit_reason"]
            kwargs["event_exit_reason"] = (
                str(val) if pd.notna(val) and str(val) != "" else None
            )
        if "event_exit_time" in df.columns:
            val = row["event_exit_time"]
            kwargs["event_exit_time"] = (
                str(val) if pd.notna(val) and str(val) != "" else None
            )
        rows.append(BacktestRow(**kwargs))
    return rows


def _normalize_ohlc_df(df: pd.DataFrame) -> pd.DataFrame:
    if "timestamp" not in df.columns:
        if "time" in df.columns:
            df["timestamp"] = pd.to_datetime(df["time"])
        else:
            df["timestamp"] = pd.to_datetime(df.iloc[:, 0])

    col_map = {
        "open": ["open", "Open", "OPEN"],
        "high": ["high", "High", "HIGH"],
        "low": ["low", "Low", "LOW"],
        "close": ["close", "Close", "CLOSE"],
    }
    for target, candidates in col_map.items():
        if target not in df.columns:
            for cname in candidates:
                if cname in df.columns:
                    df[target] = df[cname]
                    break
    return df.sort_values("timestamp").reset_index(drop=True)


def _load_futures_df() -> pd.DataFrame:
    try:
        from options_strategy.swing_reversal_system.data.postgres_store import (
            postgres_is_available,
            read_futures,
        )
        if postgres_is_available():
            df = read_futures("BANKNIFTY", timeframe="5min")
            if df is not None and not df.empty:
                return df.sort_values("timestamp").reset_index(drop=True)
    except Exception:
        pass
    if not os.path.exists(FUTURES_FILE):
        raise FileNotFoundError(f"Futures file not found: {FUTURES_FILE}")
    df = pd.read_csv(FUTURES_FILE)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"])
    else:
        df = _normalize_ohlc_df(df)
    for col in ("open", "high", "low", "close"):
        if col not in df.columns and col.capitalize() in df.columns:
            df[col] = df[col.capitalize()]
    return df.sort_values("timestamp").reset_index(drop=True)


def _load_option_df(inst_id: str) -> pd.DataFrame:
    """
    Load option data by instrument id. Supports opt_pg:BANKNIFTY_{strike}_{option_type}_{expiry} (Postgres) or opt_hist:{stem} (CSV).
    """
    if inst_id.startswith("opt_pg:"):
        try:
            from options_strategy.swing_reversal_system.data.postgres_store import read_options
            _, rest = inst_id.split(":", 1)
            parts = rest.split("_")
            if len(parts) < 4:
                raise FileNotFoundError(f"Invalid opt_pg id: {inst_id}")
            symbol, strike_s, option_type, expiry = parts[0], parts[1], parts[2], parts[3]
            strike = int(strike_s)
            df = read_options(symbol, strike, option_type, expiry=expiry, timeframe="5min")
            if df is not None and not df.empty:
                return df.sort_values("timestamp").reset_index(drop=True)
            raise FileNotFoundError(f"No option data in DB for {inst_id}")
        except Exception as e:
            if isinstance(e, FileNotFoundError):
                raise
            raise FileNotFoundError(f"Option data not found for id {inst_id}: {e}")
    if inst_id.startswith("opt_hist:"):
        _, stem = inst_id.split(":", 1)
        # Try local options dir first, then options_strategy fallback.
        candidates = [
            os.path.join(OPTIONS_BASE_DIR, stem + ".csv"),
            os.path.join(OPTIONS_FALLBACK_DIR, stem + ".csv"),
        ]
        for path in candidates:
            if path and os.path.exists(path):
                df = pd.read_csv(path)
                df = _normalize_ohlc_df(df)
                return df
        raise FileNotFoundError(
            f"Option data file not found for id {inst_id}: "
            f"{candidates[0]} (or fallback {candidates[1]})"
        )
    raise FileNotFoundError(f"Unrecognized option instrument id: {inst_id}")


def _chart_timestamps_to_ist(s: pd.Series) -> pd.Series:
    """
    Interpret OHLC timestamps for chart APIs: naive → Asia/Kolkata; already aware → convert.
    """
    ts = pd.to_datetime(s, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        return ts.dt.tz_localize(
            _CHART_DATA_TZ,
            ambiguous="infer",
            nonexistent="shift_forward",
        )
    return ts.dt.tz_convert(_CHART_DATA_TZ)


def _parse_window_bound_ist(value: str) -> pd.Timestamp:
    """Parse query `start` / `end` (often ISO-8601 with Z from the browser) to IST."""
    return pd.to_datetime(value, utc=True).tz_convert(_CHART_DATA_TZ)


def _row_ts_to_unix_utc(ts) -> int:
    """Unix seconds in UTC for Lightweight Charts (handles naive-as-IST and tz-aware)."""
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize(_CHART_DATA_TZ)
    return int(t.timestamp())


def _resample_df(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """
    Resample OHLC data to a higher timeframe (e.g. 5m, 15m) using pandas.

    Works for both futures and options, regardless of base granularity (1m, 5m, etc.).
    """
    tf_map = {
        "1m": "1min",
        "5m": "5min",
        "15m": "15min",
    }
    rule = tf_map.get(tf)
    if not rule or df.empty:
        return df

    # Ensure timestamp column is datetime and set as index.
    df = df.copy()
    df["timestamp"] = _chart_timestamps_to_ist(df["timestamp"])
    df = df.set_index("timestamp")

    ohlc = (
        df[["open", "high", "low", "close"]]
        .resample(rule)
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
        .reset_index()
    )
    return ohlc


@app.get("/api/candles")
def get_candles(id: str, tf: str = "", start: Optional[str] = None, end: Optional[str] = None):
    """
    Return OHLC candles for the requested instrument.

    Response format is compatible with TradingView Lightweight Charts:
      [{ time: unix, open, high, low, close }, ...]
    """
    try:
        if id.startswith("futures:"):
            df = _load_futures_df()
        else:
            df = _load_option_df(id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load data: {e}")

    df = df.copy()
    df["timestamp"] = _chart_timestamps_to_ist(df["timestamp"])
    df = df[df["timestamp"].notna()]

    # Optional windowing (browser sends UTC ISO strings; CSV is IST — compare in IST).
    if start:
        try:
            start_ist = _parse_window_bound_ist(start)
            df = df[df["timestamp"] >= start_ist]
        except Exception:
            pass
    if end:
        try:
            end_ist = _parse_window_bound_ist(end)
            df = df[df["timestamp"] <= end_ist]
        except Exception:
            pass

    # Optional timeframe aggregation (e.g. 5m, 15m)
    if tf in ("5m", "15m"):
        df = _resample_df(df, tf)

    if df.empty:
        return []

    candles = []
    for _, row in df.iterrows():
        ts = row["timestamp"]
        candles.append(
            {
                "time": _row_ts_to_unix_utc(ts),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
            }
        )
    return candles


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("chart_server:app", host="127.0.0.1", port=8000, reload=True)

