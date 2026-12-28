#!/usr/bin/env python3
"""Send swing-reversal signal alerts to Telegram."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Simple Telegram notifier for swing-reversal signals."""

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> None:
        self.bot_token = bot_token or os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.enabled = bool(self.bot_token and self.chat_id)
        if not self.enabled:
            logger.info("Telegram notifier disabled (missing token or chat id)")

    def send_message(self, text: str) -> bool:
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        try:
            resp = requests.post(url, json=payload, timeout=15)
            resp.raise_for_status()
            logger.info("Telegram message sent")
            return True
        except Exception as e:
            logger.warning("Failed to send Telegram message: %s", e)
            return False

    def notify_signal(self, signal: Dict[str, Any], setup_name: str = "setup") -> None:
        if not self.enabled:
            return
        side = str(signal.get("active_side", "CE")).upper()
        strike = signal.get("strike", "-")
        entry_price = signal.get("entry_price", "-")
        entry_time = signal.get("entry_time", "-")
        symbol = f"BANKNIFTY_{strike}_{side}"
        emoji = "🟢 LONG" if side == "CE" else "🔴 SHORT"
        text = (
            f"*{emoji} Swing Reversal Signal | {setup_name.upper()}*\n"
            f"Symbol: `{symbol}`\n"
            f"Strike: `{strike}`\n"
            f"Side: `{side}`\n"
            f"Entry Price: `{entry_price}`\n"
            f"Entry Time: `{entry_time}`\n"
            f"Mode: `PAPER`"
        )
        self.send_message(text)

    def notify_exit(self, exit_info: Dict[str, Any], setup_name: str = "setup") -> None:
        if not self.enabled:
            return
        side = str(exit_info.get("active_side", "CE")).upper()
        strike = exit_info.get("strike", "-")
        entry_price = exit_info.get("entry_price", "-")
        entry_time = exit_info.get("entry_time", "-")
        exit_price = exit_info.get("exit_price", "-")
        exit_time = exit_info.get("exit_time", "-")
        end_reason = exit_info.get("end_reason", "-")
        pnl_points = exit_info.get("pnl_points", "-")
        pnl_pct = exit_info.get("pnl_pct", "-")
        symbol = f"BANKNIFTY_{strike}_{side}"
        emoji = "✅ EXIT" if (isinstance(pnl_points, (int, float)) and pnl_points >= 0) else "❌ EXIT"
        text = (
            f"*{emoji} Swing Reversal Exit | {setup_name.upper()}*\n"
            f"Symbol: `{symbol}`\n"
            f"Strike: `{strike}`\n"
            f"Side: `{side}`\n"
            f"Entry Price: `{entry_price}`\n"
            f"Entry Time: `{entry_time}`\n"
            f"Exit Price: `{exit_price}`\n"
            f"Exit Time: `{exit_time}`\n"
            f"Exit Reason: `{end_reason}`\n"
            f"PnL Points: `{pnl_points}`\n"
            f"PnL %: `{pnl_pct}`\n"
            f"Mode: `PAPER`"
        )
        self.send_message(text)

    def notify_startup(self, setup_name: str = "setup") -> None:
        if not self.enabled:
            return
        self.send_message(
            f"🚀 Swing Reversal paper bot started\n"
            f"Setup: `{setup_name.upper()}`\n"
            f"Broker: `Dhan`"
        )

    def notify_error(self, message: str) -> None:
        if not self.enabled:
            return
        self.send_message(f"⚠️ Swing Reversal Bot Error\n{message}")
