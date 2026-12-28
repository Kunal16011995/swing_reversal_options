"""Unit checks for multi-swing keeper (no broker / no Angel One). Run with:

  python -m unittest swing_reversal_system.tests.test_multi_swing_keeper -v

Or with pytest if installed: pytest swing_reversal_system/tests/test_multi_swing_keeper.py
"""

from __future__ import annotations

import unittest
from datetime import datetime

from swing_reversal_system.live.multi_swing_keeper import (
    MultiSwingPaperTrader,
    fork_engine_from_discovery,
)
from swing_reversal_system.live.paper_trader import PaperTrader, PaperTraderConfig
from swing_reversal_system.strategy import Candle


class TestMultiSwingKeeper(unittest.TestCase):
    def test_fork_engine_deep_copies_setup_shares_futures_list(self) -> None:
        cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup2")
        d = MultiSwingPaperTrader(config=cfg).discovery
        d.feed_futures_candle(
            Candle(
                time=datetime(2026, 3, 27, 9, 15),
                open=100.0,
                high=101.0,
                low=99.0,
                close=100.5,
            )
        )
        leg = fork_engine_from_discovery(d)
        self.assertIsNot(leg.setup, d.setup)
        self.assertIs(leg.futures_candles, d.futures_candles)
        self.assertEqual(len(leg.futures_candles), len(d.futures_candles))

    def test_on_futures_returns_tuple(self) -> None:
        cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup2")
        m = MultiSwingPaperTrader(config=cfg)
        ev, leg_id = m.on_futures_candle(
            datetime(2026, 3, 27, 9, 20), 100.0, 101.0, 99.0, 100.0, 0.0
        )
        self.assertTrue(leg_id is None or isinstance(leg_id, str))
        self.assertTrue(
            ev is None
            or getattr(ev, "kind", None)
            in ("move_detected", "seller_activated", "buyer_activated")
        )

    def test_multi_swing_creates_setup_on_move_detected(self) -> None:
        cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup2")
        m = MultiSwingPaperTrader(config=cfg)
        m.on_futures_candle(datetime(2026, 3, 27, 9, 15), 100.0, 100.0, 99.0, 99.5, 0.0)
        ev, leg_id = m.on_futures_candle(
            datetime(2026, 3, 27, 9, 20), 150.0, 205.0, 150.0, 204.0, 0.0
        )
        self.assertIsNotNone(ev)
        self.assertEqual(ev.kind, "move_detected")
        self.assertIsNone(leg_id)
        setup = m.active_setup()
        self.assertIsNotNone(setup)
        self.assertEqual(setup.status, "swing_detected")
        self.assertEqual(setup.swing_direction, "up")
        self.assertEqual(setup.calculations["move_detected"], True)

    def test_paper_trader_creates_setup_on_move_detected(self) -> None:
        cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup2")
        p = PaperTrader(config=cfg)
        p.on_futures_candle(datetime(2026, 3, 27, 9, 15), 100.0, 100.0, 99.0, 99.5, 0.0)
        ev = p.on_futures_candle(
            datetime(2026, 3, 27, 9, 20), 150.0, 205.0, 150.0, 204.0, 0.0
        )
        self.assertIsNotNone(ev)
        self.assertEqual(ev.kind, "move_detected")
        setup = p.active_setup()
        self.assertIsNotNone(setup)
        self.assertEqual(setup.status, "swing_detected")
        self.assertEqual(len(p.setups), 1)


if __name__ == "__main__":
    unittest.main()
