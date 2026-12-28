#!/usr/bin/env python3
"""
Broker data provider interfaces for the swing reversal backtest.

These classes are separated so that:
  - the main backtest runner focuses on futures scanning and CSV writing,
  - broker-specific integrations can live behind the `BrokerDataProvider` protocol.
"""

from __future__ import annotations

import os
import time as time_stdlib
from calendar import monthrange
from datetime import date as date_type, datetime, time, timedelta
from typing import Protocol

import pandas as pd


def _last_tuesday_of_month(year: int, month: int) -> date_type:
    """Last Tuesday of the given month (BankNifty monthly expiry rule)."""
    last_day = monthrange(year, month)[1]
    d = date_type(year, month, last_day)
    # Monday=0, Tuesday=1, ...
    offset = (d.weekday() - 1) % 7
    return d - timedelta(days=offset)


def _expiry_date_for_trade(trade_start: datetime) -> date_type:
    """
    Expiry is last Tuesday of the month. For a trade date, return the expiry date
    of the contract that would be used (first month whose last Tuesday >= trade date).
    E.g. 28 Jan 2026 -> 24 Feb 2026.
    """
    d = trade_start.date() if hasattr(trade_start, "date") else trade_start
    year, month = d.year, d.month
    for k in range(0, 3):
        m = month + k
        y = year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        lt = _last_tuesday_of_month(y, m)
        if lt >= d:
            # NSE rule: expiry is last Tuesday; if that Tuesday is a holiday,
            # actual expiry is the previous trading day. For March 2026,
            # NSE uses 30 Mar 2026 instead of 31 Mar 2026, so special-case that.
            if lt == date_type(2026, 3, 31):
                return date_type(2026, 3, 30)
            return lt
    lt = _last_tuesday_of_month(year, month)
    if lt == date_type(2026, 3, 31):
        return date_type(2026, 3, 30)
    return lt


class BrokerDataProvider(Protocol):
    """Abstract interface for fetching option OHLC data from a broker."""

    def get_option_ohlc(
        self,
        strike: int,
        option_type: str,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        ...

    def get_futures_ohlc(
        self,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """5-minute BankNifty futures OHLC (timestamp, open, high, low, close[, volume])."""
        ...


class NoopBrokerDataProvider:
    """
    Placeholder broker provider.

    Returns empty frames – useful for wiring the futures-side of the backtest
    before connecting to a real broker client.
    """

    def get_option_ohlc(
        self,
        strike: int,
        option_type: str,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        return pd.DataFrame()

    def get_futures_ohlc(
        self,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        return pd.DataFrame()


def _expiry_month_year_for_trade(trade_start: datetime) -> tuple[int, int]:
    """
    Map a trade date to its target expiry month/year using the same rule
    as the strategy: monthly expiry is the first month whose last Tuesday
    is >= the trade date.
    """
    from calendar import monthrange

    d = trade_start.date()
    year = d.year
    month = d.month

    def last_tuesday(y: int, m: int):
        last_day = monthrange(y, m)[1]
        from datetime import date as _date, timedelta as _timedelta

        dt = _date(y, m, last_day)
        # Monday=0, Tuesday=1, ...
        offset = (dt.weekday() - 1) % 7
        return dt - _timedelta(days=offset)

    for k in range(0, 3):
        m = month + k
        y = year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        lt = last_tuesday(y, m)
        if lt >= d:
            return y, m

    return year, month


def _segment_dates_by_front_expiry(
    start: date_type, end: date_type
) -> list[tuple[date_type, date_type, date_type]]:
    """
    Split [start, end] into calendar sub-ranges where `_expiry_date_for_trade`
    (front-month contract) is constant, so each range maps to one futures series.
    """
    segments: list[tuple[date_type, date_type, date_type]] = []
    d = start
    while d <= end:
        anchor = datetime.combine(d, time(12, 0))
        exp = _expiry_date_for_trade(anchor)
        seg_start = d
        d_next = d + timedelta(days=1)
        while d_next <= end:
            e2 = _expiry_date_for_trade(datetime.combine(d_next, time(12, 0)))
            if e2 != exp:
                break
            d_next += timedelta(days=1)
        seg_end = d_next - timedelta(days=1)
        segments.append((seg_start, seg_end, exp))
        d = d_next
    return segments


def _expiry_candidate_days_for_month(
    year: int, month: int, prefer: date_type | None = None
) -> list[date_type]:
    """Calendar days in a month; optional `prefer` tried first (strategy expiry date)."""
    last_dom = monthrange(year, month)[1]
    days: list[date_type] = []
    d0 = date_type(year, month, 1)
    end = date_type(year, month, last_dom)
    while d0 <= end:
        days.append(d0)
        d0 += timedelta(days=1)
    if prefer is not None and prefer in days:
        days.remove(prefer)
        days.insert(0, prefer)
    return days


def _following_calendar_month(y: int, m: int) -> tuple[int, int]:
    if m == 12:
        return y + 1, 1
    return y, m + 1


def _weekday_probe_dates(seg_start: date_type, seg_end: date_type, limit: int = 22) -> list[date_type]:
    """
    First weekdays in [seg_start, seg_end] for Breeze probes.

    Probing only ``seg_start`` fails when that day is a weekend or NSE holiday:
    the API returns empty for every expiry and we would skip the whole segment
    (e.g. January when the month starts on Sunday, or May when the 1st is closed).
    """
    out: list[date_type] = []
    d = seg_start
    while d <= seg_end and len(out) < limit:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class DhanBrokerDataProvider:
    """
    Broker provider backed by the existing `dhan_downloader` client.

    It queries Dhan's intraday historical API for a single strike/side and
    returns a 1-minute OHLCV dataframe in the format expected by the
    swing reversal backtest (timestamp/open/high/low/close[/volume]).
    """

    def __init__(self, access_token: str, client_id: str | None = None) -> None:
        # Import here so that core backtest does not depend on Dhan unless used.
        from options_strategy.dhan_downloader.client import DhanClient
        from options_strategy.dhan_downloader.instruments import InstrumentManager

        self._DhanClient = DhanClient
        self._InstrumentManager = InstrumentManager
        self._access_token = access_token
        self._client_id = client_id

    def _ensure_client_and_instruments(self):
        if not hasattr(self, "_client"):
            self._client = self._DhanClient(
                client_id=self._client_id, access_token=self._access_token
            )
        if not hasattr(self, "_inst_mgr"):
            self._inst_mgr = self._InstrumentManager()

    def get_option_ohlc(
        self,
        strike: int,
        option_type: str,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """
        Fetch 1-minute OHLCV candles for a given strike and side between start/end.

        We explicitly pick the correct expired contract by:
          1) Deriving the target expiry month/year from the trade date (last-Tuesday rule),
          2) Looking up the BANKNIFTY option in Dhan's instrument master for that month,
          3) Choosing the contract whose strike and CE/PE match.
        """
        self._ensure_client_and_instruments()

        opt_type_up = option_type.upper()

        # Narrow instrument master to BANKNIFTY options around this strike.
        df_opts = self._inst_mgr.search_options(
            underlying="BANKNIFTY",
            strike_from=strike,
            strike_to=strike,
        )
        if df_opts.empty:
            print(f"[DhanProvider] No options in instrument master for BANKNIFTY {strike} {opt_type_up}")
            return pd.DataFrame()

        # Determine desired expiry month/year for this trade date.
        target_year, target_month = _expiry_month_year_for_trade(start)

        exp_col = "SEM_EXPIRY_DATE"
        if exp_col not in df_opts.columns:
            print(f"[DhanProvider] Instrument master missing {exp_col} column")
            return pd.DataFrame()

        exp_dt = pd.to_datetime(df_opts[exp_col], errors="coerce")
        mask_month = (exp_dt.dt.year == target_year) & (exp_dt.dt.month == target_month)
        df_month = df_opts[mask_month]
        if df_month.empty:
            # If we can't find that month, don't silently pick a wrong expiry.
            print(
                f"[DhanProvider] No contracts for BANKNIFTY {strike} {opt_type_up} in "
                f"{target_year}-{target_month:02d}; skipping download."
            )
            return pd.DataFrame()

        # Now choose the specific contract for this strike/side.
        strike_col = "SEM_STRIKE_PRICE"
        opt_col = "SEM_OPTION_TYPE"
        mask_contract = (
            (df_month[strike_col].astype(float).round().astype(int) == int(strike))
            & (df_month[opt_col].str.upper() == opt_type_up)
        )
        df_contracts = df_month[mask_contract]
        if df_contracts.empty:
            print(
                f"[DhanProvider] No contract row matching strike/side for BANKNIFTY {strike} {opt_type_up} "
                f"in {target_year}-{target_month:02d}; available expiries: "
                f"{sorted(df_month[exp_col].dropna().unique())}"
            )
            return pd.DataFrame()

        row = df_contracts.iloc[0]
        id_cols = [
            c
            for c in (
                "SEM_SMST_SECURITY_ID",
                "SMST_SECURITY_ID",
                "security_id",
            )
            if c in df_contracts.columns
        ]
        if not id_cols:
            return pd.DataFrame()
        security_id = str(row[id_cols[0]])
        print(
            f"[DhanProvider] Using security_id={security_id} for BANKNIFTY {strike} {opt_type_up}, "
            f"expiry={row[exp_col]}"
        )

        # Single intraday range; we always ask for 1-minute candles.
        from_str = start.strftime("%Y-%m-%d %H:%M:%S")
        to_str = end.strftime("%Y-%m-%d %H:%M:%S")

        data = self._client.get_intraday_historical(
            security_id=security_id,
            exchange_segment="NSE_FNO",
            instrument="OPTIDX",
            interval=1,
            from_date=from_str,
            to_date=to_str,
            include_oi=False,
        )

        if not data or "timestamp" not in data or not data["timestamp"]:
            return pd.DataFrame()

        # Dhan returns UNIX seconds in 'timestamp'; convert to Asia/Kolkata tz-aware datetimes.
        ts = pd.to_datetime(data["timestamp"], unit="s", utc=True).tz_convert(
            "Asia/Kolkata"
        )
        df = pd.DataFrame(
            {
                "timestamp": ts,
                "open": data.get("open", []),
                "high": data.get("high", []),
                "low": data.get("low", []),
                "close": data.get("close", []),
                "volume": data.get("volume", [0] * len(data["timestamp"])),
            }
        )
        return df.sort_values("timestamp").reset_index(drop=True)

    def _resolve_banknifty_fut_security_id_for_expiry(self, expiry: date_type) -> str | None:
        """Pick BANKNIFTY index future (FUTIDX) row matching monthly expiry date."""
        self._ensure_client_and_instruments()
        df_fut = self._inst_mgr.search_futures("BANKNIFTY")
        if df_fut.empty:
            print("[DhanProvider] No BANKNIFTY futures in instrument master")
            return None
        if "SEM_INSTRUMENT_NAME" in df_fut.columns:
            df_fut = df_fut[
                df_fut["SEM_INSTRUMENT_NAME"].astype(str).str.upper() == "FUTIDX"
            ]
        exp_col = "SEM_EXPIRY_DATE"
        if exp_col not in df_fut.columns:
            print("[DhanProvider] Instrument master missing SEM_EXPIRY_DATE for futures")
            return None
        exp_series = pd.to_datetime(df_fut[exp_col], errors="coerce")
        target = pd.Timestamp(expiry).normalize()
        mask = exp_series.dt.normalize() == target
        # Some rows use T+1 calendar in master vs NSE holiday adjustment — try date match.
        if not mask.any():
            mask = exp_series.dt.date == expiry
        df_m = df_fut[mask]
        if df_m.empty:
            print(
                f"[DhanProvider] No FUTIDX row for expiry {expiry} "
                f"(available: {sorted(exp_series.dt.date.dropna().unique())[:8]}...)"
            )
            return None
        row = df_m.iloc[0]
        id_cols = [
            c
            for c in (
                "SEM_SMST_SECURITY_ID",
                "SMST_SECURITY_ID",
                "security_id",
            )
            if c in df_m.columns
        ]
        if not id_cols:
            return None
        return str(row[id_cols[0]])

    def get_futures_ohlc(
        self,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """
        Fetch 5-minute BANKNIFTY futures OHLC between start/end (IST session bounds).

        Resolves the front-month contract per segment (monthly expiry rule) and
        calls Dhan intraday historical (max ~90 days per request; segments are shorter).
        """
        self._ensure_client_and_instruments()
        start_d = start.date() if isinstance(start, datetime) else start
        end_d = end.date() if isinstance(end, datetime) else end
        segments = _segment_dates_by_front_expiry(start_d, end_d)
        all_parts: list[pd.DataFrame] = []
        for seg_start, seg_end, exp in segments:
            sid = self._resolve_banknifty_fut_security_id_for_expiry(exp)
            if not sid:
                continue
            from_dt = datetime.combine(seg_start, time(9, 15))
            to_dt = datetime.combine(seg_end, time(15, 29, 59))
            from_str = from_dt.strftime("%Y-%m-%d %H:%M:%S")
            to_str = to_dt.strftime("%Y-%m-%d %H:%M:%S")
            print(
                f"[DhanProvider] FUTIDX security_id={sid} expiry={exp} "
                f"segment={seg_start}..{seg_end}"
            )
            data = self._client.get_intraday_historical(
                security_id=sid,
                exchange_segment="NSE_FNO",
                instrument="FUTIDX",
                interval=5,
                from_date=from_str,
                to_date=to_str,
                include_oi=False,
            )
            time_stdlib.sleep(0.25)
            if not data or "timestamp" not in data or not data["timestamp"]:
                continue
            ts = pd.to_datetime(data["timestamp"], unit="s", utc=True).tz_convert(
                "Asia/Kolkata"
            )
            part = pd.DataFrame(
                {
                    "timestamp": ts,
                    "open": data.get("open", []),
                    "high": data.get("high", []),
                    "low": data.get("low", []),
                    "close": data.get("close", []),
                    "volume": data.get("volume", [0] * len(data["timestamp"])),
                }
            )
            all_parts.append(part.sort_values("timestamp"))

        if not all_parts:
            return pd.DataFrame()
        out = pd.concat(all_parts, ignore_index=True)
        out = out.drop_duplicates(subset=["timestamp"], keep="last")
        return out.sort_values("timestamp").reset_index(drop=True)


class BreezeBrokerDataProvider:
    """
    Broker provider backed by BreezeConnect.

    This is intended for **live / recent** contracts where Breeze still exposes
    the required expiry. For deep historical expiries (like Feb 2026) you
    should continue to rely on your stored `options_banknifty_2025_2026` data.
    """

    def __init__(self, session_token: str, cred_path: str | None = None) -> None:
        # Lazy import so core backtest doesn't hard-depend on breeze-connect.
        from breeze_connect import BreezeConnect  # type: ignore[import]
        import yaml  # type: ignore[import]

        # Resolve cred.yml from breeze-historical-options by default.
        if cred_path is None:
            # backtest/ -> swing_reversal_system/ -> repo root (folder containing swing_reversal_system)
            backtest_dir = os.path.dirname(os.path.abspath(__file__))
            swing_root = os.path.dirname(backtest_dir)
            repo_root = os.path.dirname(swing_root)
            cred_path = os.path.join(
                repo_root, "breeze-historical-options", "cred.yml"
            )

        if not os.path.exists(cred_path):
            raise FileNotFoundError(f"Breeze cred.yml not found at {cred_path}")

        with open(cred_path) as f:
            cred = yaml.load(f, Loader=yaml.FullLoader)

        api_key = cred["api_key"]
        api_secret = cred["api_secret"]

        breeze = BreezeConnect(api_key=api_key)
        breeze.generate_session(api_secret=api_secret, session_token=session_token)

        self._breeze = breeze
        # BankNifty index code used in your existing scripts.
        self._scrip = "CNXBAN"

    def _breeze_probe_futures_expiry_api(
        self, probe_day: date_type, expiry_days: list[date_type]
    ) -> str | None:
        """Return first Breeze `expiry_date` API string that returns bars for a short probe."""
        probe_start = datetime.combine(probe_day, time(9, 15))
        probe_end = datetime.combine(probe_day, time(9, 45))
        for expiry_d in expiry_days:
            expiry_dt = datetime(
                expiry_d.year, expiry_d.month, expiry_d.day, 6, 0, 0, 0
            )
            expiry_api = expiry_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            try:
                probe = self._breeze.get_historical_data_v2(
                    interval="5minute",
                    from_date=probe_start,
                    to_date=probe_end,
                    stock_code=self._scrip,
                    exchange_code="NFO",
                    product_type="futures",
                    expiry_date=expiry_api,
                )
            except Exception as exc:
                print(f"[BreezeProvider] get_futures_ohlc probe error: {exc}")
                probe = None
            time_stdlib.sleep(0.15)
            if isinstance(probe, dict) and probe.get("Success"):
                return expiry_api
        return None

    def get_option_ohlc(
        self,
        strike: int,
        option_type: str,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """
        Fetch 1-minute OHLCV candles for a given strike and side between start/end
        using Breeze's `get_historical_data_v2`.

        We assume:
          - BANKNIFTY index (`CNXBAN`),
          - `product_type="options"`,
          - 1-minute interval.
        Expiry = last Tuesday of the month (e.g. 28 Jan 2026 -> 24 Feb 2026).
        """
        # Map CE/PE to Breeze's right=call/put
        right = "call" if option_type.upper() == "CE" else "put"

        # Base expiry date from strategy rule.
        base_expiry = _expiry_date_for_trade(start)

        # Try broader expiry candidates around the base expiry because historical
        # Breeze option data can be keyed to nearby listed expiries/roll dates.
        py, pm = (base_expiry.year - 1, 12) if base_expiry.month == 1 else (base_expiry.year, base_expiry.month - 1)
        ny, nm = _following_calendar_month(base_expiry.year, base_expiry.month)
        primary_expiries = _expiry_candidate_days_for_month(
            base_expiry.year, base_expiry.month, base_expiry
        )
        prev_expiries = _expiry_candidate_days_for_month(py, pm, None)
        next_expiries = _expiry_candidate_days_for_month(ny, nm, None)
        around_base = [base_expiry + timedelta(days=k) for k in range(-10, 11)]

        candidate_expiries: list[date_type] = []
        seen_exp: set[date_type] = set()
        for d in ([base_expiry] + around_base + primary_expiries + next_expiries + prev_expiries):
            if d not in seen_exp:
                seen_exp.add(d)
                candidate_expiries.append(d)

        all_rows: list[dict] = []

        probe_end = min(start + timedelta(minutes=30), end)

        for expiry_d in candidate_expiries:
            expiry_dt = datetime(expiry_d.year, expiry_d.month, expiry_d.day, 6, 0, 0, 0)
            expiry_api = expiry_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")

            # Fast probe before full-range chunking.
            try:
                probe = self._breeze.get_historical_data_v2(
                    interval="1minute",
                    from_date=start,
                    to_date=probe_end,
                    stock_code=self._scrip,
                    exchange_code="NFO",
                    product_type="options",
                    expiry_date=expiry_api,
                    right=right,
                    strike_price=str(strike),
                )
            except Exception:
                probe = None
            time_stdlib.sleep(0.1)
            if not (isinstance(probe, dict) and probe.get("Success")):
                continue

            current_start = start
            rows_for_expiry: list[dict] = []

            # Breeze docs recommend small chunks (~1000 seconds).
            while current_start < end:
                chunk_end = min(current_start + timedelta(hours=24), end)
                data = self._breeze.get_historical_data_v2(
                    interval="1minute",
                    from_date=current_start,
                    to_date=chunk_end,
                    stock_code=self._scrip,
                    exchange_code="NFO",
                    product_type="options",
                    expiry_date=expiry_api,
                    right=right,
                    strike_price=str(strike),
                )

                if isinstance(data, dict) and "Success" in data and data["Success"]:
                    rows_for_expiry.extend(data["Success"])

                current_start = chunk_end

            if rows_for_expiry:
                all_rows = rows_for_expiry
                break

        if not all_rows:
            return pd.DataFrame()

        df = pd.DataFrame(all_rows)
        # Normalize into timestamp/open/high/low/close/volume
        if "datetime" in df.columns:
            df["timestamp"] = pd.to_datetime(df["datetime"])
        elif "time" in df.columns:
            df["timestamp"] = pd.to_datetime(df["time"])
        elif "timestamp" in df.columns:
            df["timestamp"] = pd.to_datetime(df["timestamp"])
        else:
            df["timestamp"] = pd.to_datetime(df.iloc[:, 0])

        col_map = {
            "open": ["open", "Open", "OPEN"],
            "high": ["high", "High", "HIGH"],
            "low": ["low", "Low", "LOW"],
            "close": ["close", "Close", "CLOSE"],
            "volume": ["volume", "Volume", "VOLUME"],
        }
        for target, candidates in col_map.items():
            if target not in df.columns:
                for c in candidates:
                    if c in df.columns:
                        df[target] = df[c]
                        break

        return (
            df[["timestamp", "open", "high", "low", "close", "volume"]]
            .sort_values("timestamp")
            .reset_index(drop=True)
        )

    def get_futures_ohlc(
        self,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """
        Fetch 5-minute BANKNIFTY futures (NFO) when Breeze exposes `product_type="futures"`.
        Uses the same monthly expiry as options; returns empty if the API returns no rows.
        """
        start_d = start.date() if isinstance(start, datetime) else start
        end_d = end.date() if isinstance(end, datetime) else end
        segments = _segment_dates_by_front_expiry(start_d, end_d)
        all_rows: list[dict] = []

        for seg_start, seg_end, exp in segments:
            # Breeze futures expiry often matches NSE's adjusted calendar day, not always
            # identical to `_expiry_date_for_trade`. Try the whole expiry month (not only
            # the week of `base_expiry`): after a roll, the listed expiry may be e.g. 25 May
            # while `base_expiry` is 30 May, and would be missed by a single-week scan.
            base_expiry = exp
            primary_expiries = _expiry_candidate_days_for_month(
                base_expiry.year, base_expiry.month, base_expiry
            )
            ny, nm = _following_calendar_month(base_expiry.year, base_expiry.month)
            secondary_expiries = _expiry_candidate_days_for_month(ny, nm, None)
            extended_expiries = primary_expiries + secondary_expiries

            probe_days = _weekday_probe_dates(seg_start, seg_end)
            if not probe_days:
                probe_days = [seg_start]

            winning_api: str | None = None
            for probe_day in probe_days:
                winning_api = self._breeze_probe_futures_expiry_api(
                    probe_day, primary_expiries
                )
                if winning_api:
                    break

            if not winning_api:
                for probe_day in probe_days:
                    winning_api = self._breeze_probe_futures_expiry_api(
                        probe_day, extended_expiries
                    )
                    if winning_api:
                        break

            if not winning_api:
                print(
                    f"[BreezeProvider] No futures probe match for segment "
                    f"{seg_start}..{seg_end} (exp month around {base_expiry})"
                )
                continue

            segment_rows: list[dict] = []
            current_start = datetime.combine(seg_start, time(9, 15))
            range_end = datetime.combine(seg_end, time(15, 30))

            while current_start < range_end:
                chunk_end = min(current_start + timedelta(hours=24), range_end)
                try:
                    data = self._breeze.get_historical_data_v2(
                        interval="5minute",
                        from_date=current_start,
                        to_date=chunk_end,
                        stock_code=self._scrip,
                        exchange_code="NFO",
                        product_type="futures",
                        expiry_date=winning_api,
                    )
                except Exception as exc:
                    print(f"[BreezeProvider] get_futures_ohlc chunk error: {exc}")
                    data = None
                time_stdlib.sleep(0.15)
                if not (isinstance(data, dict) and data.get("Success")):
                    # Weekends: no session; skip slow expiry scans.
                    if current_start.weekday() < 5:
                        cd = current_start.date()
                        new_api = self._breeze_probe_futures_expiry_api(
                            cd, secondary_expiries
                        )
                        if new_api and new_api != winning_api:
                            winning_api = new_api
                            try:
                                data = self._breeze.get_historical_data_v2(
                                    interval="5minute",
                                    from_date=current_start,
                                    to_date=chunk_end,
                                    stock_code=self._scrip,
                                    exchange_code="NFO",
                                    product_type="futures",
                                    expiry_date=winning_api,
                                )
                            except Exception as exc:
                                print(
                                    f"[BreezeProvider] get_futures_ohlc chunk error: {exc}"
                                )
                                data = None
                            time_stdlib.sleep(0.15)
                if isinstance(data, dict) and data.get("Success"):
                    segment_rows.extend(data["Success"])
                current_start = chunk_end

            if segment_rows:
                all_rows.extend(segment_rows)

        if not all_rows:
            return pd.DataFrame()

        df = pd.DataFrame(all_rows)
        if "datetime" in df.columns:
            df["timestamp"] = pd.to_datetime(df["datetime"])
        elif "time" in df.columns:
            df["timestamp"] = pd.to_datetime(df["time"])
        elif "timestamp" in df.columns:
            df["timestamp"] = pd.to_datetime(df["timestamp"])
        else:
            df["timestamp"] = pd.to_datetime(df.iloc[:, 0])

        col_map = {
            "open": ["open", "Open", "OPEN"],
            "high": ["high", "High", "HIGH"],
            "low": ["low", "Low", "LOW"],
            "close": ["close", "Close", "CLOSE"],
            "volume": ["volume", "Volume", "VOLUME"],
        }
        for target, candidates in col_map.items():
            if target not in df.columns:
                for c in candidates:
                    if c in df.columns:
                        df[target] = df[c]
                        break

        if "volume" not in df.columns:
            df["volume"] = 0.0

        return (
            df[["timestamp", "open", "high", "low", "close", "volume"]]
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
