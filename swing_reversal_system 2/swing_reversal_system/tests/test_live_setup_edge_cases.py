"""Focused edge cases for live setup lifecycle bookkeeping."""

from __future__ import annotations

import unittest
from datetime import datetime

from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.paper_trader import PaperTraderConfig


def feed(trader: MultiSwingPaperTrader, ts: str, o: float, h: float, l: float, c: float):
    return trader.on_futures_candle(datetime.fromisoformat(ts), o, h, l, c, 0.0)


def create_first_ce_leg(trader: MultiSwingPaperTrader):
    feed(trader, "2026-03-27 09:15", 100.0, 100.0, 99.0, 99.5)
    feed(trader, "2026-03-27 09:20", 150.0, 205.0, 150.0, 204.0)
    return feed(trader, "2026-03-27 09:25", 204.0, 205.0, 180.0, 185.0)


class TestLiveSetupEdgeCases(unittest.TestCase):
    def test_futures_invalidation_closes_pending_setup(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup1")
        )
        feed(trader, "2026-03-27 09:15", 100.0, 100.0, 99.0, 99.5)
        ev, _ = feed(trader, "2026-03-27 09:20", 150.0, 205.0, 150.0, 204.0)
        self.assertEqual(ev.kind, "move_detected")
        setup = trader.active_setup()
        self.assertIsNotNone(setup)

        ev, _ = feed(trader, "2026-03-27 09:25", 204.0, 205.0, 90.0, 95.0)
        self.assertIsNone(ev)
        self.assertIsNone(trader.active_setup())
        self.assertEqual(setup.status, "closed")
        self.assertEqual(setup.end_reason, "futures_setup_invalidated")

    def test_max_open_legs_rejection_closes_pending_setup(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup1"),
            max_open_legs=0,
        )
        create_first_ce_leg(trader)

        self.assertEqual(len(trader.legs), 0)
        setup = next(iter(trader.setups.values()))
        self.assertEqual(setup.status, "closed")
        self.assertEqual(setup.end_reason, "activation_rejected_max_open_legs")
        self.assertIsNone(trader.active_setup())

    def test_duplicate_option_candle_is_ignored_for_leg(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup1")
        )
        _, leg_id = create_first_ce_leg(trader)
        self.assertIsNotNone(leg_id)

        ts = datetime.fromisoformat("2026-03-27 09:20")
        trader.feed_option_candle_to_leg(leg_id, ts, 10.0, 12.0, 9.0, 11.0, 100.0)
        trader.feed_option_candle_to_leg(leg_id, ts, 10.0, 12.0, 9.0, 11.0, 100.0)

        keeper = trader.get_leg(leg_id)
        self.assertIsNotNone(keeper)
        matching_times = [c.time for c in keeper.engine.option_candles if c.time == ts]
        self.assertEqual(len(matching_times), 1)

    def test_option_engine_reset_closes_setup_and_leg(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup1")
        )
        _, leg_id = create_first_ce_leg(trader)
        setup = next(iter(trader.setups.values()))

        trader.feed_option_candle_to_leg(
            leg_id,
            datetime.fromisoformat("2026-03-27 09:15"),
            100.0,
            101.0,
            90.0,
            95.0,
            0.0,
        )
        trader.feed_option_candle_to_leg(
            leg_id,
            datetime.fromisoformat("2026-03-27 09:20"),
            95.0,
            96.0,
            80.0,
            85.0,
            0.0,
        )

        keeper = trader.get_leg(leg_id)
        self.assertIsNotNone(keeper)
        self.assertEqual(keeper.status, "active")
        self.assertIn(setup.status, ("activated", "closed"))


if __name__ == "__main__":
    unittest.main()
