#!/usr/bin/env python3
r"""
Standalone runner: Paper trader + Dhan live market feed.

Credentials (never hard-code; load from environment or local JSON):
    $env:DHAN_CLIENT_ID="..."
    $env:DHAN_ACCESS_TOKEN="..."

Optional:
    $env:SWING_SETUP="setup1"        # setup1 | setup2 | setup3
    $env:SWING_MODE="paper"          # paper (default) | live

Usage:
    cd C:\Algos\NSE\FnO\Swing_Reversal_Harry
    python "swing_reversal_system 2\swing_reversal_system\live\run_dhan_paper_stream.py"
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _PROJECT_DIR.parent.parent  # swing_reversal_system 2

if str(_PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(_PROJECT_DIR))

# ---------------------------------------------------------------------------
# Credential loading
# ---------------------------------------------------------------------------

DHAN_CREDS_PATH = _PROJECT_DIR / "DHAN_CREDS.json"


def _load_dhan_credentials() -> tuple[str, str]:
    """Load Dhan client_id and access_token from env or local JSON."""
    client_id = os.environ.get("DHAN_CLIENT_ID", "").strip()
    access_token = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()

    if not (client_id and access_token) and DHAN_CREDS_PATH.exists():
        try:
            with open(DHAN_CREDS_PATH, "r") as f:
                creds = json.load(f)
            client_id = client_id or str(creds.get("client_id", "")).strip()
            access_token = access_token or str(creds.get("access_token", "")).strip()
        except Exception as e:
            logging.getLogger(__name__).warning("Could not read %s: %s", DHAN_CREDS_PATH, e)

    if not client_id or not access_token:
        raise ValueError(
            "Dhan credentials missing. Set environment variables:\n"
            "  $env:DHAN_CLIENT_ID='...'\n"
            "  $env:DHAN_ACCESS_TOKEN='...'\n"
            f"Or create {_PROJECT_DIR / 'DHAN_CREDS.json'} with {{\"client_id\":\"...\",\"access_token\":\"...\"}}"
        )

    return client_id, access_token


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger(__name__)

    try:
        client_id, access_token = _load_dhan_credentials()
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)

    setup_name = os.environ.get("SWING_SETUP", "setup1").strip().lower()
    if setup_name not in {"setup1", "setup2", "setup3"}:
        logger.warning("Invalid SWING_SETUP=%s; defaulting to setup1", setup_name)
        setup_name = "setup1"

    mode = os.environ.get("SWING_MODE", "paper").strip().lower()
    if mode not in {"paper", "live"}:
        logger.warning("Invalid SWING_MODE=%s; defaulting to paper", mode)
        mode = "paper"

    logger.info("=" * 70)
    logger.info("🚀 Dhan Paper Trader Started")
    logger.info("=" * 70)
    logger.info("Setup: %s", setup_name)
    logger.info("Mode:  %s", mode)
    logger.info("Project dir: %s", _PROJECT_DIR)
    logger.info("Press Ctrl+C to stop")
    logger.info("=" * 70)

    from swing_reversal_system.live.paper_trader import PaperTraderConfig
    from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
    from swing_reversal_system.live.dhan_stream import DhanPaperStreamer
    from swing_reversal_system.live.telegram_notifier import TelegramNotifier

    notifier = TelegramNotifier()
    notifier.notify_startup(setup_name)

    pt_config = PaperTraderConfig(broker="dhan", mode=mode, setup_name=setup_name)
    paper_trader = MultiSwingPaperTrader(config=pt_config)

    def on_signal(sig: dict) -> None:
        logger.info(
            "🎯 SWING BUY | time=%s strike=%s %s entry_price=%s",
            sig.get("entry_time"),
            sig.get("strike"),
            sig.get("active_side"),
            sig.get("entry_price"),
        )
        notifier.notify_signal(sig, setup_name)

    def on_exit(exit_info: dict) -> None:
        logger.info(
            "🏁 SWING EXIT | setup=%s leg=%s reason=%s pnl=%s",
            exit_info.get("setup_id"),
            exit_info.get("leg_id"),
            exit_info.get("end_reason"),
            exit_info.get("pnl_points"),
        )
        notifier.notify_exit(exit_info, setup_name)

    streamer = DhanPaperStreamer(
        client_id=client_id,
        access_token=access_token,
        paper_trader=paper_trader,
        on_signal=on_signal,
        on_exit=on_exit,
    )

    def signal_handler(signum, frame):
        logger.info("📍 Shutdown signal received, stopping gracefully...")
        streamer.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        streamer.start()
        # Keep main thread alive while daemon threads run.
        while True:
            time.sleep(1)
    except Exception as e:
        logger.error("Streamer error: %s", str(e), exc_info=True)
        notifier.notify_error(str(e))
        streamer.stop()
        sys.exit(1)


if __name__ == "__main__":
    main()
