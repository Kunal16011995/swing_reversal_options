#!/usr/bin/env python3
"""One-off: Setup1 Breeze backtest 2023-03-01 .. 2026-03-31. Invoke with BREEZE_SESSION_TOKEN set."""
from __future__ import annotations

import os
import sys
from datetime import date
from dataclasses import replace

_repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import run_backtest
from swing_reversal_system.backtest.config import BACKTEST_CONFIG
from swing_reversal_system.backtest.providers import BreezeBrokerDataProvider


def main() -> None:
    print("run_setup1_breeze_2023_2026: starting", flush=True)
    token = (os.environ.get("BREEZE_SESSION_TOKEN") or "").strip()
    if not token:
        raise SystemExit("Set BREEZE_SESSION_TOKEN")
    out_csv = os.path.join(
        _repo,
        "swing_reversal_system",
        "data",
        "backtests",
        "banknifty_swing_reversal_2023-03-01_2026-03-31_setup1.csv",
    )
    cfg = replace(
        BACKTEST_CONFIG,
        start_date=date(2023, 3, 1),
        end_date=date(2026, 3, 31),
        broker="breeze",
        output_csv=out_csv,
    )
    print("run_setup1_breeze_2023_2026: BreezeBrokerDataProvider …", flush=True)
    provider = BreezeBrokerDataProvider(session_token=token)
    print("run_setup1_breeze_2023_2026: run_backtest …", flush=True)
    path = run_backtest(cfg, broker_provider=provider)
    print("run_setup1_breeze_2023_2026: wrote", path, flush=True)


if __name__ == "__main__":
    main()
