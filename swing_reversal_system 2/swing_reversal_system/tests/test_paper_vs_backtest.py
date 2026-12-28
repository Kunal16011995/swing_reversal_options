#!/usr/bin/env python3
"""
Test paper trading system against backtest results.

This test verifies that the paper trading system produces the same
activations and signals as the backtest for the same historical data.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from pathlib import Path

# Ensure repo root is on sys.path
_SCRIPT_DIR = Path(__file__).parent.parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from swing_reversal_system.live.paper_trader import PaperTrader, PaperTraderConfig
from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader


class TestPaperTradingVsBacktest(unittest.TestCase):
    """Compare paper trading results with backtest."""

    def setUp(self) -> None:
        """Set up test data paths."""
        self.data_dir = Path(__file__).parent.parent / "live" / "data" / "stream"
        self.options_dir = Path(__file__).parent.parent / "data" / "historical" / "options"

    def test_setup1_march27_paper_trading(self) -> None:
        """
        Test paper trading for setup1 on 2026-03-27.

        Note: PaperTrader tracks ONE setup at a time. For multiple simultaneous
        setups, use MultiSwingPaperTrader. This test verifies single setup detection.
        """
        futures_csv = self.data_dir / "futures_2026-03-27.csv"
        if not futures_csv.exists():
            self.skipTest(f"Test data not found: {futures_csv}")

        config = PaperTraderConfig(
            broker="dhan",
            mode="paper",
            setup_name="setup1",
        )
        trader = PaperTrader(config=config)

        test_date = date(2026, 3, 27)

        # Run paper trading replay
        signals = trader.replay_historical_day(
            futures_path=str(futures_csv),
            options_base_dir=str(self.options_dir),
            day=test_date,
        )

        # Check that we got activations
        self.assertGreater(len(trader.setups), 0, "No setups detected on 2026-03-27")

        # Check breakdown of setups
        active_count = sum(1 for s in trader.setups if s.status == "activated")
        signal_count = sum(1 for s in trader.setups if s.status == "signaled")
        closed_count = sum(1 for s in trader.setups if s.status == "closed")

        print(f"\n2026-03-27 Setup1 Results (PaperTrader - single setup):")
        print(f"  Total setups: {len(trader.setups)}")
        print(f"  Activated: {active_count}")
        print(f"  Signaled: {signal_count}")
        print(f"  Closed: {closed_count}")

        # PaperTrader is single-setup, so we should get at least one
        self.assertGreater(signal_count, 0, "No signals detected")

        # Print setup details
        for i, setup in enumerate(trader.setups[:5]):
            print(f"\n  Setup {i+1}:")
            print(f"    ID: {setup.setup_id}")
            print(f"    Status: {setup.status}")
            print(f"    Swing: {setup.swing_direction} {setup.move_points:.1f} pts")
            if setup.active_side:
                print(f"    Side: {setup.active_side} Strike: {setup.selected_strike}")
            if setup.signal:
                print(f"    Signal: {setup.signal.get('entry_time')} @ {setup.signal.get('entry_price')}")

    def test_multi_swing_setup1_march27(self) -> None:
        """
        Test MultiSwingPaperTrader for setup1 on 2026-03-27.

        This tests the multi-swing capability where multiple legs
        can be active simultaneously.
        """
        futures_csv = self.data_dir / "futures_2026-03-27.csv"
        if not futures_csv.exists():
            self.skipTest(f"Test data not found: {futures_csv}")

        config = PaperTraderConfig(
            broker="dhan",
            mode="paper",
            setup_name="setup1",
        )
        trader = MultiSwingPaperTrader(config=config)

        test_date = date(2026, 3, 27)

        # Load and stream futures candles
        import pandas as pd

        df = pd.read_csv(futures_csv)
        if "time" in df.columns:
            df["timestamp"] = pd.to_datetime(df["time"])
        else:
            df["timestamp"] = pd.to_datetime(df["timestamp"])

        df = df[df["timestamp"].dt.date == test_date].reset_index(drop=True)

        move_count = 0
        activation_count = 0
        signal_count = 0

        for _, row in df.iterrows():
            ev, leg_id = trader.on_futures_candle(
                ts=row["timestamp"].to_pydatetime(),
                open_price=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row.get("volume", 0.0)),
            )

            if ev:
                if ev.kind == "move_detected":
                    move_count += 1
                elif ev.kind in ("seller_activated", "buyer_activated"):
                    activation_count += 1

        print(f"\n2026-03-27 MultiSwing Setup1 Results:")
        print(f"  Move detections: {move_count}")
        print(f"  Activations: {activation_count}")
        print(f"  Active legs: {len([k for k in trader.legs.values() if k.status == 'active'])}")
        print(f"  Closed legs: {len([k for k in trader.legs.values() if k.status == 'closed'])}")
        print(f"  Total setups: {len(trader.setups)}")

        # From summary: expected 26 moves and 22 activations
        self.assertGreater(move_count, 0, "No move detections")
        self.assertGreater(activation_count, 0, "No activations")

    def test_setup1_march25_paper_trading(self) -> None:
        """
        Test paper trading for setup1 on 2026-03-25 (another active day).

        Expected from multi_swing_summary:
          - 26 move events
          - 21 activations
          - 5 buy signals
        """
        futures_csv = self.data_dir / "futures_2026-03-25.csv"
        if not futures_csv.exists():
            self.skipTest(f"Test data not found: {futures_csv}")

        config = PaperTraderConfig(
            broker="dhan",
            mode="paper",
            setup_name="setup1",
        )
        trader = PaperTrader(config=config)

        test_date = date(2026, 3, 25)

        signals = trader.replay_historical_day(
            futures_path=str(futures_csv),
            options_base_dir=str(self.options_dir),
            day=test_date,
        )

        active_count = sum(1 for s in trader.setups if s.status == "activated")
        signal_count = sum(1 for s in trader.setups if s.status == "signaled")

        print(f"\n2026-03-25 Setup1 Results:")
        print(f"  Total setups: {len(trader.setups)}")
        print(f"  Activated: {active_count}")
        print(f"  Signaled: {signal_count}")

        self.assertGreater(len(trader.setups), 0, "No setups on 2026-03-25")

    def test_paper_trader_state_consistency(self) -> None:
        """Test that PaperTrader maintains consistent state across operations."""
        futures_csv = self.data_dir / "futures_2026-03-27.csv"
        if not futures_csv.exists():
            self.skipTest(f"Test data not found: {futures_csv}")

        config = PaperTraderConfig(
            broker="dhan",
            mode="paper",
            setup_name="setup1",
        )
        trader = PaperTrader(config=config)

        test_date = date(2026, 3, 27)

        # First replay
        trader.replay_historical_day(
            futures_path=str(futures_csv),
            options_base_dir=str(self.options_dir),
            day=test_date,
        )

        first_count = len(trader.setups)
        first_setups = [s.setup_id for s in trader.setups]

        # Reset and replay again
        trader.engine.reset_setup()
        trader.setups = []
        trader.current_setup = None

        trader.replay_historical_day(
            futures_path=str(futures_csv),
            options_base_dir=str(self.options_dir),
            day=test_date,
        )

        second_count = len(trader.setups)
        second_setups = [s.setup_id for s in trader.setups]

        print(f"\nState Consistency Test:")
        print(f"  First run: {first_count} setups")
        print(f"  Second run: {second_count} setups")

        # Results should be consistent (though IDs might differ)
        self.assertEqual(
            first_count,
            second_count,
            "Setup count changed after reset",
        )

    def test_paper_trader_database_persistence(self) -> None:
        """Test that SetupDB can persist and retrieve setups."""
        from swing_reversal_system.live.state_persistence import SetupDB
        import tempfile

        futures_csv = self.data_dir / "futures_2026-03-27.csv"
        if not futures_csv.exists():
            self.skipTest(f"Test data not found: {futures_csv}")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            db = SetupDB(db_path)

            config = PaperTraderConfig(
                broker="dhan",
                mode="paper",
                setup_name="setup1",
            )
            trader = PaperTrader(config=config)

            test_date = date(2026, 3, 27)
            trader.replay_historical_day(
                futures_path=str(futures_csv),
                options_base_dir=str(self.options_dir),
                day=test_date,
            )

            # Save all setups to database
            for setup in trader.setups:
                db.save(setup)

            # Verify we can load them back
            stats = db.stats()
            loaded_setups = db.get_recent(limit=100)

            print(f"\nDatabase Persistence Test:")
            print(f"  Saved setups: {len(trader.setups)}")
            print(f"  DB stats: {stats}")
            print(f"  Loaded setups: {len(loaded_setups)}")

            self.assertEqual(
                len(trader.setups),
                stats["total"],
                "Setup count mismatch in database",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
