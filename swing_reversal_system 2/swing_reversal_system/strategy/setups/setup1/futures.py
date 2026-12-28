from __future__ import annotations


def feed_futures_candle(engine, candle):
    """
    Setup1 futures move + activation.

    **Move detection** uses ``engine._detect_move_swing_lookback()`` (session open 9:15 onward) unless
    ``rules.setup1_futures_move_detector == "session_915"``, in which case it uses
    ``engine._detect_move_day_session_extreme()`` (session day high/low from 9:15, Setup2-style).
    """
    import math

    # Import locally to avoid circular import issues during module load.
    from ...swing_reversal_engine import FuturesEvent

    engine.futures_candles.append(candle)
    move_mode = getattr(engine.rules, "setup1_futures_move_detector", "swing_920")
    cap = 3000 if move_mode == "session_915" else 100
    if len(engine.futures_candles) > cap:
        engine.futures_candles.pop(0)

    # Detect new trading day. We keep 9:15 absorption info but no longer
    # disable the day based on a fixed gap-size rule.
    if len(engine.futures_candles) >= 2:
        prev_candle = engine.futures_candles[-2]
        if prev_candle.time.date() != candle.time.date():
            # New day: reset intraday setup state
            engine.reset_setup()

            # Part 8: 9:15 first-candle 55% absorption — record whether the first 5m bar was a strong
            # buyer/seller vs the previous session candle (>= first_candle_absorption_ratio_threshold).
            if candle.time.hour == 9 and candle.time.minute == 15:
                prev_body = abs(prev_candle.close - prev_candle.open)
                curr_body = abs(candle.close - candle.open)
                direction = None
                if candle.close > candle.open:
                    direction = "up"
                elif candle.close < candle.open:
                    direction = "down"

                absorption_ok = False
                ratio = 0.0
                if prev_body > 0 and curr_body > 0 and direction is not None:
                    ratio = curr_body / prev_body
                    if ratio >= engine.rules.first_candle_absorption_ratio_threshold:
                        absorption_ok = True

                engine.setup.first_candle_55_absorption_ok = absorption_ok
                engine.setup.first_candle_direction = direction
                engine.setup.first_candle_absorption_ratio = ratio

    # Note: we intentionally do NOT disallow days based on gap size anymore.

    engine.maybe_record_futures_first_15m_odr_str(candle)

    # Step 1: Detect move (do not return yet — check activation on same candle)
    move_detected_this_candle = None  # (direction, move_points, move_start, move_end, swing_time, extreme_time, first_leg_time) if just detected
    if not engine.setup.move_detected:
        if move_mode == "session_915":
            result = engine._detect_move_day_session_extreme()
        else:
            result = engine._detect_move_swing_lookback()
        if result is not None:
            direction, move_points, move_start, move_end, swing_time, extreme_time, first_leg_time = result
            engine.setup.move_detected = True
            engine.setup.move_direction = direction
            engine.setup.move_start_price = move_start
            engine.setup.move_end_price = move_end
            engine.setup.move_points = move_points
            engine.setup.swing_time = swing_time
            engine.setup.first_leg_time = first_leg_time

            # New move: clear retrace arming flags so they must be re-armed by opposite-colour candles.
            engine.setup.retrace_armed_for_up = False
            engine.setup.retrace_armed_for_down = False

            if direction == "up":
                engine.setup.topmost_point = move_end
                engine.setup.topmost_time = candle.time
                # Find the candle that made the highest high (for strike selection)
                for c in engine.futures_candles[-20:]:
                    if c.high == move_end:
                        engine.setup.topmost_candle = c
                        break
                if engine.setup.topmost_candle is None:
                    engine.setup.topmost_candle = candle  # Fallback to current
                engine.setup.bottom_most_point = move_start
                engine.setup.bottom_most_time = candle.time
            else:
                engine.setup.bottom_most_point = move_end
                engine.setup.bottom_most_time = candle.time
                # Find the candle that made the lowest low (for strike selection)
                for c in engine.futures_candles[-20:]:
                    if c.low == move_end:
                        engine.setup.bottom_most_candle = c
                        break
                if engine.setup.bottom_most_candle is None:
                    engine.setup.bottom_most_candle = candle  # Fallback to current
                engine.setup.topmost_point = move_start
                engine.setup.topmost_time = candle.time

            move_detected_this_candle = (direction, move_points, move_start, move_end, swing_time, extreme_time, first_leg_time)

    # Step 2: Update extreme (track highest/lowest candle) and check activation.
    # Skip activation on the same candle where the move was first detected so
    # the base-breach check gets at least one candle to fire.
    if engine.setup.move_detected and engine.setup.active_side is None:
        # Base breach check: if a candle after the detection candle breaks
        # above the base (DOWN) or below the base (UP), invalidate and
        # let _detect_move find a new swing on the next feed.
        if move_detected_this_candle is None and engine.setup.move_start_price is not None:
            base = engine.setup.move_start_price
            if engine.setup.move_direction == "down" and candle.high > base:
                engine.reset_setup()
                return None
            if engine.setup.move_direction == "up" and candle.low < base:
                engine.reset_setup()
                return None

        if engine.setup.move_direction == "up":
            if candle.high > (engine.setup.topmost_point or 0):
                engine.setup.topmost_point = candle.high
                engine.setup.topmost_time = candle.time
                engine.setup.topmost_candle = candle  # Track the highest candle
        else:
            if candle.low < (engine.setup.bottom_most_point or float("inf")):
                engine.setup.bottom_most_point = candle.low
                engine.setup.bottom_most_time = candle.time
                engine.setup.bottom_most_candle = candle  # Track the lowest candle

        current_price = candle.close
        is_red = candle.close < candle.open
        is_green = candle.close > candle.open

        # Never activate on the same candle that first detected the move —
        # wait at least one candle so the base-breach check can fire first.
        if move_detected_this_candle is not None:
            return FuturesEvent(
                kind="move_detected",
                direction=move_detected_this_candle[0],
                move_points=move_detected_this_candle[1],
                move_start=move_detected_this_candle[2],
                move_end=move_detected_this_candle[3],
                swing_time=move_detected_this_candle[4],
                extreme_time=move_detected_this_candle[5],
                first_leg_time=move_detected_this_candle[6],
                candle_time=candle.time,
            )

        seller_ok = False
        buyer_ok = False

        if (
            engine.setup.move_direction == "up"
            and engine.setup.topmost_point is not None
            and engine.setup.move_start_price is not None
        ):
            current_move = engine.setup.topmost_point - engine.setup.move_start_price
            # Arm retracement only after we see the *first* red candle after the move extreme.
            if current_move > 0:
                if not engine.setup.retrace_armed_for_up and is_red:
                    engine.setup.retrace_armed_for_up = True
                if engine.setup.retrace_armed_for_up:
                    required_move = current_move * engine.rules.futures_retrace_ratio
                    seller_ok = candle.low <= (engine.setup.topmost_point - required_move)

        if (
            engine.setup.move_direction == "down"
            and engine.setup.bottom_most_point is not None
            and engine.setup.move_start_price is not None
        ):
            current_move = engine.setup.move_start_price - engine.setup.bottom_most_point
            # Arm retracement only after we see the *first* green candle after the move extreme.
            if current_move > 0:
                if not engine.setup.retrace_armed_for_down and is_green:
                    engine.setup.retrace_armed_for_down = True
                if engine.setup.retrace_armed_for_down:
                    required_move = current_move * engine.rules.futures_retrace_ratio
                    buyer_ok = candle.high >= (engine.setup.bottom_most_point + required_move)

        if seller_ok:
            engine.setup.seller_activated = True
            engine.setup.active_side = "CE"
            engine.setup.activation_time = candle.time
            engine.setup.activation_price = current_price

            # Strike = floor(close of the highest candle) — same rounding as Setup2 futures.
            if engine.setup.topmost_candle:
                engine.setup.selected_strike_ce = int(math.floor(engine.setup.topmost_candle.close / 100)) * 100
            else:
                engine.setup.selected_strike_ce = int(math.floor(current_price / 100)) * 100
            engine.setup.selected_strike = engine.setup.selected_strike_ce

            engine.option_candles.clear()  # Start fresh for this activation’s option series
            return FuturesEvent(
                kind="seller_activated",
                direction="up",
                move_points=engine.setup.move_points,
                topmost_point=engine.setup.topmost_point,
                strike=engine.setup.selected_strike_ce,
                activation_price=current_price,
                activation_time=candle.time,
                swing_time=engine.setup.swing_time,
                first_leg_time=engine.setup.first_leg_time,
                candle_time=candle.time,
            )

        if buyer_ok:
            engine.setup.buyer_activated = True
            engine.setup.active_side = "PE"
            engine.setup.activation_time = candle.time
            engine.setup.activation_price = current_price

            # Strike (PE) = ceil(close of the lowest candle / 100) * 100 — same as Setup2 futures.
            if engine.setup.bottom_most_candle:
                engine.setup.selected_strike_pe = int(math.ceil(engine.setup.bottom_most_candle.close / 100)) * 100
            else:
                engine.setup.selected_strike_pe = int(math.ceil(current_price / 100)) * 100
            engine.setup.selected_strike = engine.setup.selected_strike_pe

            engine.option_candles.clear()  # Start fresh for this activation’s option series
            return FuturesEvent(
                kind="buyer_activated",
                direction="down",
                move_points=engine.setup.move_points,
                bottom_most_point=engine.setup.bottom_most_point,
                strike=engine.setup.selected_strike_pe,
                activation_price=current_price,
                activation_time=candle.time,
                swing_time=engine.setup.swing_time,
                first_leg_time=engine.setup.first_leg_time,
                candle_time=candle.time,
            )

    return None

