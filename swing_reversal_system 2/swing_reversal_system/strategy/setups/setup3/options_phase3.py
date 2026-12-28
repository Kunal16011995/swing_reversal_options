from __future__ import annotations

from datetime import time as time_cls
from typing import Optional, Any

from ... import phase3
from ...patterns import (
    PATTERN_SWING_IS_HAMMER,
    PATTERN_SWING_BEFORE_HAMMER,
)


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


def _behaviour_search_stages_reset_if_broken(engine, candle) -> bool:
    """
    Setup3: full reset if, during behaviour discovery on the option chart,
    the session day low (frozen at UDP touch) is broken below, or the prior
    day's high is broken above.
    Returns True if engine was reset (caller should return immediately).
    """
    st = engine._phase3_state
    if st is None or st.stage not in ("ldp_retouch_pending", "searching_behaviour"):
        return False
    dl = engine.setup.phase3_behaviour_ref_day_low
    if dl is not None and candle.low < dl:
        engine.reset_setup()
        return True
    # v2 experiment: disable previous-day-high reset.
    # if ph is not None and candle.high > ph:
    #     engine.reset_setup()
    #     return True
    return False


def _is_reverse_hammer(candle) -> bool:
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


def _reverse_hammer_phase3_trigger(engine, candle) -> bool:
    if not getattr(engine.rules, "phase3_enable_reverse_hammer_trigger", False):
        return False
    if not _is_reverse_hammer(candle):
        return False
    if engine.setup.swing_time is None:
        return False
    return candle.time >= engine.setup.swing_time


def phase3_step(engine, candle) -> Optional[dict[str, Any]]:
    """
    Phase 3 logic (Decision Box execution) for Setup3.

    Same as Setup2 Phase3 but with two UDP-proximity guards removed:
      - ODR candidate: prev.high >= UDP  (commented out)
      - All candidates: prev.close >= UDP - buffer  (commented out)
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

        # Manipulation filter:
        # once behaviour candle is found, do NOT allow manipulation resets.
        if prev is not None and st.behaviour_candle is None:
            phase3.update_manipulation_at_zone(
                candle,
                zu,
                zl,
                prev.high,
                prev.low,
                prev.time,
                st,
            )
        if phase3.is_in_manipulation_reset(candle, st):
            return None

        # Stage 1: Wait for LDP re-touch
        if st.stage == "ldp_retouch_pending":
            if zl is not None and candle.low <= zl + zbuf:
                st.ldp_retouched = True
                st.ldp_retouch_candle_time = candle.time
                st.stage = "searching_behaviour"
            return None

        # Stage 2: Search for behaviour candle
        if st.stage == "searching_behaviour" and prev is not None and zu is not None and zl is not None:
            not_above_udp = prev.low <= zu + zbuf
            if not not_above_udp:
                return None

            prev_prev = engine._prev_candle_to(prev)
            if prev_prev is None:
                return None

            interval = engine._infer_option_bar_interval(engine.option_candles)
            if not engine._is_consecutive_triplet(prev_prev, prev, candle, interval):
                return None

            p2_type = engine.setup.higher_high_pattern_type or PATTERN_SWING_IS_HAMMER

            reverse_hammer_allowed = st.ldp_retouched and getattr(
                engine.rules, "phase3_enable_reverse_hammer_trigger", False
            )
            behaviour_shape_ok = (
                engine._is_hammer(prev)
                or (reverse_hammer_allowed and _is_reverse_hammer(prev))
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
                # Behaviour candle low must reach LDP or below (no buffer).
                if prev.low > zl:
                    return None
                # Invalidate if next candle is a reverse-pattern.
                if _is_invalid_reverse_pattern(candle):
                    return None

                bc_is_odr = p2_type == PATTERN_SWING_IS_HAMMER
                if bc_is_odr:
                    # Setup3: removed guard — prev.high >= UDP no longer rejects ODR candidates.
                    # if prev.high >= zu:
                    #     return None
                    protection = prev.low
                else:
                    protection = prev.open

                # Setup3: removed guard — prev.close >= UDP - buffer no longer rejects candidates.
                # if prev.close >= zu - buf:
                #     return None

                if candle.low >= protection:
                    if st.skip_manipulation_triplets:
                        manip_times = set(st.manipulation_marker_times)
                        triplet_has_manip = (
                            (prev_prev is not None and prev_prev.time in manip_times)
                            or (prev.time in manip_times)
                            or (candle.time in manip_times)
                        )
                        if triplet_has_manip:
                            return None

                        # First valid behaviour after manipulation -> reject once,
                        # then allow subsequent behaviour candidates.
                        st.skip_manipulation_triplets = False
                        return None
                    st.behaviour_candle = prev
                    st.behaviour_candle_close = prev.close
                    st.behaviour_candle_time = prev.time
                    st.behaviour_protection_level = protection
                    st.parameter_level = phase3.parameter_level_from_close(prev.close)

                    if candle.high >= zu - zbuf:
                        # Immediate 5m HH path
                        st.hh_candles_checked = 1
                        st.hh_candles_buffer = [candle]
                        st.hh_candle = candle
                        st.hh_candle_close = candle.close
                        st.hh_is_15min = False
                        pl = st.parameter_level
                        tbs_allowed = (
                            pl is not None
                            and zl is not None
                            and pl >= zl
                        )
                        if tbs_allowed and candle.high >= pl - buf:
                            st.signal_type = "TBS"
                            st.target_level = phase3.target_from_close(candle.close)
                        else:
                            st.signal_type = "TBF"
                            st.target_level = phase3.target_from_close(st.behaviour_candle_close)
                        st.stage = "waiting_parameter"
                        # Allow same-candle parameter crossing when HH/TBS candle
                        # already closes above the computed parameter.
                        if pl is not None and candle.close > pl:
                            st.param_crossing_candle = candle
                            st.param_crossing_candle_high = candle.high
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
                bc_15 = engine._build_15min_candle_for(st.behaviour_candle.time)
                if bc_15 is not None:
                    st.behaviour_candle_close = bc_15.close
                    st.parameter_level = phase3.parameter_level_from_close(bc_15.close)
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
                session_filter=None,
            )
            # Invalidate if the 15-min HH candle is a reverse-pattern.
            if hh_15 is not None and _is_invalid_reverse_pattern(hh_15):
                phase3._reset_behaviour_search(st)
                return None
            if hh_15 is not None and hh_15.high >= zu - zbuf:
                st.hh_candle = hh_15
                st.hh_candle_close = hh_15.close
                st.hh_is_15min = True
                pl = st.parameter_level
                tbs_allowed = (
                    pl is not None
                    and zl is not None
                    and pl >= zl
                )
                if tbs_allowed and hh_15.high >= pl - buf:
                    st.signal_type = "TBS"
                    st.target_level = phase3.target_from_close(hh_15.close)
                else:
                    st.signal_type = "TBF"
                    st.target_level = phase3.target_from_close(st.behaviour_candle_close)
                st.stage = "waiting_parameter"
            else:
                phase3._reset_behaviour_search(st)
                return None

        # Stages 5 & 6: parameter touch -> next-bar high break entry
        if st.stage == "waiting_parameter":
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

            if st.param_crossing_candle is None:
                if candle.close > pl:
                    st.param_crossing_candle = candle
                    st.param_crossing_candle_high = candle.high
                return None

            pch = st.param_crossing_candle_high
            if pch is not None and candle.high > pch:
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
                    "entry_price": entry_price,
                    "exit_price": exit_price,
                }

                engine.setup.upper_level_reached = True
                engine.setup.phase3_active = False
                engine.setup.zone_breaking_candle = None
                engine._phase3_state = None
                return _build_buy_signal(phase3_metrics)

            if candle.low < st.param_crossing_candle.low:
                st.param_crossing_candle = None
                st.param_crossing_candle_high = None

        return None

    # If Phase3 not active: start Phase3 either by
    # 1) UDP touch (existing rule), or
    # 2) reverse-hammer special-case trigger.
    if (
        engine.setup.options_setup_active
        and not engine.setup.upper_level_reached
        and not engine.setup.phase3_active
        and (
            (
                engine.setup.zone_upper is not None
                and candle.high >= engine.setup.zone_upper
            )
            or _reverse_hammer_phase3_trigger(engine, candle)
        )
    ):
        if engine.use_phase3:
            engine._phase3_state = phase3.init_phase3_state(use_advanced_rules=True)
            engine.setup.phase3_active = True
            engine.setup.zone_breaking_candle = candle
            _set_phase3_behaviour_refs(engine, candle)
            return None

        engine.setup.upper_level_reached = True
        return _build_buy_signal()

    return None
