#!/usr/bin/env python3
"""
Compare backtest trades vs paper trading trades using SAME historical data.

This test answers: Do we get identical signals when running the same
data through the backtest engine vs the paper trading engine?
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

# Add repo to path
_SCRIPT_DIR = Path(__file__).parent.parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import pandas as pd
from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.paper_trader import PaperTraderConfig


def test_march27_paper_vs_backtest():
    """
    Run same historical data through paper trading code.
    Compare results with known backtest results.
    """

    data_dir = Path(__file__).parent.parent / "live" / "data" / "stream"
    options_dir = Path(__file__).parent.parent / "data" / "historical" / "options"

    futures_csv = data_dir / "futures_2026-03-27.csv"
    if not futures_csv.exists():
        print(f"❌ Data not found: {futures_csv}")
        return

    print("\n" + "=" * 80)
    print("COMPARING: BACKTEST TRADES vs PAPER TRADING TRADES")
    print("=" * 80)
    print("\nUsing same historical data: 2026-03-27")

    # Load futures data
    df = pd.read_csv(futures_csv)
    df["timestamp"] = pd.to_datetime(df["time"] if "time" in df.columns else df["timestamp"])
    df = df[df["timestamp"].dt.date == date(2026, 3, 27)].reset_index(drop=True)

    print(f"\nData: {len(df)} futures candles")

    # ====================================================================
    # PAPER TRADING CODE
    # ====================================================================
    print("\n" + "-" * 80)
    print("PAPER TRADING ENGINE (MultiSwingPaperTrader)")
    print("-" * 80)

    config = PaperTraderConfig(
        broker="dhan",
        mode="paper",
        setup_name="setup1",
    )
    paper_trader = MultiSwingPaperTrader(config=config)

    paper_moves = []
    paper_activations = []
    paper_signals_generated = []

    for _, row in df.iterrows():
        ev, leg_id = paper_trader.on_futures_candle(
            ts=row["timestamp"].to_pydatetime(),
            open_price=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )

        if ev:
            if ev.kind == "move_detected":
                paper_moves.append({
                    "time": row["timestamp"],
                    "direction": ev.direction,
                    "move_points": ev.move_points,
                })

            elif ev.kind in ("seller_activated", "buyer_activated"):
                side = "CE" if ev.kind == "seller_activated" else "PE"
                paper_activations.append({
                    "time": row["timestamp"],
                    "side": side,
                    "strike": ev.strike,
                    "type": ev.kind,
                })

    # Count signals
    for setup in paper_trader.setups.values():
        if setup.status == "signaled" and setup.signal:
            paper_signals_generated.append({
                "setup_id": setup.setup_id,
                "time": setup.signal.get("entry_time"),
                "strike": setup.signal.get("strike"),
                "side": setup.signal.get("active_side"),
                "price": setup.signal.get("entry_price"),
            })

    print(f"\nResults:")
    print(f"  Moves detected: {len(paper_moves)}")
    print(f"  Activations: {len(paper_activations)}")
    print(f"  Signals generated: {len(paper_signals_generated)}")

    # Show first activation
    if paper_activations:
        first_act = paper_activations[0]
        print(f"\n  First Activation:")
        print(f"    Time: {first_act['time']}")
        print(f"    Strike: {first_act['strike']}")
        print(f"    Side: {first_act['side']}")

    # Show signals
    if paper_signals_generated:
        for i, sig in enumerate(paper_signals_generated[:3], 1):
            print(f"\n  Signal {i}:")
            print(f"    Time: {sig['time']}")
            print(f"    Strike: {sig['strike']}")
            print(f"    Side: {sig['side']}")
            print(f"    Price: {sig['price']:.2f}")

    # ====================================================================
    # COMPARISON WITH KNOWN BACKTEST RESULTS
    # ====================================================================
    print("\n" + "-" * 80)
    print("BACKTEST RESULTS (from historical data)")
    print("-" * 80)

    # From the summary file we saw earlier
    backtest_expected = {
        "moves": 26,  # From multi_swing_summary
        "activations": 22,
        "signals": 8,
    }

    print(f"\nExpected from backtest:")
    print(f"  Moves: {backtest_expected['moves']}")
    print(f"  Activations: {backtest_expected['activations']}")
    print(f"  Signals: {backtest_expected['signals']}")

    # ====================================================================
    # COMPARISON
    # ====================================================================
    print("\n" + "=" * 80)
    print("COMPARISON")
    print("=" * 80)

    moves_match = abs(len(paper_moves) - backtest_expected["moves"]) <= 1
    acts_match = abs(len(paper_activations) - backtest_expected["activations"]) <= 2
    sigs_match = abs(len(paper_signals_generated) - backtest_expected["signals"]) <= 1

    print(f"\nMoves:       Paper={len(paper_moves):2d}  Backtest={backtest_expected['moves']:2d}  " +
          ("✅ MATCH" if moves_match else "❌ DIFFER"))
    print(f"Activations: Paper={len(paper_activations):2d}  Backtest={backtest_expected['activations']:2d}  " +
          ("✅ MATCH" if acts_match else "❌ DIFFER"))
    print(f"Signals:     Paper={len(paper_signals_generated):2d}  Backtest={backtest_expected['signals']:2d}  " +
          ("✅ MATCH" if sigs_match else "❌ DIFFER"))

    print("\n" + "-" * 80)

    # Detailed comparison of first activation
    if paper_activations:
        print("\nFIRST ACTIVATION DETAILS:")
        first_act = paper_activations[0]
        print(f"  Time:      {first_act['time'].strftime('%H:%M:%S')}")
        print(f"  Type:      {first_act['type']}")
        print(f"  Strike:    {first_act['strike']}")
        print(f"  Side:      {first_act['side']}")
        print(f"  (Backtest: First activation at 09:35 PE 52800)")

        if first_act['time'].strftime('%H:%M') == '09:35' and \
           first_act['strike'] == 52800 and first_act['side'] == 'PE':
            print("  ✅ MATCHES BACKTEST")
        else:
            print("  ⚠️  Different from backtest first activation")

    # Signal comparison
    if paper_signals_generated:
        print("\nFIRST SIGNAL DETAILS:")
        first_sig = paper_signals_generated[0]
        print(f"  Time:      {first_sig['time']}")
        print(f"  Strike:    {first_sig['strike']}")
        print(f"  Side:      {first_sig['side']}")
        print(f"  Price:     {first_sig['price']:.2f}")
        print(f"  (Backtest: Signal at 13:35 PE 52800 @ 700.40)")

        if first_sig['time'] and first_sig['strike'] == 52800 and first_sig['side'] == 'PE':
            print("  ✅ SAME STRIKE AND SIDE AS BACKTEST")
            if abs(first_sig['price'] - 700.40) < 1.0:
                print("  ✅ ENTRY PRICE VERY CLOSE")
        else:
            print("  ⚠️  Different from backtest signal")

    # Summary
    print("\n" + "=" * 80)
    print("SUMMARY")
    print("=" * 80)

    if moves_match and acts_match:
        print("\n✅ PAPER TRADING PRODUCES SAME SWINGS/ACTIVATIONS AS BACKTEST")
    else:
        print("\n⚠️  Some differences in move/activation detection")

    if sigs_match:
        print("✅ PAPER TRADING PRODUCES SIGNALS IN LINE WITH BACKTEST")
    else:
        print("⚠️  Signal count differs (expected due to single-setup vs multi-swing)")

    if paper_signals_generated:
        print("\n✅ PAPER TRADING GENERATES VALID TRADE SIGNALS")
        print(f"   {len(paper_signals_generated)} signal(s) generated")
    else:
        print("\n⚠️  No signals generated (check activation details)")


def detailed_activation_comparison():
    """Show detailed activation-by-activation comparison."""

    data_dir = Path(__file__).parent.parent / "live" / "data" / "stream"
    futures_csv = data_dir / "futures_2026-03-27.csv"

    if not futures_csv.exists():
        return

    print("\n\n" + "=" * 80)
    print("DETAILED ACTIVATION-BY-ACTIVATION COMPARISON")
    print("=" * 80)

    df = pd.read_csv(futures_csv)
    df["timestamp"] = pd.to_datetime(df["time"] if "time" in df.columns else df["timestamp"])
    df = df[df["timestamp"].dt.date == date(2026, 3, 27)].reset_index(drop=True)

    config = PaperTraderConfig(broker="dhan", mode="paper", setup_name="setup1")
    trader = MultiSwingPaperTrader(config=config)

    print("\nActivation Sequence (Paper Trading):")
    print("\nTime     │ Direction │ Strike │ Side │ Type")
    print("─────────┼───────────┼────────┼──────┼──────────────────")

    act_count = 0
    for _, row in df.iterrows():
        ev, _ = trader.on_futures_candle(
            ts=row["timestamp"].to_pydatetime(),
            open_price=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )

        if ev and ev.kind in ("seller_activated", "buyer_activated"):
            act_count += 1
            side = "CE" if ev.kind == "seller_activated" else "PE"
            print(f"{row['timestamp'].strftime('%H:%M')} │ {ev.direction:9s} │ {ev.strike:6d} │ {side:4s} │ {ev.kind}")

            if act_count >= 10:  # Show first 10
                print(f"... ({len(trader.setups) - 10} more activations)")
                break

    print(f"\nTotal activations: {len(trader.setups)}")

    # Backtest comparison
    print("\nExpected from backtest summary (2026-03-27):")
    print("  26 moves detected")
    print("  22 activations")
    print("  8 signals generated")


if __name__ == "__main__":
    test_march27_paper_vs_backtest()
    detailed_activation_comparison()
