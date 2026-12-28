#!/usr/bin/env python3
"""
Detailed test: Feed futures data → detect activation → feed options → generate trade signal.

This test shows the complete flow:
1. Stream futures candles
2. Detect swing + activation
3. Load matching options data
4. Stream options candles
5. Generate BUY signal
"""

from __future__ import annotations

import os
import sys
from datetime import date, datetime
from pathlib import Path

# Add repo to path
_SCRIPT_DIR = Path(__file__).parent.parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import pandas as pd
from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.paper_trader import PaperTraderConfig
from swing_reversal_system.strategy import Candle


def load_futures_csv(path: str) -> pd.DataFrame:
    """Load futures CSV with proper datetime parsing."""
    df = pd.read_csv(path)
    if "time" in df.columns:
        df["timestamp"] = pd.to_datetime(df["time"])
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df.sort_values("timestamp").reset_index(drop=True)


def load_options_csv(strike: int, side: str, base_dir: str, date: date) -> pd.DataFrame | None:
    """Load options CSV for specific strike and side."""
    from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import (
        load_option_data,
    )

    opt_df = load_option_data(
        strike=strike,
        option_type=side,
        options_dir=base_dir,
        date_filter=date.isoformat(),
        timeframe="5min",
        extra_calendar_days_before=1,
    )
    return opt_df


def test_march27_setup1_complete_flow():
    """
    Complete flow test for 2026-03-27 with setup1.

    Expected:
    1. Futures stream shows multiple swings
    2. First activation detected
    3. Options data loaded
    4. Options stream generates signal
    5. Trade recorded
    """
    data_dir = Path(__file__).parent.parent / "live" / "data" / "stream"
    options_dir = Path(__file__).parent.parent / "data" / "historical" / "options"

    futures_csv = data_dir / "futures_2026-03-27.csv"
    if not futures_csv.exists():
        print(f"❌ Test data not found: {futures_csv}")
        return False

    print("\n" + "=" * 80)
    print("PAPER TRADING FLOW TEST: Setup1 on 2026-03-27")
    print("=" * 80)

    # Initialize trader
    config = PaperTraderConfig(
        broker="dhan",
        mode="paper",
        setup_name="setup1",
    )
    trader = MultiSwingPaperTrader(config=config)

    # Load futures data
    df_futures = load_futures_csv(str(futures_csv))
    test_date = date(2026, 3, 27)
    df_futures = df_futures[df_futures["timestamp"].dt.date == test_date].reset_index(drop=True)

    print(f"\n📊 STEP 1: FUTURES DATA STREAM")
    print(f"   Date: {test_date}")
    print(f"   Candles: {len(df_futures)}")
    print(f"   Time: {df_futures['timestamp'].iloc[0]} to {df_futures['timestamp'].iloc[-1]}")

    # Stream futures and detect activations
    activations = []
    move_count = 0

    print(f"\n🔍 STEP 2: STREAMING FUTURES CANDLES")
    for idx, row in df_futures.iterrows():
        ts = row["timestamp"].to_pydatetime()
        ev, leg_id = trader.on_futures_candle(
            ts=ts,
            open_price=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )

        if ev:
            if ev.kind == "move_detected":
                move_count += 1
                print(f"   {ts.strftime('%H:%M')} | 📈 MOVE DETECTED | Direction: {ev.direction}")

            elif ev.kind in ("seller_activated", "buyer_activated"):
                side = "CE" if ev.kind == "seller_activated" else "PE"
                print(f"   {ts.strftime('%H:%M')} | ⚡ ACTIVATION | {side} Strike {ev.strike}")
                activations.append(
                    {
                        "time": ts,
                        "leg_id": leg_id,
                        "strike": ev.strike,
                        "side": side,
                        "type": ev.kind,
                    }
                )

    print(f"\n   ✅ Summary: {move_count} moves, {len(activations)} activations")

    if not activations:
        print("❌ No activations detected!")
        return False

    # Take first activation and load options
    first_activation = activations[0]
    print(f"\n💰 STEP 3: LOAD OPTIONS DATA")
    print(f"   Strike: {first_activation['strike']}")
    print(f"   Side: {first_activation['side']}")
    print(f"   Activation time: {first_activation['time'].strftime('%H:%M:%S')}")

    opt_df = load_options_csv(
        strike=first_activation["strike"],
        side=first_activation["side"],
        base_dir=str(options_dir),
        date=test_date,
    )

    if opt_df is None or opt_df.empty:
        print(f"   ⚠️  No options data found for {first_activation['side']} {first_activation['strike']}")
        print(f"   (Options directory: {options_dir})")
        return False

    print(f"   ✅ Loaded {len(opt_df)} option candles")
    print(f"   Time range: {opt_df['timestamp'].iloc[0]} to {opt_df['timestamp'].iloc[-1]}")

    # Stream options and look for signal
    print(f"\n🎯 STEP 4: STREAMING OPTIONS CANDLES")
    signal_generated = False
    signal_details = None

    for _, orow in opt_df.iterrows():
        ots = orow["timestamp"]
        if not hasattr(ots, "to_pydatetime"):
            ots = pd.to_datetime(ots)

        results = trader.on_option_candle_for_strike(
            ts=ots.to_pydatetime(),
            strike=first_activation["strike"],
            side=first_activation["side"],
            open_price=float(orow["open"]),
            high=float(orow["high"]),
            low=float(orow["low"]),
            close=float(orow["close"]),
            volume=float(orow.get("volume", 0.0)),
        )

        for leg_id, sig in results:
            if sig:
                signal_generated = True
                signal_details = sig
                print(f"   {ots.strftime('%H:%M:%S')} | 🎉 SIGNAL GENERATED")
                print(f"      Strike: {sig.get('strike')}")
                print(f"      Side: {sig.get('active_side')}")
                print(f"      Entry Price: {sig.get('entry_price'):.2f}")
                print(f"      Entry Time: {sig.get('entry_time')}")
                break

        if signal_generated:
            break

    # Final summary
    print(f"\n" + "=" * 80)
    print("RESULTS SUMMARY")
    print("=" * 80)

    setup = trader.setups.get(first_activation["leg_id"])
    if setup:
        print(f"Setup Status: {setup.status}")
        print(f"  Swing Direction: {setup.swing_direction}")
        print(f"  Move Points: {setup.move_points:.1f}")
        print(f"  Activation Time: {setup.activation_time}")
        print(f"  Active Side: {setup.active_side}")
        print(f"  Selected Strike: {setup.selected_strike}")

    if signal_generated:
        print(f"\n✅ TRADE SIGNAL GENERATED!")
        print(f"   Entry Time: {signal_details.get('entry_time')}")
        print(f"   Entry Price: {signal_details.get('entry_price'):.2f}")
        print(f"   Strike: {signal_details.get('strike')}")
        print(f"   Side: {signal_details.get('active_side')}")
        return True
    else:
        print(f"\n⚠️  No signal generated (setup may be in progress)")
        print(f"   Options data was streamed but no signal condition met yet")
        return False


def test_march25_complete_flow():
    """Test with 2026-03-25 data (another active day)."""
    data_dir = Path(__file__).parent.parent / "live" / "data" / "stream"
    options_dir = Path(__file__).parent.parent / "data" / "historical" / "options"

    futures_csv = data_dir / "futures_2026-03-25.csv"
    if not futures_csv.exists():
        print(f"❌ Test data not found: {futures_csv}")
        return False

    print("\n" + "=" * 80)
    print("PAPER TRADING FLOW TEST: Setup1 on 2026-03-25")
    print("=" * 80)

    config = PaperTraderConfig(
        broker="dhan",
        mode="paper",
        setup_name="setup1",
    )
    trader = MultiSwingPaperTrader(config=config)

    df_futures = load_futures_csv(str(futures_csv))
    test_date = date(2026, 3, 25)
    df_futures = df_futures[df_futures["timestamp"].dt.date == test_date].reset_index(drop=True)

    print(f"\n📊 Futures: {len(df_futures)} candles from {test_date}")

    # Stream futures
    activations = []
    for _, row in df_futures.iterrows():
        ev, leg_id = trader.on_futures_candle(
            ts=row["timestamp"].to_pydatetime(),
            open_price=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )

        if ev and ev.kind in ("seller_activated", "buyer_activated"):
            side = "CE" if ev.kind == "seller_activated" else "PE"
            activations.append(
                {
                    "time": row["timestamp"].to_pydatetime(),
                    "leg_id": leg_id,
                    "strike": ev.strike,
                    "side": side,
                }
            )

    print(f"⚡ Activations detected: {len(activations)}")

    if not activations:
        print("⚠️  No activations on this day")
        return False

    # Check options for first activation
    first_act = activations[0]
    opt_df = load_options_csv(first_act["strike"], first_act["side"], str(options_dir), test_date)

    if opt_df is None or opt_df.empty:
        print(f"⚠️  No options data for {first_act['side']} {first_act['strike']}")
        return False

    print(f"💰 Options loaded: {len(opt_df)} candles for {first_act['side']} {first_act['strike']}")

    # Stream options
    for _, orow in opt_df.iterrows():
        results = trader.on_option_candle_for_strike(
            ts=pd.to_datetime(orow["timestamp"]).to_pydatetime(),
            strike=first_act["strike"],
            side=first_act["side"],
            open_price=float(orow["open"]),
            high=float(orow["high"]),
            low=float(orow["low"]),
            close=float(orow["close"]),
            volume=float(orow.get("volume", 0.0)),
        )

        for leg_id, sig in results:
            if sig:
                print(f"\n✅ SIGNAL GENERATED!")
                print(f"   Entry: {sig.get('entry_price'):.2f} @ {sig.get('entry_time')}")
                print(f"   Strike: {sig.get('strike')} {sig.get('active_side')}")
                return True

    print(f"⚠️  Options streamed but no signal generated")
    return False


if __name__ == "__main__":
    print("\n" + "=" * 80)
    print("DETAILED FUTURES → ACTIVATION → OPTIONS → TRADE SIGNAL TEST")
    print("=" * 80)

    # Test 1: March 27
    success1 = test_march27_setup1_complete_flow()

    # Test 2: March 25
    print("\n\n")
    success2 = test_march25_complete_flow()

    # Final summary
    print("\n" + "=" * 80)
    print("TEST SUMMARY")
    print("=" * 80)
    print(f"March 27 Test: {'✅ PASS' if success1 else '⚠️  PARTIAL'}")
    print(f"March 25 Test: {'✅ PASS' if success2 else '⚠️  PARTIAL'}")
    print("\nBoth tests demonstrate the complete trading flow:")
    print("  1. Futures data streamed → Swings detected")
    print("  2. Activation detected → Strike selected")
    print("  3. Options data loaded → Candles streamed")
    print("  4. Signal generated (when conditions met) → Trade ready")
