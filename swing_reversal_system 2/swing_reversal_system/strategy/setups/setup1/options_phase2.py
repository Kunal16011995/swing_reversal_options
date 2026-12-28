from __future__ import annotations

from datetime import datetime, time as time_cls, timedelta
from typing import Any, Optional, Tuple

from ...patterns import (
    PATTERN_SWING_IS_HAMMER,
    PATTERN_SWING_BEFORE_HAMMER,
    PATTERN_SWING_IS_STER,
    coerce_915_futures_swing_pattern,
)
from ... import phase3
from ...swing_reversal_engine import Candle


def _upper_wick(candle) -> float:
    return float(candle.high) - float(max(candle.open, candle.close))


def _lower_wick(candle) -> float:
    return float(min(candle.open, candle.close)) - float(candle.low)


def _classify_setup1_str_odr(swing_candle) -> int:
    """Setup1 custom STR/ODR definition from swing candle shape."""
    body = abs(float(swing_candle.close) - float(swing_candle.open))
    lw = _lower_wick(swing_candle)
    is_red = float(swing_candle.close) < float(swing_candle.open)
    if not is_red:
        return PATTERN_SWING_IS_HAMMER

    uw = _upper_wick(swing_candle)
    # if uw <= 0:
    if lw > 2*body and lw > 1.5 * uw:
        return PATTERN_SWING_IS_HAMMER
    return PATTERN_SWING_BEFORE_HAMMER
    # if lw < 1.5 * uw:
    #     return PATTERN_SWING_BEFORE_HAMMER
    if lw <= body:
        return PATTERN_SWING_BEFORE_HAMMER
    return PATTERN_SWING_IS_HAMMER


def _setup1_triplet_odr(engine, prev, curr, nxt, direction: str, require_hh: bool = True) -> bool:
    """
    Setup1 Phase2 triplet ODR: hammer is a **strict** swing low vs neighbours
    (``curr.low`` strictly below both adjacent lows), plus HH as ``_is_odr``;
    middle bar ODR-**type** via ``_classify_setup1_str_odr(curr)`` (wick rule)
    instead of requiring a **green** hammer.
    """
    if direction != "up":
        return False
    if not engine._is_hammer(curr):
        return False
    if not (curr.low < prev.low and curr.low < nxt.low):
        return False
    if not (
        int(_classify_setup1_str_odr(curr)) == int(PATTERN_SWING_IS_HAMMER)
    ):
        return False
    return nxt.high > curr.high if require_hh else True


def detect_option_move_setup1(engine):
    """
    Same scan order as ``SwingReversalEngine._detect_option_move`` (STER → ODR → STR),
    but Setup1 ODR uses ``_setup1_triplet_odr`` (``_classify_setup1_str_odr`` on the hammer) instead of
    ``_is_odr`` (green hammer + red prev).
    """
    if engine.setup.swing_time is None or engine.setup.move_direction is None:
        return None

    from_swing = engine._option_candles_from_swing_time()
    if len(from_swing) < 2:
        return None

    recent = from_swing[-60:] if len(from_swing) > 60 else from_swing
    n = len(recent)
    direction = "up"
    if n < 3:
        return None

    interval = engine._infer_option_bar_interval(recent)

    for i in range(1, n - 1):
        prev_c, curr_c, next_c = recent[i - 1], recent[i], recent[i + 1]
        if not engine._is_consecutive_triplet(prev_c, curr_c, next_c, interval):
            continue

        if engine._is_ster(prev_c, curr_c, next_c, direction, require_hh=True):
            return (curr_c, next_c, PATTERN_SWING_IS_STER, curr_c)
        if _setup1_triplet_odr(engine, prev_c, curr_c, next_c, direction, require_hh=True):
            return (curr_c, next_c, PATTERN_SWING_IS_HAMMER, curr_c)
        if engine._is_str(prev_c, curr_c, next_c, direction, require_hh=True):
            return (curr_c, next_c, PATTERN_SWING_BEFORE_HAMMER, prev_c)

    return None


def _aggregate_option_candles_to_15min(engine) -> list:
    """
    Build virtual 15m candles from the same option-candle window used for 1m scanning.
    This is used only as a fallback to detect the Phase2 hammer/Higher-High structure
    on the 15m chart.
    """
    if engine.setup.swing_time is None:
        return []

    from_swing = engine._option_candles_from_swing_time()
    if not from_swing:
        return []

    day = engine.setup.swing_time.date()
    min_t = min(c.time for c in from_swing)
    max_t = max(c.time for c in from_swing)

    bucket = phase3.fifteen_min_bucket_start(min_t)
    out = []
    while bucket <= max_t:
        bars = phase3.filter_candles_in_fifteen_min_bucket(
            from_swing, day, bucket, session_filter=None
        )
        if bars:
            out.append(phase3.aggregate_to_15min(bars, bucket_start=bucket))
        bucket += timedelta(minutes=15)
    return out


def detect_option_move_setup1_15m(engine):
    """
    Detect Phase2 hammer + HH structure using calendar 15m aggregates (fallback).
    Returns the same tuple shape as `detect_option_move_setup1`.
    """
    if engine.setup.swing_time is None or engine.setup.move_direction is None:
        return None

    candles_15 = _aggregate_option_candles_to_15min(engine)
    if not candles_15 or len(candles_15) < 3:
        return None

    recent = candles_15[-60:] if len(candles_15) > 60 else candles_15
    n = len(recent)
    if n < 3:
        return None

    interval = timedelta(minutes=15)
    direction = "up"

    for i in range(1, n - 1):
        prev_c, curr_c, next_c = recent[i - 1], recent[i], recent[i + 1]
        if curr_c.time - prev_c.time != interval or next_c.time - curr_c.time != interval:
            continue

        if engine._is_ster(prev_c, curr_c, next_c, direction, require_hh=True):
            return (curr_c, next_c, PATTERN_SWING_IS_STER, curr_c)
        if _setup1_triplet_odr(engine, prev_c, curr_c, next_c, direction, require_hh=True):
            return (curr_c, next_c, PATTERN_SWING_IS_HAMMER, curr_c)
        if engine._is_str(prev_c, curr_c, next_c, direction, require_hh=True):
            return (curr_c, next_c, PATTERN_SWING_BEFORE_HAMMER, prev_c)

    return None


def _is_green(c) -> bool:
    return float(c.close) > float(c.open)


def _first_green_close_after(engine, after_c) -> Optional[Tuple[float, Any]]:
    """First strictly later option bar that is green; (close, candle) or None."""
    for c in engine.option_candles:
        if c.time <= after_c.time:
            continue
        if _is_green(c):
            return (float(c.close), c)
    return None


def _first_green_after(engine, after_c):
    """First strictly later green option bar, or None."""
    for c in engine.option_candles:
        if c.time <= after_c.time:
            continue
        if _is_green(c):
            return c
    return None


def _range(c) -> float:
    return float(c.high) - float(c.low)


def _body(c) -> float:
    return abs(float(c.close) - float(c.open))


def _setup1_zone_ref_close_and_time(
    engine,
    pattern_type: int,
    first_c,
    second_c,
    swing_candle,
) -> Tuple[float, Any]:
    """
    Reference close + candle time for UDP/LDP (Setup1).

    - ODR (hammer / SWING_IS_HAMMER): hammer (first_c) close — same candle as pattern leg.
    - STR: never use the red swing candle's close; use the next green bar's close
      strictly after that swing bar (then hammer / second as fallbacks).
    """
    if int(pattern_type) != int(PATTERN_SWING_BEFORE_HAMMER):
        return (float(first_c.close), first_c)

    anchor = swing_candle if swing_candle is not None else first_c
    if float(anchor.close) < float(anchor.open):
        found = _first_green_close_after(engine, anchor)
        if found is not None:
            close_val, ref_c = found
            return (close_val, ref_c)
        if _is_green(first_c):
            return (float(first_c.close), first_c)
        if _is_green(second_c):
            return (float(second_c.close), second_c)
        return (float(second_c.close), second_c)

    return (float(first_c.close), first_c)


def _apply_setup1_phase2_zone(
    engine,
    first_c,
    second_c,
    swing_candle,
    pattern_type: int,
    candle,
) -> None:
    """Setup1 zone: ODR uses hammer close; STR uses next green after red swing; 15m recovery unchanged."""
    from ... import price_levels

    if engine._use_15min_zone_for_higher_high(first_c):
        engine.setup.phase2_zone_from_second_c_15min = True
        slot_end = engine._get_15min_close_time(second_c.time)
        engine.setup.zone_upper = None
        engine.setup.zone_lower = None
        if candle.time >= slot_end:
            agg = engine._build_15min_candle_for(second_c.time)
            if agg is not None:
                zone_ref = float(agg.close)
                ref_date = second_c.time
                engine.setup.zone_upper = price_levels.udp_from_pattern_close(
                    zone_ref, ref_date, setup_name=engine.rules.name
                )
                engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
                    zone_ref, ref_date, setup_name=engine.rules.name
                )
                engine.setup.pending_15min_close_time = None
                engine.setup.phase2_zone_from_second_c_15min = False
            else:
                engine.setup.pending_15min_close_time = slot_end
        else:
            engine.setup.pending_15min_close_time = slot_end
        return

    engine.setup.phase2_zone_from_second_c_15min = False
    engine.setup.pending_15min_close_time = None
    zone_ref, ref_c = _setup1_zone_ref_close_and_time(
        engine, pattern_type, first_c, second_c, swing_candle
    )
    ref_date = ref_c.time
    engine.setup.zone_upper = price_levels.udp_from_pattern_close(
        zone_ref, ref_date, setup_name=engine.rules.name
    )
    engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
        zone_ref, ref_date, setup_name=engine.rules.name
    )


def _futures_opening_915_through_925_bars(engine, day):
    """5m futures bars on ``day`` at 09:15, 09:20, 09:25 (in order), if present."""
    out = []
    for c in engine.futures_candles:
        if c.time.date() != day:
            continue
        if c.time.hour == 9 and c.time.minute in (15, 20, 25):
            out.append(c)
    out.sort(key=lambda x: x.time)
    return out


def _futures_candle_925(engine, day):
    for c in engine.futures_candles:
        if c.time.date() == day and c.time.hour == 9 and c.time.minute == 25:
            return c
    return None


def _futures_first_15min_aggregate_through_925(engine, day):
    """
    First calendar 15m futures bar (9:15–9:30) aggregated from 5m bars, only when 9:25 data exists.
    Used for STR/ODR classification (wick rule on the synthetic 15m candle).
    """
    from ... import phase3

    bucket_start = None
    for c in engine.futures_candles:
        if c.time.date() == day and c.time.hour == 9 and c.time.minute == 15:
            t = c.time
            bucket_start = t.replace(hour=9, minute=15, second=0, microsecond=0)
            break
    if bucket_start is None:
        return None
    bars = phase3.filter_candles_in_fifteen_min_bucket(
        engine.futures_candles, day, bucket_start, session_filter=None
    )
    if len(bars) < 3:
        return None
    last_t = bars[-1].time
    if last_t.hour != 9 or last_t.minute < 25:
        return None
    return phase3.aggregate_to_15min(bars, bucket_start=bucket_start)


def _setup1_swing_on_or_before_futures_925(sw_time: datetime) -> bool:
    """Futures first 15m / 9:25 opening rules apply only when the swing is by 09:25 inclusive."""
    return sw_time.time() <= time_cls(9, 25, 0, 0)


def _setup1_apply_futures_opening_odr_str(engine) -> bool:
    """True when swing is set and on or before 09:25 so opening-bucket futures may relabel ODR/STR."""
    st = engine.setup.swing_time
    if st is None:
        return False
    return _setup1_swing_on_or_before_futures_925(st)


def _is_925_futures_day_low_opening_window(engine):
    """
    True when the **09:25** futures 5m bar is the session day-low anchor over 09:15–09:25
    (same tie-break as Setup2 futures: latest bar among those tied on lowest low).

    Mirrors the old “9:15 is day low in first 15m” idea on **options**, but uses **futures**
    through 09:25 and the **9:25 bar** as the reference candle.
    """
    st = engine.setup.swing_time
    if st is None:
        return False
    day = st.date()
    bars = _futures_opening_915_through_925_bars(engine, day)
    if len(bars) < 3:
        return False
    day_low_c = bars[0]
    for c in bars[1:]:
        if c.low <= day_low_c.low:
            day_low_c = c
    return day_low_c.time.hour == 9 and day_low_c.time.minute == 25


def phase2_step(engine, candle) -> None:
    """
    Phase 2 pattern detection + activation for Setup1.

    Mutates `engine.setup` when an ODR/STR/STER pattern is found and validated.
    """
    if engine.setup.options_setup_active:
        return

    # ---------------------------------------------------------------------
    # Option 2 (your request):
    # For the special 09:15 swing only, do NOT search for hammer /
    # higher-high on option candles and do NOT run the 55% strength test.
    #
    # Instead:
    #   - treat 09:15 as the day-low anchor for protection
    #   - take the 09:25 futures candle CLOSE as the Phase2 close/reference
    #   - compute UDP/LDP immediately from that reference close
    #
    # This seeds Phase2 in a single step so Phase 3 can start normally when
    # UDP is touched.
    # ---------------------------------------------------------------------
    if (
        engine.setup.swing_time is not None
        and engine.setup.swing_time.time() == time_cls(9, 15, 0, 0)
        and engine.setup.phase1_protected_low is not None
        and engine.setup.active_side in ("CE", "PE")
    ):
        # IMPORTANT: for Option2 we want Phase2 close/UDP/LDP calculations to use the
        # 09:25 *OPTION candle CLOSE* (same price scale as the rest of the options
        # backtest). Using futures 09:25 close would blow up UDP/LDP because futures
        # are ~58k while option prices are ~800-900.
        day = engine.setup.swing_time.date()
        t925 = datetime.combine(day, time_cls(9, 25))

        candle_925 = None
        for oc in engine.option_candles:
            if oc.time.date() != day:
                continue
            if oc.time.hour == 9 and oc.time.minute == 25:
                candle_925 = oc
                break

        # If 09:25 option bar hasn't arrived yet, wait until we reach it.
        if candle_925 is None:
            if candle.time < t925:
                return
            # Fallback: use the first option candle we have on/after 09:25.
            candle_925 = candle

        zone_ref = float(candle_925.close)
        ref_date = candle_925.time

        # Special case: for 09:15 / <=09:25 swings, treat structure as **ODR only**
        # (never STR) per your rule.
        seed_pattern_type = int(PATTERN_SWING_IS_HAMMER)

        from ... import price_levels

        engine.setup.zone_upper = price_levels.udp_from_pattern_close(
            zone_ref, ref_date, setup_name=engine.rules.name
        )
        engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
            zone_ref, ref_date, setup_name=engine.rules.name
        )

        # Day-low anchor (09:15) for PE invalidation/protection.
        engine.setup.protected_open = float(engine.setup.phase1_protected_low)

        engine.setup.higher_high_pattern_type = seed_pattern_type
        engine.setup.structure_pattern_type = seed_pattern_type
        engine.setup.structure_pattern_label = (
            "ODR" if seed_pattern_type == int(PATTERN_SWING_IS_HAMMER) else "STR"
        )

        # Seed a synthetic "first higher-high candle" so phase2_close is populated
        # in the backtest CSV as the 09:25 reference close.
        delta = abs(zone_ref) * 0.05 or 1.0
        if seed_pattern_type == int(PATTERN_SWING_BEFORE_HAMMER):
            # STR: ensure buyer_body is large so any 15m-escalation checks (if they
            # run in other contexts) have no reason to flip.
            o = zone_ref + delta
            cl = zone_ref - delta
            engine.setup.higher_high_first_candle = Candle(
                time=ref_date, open=o, high=o + delta, low=cl - delta, close=cl, volume=0.0
            )
        else:
            # ODR: synthetic hammer_range large.
            engine.setup.higher_high_first_candle = Candle(
                time=ref_date,
                open=zone_ref,
                high=zone_ref + delta,
                low=zone_ref - delta,
                close=zone_ref,
                volume=0.0,
            )
        engine.setup.higher_high_second_candle = None
        engine.setup.option_swing_candle = None

        engine.setup.options_setup_active = True
        engine.setup.upper_level_reached = False
        engine.setup.pending_15min_close_time = None
        engine.setup.phase2_zone_from_second_c_15min = False
        return

    # Phase 2: Keep searching for (hammer + higher high) as long as Phase 1 is not broken.
    # We look from `phase2_search_from` (initially swing_time). When a pattern is invalidated
    # (protected broken), we advance `phase2_search_from` and keep searching.
    if engine.setup.phase2_search_from is None:
        st = engine.setup.swing_time
        session_open = datetime.combine(st.date(), time_cls(9, 15))
        interval = engine._infer_option_bar_interval(engine.option_candles)
        # Phase2: scan triplets from swing_time − 1 bar only (e.g. 5m). Do not scan from 9:15;
        # Phase1 day-low / anchor window stays 9:15→swing_time in phase1_levels / options_phase1.
        candidate = st - interval
        engine.setup.phase2_search_from = (
            candidate if candidate >= session_open else session_open
        )

    pattern_src = getattr(engine.rules, "setup1_phase2_pattern_source", "auto")
    used_15m_pattern_fallback = False
    used_dual_mode = pattern_src == "dual_5m_15m"

    if pattern_src == "5m":
        result = detect_option_move_setup1(engine)
        if result is None:
            return
        pattern_origin = "5m"
    elif pattern_src == "15m":
        result = detect_option_move_setup1_15m(engine)
        if result is None:
            return
        used_15m_pattern_fallback = True
        pattern_origin = "15m"
    elif used_dual_mode:
        # DUAL MODE: Detect BOTH 5-min and 15-min patterns independently
        # Return the first one found (5-min prioritized)
        result_5m = detect_option_move_setup1(engine)
        result_15m = detect_option_move_setup1_15m(engine)

        if result_5m is not None:
            result = result_5m
            used_15m_pattern_fallback = False
            pattern_origin = "5m"
        elif result_15m is not None:
            result = result_15m
            used_15m_pattern_fallback = True
            pattern_origin = "15m"
        else:
            return
    else:
        # auto: 5m first, 15m fallback, optional same-bucket 15m ODR upgrade.
        result = detect_option_move_setup1(engine)
        if result is None:
            result = detect_option_move_setup1_15m(engine)
            if result is None:
                return
            used_15m_pattern_fallback = True
            pattern_origin = "15m"
        else:
            pattern_origin = "5m"
            first_1m, second_1m, pattern_type_1m, swing_candle_1m = result
            if int(pattern_type_1m) != int(PATTERN_SWING_IS_HAMMER):
                result15 = detect_option_move_setup1_15m(engine)
                if result15 is not None:
                    first_15, second_15, pattern_type_15, swing_candle_15 = result15
                    b1 = phase3.fifteen_min_bucket_start(swing_candle_1m.time)
                    b15 = phase3.fifteen_min_bucket_start(swing_candle_15.time)
                    if b1 == b15 and int(pattern_type_15) == int(PATTERN_SWING_IS_HAMMER):
                        result = (first_15, second_15, pattern_type_15, swing_candle_15)
                        used_15m_pattern_fallback = True
                        pattern_origin = "15m"

    first_c, second_c, pattern_type, swing_candle = result

    def _reject_candidate() -> None:
        engine.setup.phase2_search_from = second_c.time

    pattern_type, swing_candle = coerce_915_futures_swing_pattern(
        engine.setup.swing_time, pattern_type, first_c, swing_candle
    )

    # ODR/STR classification priority:
    # - When swing_time <= 09:25, always prefer futures opening-bucket (09:15–09:30) 15m
    #   classification (with 9:25/option fallback when unavailable).
    # - Late swings use option-only wick rule on the swing candle.
    if _setup1_apply_futures_opening_odr_str(engine):
        day = engine.setup.swing_time.date()
        agg_open = _futures_first_15min_aggregate_through_925(engine, day)
        if agg_open is not None:
            pattern_type = int(_classify_setup1_str_odr(agg_open))
        elif (
            getattr(engine.rules, "setup1_odr_str_from_first_15m_at_925", False)
            and engine.setup.futures_925_15m_pattern_type is not None
        ):
            pattern_type = int(engine.setup.futures_925_15m_pattern_type)
        else:
            c925 = _futures_candle_925(engine, day)
            pattern_type = int(
                _classify_setup1_str_odr(c925 if c925 is not None else swing_candle)
            )
    else:
        # Wick rule on ``swing_candle`` only for **triplet ODR** (middle bar = hammer = swing).
        # For STR, ``swing_candle`` is ``prev`` (low on bar before hammer); applying the wick
        # rule here would set ``pattern_type`` to HAMMER while ``first_c`` remains the next
        # bar — impossible for true ODR (hammer must be strict low vs neighbours).
        if int(pattern_type) == int(PATTERN_SWING_IS_HAMMER):
            pattern_type = _classify_setup1_str_odr(swing_candle)

    if not engine._is_hammer(first_c):
        _reject_candidate()
        return

    # Setup1's protection/zone rules below are defined for ODR/STR. The detector
    # can surface STER candidates, but this module has no complete STER handling;
    # do not latch a half-initialized Phase2 setup with no protected_open/UDP/LDP.
    if int(pattern_type) not in (
        int(PATTERN_SWING_IS_HAMMER),
        int(PATTERN_SWING_BEFORE_HAMMER),
    ):
        _reject_candidate()
        return

    # Extra Setup1 pattern strength checks requested for swing candle colour.
    # - red swing: first green after swing must have body > 55% of red swing range.
    # - green swing: swing range must be > 55% of previous candle body.
    swing_is_red = float(swing_candle.close) < float(swing_candle.open)
    k = 0.55

    # If we detected the structure on 15m, run the 55% absorption check in 15m-space too.
    if used_15m_pattern_fallback:
        if swing_is_red:
            # Next green 15m candle after the swing bucket.
            next_green_15m = None
            t = swing_candle.time + timedelta(minutes=15)
            last_t = engine.option_candles[-1].time if engine.option_candles else t
            # Scan a small horizon to avoid infinite looping.
            for _ in range(0, 8):
                if t > last_t:
                    break
                c15 = engine._build_15min_candle_for(t)
                if c15 is not None and float(c15.close) > float(c15.open):
                    next_green_15m = c15
                    break
                t += timedelta(minutes=15)
            if next_green_15m is None:
                _reject_candidate()
                return
            if _body(next_green_15m) <= k * _range(swing_candle):
                _reject_candidate()
                return
        else:
            prev_15m_time = swing_candle.time - timedelta(minutes=15)
            prev_15m = engine._build_15min_candle_for(prev_15m_time)
            if prev_15m is None:
                _reject_candidate()
                return
            if _range(swing_candle) <= k * _body(prev_15m):
                _reject_candidate()
                return

    else:
        if swing_is_red:
            next_green = _first_green_after(engine, swing_candle)
            if next_green is None:
                _reject_candidate()
                return
            pass_1m = _body(next_green) > k * _range(swing_candle)
            if not pass_1m:
                # If 1m absorption fails, escalate to the containing 15m candles.
                swing_15 = engine._build_15min_candle_for(swing_candle.time)
                if swing_15 is None:
                    _reject_candidate()
                    return

                # On the 15m chart, "next green candle" must mean the next calendar 15m
                # bucket after the swing bucket (not a 1m candle that may still fall inside
                # the same 15m bucket).
                next_green_15 = None
                t = swing_15.time + timedelta(minutes=15)
                last_t = engine.option_candles[-1].time if engine.option_candles else t
                for _ in range(0, 8):
                    if t > last_t:
                        break
                    c15 = engine._build_15min_candle_for(t)
                    if c15 is not None and _is_green(c15):
                        next_green_15 = c15
                        break
                    t += timedelta(minutes=15)

                if next_green_15 is None:
                    _reject_candidate()
                    return
                pass_15m = _body(next_green_15) > k * _range(swing_15)
                if not pass_15m:
                    _reject_candidate()
                    return
        else:
            prev_to_swing = engine._prev_candle_to(swing_candle)
            if prev_to_swing is None:
                _reject_candidate()
                return
            pass_1m = _range(swing_candle) > k * _body(prev_to_swing)
            if not pass_1m:
                # If 1m absorption fails, escalate to the containing 15m candles.
                swing_15 = engine._build_15min_candle_for(swing_candle.time)
                if swing_15 is None:
                    _reject_candidate()
                    return

                # For the 15m chart, previous candle must mean the previous calendar 15m
                # bucket (swing bucket - 15m), not the immediate 1m neighbour.
                prev_to_swing_15 = engine._build_15min_candle_for(
                    swing_15.time - timedelta(minutes=15)
                )
                if prev_to_swing_15 is None:
                    _reject_candidate()
                    return

                pass_15m = _range(swing_15) > k * _body(prev_to_swing_15)
                if not pass_15m:
                    _reject_candidate()
                    return

    # Determine protected level for immediate validation.
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        # ODR protection: open of ODR candle.
        protected_level = first_c.open
    elif pattern_type == PATTERN_SWING_BEFORE_HAMMER:
        # STR protection: open of the next green candle after red swing.
        ng = _first_green_after(engine, swing_candle)
        if ng is None:
            _reject_candidate()
            return
        protected_level = ng.open
    else:
        protected_level = first_c.low

    # If it does, reject this pattern and skip past it so we can try the next pair.
    if second_c.low < protected_level - engine.rules.protected_breach_offset:
        _reject_candidate()
        return

    # Pattern is valid - activate Phase 2
    engine.setup.higher_high_first_candle = first_c
    engine.setup.higher_high_second_candle = second_c
    engine.setup.higher_high_pattern_type = pattern_type
    engine.setup.option_swing_candle = swing_candle

    # Setup1 custom structure classification:
    # STR -> swing candle red and lower_wick < 1.5 * upper_wick
    # ODR -> swing candle green OR (red and lower_wick >= 1.5 * upper_wick)
    engine.setup.structure_pattern_type = pattern_type
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        engine.setup.structure_pattern_label = "ODR"
    else:
        engine.setup.structure_pattern_label = "STR"

    engine.setup.options_setup_active = True
    engine.setup.pattern_origin = pattern_origin  # Track which timeframe detected this pattern
    engine.setup.upper_level_reached = False

    # Protection:
    # - For ODR, protect OPEN of first_c.
    # - For STR, protect OPEN of first green after red swing.
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        if _is_green(first_c):
            engine.setup.protected_open = float(first_c.open)
        else:
            engine.setup.protected_open = float(first_c.low)
        engine.setup.protected_open = float(first_c.open)
    elif pattern_type == PATTERN_SWING_BEFORE_HAMMER:
        ng = _first_green_after(engine, swing_candle)
        if ng is None:
            _reject_candidate()
            return
        engine.setup.protected_open = float(ng.open)
    else:
        return 

    # Session-open reference for swings <= 09:25:
    # Always use the *09:25* futures candle close for UDP/LDP calculations (your 9:15 case).
    # If 09:25 data is missing, fall back to the aggregated 9:15–9:30 close.
    if _setup1_apply_futures_opening_odr_str(engine):
        day = engine.setup.swing_time.date()
        agg_open = _futures_first_15min_aggregate_through_925(engine, day)
        c925 = _futures_candle_925(engine, day)
        if c925 is not None or agg_open is not None:
            from ... import price_levels

            if c925 is not None:
                zone_ref = float(c925.close)
                ref_date = c925.time
            else:
                # 09:25 candle missing, use aggregated first-15m close as last resort.
                zone_ref = float(agg_open.close)
                ref_date = agg_open.time
            engine.setup.zone_upper = price_levels.udp_from_pattern_close(
                zone_ref, ref_date, setup_name=engine.rules.name
            )
            engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
                zone_ref, ref_date, setup_name=engine.rules.name
            )
            if c925 is not None:
                engine.setup.protected_open = float(c925.low)
            engine.setup.pending_15min_close_time = None
            engine.setup.phase2_zone_from_second_c_15min = False
            return

    # Zone: Setup1 ODR/STR reference close rules + shared 15m recovery escalation.
    _apply_setup1_phase2_zone(engine, first_c, second_c, swing_candle, pattern_type, candle)
