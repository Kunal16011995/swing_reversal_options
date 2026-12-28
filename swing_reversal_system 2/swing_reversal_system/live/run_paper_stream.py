#!/usr/bin/env python3
"""
Standalone runner: Paper trader + Angel One WebSocket stream.

Credentials can be loaded from:
  1. Environment variables (recommended for security):
     - ANGEL_ONE_API_KEY
     - ANGEL_ONE_USERNAME
     - ANGEL_ONE_PASSWORD
     - ANGEL_ONE_TOTP_TOKEN

  2. .env file in parent directory (broker_config.json)

Usage:
  # With environment variables
  export ANGEL_ONE_API_KEY="your_api_key"
  export ANGEL_ONE_USERNAME="your_username"
  export ANGEL_ONE_PASSWORD="your_password"
  export SWING_SETUP=setup2
  python swing_reversal_system/live/run_paper_stream.py

  # Or with .env file
  cd /path/to/Traderbot12
  export PYTHONPATH="Indian Market/tcap/lib/python3.9/site-packages:$PYTHONPATH"
  python swing_reversal_system/live/run_paper_stream.py
"""

import json
import logging
import os
import signal
import sys
import threading
from typing import Optional

# This directory (same as paper_trader.py)
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Repo root
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# tcap (Angel One SmartApi) added later in main() so pandas/numpy come from env first
_INDIAN_MARKET = os.path.join(_REPO_ROOT, "Indian Market")
_TCAP = os.path.join(_INDIAN_MARKET, "tcap", "lib", "python3.9", "site-packages")

# Config next to paper_trader
BROKER_CONFIG_PATH = os.path.join(_SCRIPT_DIR, "broker_config.json")
ENV_FILE_PATH = os.path.abspath(os.path.join(_SCRIPT_DIR, "..", ".env"))


def _load_env_file(path: str) -> None:
    """Load KEY=VALUE entries from a local .env file without overriding shell env."""
    if not os.path.exists(path):
        return
    with open(path, "r") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if not key:
                continue
            os.environ.setdefault(key, value.strip())


class StreamController:
    """Controls pause/resume of streaming."""

    def __init__(self):
        self.paused = False
        self.stopped = False
        self._lock = threading.Lock()

    def pause(self) -> None:
        """Pause streaming."""
        with self._lock:
            self.paused = True

    def resume(self) -> None:
        """Resume streaming."""
        with self._lock:
            self.paused = False

    def stop(self) -> None:
        """Stop streaming (graceful shutdown)."""
        with self._lock:
            self.stopped = True

    def is_paused(self) -> bool:
        with self._lock:
            return self.paused

    def is_stopped(self) -> bool:
        with self._lock:
            return self.stopped


def _load_angel_credentials() -> tuple[str, str, str, str]:
    """
    Load Angel One credentials from environment or broker_config.json.

    Prefers environment variables for security.
    """
    # Try environment variables first (secure)
    api_key = os.environ.get("ANGEL_ONE_API_KEY", "").strip()
    username = os.environ.get("ANGEL_ONE_USERNAME", "").strip()
    password = os.environ.get("ANGEL_ONE_PASSWORD", "").strip()
    totp_token = os.environ.get("ANGEL_ONE_TOTP_TOKEN", "").strip()

    # Fall back to broker_config.json if not fully provided
    if not (api_key and username and password and totp_token):
        if not os.path.exists(BROKER_CONFIG_PATH):
            raise FileNotFoundError(
                f"Broker config not found: {BROKER_CONFIG_PATH}\n"
                "Use environment variables instead:\n"
                "  export ANGEL_ONE_API_KEY=...\n"
                "  export ANGEL_ONE_USERNAME=...\n"
                "  export ANGEL_ONE_PASSWORD=...\n"
                "  export ANGEL_ONE_TOTP_TOKEN=..."
            )

        with open(BROKER_CONFIG_PATH, "r") as f:
            broker_cfg = json.load(f)

        brokers = broker_cfg.get("brokers", {})
        angel = brokers.get("angel_one", {})
        if not angel:
            raise ValueError(
                "angel_one not found in broker_config.json\n"
                "Use environment variables instead."
            )

        api_key = api_key or angel.get("api_key", "").strip()
        username = username or angel.get("username", "").strip()
        password = password or angel.get("password", "").strip()
        totp_token = totp_token or angel.get("totp_token", "").strip()

    if not (api_key and username and password):
        raise ValueError(
            "Missing Angel One credentials. Provide via:\n"
            "  Environment: ANGEL_ONE_API_KEY, ANGEL_ONE_USERNAME, ANGEL_ONE_PASSWORD\n"
            "  File: broker_config.json"
        )

    return api_key, username, password, totp_token


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger(__name__)
    _load_env_file(ENV_FILE_PATH)

    try:
        api_key, username, password, totp_token = _load_angel_credentials()
    except (FileNotFoundError, ValueError) as e:
        logger.error(str(e))
        sys.exit(1)

    logger.info("✓ Credentials loaded from environment/config")

    # Import paper_trader and providers first (they use pandas/numpy from current env).
    # Then add tcap so Angel One SmartApi is found without pulling tcap's pandas (NumPy 1.x).
    from swing_reversal_system.live.paper_trader import PaperTraderConfig
    from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
    from swing_reversal_system.backtest.providers import NoopBrokerDataProvider

    if os.path.exists(_TCAP) and _TCAP not in sys.path:
        sys.path.append(_TCAP)
    from swing_reversal_system.live.angel_one_stream import (
        AngelOneStreamConfig,
        AngelOneSwingStreamer,
        StreamRecorder,
        DEFAULT_STREAM_DATA_DIR,
    )

    config = AngelOneStreamConfig(
        api_key=api_key,
        username=username,
        password=password,
        totp_token=totp_token,
    )

    setup_name = os.environ.get("SWING_SETUP", "setup1").strip().lower()
    if setup_name not in {"setup1", "setup2", "setup3"}:
        logger.warning("Invalid SWING_SETUP=%s; defaulting to setup1", setup_name)
        setup_name = "setup1"

    pt_config = PaperTraderConfig(broker="dhan", mode="paper", setup_name=setup_name)
    # Use MultiSwingPaperTrader for multiple concurrent setups
    paper_trader = MultiSwingPaperTrader(config=pt_config, broker_provider=NoopBrokerDataProvider())

    # Ensure stream data directory exists
    os.makedirs(DEFAULT_STREAM_DATA_DIR, exist_ok=True)

    controller = StreamController()

    def on_signal(sig: dict) -> None:
        logger.info(
            "🎯 SWING BUY | time=%s strike=%s %s entry_price=%s",
            sig.get("entry_time"),
            sig.get("strike"),
            sig.get("active_side"),
            sig.get("entry_price"),
        )

    recorder = StreamRecorder(base_dir=DEFAULT_STREAM_DATA_DIR)
    streamer = AngelOneSwingStreamer(
        config=config,
        paper_trader=paper_trader,
        on_signal=on_signal,
        stream_recorder=recorder,
    )

    def signal_handler(signum, frame):
        """Handle Ctrl+C gracefully."""
        logger.info("📍 Received shutdown signal, stopping gracefully...")
        controller.stop()
        streamer.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    logger.info("=" * 70)
    logger.info("🚀 Paper Trader + Angel One Stream Started")
    logger.info("=" * 70)
    logger.info("Setup: %s", setup_name)
    logger.info("Stream data dir: %s", DEFAULT_STREAM_DATA_DIR)
    logger.info("Press Ctrl+C to stop gracefully")
    logger.info("=" * 70)

    try:
        streamer.run()
    except Exception as e:
        logger.error("Stream error: %s", str(e), exc_info=True)
        sys.exit(1)
    finally:
        logger.info("Stream stopped")


if __name__ == "__main__":
    main()
