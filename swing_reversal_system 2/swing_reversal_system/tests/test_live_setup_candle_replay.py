"""Candle-by-candle live-style replay for LiveSetup capture.

The fixture below deliberately avoids broker/dataframe shortcuts. Each futures
bar is fed one at a time through ``MultiSwingPaperTrader.on_futures_candle`` so
the path matches the live streamer.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.paper_trader import PaperTraderConfig


@dataclass(frozen=True)
class MockBar:
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


def bar(ts: str, open_: float, high: float, low: float, close: float) -> MockBar:
    return MockBar(datetime.fromisoformat(ts), open_, high, low, close)


MOCK_LIVE_FUTURES_STREAM = [
    # Seed the session low/high. No setup yet.
    bar("2026-03-27 09:15", 100.0, 100.0, 99.0, 99.5),
    # Swing 1: UP move from day low qualifies for move_detected.
    bar("2026-03-27 09:20", 150.0, 205.0, 150.0, 204.0),
    # Swing 1 activation: first red retrace > 10% from the high.
    bar("2026-03-27 09:25", 204.0, 205.0, 180.0, 185.0),
    # Discovery resets after activation; this creates a fresh unactivated setup.
    bar("2026-03-27 09:30", 185.0, 186.0, 60.0, 65.0),
    # A newer opposite swing supersedes the unactivated setup.
    bar("2026-03-27 09:35", 65.0, 80.0, 55.0, 60.0),
    # Swing 2 activation: first green retrace > 10% from the low.
    bar("2026-03-27 09:40", 60.0, 80.0, 40.0, 75.0),
]


class TestLiveSetupCandleReplay(unittest.TestCase):
    def test_setup1_live_setup_stores_detected_swing_values(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup1")
        )

        ev, leg_id = trader.on_futures_candle(
            datetime.fromisoformat("2026-03-27 09:15"),
            100.0,
            100.0,
            99.0,
            99.5,
            0.0,
        )
        self.assertIsNone(ev)
        self.assertIsNone(leg_id)

        ev, leg_id = trader.on_futures_candle(
            datetime.fromisoformat("2026-03-27 09:20"),
            150.0,
            205.0,
            150.0,
            204.0,
            0.0,
        )
        self.assertIsNotNone(ev)
        self.assertEqual(ev.kind, "move_detected")
        self.assertIsNone(leg_id)

        setup = trader.active_setup()
        self.assertIsNotNone(setup)
        self.assertEqual(setup.status, "swing_detected")
        self.assertEqual(setup.swing_direction, "up")
        self.assertEqual(setup.move_start, 99.0)
        self.assertEqual(setup.move_end, 205.0)
        self.assertEqual(setup.swing_time, datetime.fromisoformat("2026-03-27 09:15"))
        self.assertEqual(setup.calculations["move_start_price"], 99.0)
        self.assertEqual(setup.calculations["move_end_price"], 205.0)
        self.assertEqual(
            setup.calculations["swing_time"],
            datetime.fromisoformat("2026-03-27 09:15"),
        )

        ev, leg_id = trader.on_futures_candle(
            datetime.fromisoformat("2026-03-27 09:25"),
            204.0,
            205.0,
            180.0,
            185.0,
            0.0,
        )
        self.assertIsNotNone(ev)
        self.assertEqual(ev.kind, "seller_activated")
        self.assertIsNotNone(leg_id)

        setup = next(iter(trader.setups.values()))
        self.assertEqual(setup.status, "activated")
        self.assertEqual(setup.active_side, "CE")
        self.assertEqual(setup.selected_strike, 200)
        self.assertEqual(setup.calculations["active_side"], "CE")
        self.assertEqual(setup.calculations["selected_strike"], 200)

    def test_mock_futures_stream_captures_setups_candle_by_candle(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup2")
        )
        timeline: list[tuple[str, Optional[str], Optional[str], int, int]] = []

        for candle in MOCK_LIVE_FUTURES_STREAM:
            ev, leg_id = trader.on_futures_candle(
                candle.ts,
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )
            timeline.append(
                (
                    candle.ts.strftime("%H:%M"),
                    getattr(ev, "kind", None),
                    leg_id,
                    len(trader.setups),
                    len(trader.legs),
                )
            )

        self.assertEqual(
            timeline,
            [
                ("09:15", None, None, 0, 0),
                ("09:20", "move_detected", None, 1, 0),
                ("09:25", "seller_activated", next(iter(trader.legs)), 1, 1),
                ("09:30", "move_detected", None, 2, 1),
                ("09:35", "move_detected", None, 3, 1),
                ("09:40", "buyer_activated", list(trader.legs.keys())[1], 3, 2),
            ],
        )

        setups = list(trader.setups.values())
        self.assertEqual([s.status for s in setups], ["activated", "closed", "activated"])
        self.assertEqual([s.swing_direction for s in setups], ["up", "up", "down"])
        self.assertEqual(setups[1].end_reason, "superseded_by_new_swing")

        ce_setup, _, pe_setup = setups
        self.assertEqual(ce_setup.active_side, "CE")
        self.assertEqual(ce_setup.selected_strike, 200)
        self.assertIsNotNone(ce_setup.leg_id)
        self.assertEqual(pe_setup.active_side, "PE")
        self.assertEqual(pe_setup.selected_strike, 100)
        self.assertIsNotNone(pe_setup.leg_id)

        self.assertEqual(ce_setup.calculations["move_detected"], True)
        self.assertEqual(ce_setup.calculations["active_side"], "CE")
        self.assertEqual(pe_setup.calculations["active_side"], "PE")

    def test_mock_option_stream_updates_activated_setup_calculations(self) -> None:
        trader = MultiSwingPaperTrader(
            config=PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup2")
        )
        for candle in MOCK_LIVE_FUTURES_STREAM[:3]:
            trader.on_futures_candle(
                candle.ts,
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )

        setup = next(iter(trader.setups.values()))
        self.assertEqual(setup.status, "activated")
        self.assertEqual(setup.active_side, "CE")
        self.assertEqual(setup.selected_strike, 200)

        out = trader.on_option_candle_for_strike(
            datetime.fromisoformat("2026-03-27 09:20"),
            200,
            "CE",
            10.0,
            12.0,
            9.0,
            11.0,
            100.0,
        )

        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1], None)
        self.assertEqual(setup.status, "activated")
        self.assertEqual(setup.calculations["active_side"], "CE")
        self.assertEqual(setup.calculations["selected_strike"], 200)


if __name__ == "__main__":
    unittest.main()
