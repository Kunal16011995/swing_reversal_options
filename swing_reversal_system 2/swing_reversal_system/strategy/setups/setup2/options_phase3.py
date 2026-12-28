from __future__ import annotations

import logging
from datetime import time as time_cls
from typing import Optional, Any

from ... import phase3
from ...patterns import (
    PATTERN_SWING_IS_HAMMER,
    PATTERN_SWING_BEFORE_HAMMER,
)

logger = logging.getLogger(__name__)


def _behaviour_close_for_phase3_levels(st: phase3.Phase3State) -> Optional[float]:
    """5m behaviour candle close — anchor for parameter/target on the 15m UDP-cross path."""
    if st.behaviour_candle is not None:
        return float(st.behaviour_candle.close)
    if st.behaviour_candle_close is not None:
        return float(st.behaviour_candle_close)
    return None


def _behaviour_ref_close_when_behaviour_crosses_both(
    engine,
    st: phase3.Phase3State,
    beh_slot_bar: Optional[Any],
) -> Optional[float]:
    """
    When 5m behaviour crossed LDP+UDP: param/target anchor is normally the 5m behaviour close.
    If ``phase3_use_15min_close_for_levels`` is True, use the calendar 15m aggregate close for
    the bucket that contains the behaviour bar (same bar as ``beh_slot_bar`` when provided).
    """
    use_15m = bool(getattr(engine.rules, "phase3_use_15min_close_for_levels", False))
    if use_15m:
        bar = beh_slot_bar
        if bar is None and st.behaviour_candle is not None:
            bar = _behaviour_slot_15m_bar(engine, st.behaviour_candle)
        if bar is not None:
            return float(bar.close)
    return _behaviour_close_for_phase3_levels(st)


def _set_param_crossing_from_candle(
    st: phase3.Phase3State,
    candle,
    pl: Optional[float],
    buf: float,
    *,
    allow_wick_cross_without_close: bool,
) -> None:
    """
    Parameter interaction bar for the high-break entry sequence:
    - Close above parameter (original rule), or
    - With allow_wick_cross_without_close: high clears parameter (buffered) but close not above it.
    """
    if pl is None:
        return
    plf = float(pl)
    hi = float(candle.high)
    cl = float(candle.close)
    b = float(buf)
    if cl > plf:
        st.param_crossing_candle = candle
        st.param_crossing_candle_high = hi
        if st.target_level is not None and float(st.target_level) < hi:
            st.target_level = phase3.target_from_close(cl)
    elif allow_wick_cross_without_close and hi > plf - b:
        st.param_crossing_candle = candle
        st.param_crossing_candle_high = hi
        if st.target_level is not None and float(st.target_level) < hi:
            st.target_level = phase3.target_from_close(cl)


def _set_phase3_behaviour_refs(engine, udp_touch_candle) -> None:
    """
    Freeze option-chart references when Phase 3 starts (UDP touch):
    - Session day low up to and including the UDP-touch bar (same calendar day).
    - Prior *trading* day high in loaded option history (latest date < touch day).
    """
    touch_d = udp_touch_candle.time.date()
    touch_t = udp_touch_candle.time

    day_lows = [
        c.low
        for c in engine.option_candles
        if c.time.date() == touch_d and c.time <= touch_t and _session_filter(c)
    ]
    engine.setup.phase3_behaviour_ref_day_low = min(day_lows) if day_lows else None

    prior_dates = sorted({c.time.date() for c in engine.option_candles if c.time.date() < touch_d})
    prev_d = prior_dates[-1] if prior_dates else None
    if prev_d is None:
        engine.setup.phase3_behaviour_ref_prev_day_high = None
    else:
        highs = [c.high for c in engine.option_candles if c.time.date() == prev_d and _session_filter(c)]
        engine.setup.phase3_behaviour_ref_prev_day_high = max(highs) if highs else None


def _session_filter(c) -> bool:
    """NSE cash-style session from 9:15 (inclusive) for a given bar."""
    t = c.time.time()
    return t >= time_cls(9, 15)


def _behaviour_slot_15m_bar(engine, behaviour_candle) -> Optional[Any]:
    """Calendar 15m OHLC for the bucket that contains the 5m behaviour candle."""
    if behaviour_candle is None:
        return None
    bucket_start = phase3.fifteen_min_bucket_start(behaviour_candle.time)
    return phase3.build_calendar_15m_bar_from_series(
        engine.option_candles,
        behaviour_candle.time.date(),
        bucket_start,
        session_filter=_session_filter,
    )


def _behaviour_15m_crosses_ldp_udp(
    engine, behaviour_candle, zl: Optional[float], zu: Optional[float], buf: float
) -> tuple[Optional[Any], bool]:
    """True if the behaviour-slot 15m aggregate crosses LDP and UDP (same test as HH box cross)."""
    bar = _behaviour_slot_15m_bar(engine, behaviour_candle)
    if bar is None or zl is None or zu is None:
        return None, False
    ok = phase3.candle_crosses_ldp_and_udp(
        bar, zl, zu, buf, require_ldp=True
    )
    return bar, ok


def _behaviour_search_stages_reset_if_broken(engine, candle) -> bool:
    """
    Setup2: full reset if, during behaviour discovery on the option chart,
    the session day low (frozen at UDP touch) is broken below, or the prior
    day's high is broken above.
    Returns True if engine was reset (caller should return immediately).
    """
    st = engine._phase3_state
    if st is None or st.stage not in (
        "ldp_retouch_pending",
        "searching_behaviour",
        "waiting_rule1_high_break",
    ):
        return False
    dl = engine.setup.phase3_behaviour_ref_day_low
    ph = engine.setup.phase3_behaviour_ref_prev_day_high
    if dl is not None and candle.low < dl:
        engine.reset_setup()
        return True
    # v2 experiment: disable previous-day-high reset.
    # if ph is not None and candle.high > ph:
    #     engine.reset_setup()
    #     return True
    return False


def _is_reverse_hammer(candle) -> bool:
    """
    Generic reverse-hammer shape:
    - Candle has an upside tail (high above both open and close).
    """
    return candle.high > max(candle.open, candle.close)


def _is_invalid_reverse_pattern(candle) -> bool:
    """
    Reverse-pattern invalidation condition:
      body < upper_wick  AND  low_wick * 2 < upper_wick
    """
    body = abs(candle.close - candle.open)
    upper_wick = abs(candle.high - max(candle.open, candle.close))
    low_wick = abs(min(candle.open, candle.close) - candle.low)
    return body < upper_wick and (low_wick * 2) < upper_wick


def _is_weak_indecision_behaviour(candle) -> bool:
    """
    Weak behaviour candle filter:
    - zero / non-positive body (doji-like)
    - OR large wicks on both sides: each wick >= 1.5× body

    Note: the older "dominant upper wick > body" rule was removed for A/B backtests;
    re-enable by OR-ing ``upper_wick > body`` into the return if desired.
    """
    body = abs(candle.close - candle.open)
    upper_wick = abs(candle.high - max(candle.open, candle.close))
    lower_wick = abs(min(candle.open, candle.close) - candle.low)
    if body <= 0:
        return True
    both_sides = (upper_wick >= body * 1.5) and (lower_wick >= body * 1.5)
    return both_sides


def _reverse_hammer_phase3_trigger(engine, candle) -> bool:
    """
    RHBU trigger (Reverse Hammer Before UDP).

    Conditions:
    1) body*2 < upper_wick
    2) lower_wick*2 < upper_wick
    3) candle high past LDP (no buffer)
    4) before raw UDP line (high < zone_upper; same threshold as Phase3 UDP start)
    """
    if not getattr(engine.rules, "phase3_enable_reverse_hammer_trigger", False):
        return False
    if engine.setup.swing_time is None:
        return False
    if candle.time < engine.setup.swing_time:
        return False
    zl = engine.setup.zone_lower
    zu = engine.setup.zone_upper
    if zl is None or zu is None:
        return False
    buf = engine.rules.phase3_buffer_points

    body = abs(candle.close - candle.open)
    upper_wick = abs(candle.high - max(candle.open, candle.close))
    lower_wick = abs(min(candle.open, candle.close) - candle.low)
    if upper_wick <= 0:
        return False
    if not (body * 2 < (upper_wick + buf) and lower_wick * 2 < upper_wick):
        return False

    high_touches_ldp = candle.high > zl
    before_udp_touch = candle.high < zu
    return high_touches_ldp and before_udp_touch


def phase3_step(engine, candle) -> Optional[dict[str, Any]]:
    """
    Phase 3 logic (Decision Box execution) for Setup2.

    Returns:
      - signal dict when a BUY signal is emitted
      - None otherwise
    """
    if not (engine.setup.options_setup_active and engine.setup.protected_open is not None):
        return None

    # Phase 2 invalidation (protected broken) → clear Phase 2/3 when upper zone not reached yet.
    if candle.low < engine.setup.protected_open - engine.rules.protected_breach_offset:
        if not engine.setup.upper_level_reached:
            engine.setup.options_setup_active = False
            engine.setup.higher_high_first_candle = None
            engine.setup.higher_high_second_candle = None
            engine.setup.higher_high_pattern_type = None
            engine.setup.option_swing_candle = None
            engine.setup.protected_open = None
            engine.setup.zone_upper = None
            engine.setup.zone_lower = None
            engine.setup.upper_level_reached = False
            engine.setup.pending_15min_close_time = None
            engine.setup.phase2_zone_from_second_c_15min = False
            engine.setup.phase2_search_from = candle.time
            engine.setup.phase3_active = False
            engine.setup.zone_breaking_candle = None
            engine.setup.rhbu_active = False
            engine.setup.rhbu_candle_time = None
            engine.setup.rhbu_candle_high = None
            engine.setup.phase3_opened_via_rhbu = False
            engine._phase3_state = None
            return None

    def _build_buy_signal(phase3_metrics: Optional[dict] = None) -> dict:
        pattern_type = engine.setup.higher_high_pattern_type
        if pattern_type == PATTERN_SWING_BEFORE_HAMMER:
            pattern_label = "SLSTR"
            pattern_name = "Swing low Seller Trap Reversal"
        else:
            pattern_label = "SLODR"
            pattern_name = "Swing low Open defence rally"

        bc = engine._phase3_state.behaviour_candle if engine._phase3_state else None
        signal = {
            "signal": "BUY",
            "active_side": engine.setup.active_side,
            "strike": engine.setup.selected_strike,
            "strike_ce": engine.setup.selected_strike_ce,
            "strike_pe": engine.setup.selected_strike_pe,
            "entry_time": candle.time,
            "entry_price": candle.close,
            "protected_open": engine.setup.protected_open,
            "zone_lower": engine.setup.zone_lower,
            "zone_upper": engine.setup.zone_upper,
            "phase1_protected_low": engine.setup.phase1_protected_low,
            "phase1_protected_high": engine.setup.phase1_protected_high,
            "setup_breaker_low": (
                engine.setup.phase1_protected_low
                if engine.setup.phase1_protected_low is not None
                else engine.setup.phase1_protected_high
            ),
            "higher_high_pattern_type": pattern_type,
            "higher_high_pattern_label": pattern_label,
            "higher_high_pattern_name": pattern_name,
            "option_swing_candle_time": engine.setup.option_swing_candle.time if engine.setup.option_swing_candle else None,
            "option_swing_candle_low": engine.setup.option_swing_candle.low if engine.setup.option_swing_candle else None,
            "option_swing_candle_high": engine.setup.option_swing_candle.high if engine.setup.option_swing_candle else None,
            "hammer_candle_time": engine.setup.higher_high_first_candle.time if engine.setup.higher_high_first_candle else None,
            "hammer_candle_ohlc": (
                engine.setup.higher_high_first_candle.open,
                engine.setup.higher_high_first_candle.high,
                engine.setup.higher_high_first_candle.low,
                engine.setup.higher_high_first_candle.close,
            )
            if engine.setup.higher_high_first_candle
            else None,
            "behaviour_candle_time": bc.time if bc else None,
            "behaviour_candle_close": bc.close if bc else None,
        }

        if phase3_metrics:
            signal.update(phase3_metrics)
        return signal

    # Execute Phase 3 state machine if active.
    if engine.setup.phase3_active and engine._phase3_state is not None:
        st = engine._phase3_state
        if _behaviour_search_stages_reset_if_broken(engine, candle):
            return None
        zu = engine.setup.zone_upper
        zl = engine.setup.zone_lower
        buf = engine.rules.phase3_buffer_points
        zbuf = float(getattr(engine.rules, "phase3_zone_buffer_points", phase3.BUFFER_ZONE_POINTS))
        prev = engine._prev_candle_to(candle)

        phase3_opened_via_rhbu = bool(
            getattr(engine.setup, "phase3_opened_via_rhbu", False)
        )
        if zu is not None and not st.phase3_udp_touched:
            if float(candle.high) >= float(zu) - zbuf:
                st.phase3_udp_touched = True
                if phase3_opened_via_rhbu:
                    engine.setup.rhbu_active = False

        # RHBU re-arm rule:
        # Until UDP is touched, keep scanning for a fresh RHBU candle whenever
        # previous RHBU attempt is inactive/failed.
        if (
            getattr(engine.rules, "phase3_enable_reverse_hammer_trigger", False)
            and zu is not None
            and not st.phase3_udp_touched
            and candle.high < zu
            and not getattr(engine.setup, "rhbu_active", False)
            and _reverse_hammer_phase3_trigger(engine, candle)
        ):
            engine.setup.rhbu_active = True
            engine.setup.rhbu_candle_time = candle.time
            engine.setup.rhbu_candle_high = float(candle.high)
            st.ldp_retouched = True
            st.ldp_retouch_candle_time = candle.time
            st.stage = "searching_behaviour"
            st.skip_manipulation_triplets = False
            return None

        rhbu_active = bool(getattr(engine.setup, "rhbu_active", False))
        # Bypass manipulation / standard behaviour-only guards only when Phase3 was
        # opened by pre-UDP RHBU and rhbu_active (not when Phase3 started on UDP).
        rhbu_bypass_standard_guards = rhbu_active and phase3_opened_via_rhbu
        # Manipulation filter (Setup2): at most one check per Phase 3 activation,
        # on the first bar with a prior candle and no behaviour locked yet.
        # Engulf-only — no LDP/UDP overlap requirement. Bypassed for RHBU-opened Phase3.
        if not rhbu_bypass_standard_guards:
            if (
                prev is not None
                and st.behaviour_candle is None
                and not st.manipulation_initial_check_done
            ):
                st.manipulation_initial_check_done = True
                st.manipulation_initial_check_candle_time = candle.time
                phase3.update_manipulation_at_zone(
                    candle,
                    zu,
                    zl,
                    prev.high,
                    prev.low,
                    prev.time,
                    st,
                    require_zone_overlap=False,
                )
        elif not st.manipulation_initial_check_done:
            st.manipulation_initial_check_done = True
            st.manipulation_initial_check_candle_time = candle.time
        if phase3.is_in_manipulation_reset(candle, st):
            return None

        # RHBU rule: until behaviour candle is found, RHBU high must not be broken.
        rhbu_high = getattr(engine.setup, "rhbu_candle_high", None)
        if rhbu_active and st.behaviour_candle is None and rhbu_high is not None:
            if candle.high > rhbu_high:
                # RHBU attempt failed; keep phase3 alive and continue scanning
                # for another RHBU candle before UDP touch.
                engine.setup.rhbu_active = False
                engine.setup.rhbu_candle_time = None
                engine.setup.rhbu_candle_high = None
                return None

        # Stage 1: Wait for LDP re-touch
        if st.stage == "ldp_retouch_pending":
            if zl is not None and candle.low <= zl + zbuf:
                st.ldp_retouched = True
                st.ldp_retouch_candle_time = candle.time
                st.stage = "searching_behaviour"
            return None

        # Rule-1 (disabled): was — candle A crosses UDP with behaviour below UDP; wait for B with
        # B.high > A.high, then enter on slippage(B.high). Replaced by falling through to
        # waiting_parameter (close > parameter, then break pch). Clear stale stage if present.
        if st.stage == "waiting_rule1_high_break":
            st.rule1_udp_cross_ref_high = None
            st.stage = "waiting_parameter"
        # if st.stage == "waiting_rule1_high_break":
        #     if st.behaviour_candle is not None and candle.time.date() != st.behaviour_candle.time.date():
        #         phase3._reset_behaviour_search(st)
        #         return None
        #     if st.behaviour_protection_level is not None and candle.low < st.behaviour_protection_level:
        #         phase3._reset_behaviour_search(st)
        #         return None
        #     ref_h = st.rule1_udp_cross_ref_high
        #     if ref_h is None:
        #         phase3._reset_behaviour_search(st)
        #         return None
        #     if candle.high > ref_h:
        #         target = st.target_level
        #         if target is None:
        #             return None
        #         phase3_metrics = {
        #             "phase3_used": True,
        #             "phase3_parameter_level": st.parameter_level,
        #             "phase3_signal_type": st.signal_type,
        #             "phase3_target_level": target,
        #             "phase3_hh_is_15min": False,
        #             "phase3_protection_level": st.behaviour_protection_level,
        #             "phase3_protection_held": True,
        #             "behaviour_candle_time": st.behaviour_candle.time if st.behaviour_candle else None,
        #             "behaviour_candle_close": st.behaviour_candle.close if st.behaviour_candle else None,
        #             "entry_price": phase3.apply_entry_slippage(candle.high),
        #             "exit_price": phase3.apply_exit_slippage(target),
        #         }
        #         engine.setup.upper_level_reached = True
        #         engine.setup.phase3_active = False
        #         engine.setup.zone_breaking_candle = None
        #         engine.setup.rhbu_active = False
        #         engine.setup.rhbu_candle_time = None
        #         engine.setup.rhbu_candle_high = None
        #         engine.setup.phase3_opened_via_rhbu = False
        #         engine._phase3_state = None
        #         return _build_buy_signal(phase3_metrics)
        #     return None

        # Stage 2: Search for behaviour candle
        if st.stage == "searching_behaviour" and prev is not None and zu is not None and zl is not None:
            # RHBU rule: behaviour candle must cross BOTH LDP and UDP (pre-UDP RHBU path only).
            if rhbu_bypass_standard_guards:
                behaviour_crosses_both = prev.low <= zl and prev.high >= zu - zbuf
                if not behaviour_crosses_both:
                    return None
            # not_above_udp = prev.low <= zu + zbuf
            # if not not_above_udp:
            #     return None

            prev_prev = engine._prev_candle_to(prev)
            if prev_prev is None:
                return None

            interval = engine._infer_option_bar_interval(engine.option_candles)
            if not engine._is_consecutive_triplet(prev_prev, prev, candle, interval):
                return None

            p2_type = engine.setup.higher_high_pattern_type or PATTERN_SWING_IS_HAMMER

            # Setup2 behaviour matching removes colour filters:
            # - ODR: swing candle IS hammer/reverse-hammer, local low triplet
            # - STR: swing before hammer/reverse-hammer
            #
            # Reverse-hammer shortcut only before UDP touch on RHBU-open Phase3;
            # after UDP, behaviour must be a hammer (STR/ODR hammer path), not RH alone.
            rh_behaviour_shape_fallback = (
                phase3_opened_via_rhbu
                and not st.phase3_udp_touched
                and getattr(engine.rules, "phase3_enable_reverse_hammer_trigger", False)
            )
            behaviour_shape_ok = engine._is_hammer(prev) or (
                rh_behaviour_shape_fallback and _is_reverse_hammer(prev)
            )
            if p2_type == PATTERN_SWING_BEFORE_HAMMER:
                bc_matches = (
                    behaviour_shape_ok
                    and prev_prev.low < prev.low
                )
            else:
                bc_matches = (
                    behaviour_shape_ok
                    and prev.low <= prev_prev.low
                    and prev.low < candle.low
                )

            if bc_matches:
                # Strict outside-range engulf without the 55% range gate: record as
                # manipulation (same as ``update_manipulation_at_zone`` with loose_engulf).
                if (
                    not rhbu_bypass_standard_guards
                    and st.manipulation_candle_time is None
                    and phase3.is_high_low_cross_candle(
                        float(prev_prev.high),
                        float(prev_prev.low),
                        prev,
                        require_range_expansion=False,
                    )
                ):
                    phase3.update_manipulation_at_zone(
                        prev,
                        zu,
                        zl,
                        float(prev_prev.high),
                        float(prev_prev.low),
                        prev_prev.time,
                        st,
                        require_zone_overlap=False,
                        loose_engulf=True,
                    )
                    return None
                # Additional behaviour-candle guard:
                # behaviour candle low must reach LDP or below (no buffer).
                if prev.low > zl:
                    return None
                # New rule (5-min path):
                # invalidate behaviour candidate if next candle forms the
                # reverse-pattern by your condition.
                if (not rhbu_active) and _is_invalid_reverse_pattern(candle):
                    return None
                bc_is_odr = p2_type == PATTERN_SWING_IS_HAMMER
                if bc_is_odr:
                    protection = prev.low
                else:
                    protection = prev.open

                # Behaviour-candle selection is anchored on the LDP low-touch
                # condition (prev.low <= LDP). We do not reject solely
                # based on where the candle closed relative to UDP.
                if candle.low >= protection:
                    # Setup2 manipulation rule (one detection per Phase 3 activation):
                    # - If that bar is engulfing: markers + skip_manipulation_triplets True.
                    # - While True: skip triplets touching marker times; reject the first clean
                    #   triplet once; then clear skip.
                    if st.skip_manipulation_triplets and not rhbu_bypass_standard_guards:
                        manip_times = set(st.manipulation_marker_times)
                        triplet_has_manip = (
                            (prev_prev is not None and prev_prev.time in manip_times)
                            or (prev.time in manip_times)
                            or (candle.time in manip_times)
                        )
                        # Exception: when reverse-hammer behaviour is explicitly enabled
                        # and the detected behaviour candle is a reverse hammer, allow the
                        # triplet even if it overlaps manipulation markers.
                        reverse_hammer_detected = (
                            getattr(engine.rules, "phase3_enable_reverse_hammer_trigger", False)
                            and rhbu_bypass_standard_guards
                            and _is_reverse_hammer(prev)
                        )
                        if triplet_has_manip and not reverse_hammer_detected:
                            logger.info(
                                "Setup2 Phase3: skip behaviour candidate (triplet touches manipulation "
                                "markers) strike=%s side=%s | prev_prev=%s prev(behaviour)=%s next=%s",
                                getattr(engine.setup, "selected_strike", None),
                                getattr(engine.setup, "active_side", None),
                                prev_prev.time if prev_prev is not None else None,
                                prev.time,
                                candle.time,
                            )
                            return None

                        # First clean triplet after this manipulation cycle -> reject once.
                        # Exception: if this candidate is explicitly a reverse-hammer
                        # (RH mode), do not consume/reject it.
                        if not reverse_hammer_detected:
                            logger.info(
                                "Setup2 Phase3: reject post-manipulation behaviour candidate "
                                "(cycle complete) strike=%s side=%s | "
                                "behaviour_bar=%s O=%.4f H=%.4f L=%.4f C=%.4f | next_bar=%s",
                                getattr(engine.setup, "selected_strike", None),
                                getattr(engine.setup, "active_side", None),
                                prev.time,
                                float(prev.open),
                                float(prev.high),
                                float(prev.low),
                                float(prev.close),
                                candle.time,
                            )
                            st.skip_manipulation_triplets = False
                            return None
                        st.skip_manipulation_triplets = False
                    st.behaviour_candle = prev
                    st.behaviour_candle_close = prev.close
                    st.behaviour_candle_time = prev.time
                    st.behaviour_protection_level = protection
                    st.parameter_level = phase3.parameter_level_from_close(prev.close)
                    pl = st.parameter_level
                    setattr(st, "behaviour_crosses_both", prev.low <= zl and prev.high >= zu - zbuf)

                    # Rule-4 (normal mode): reject weak indecision behaviour candles.
                    if not rhbu_bypass_standard_guards and _is_weak_indecision_behaviour(prev):
                        phase3._reset_behaviour_search(st)
                        return None

                    hh_crosses_box = (
                        zl is not None
                        and phase3.candle_crosses_ldp_and_udp(
                            candle,
                            zl,
                            zu,
                            zbuf,
                            require_ldp=True,
                        )
                    )
                    hh_crosses_udp_param = (
                        pl is not None
                        and float(candle.high) >= float(pl) - float(buf)
                        and float(candle.high) >= float(zu) - float(zbuf)
                    )
                    if hh_crosses_box or hh_crosses_udp_param:
                        # Immediate 5m HH path: (1) 5m behaviour crossed LDP+UDP; or (2) the calendar
                        # 15m bar for the behaviour slot crossed both (5m behaviour alone did not); or
                        # (3) HH 5m crosses both; else HH close if only udp+param gate.
                        st.hh_candles_checked = 1
                        st.hh_candles_buffer = [candle]
                        st.hh_candle = candle
                        st.hh_candle_close = candle.close
                        st.hh_is_15min = False
                        crosses_both_beh_5m = bool(getattr(st, "behaviour_crosses_both", False))
                        beh_15_bar, beh_15_crosses_both = _behaviour_15m_crosses_ldp_udp(
                            engine, st.behaviour_candle, zl, zu, zbuf
                        )
                        # Behaviour crossed both LDP and UDP on 5m → anchor param/target on
                        # behaviour 5m close, or behaviour-slot 15m close if use_15m_levels.
                        if crosses_both_beh_5m:
                            ref = _behaviour_ref_close_when_behaviour_crosses_both(
                                engine, st, beh_15_bar
                            )
                            if ref is None:
                                phase3._reset_behaviour_search(st)
                                return None
                            st.parameter_level = phase3.parameter_level_from_close(ref)
                            st.target_level = phase3.target_from_close(ref)
                            st.signal_type = "behaviour_both"
                        elif beh_15_crosses_both and beh_15_bar is not None:
                            ref = float(beh_15_bar.close)
                            st.parameter_level = phase3.parameter_level_from_close(ref)
                            st.target_level = phase3.target_from_close(ref)
                            st.signal_type = "behaviour_15m_both"
                        elif hh_crosses_box:
                            hc = float(candle.close)
                            st.parameter_level = phase3.parameter_level_from_close(hc)
                            st.target_level = phase3.target_from_close(hc)
                            st.signal_type = "hh_both"
                        else:
                            hc = float(candle.close)
                            st.parameter_level = phase3.parameter_level_from_close(hc)
                            st.target_level = phase3.target_from_close(hc)
                            st.signal_type = "hh_udp_param"
                        # Rule-1 (disabled): behaviour below UDP + HH crosses UDP used to defer entry until
                        # a later bar broke A.high; now always use waiting_parameter (close > pl, pch break).
                        # behaviour_below_udp = prev.high < zu - buf
                        # if not rhbu_bypass_standard_guards and behaviour_below_udp:
                        #     st.rule1_udp_cross_ref_high = float(candle.high)
                        #     st.stage = "waiting_rule1_high_break"
                        #     return None

                        st.stage = "waiting_parameter"
                        allow_wick = bool(
                            getattr(engine.rules, "phase3_parameter_wick_cross_without_close", False)
                        )
                        _set_param_crossing_from_candle(
                            st,
                            candle,
                            st.parameter_level,
                            buf,
                            allow_wick_cross_without_close=allow_wick,
                        )
                    else:
                        # First HH doesn't cross -> escalate to 15-min (calendar buckets)
                        bc_min = prev.time.hour * 60 + prev.time.minute
                        slot_end = (bc_min // 15) * 15 + 15
                        st.bc_15min_slot_end = slot_end
                        st.bc_15min_param_set = False
                        st.hh_candles_buffer = []
                        st.hh_candles_checked = 0
                        st.hh_last_evaluated_15m_bucket = None
                        st.stage = "waiting_hh_crossing"
                    return None

            return None

        # Stage 2b: verify behaviour candle protection
        if st.stage == "waiting_hh_crossing" and st.behaviour_candle is not None:
            if st.behaviour_protection_level is not None and candle.low < st.behaviour_protection_level:
                phase3._reset_behaviour_search(st)
                return None

        # Stage 3: 15-min escalation: build 15min candles and confirm HH
        if st.stage == "waiting_hh_crossing" and zu is not None:
            # Do not continue a 15m-HH attempt from a prior calendar session: slot_end
            # is minute-of-day only; comparing it on the next day mis-gates bars
            # (e.g. 09:15 → 555 < 900) or can mix overnight 5m bars into one aggregate.
            if st.behaviour_candle is not None and candle.time.date() != st.behaviour_candle.time.date():
                phase3._reset_behaviour_search(st)
                return None

            slot_end = st.bc_15min_slot_end
            candle_min = candle.time.hour * 60 + candle.time.minute

            if (
                slot_end is not None
                and st.behaviour_candle is not None
                and candle.time.date() == st.behaviour_candle.time.date()
                and candle_min < slot_end
            ):
                return None

            if not st.bc_15min_param_set:
                # Slot boundary only: keep behaviour_candle_close as the 5m behaviour bar;
                # parameter/target after UDP cross use that close, not bc_15 aggregate.
                st.bc_15min_param_set = True

            if not phase3.is_close_bar_of_calendar_15m_bucket(candle.time):
                return None
            bucket_start = phase3.fifteen_min_bucket_start(candle.time)
            if st.hh_last_evaluated_15m_bucket == bucket_start:
                return None
            st.hh_last_evaluated_15m_bucket = bucket_start

            hh_15 = phase3.build_calendar_15m_bar_from_series(
                engine.option_candles,
                st.behaviour_candle.time.date(),
                bucket_start,
                session_filter=_session_filter,
            )
            # New rule (15-min path):
            # validate reverse-pattern on the *next* 15-min candle (hh_15),
            # analogous to the 5-min "next candle" behaviour check.
            if hh_15 is not None and _is_invalid_reverse_pattern(hh_15):
                phase3._reset_behaviour_search(st)
                return None
            hh_15_crosses_box = (
                hh_15 is not None
                and zl is not None
                and phase3.candle_crosses_ldp_and_udp(
                    hh_15,
                    zl,
                    zu,
                    zbuf,
                    require_ldp=True,
                )
            )
            hh_15_crosses_udp_param = (
                hh_15 is not None
                and st.parameter_level is not None
                and float(hh_15.high) >= float(zu) - float(zbuf)
                and float(hh_15.high) >= float(st.parameter_level) - float(buf)
            )
            if hh_15_crosses_box or hh_15_crosses_udp_param:
                st.hh_candle = hh_15
                st.hh_candle_close = hh_15.close
                st.hh_is_15min = True
                # Same priority as 5m path: 5m behaviour both → behaviour-slot 15m both (close) →
                # HH 15m crosses both → else HH 15m close (udp+param only).
                crosses_both_beh_5m = bool(getattr(st, "behaviour_crosses_both", False))
                beh_slot_bar, beh_slot_crosses_both = _behaviour_15m_crosses_ldp_udp(
                    engine, st.behaviour_candle, zl, zu, zbuf
                )
                if crosses_both_beh_5m:
                    ref = _behaviour_ref_close_when_behaviour_crosses_both(
                        engine, st, beh_slot_bar
                    )
                    if ref is None:
                        phase3._reset_behaviour_search(st)
                        return None
                    st.parameter_level = phase3.parameter_level_from_close(ref)
                    st.target_level = phase3.target_from_close(ref)
                    st.signal_type = "behaviour_both"
                elif beh_slot_crosses_both and beh_slot_bar is not None:
                    ref = float(beh_slot_bar.close)
                    st.parameter_level = phase3.parameter_level_from_close(ref)
                    st.target_level = phase3.target_from_close(ref)
                    st.signal_type = "behaviour_15m_both"
                elif hh_15_crosses_box:
                    ref = float(hh_15.close)
                    st.parameter_level = phase3.parameter_level_from_close(ref)
                    st.target_level = phase3.target_from_close(ref)
                    st.signal_type = "hh_both"
                else:
                    ref = float(hh_15.close)
                    st.parameter_level = phase3.parameter_level_from_close(ref)
                    st.target_level = phase3.target_from_close(ref)
                    st.signal_type = "hh_udp_param"
                st.stage = "waiting_parameter"
            else:
                phase3._reset_behaviour_search(st)
                return None

        # Stages 5 & 6: parameter touch -> next-bar high break entry
        if st.stage == "waiting_parameter":
            # Before parameter crossing is established, behaviour protection must hold.
            # If this is broken, discard current behaviour setup and search again.
            if (
                st.param_crossing_candle is None
                and st.behaviour_protection_level is not None
                and candle.low < st.behaviour_protection_level
            ):
                phase3._reset_behaviour_search(st)
                return None

            pl = st.parameter_level
            if pl is None:
                return None

            allow_wick = bool(
                getattr(engine.rules, "phase3_parameter_wick_cross_without_close", False)
            )

            if st.param_crossing_candle is None:
                _set_param_crossing_from_candle(
                    st,
                    candle,
                    pl,
                    buf,
                    allow_wick_cross_without_close=allow_wick,
                )
                return None

            if float(candle.low) < float(st.param_crossing_candle.low):
                st.param_crossing_candle = None
                st.param_crossing_candle_high = None
                return None

            pch = st.param_crossing_candle_high
            if pch is not None and candle.high > pch:
                # Entry is anchored to the breached level itself:
                # high of the close>parameter candle.
                entry_price = phase3.apply_entry_slippage(pch)
                target = st.target_level

                if target is None:
                    st.param_crossing_candle = None
                    st.param_crossing_candle_high = None
                    return None

                exit_price = phase3.apply_exit_slippage(target)
                bc = st.behaviour_candle
                phase3_metrics = {
                    "phase3_used": True,
                    "phase3_parameter_level": st.parameter_level,
                    "phase3_signal_type": st.signal_type,
                    "phase3_target_level": target,
                    "phase3_hh_is_15min": st.hh_is_15min,
                    "phase3_protection_level": st.behaviour_protection_level,
                    "phase3_protection_held": True,
                    "behaviour_candle_time": bc.time if bc else None,
                    "behaviour_candle_close": bc.close if bc else None,
                    "phase3_manipulation_candle_time": st.manipulation_candle_time,
                    "phase3_manipulation_prev_candle_time": st.manipulation_prev_candle_time,
                    "phase3_manipulation_initial_check_candle_time": (
                        st.manipulation_initial_check_candle_time
                    ),
                    "entry_price": entry_price,
                    "exit_price": exit_price,
                }

                engine.setup.upper_level_reached = True
                engine.setup.phase3_active = False
                engine.setup.zone_breaking_candle = None
                engine.setup.rhbu_active = False
                engine.setup.rhbu_candle_time = None
                engine.setup.rhbu_candle_high = None
                engine.setup.phase3_opened_via_rhbu = False
                engine._phase3_state = None
                return _build_buy_signal(phase3_metrics)

        return None

    # If Phase3 not active: start Phase3 either by
    # 1) UDP touch (existing rule), or
    # 2) reverse-hammer special-case trigger.
    udp_touch_now = (
        engine.setup.zone_upper is not None
        and candle.high >= engine.setup.zone_upper
    )
    rhbu_trig_now = _reverse_hammer_phase3_trigger(engine, candle)
    if (
        engine.setup.options_setup_active
        and not engine.setup.upper_level_reached
        and not engine.setup.phase3_active
        and (udp_touch_now or rhbu_trig_now)
    ):
        if engine.use_phase3:
            engine._phase3_state = phase3.init_phase3_state(use_advanced_rules=True)
            engine.setup.phase3_active = True
            engine.setup.zone_breaking_candle = candle
            # Phase3 opened by UDP → keep manipulation / standard guards even if RH flag on.
            # Opened by pre-UDP RHBU only (not same-bar UDP) → rhbu_active and bypass flags apply.
            engine.setup.phase3_opened_via_rhbu = bool(rhbu_trig_now and not udp_touch_now)
            engine.setup.rhbu_active = engine.setup.phase3_opened_via_rhbu
            if engine.setup.rhbu_active:
                engine.setup.rhbu_candle_time = candle.time
                engine.setup.rhbu_candle_high = float(candle.high)
                # RHBU starts behaviour search immediately; no manipulation gate.
                engine._phase3_state.ldp_retouched = True
                engine._phase3_state.ldp_retouch_candle_time = candle.time
                engine._phase3_state.stage = "searching_behaviour"
            else:
                engine.setup.rhbu_candle_time = None
                engine.setup.rhbu_candle_high = None
                engine._phase3_state.phase3_udp_touched = True
            _set_phase3_behaviour_refs(engine, candle)
            return None

        engine.setup.upper_level_reached = True
        return _build_buy_signal()

    return None

