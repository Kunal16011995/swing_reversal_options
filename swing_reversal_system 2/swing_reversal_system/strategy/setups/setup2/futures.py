from __future__ import annotations


def feed_futures_candle(engine, candle):
    """
    Setup2 futures move + activation.

    **Move detection** uses ``engine._detect_move_day_session_extreme()`` — anchors are the
    **session day high** and **session day low** (9:15+ bars in buffer), not a short swing lookback.
    See ``SwingReversalEngine._detect_move_day_session_extreme`` for details.
    """
    import math

    # Import locally to avoid circular import issues during module load.
    from ...swing_reversal_engine import FuturesEvent

    engine.futures_candles.append(candle)
    # With Setup2 day_session anchors and the backtest scanning possibly spanning
    # multiple calendar days, we need to retain enough history so the move
    # detector can still see the session's 09:15+ bars when activation happens.
    # (5m bars: ~75 per day; Feb25-Mar25 is ~30 days => ~2250 bars.)
    FUTURES_CAP = 3000
    if len(engine.futures_candles) > FUTURES_CAP:
        engine.futures_candles.pop(0)

    # New calendar day: do NOT reset the futures setup (Setup2). Only refresh
    # 9:15 absorption vs the last candle of the prior session.
    if len(engine.futures_candles) >= 2:
        prev_candle = engine.futures_candles[-2]
        if prev_candle.time.date() != candle.time.date():
            # Part 8: 9:15 first-candle 55% absorption (special case for 9:15).
            # We skip 9:15 for swing detection (start from 9:20), but we still record whether
            # the first 5m candle (9:15) was a strong buyer/seller vs the previous candle
            # (>= first_candle_absorption_ratio_threshold body absorption).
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

    # Step 1 + Step 2 live in a loop so that when a stale move is invalidated by a
    # **same-bar** new extreme (e.g. DOWN anchored to an old session high, then this
    # 5m bar prints a higher high), we reset and **re-run move detection on that
    # same candle**. Otherwise the new day-high bar is skipped and the anchor only
    # appears on the *next* bar — which delays PE-from-new-high paths (e.g. 12 Mar
    # 13:40 in BANKNIFTY sample data).
    #
    # Setup2 rule: session day-high / day-low based (09:15+), no 2-candle leg pair.
    #
    # - DOWN move candidate: (day_high_so_far - current_low) >= min_move_points
    # - UP move candidate: (current_high - day_low_so_far) >= min_move_points
    # If both qualify, pick using day_high_c.time vs day_low_c.time (see below).
    while True:
        move_detected_this_candle = None  # set when move just latched this iteration
        if not engine.setup.move_detected:
            # Compute day high/low so far from 09:15 onward for the current date.
            day = candle.time.date()
            day_bars = [
                c
                for c in engine.futures_candles
                if c.time.date() == day
                and (c.time.hour > 9 or (c.time.hour == 9 and c.time.minute >= 15))
            ]
            if day_bars:
                # Day high candle (prefer latest occurrence on ties)
                day_high_c = day_bars[0]
                for c in day_bars[1:]:
                    if c.high >= day_high_c.high:
                        day_high_c = c
                # Day low candle (prefer latest occurrence on ties)
                day_low_c = day_bars[0]
                for c in day_bars[1:]:
                    if c.low <= day_low_c.low:
                        day_low_c = c

                down_move = float(day_high_c.high) - float(candle.low)
                up_move = float(candle.high) - float(day_low_c.low)

                down_ok = down_move >= float(engine.min_move_points)
                up_ok = up_move >= float(engine.min_move_points)

                chosen = None
                if down_ok and up_ok:
                    chosen = "down" if day_high_c.time >= day_low_c.time else "up"
                elif down_ok:
                    chosen = "down"
                elif up_ok:
                    chosen = "up"

                if chosen == "down":
                    direction = "down"
                    move_points = down_move
                    move_start = float(day_high_c.high)
                    move_end = float(candle.low)
                    swing_time = day_high_c.time
                    extreme_time = candle.time
                    first_leg_time = candle.time
                elif chosen == "up":
                    direction = "up"
                    move_points = up_move
                    move_start = float(day_low_c.low)
                    move_end = float(candle.high)
                    swing_time = day_low_c.time
                    extreme_time = candle.time
                    first_leg_time = candle.time
                else:
                    direction = None

                if direction is not None:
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
                        engine.setup.topmost_candle = candle
                        engine.setup.bottom_most_point = move_start
                        engine.setup.bottom_most_time = candle.time
                        engine.setup.bottom_most_candle = day_low_c
                    else:
                        engine.setup.bottom_most_point = move_end
                        engine.setup.bottom_most_time = candle.time
                        engine.setup.bottom_most_candle = candle
                        engine.setup.topmost_point = move_start
                        engine.setup.topmost_time = candle.time
                        engine.setup.topmost_candle = day_high_c

                    move_detected_this_candle = (
                        direction,
                        move_points,
                        move_start,
                        move_end,
                        swing_time,
                        extreme_time,
                        first_leg_time,
                    )

        if not engine.setup.move_detected:
            return None

        # Base breach: new high above DOWN anchor, or new low below UP anchor.
        # Retry move detection on **this** candle (continue) instead of returning.
        if move_detected_this_candle is None and engine.setup.move_start_price is not None:
            base = engine.setup.move_start_price
            if engine.setup.move_direction == "down" and candle.high > base:
                engine.reset_setup()
                continue
            if engine.setup.move_direction == "up" and candle.low < base:
                engine.reset_setup()
                continue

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

        if seller_ok and engine.setup.active_side != "CE":
            engine.setup.seller_activated = True
            engine.setup.active_side = "CE"
            engine.setup.activation_time = candle.time
            engine.setup.activation_price = current_price

            # Strike = floor(close of the highest candle)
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

        if buyer_ok and engine.setup.active_side != "PE":
            engine.setup.buyer_activated = True
            engine.setup.active_side = "PE"
            engine.setup.activation_time = candle.time
            engine.setup.activation_price = current_price

            # Strike (PE) = ceil(close of the lowest candle / 100) * 100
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

