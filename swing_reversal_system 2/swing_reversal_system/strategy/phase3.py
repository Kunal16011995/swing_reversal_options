#!/usr/bin/env python3
"""
Phase 3 – Decision Box advanced execution rules (v2).

New flow after Phase 3 activates (UDP touched):
  1. Wait for price to come back and touch LDP (re-touch).
  2. Find a behaviour candle (hammer + HH matching Phase 2 ODR/STR type).
     This is the "first candle" of the higher-high pattern.
  3. The "second candle" (HH candle) must cross through both LDP and UDP.
     If not in 1 candle, check up to 2 more; if takes multiple → aggregate to 15min.
  4. Classify: TBS (2nd crosses LDP+UDP+Parameter) vs TBF (only LDP+UDP).
     Parameter always from first HH candle close.
     Target: TBF from 1st candle close, TBS from 2nd candle close.
  5. Entry: candle touches/breaks parameter → next candle goes above its high.
  6. Exit at target.

Buffer: configurable points on LDP/UDP checks.
Slippage: 0.1% on entry and exit prices.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, List, Optional, Protocol, Set

from . import price_levels

logger = logging.getLogger(__name__)

BUFFER_POINTS = 0.5
# Wider tolerance only for LDP/UDP decision-box *crossing* and zone-touch gates
# (behaviour/HH spanning the band, LDP re-touch, RHBU “before UDP”).
BUFFER_ZONE_POINTS = 1.0
SLIPPAGE_PCT = 0.001  # 0.1%
MAX_HH_CANDLES = 3  # max 5min candles to wait for LDP+UDP crossing


class CandleLike(Protocol):
    """Any object with OHLC + time (e.g. Candle from swing_reversal_engine)."""
    time: datetime
    open: float
    high: float
    low: float
    close: float


def is_high_low_cross_candle(
    prev_high: float,
    prev_low: float,
    candle: CandleLike,
    *,
    require_range_expansion: bool = True,
) -> bool:
    """
    Manipulation candle (range expansion + strict outside range vs prior bar):

    1. Current bar strictly engulfs the prior bar's range:
       candle.high > prev_high and candle.low < prev_low
    2. If ``require_range_expansion`` (default): current range is large vs the prior range:
       (candle.high - candle.low) * 0.55 > (prev_high - prev_low)

    When ``require_range_expansion=False``, only (1) is required — used to flag
    strict outside-range engulfs that fail the 55% gate but must not be behaviour.
    """
    ph = float(prev_high)
    pl = float(prev_low)
    prev_range = ph - pl
    ch = float(candle.high)
    cl = float(candle.low)
    curr_range = ch - cl
    if prev_range <= 0 or curr_range <= 0:
        return False
    if not (ch > ph and cl < pl):
        return False
    if not require_range_expansion:
        return True
    return (curr_range * 0.55) > prev_range


@dataclass
class Phase3State:
    """
    State machine for new Phase 3 logic.

    Stages (in order):
      ldp_retouch_pending  → waiting for price to come back and hit LDP
      searching_behaviour  → looking for behaviour candle (hammer + HH at box)
      waiting_hh_crossing  → behaviour found, waiting for HH candle to cross LDP+UDP
      waiting_parameter    → HH confirmed, waiting for parameter touch
      waiting_rule1_high_break → (Setup2) UDP-cross candle A logged; wait for candle B with B.high > A.high
      waiting_entry_confirm → parameter touched, waiting for next candle to confirm
      done                 → signal emitted (caller resets)
    """
    # Current stage
    stage: str = "ldp_retouch_pending"

    # LDP re-touch
    ldp_retouched: bool = False
    ldp_retouch_candle_time: Optional[datetime] = None

    # Behaviour candle (1st candle of HH pattern)
    behaviour_candle: Optional[CandleLike] = None
    behaviour_candle_close: Optional[float] = None
    behaviour_candle_time: Optional[datetime] = None
    behaviour_protection_level: Optional[float] = None

    # 15-min escalation: end minute of the behaviour candle's 15-min slot
    # (e.g. 615 for the 10:00-10:15 slot). Set only when escalated to 15-min.
    bc_15min_slot_end: Optional[int] = None
    bc_15min_param_set: bool = False  # True once 1st 15-min candle param recalculated

    # HH crossing tracking
    hh_candles_checked: int = 0
    hh_candles_buffer: list = field(default_factory=list)
    # Calendar 15m HH path: last bucket (left edge) we already ran UDP check on.
    hh_last_evaluated_15m_bucket: Optional[datetime] = None
    hh_candle: Optional[CandleLike] = None  # the 2nd candle (or 15min aggregate)
    hh_candle_close: Optional[float] = None
    hh_is_15min: bool = False  # True if we aggregated to 15min

    # Setup2: behaviour_both | behaviour_15m_both | hh_both | hh_udp_param. Legacy setups may use TBS/TBF.
    signal_type: Optional[str] = None

    # Parameter / Target
    parameter_level: Optional[float] = None
    target_level: Optional[float] = None

    # Parameter crossing candle (step 5)
    param_crossing_candle: Optional[CandleLike] = None
    param_crossing_candle_high: Optional[float] = None

    # Manipulation filter (carried over from v1)
    manipulation_reset_until_low: Optional[float] = None
    # Latest manipulation bar (for logs); each new detection overwrites.
    manipulation_candle_time: Optional[datetime] = None
    manipulation_prev_candle_time: Optional[datetime] = None
    # All bar timestamps that belong to any manipulation event this Phase 3
    # (engulfing bar + engulfed previous bar). Used to skip behaviour triplets.
    manipulation_marker_times: Set[datetime] = field(default_factory=set)
    # When True: skip triplets touching manipulation_marker_times, then reject
    # the first clean behaviour candidate; cleared after that reject. Re-armed
    # on every new manipulation detection.
    skip_manipulation_triplets: bool = False
    # Setup2: run at most one manipulation evaluation per Phase 3 activation
    # (first eligible bar after activation, or bypassed entirely for RHBU path).
    manipulation_initial_check_done: bool = False
    # True once zone upper (UDP) is touched this activation (with zone buffer).
    # RHBU-only relaxations apply only while False on the RHBU-open path.
    phase3_udp_touched: bool = False
    # Global one-shot guard: after first manipulation detection in this Phase 3
    # cycle, do not run manipulation detection again.
    manipulation_detected_once: bool = False
    # Bar time (current candle) when the one-shot ``update_manipulation_at_zone`` ran
    # at Phase3 entry (Setup1); None if bypassed (RHBU path) or not yet run.
    manipulation_initial_check_candle_time: Optional[datetime] = None

    # Enable/disable
    use_advanced_rules: bool = True

    # Setup2 Rule-1: UDP-cross candle A records ref high; enter only when a later
    # candle B has high > ref (same idea as parameter high-break confirm).
    rule1_udp_cross_ref_high: Optional[float] = None

    # CASE 3: Retirement candle logic
    # True when price has dropped 25% below UDP (retirement phase active)
    retirement_phase_active: bool = False
    # The UDP level at time retirement was triggered (for reference)
    retirement_udp_at_activation: Optional[float] = None
    # The 25% threshold level (UDP × 0.75)
    retirement_threshold: Optional[float] = None
    # Lowest price reached during retirement phase
    retirement_low: Optional[float] = None
    # Candle time when retirement phase was activated
    retirement_activated_time: Optional[datetime] = None
    # The candle that crosses back above UDP after retirement
    retirement_crossing_candle: Optional[CandleLike] = None
    retirement_crossing_candle_close: Optional[float] = None
    retirement_crossing_candle_time: Optional[datetime] = None


def init_phase3_state(use_advanced_rules: bool = True) -> Phase3State:
    return Phase3State(use_advanced_rules=use_advanced_rules)


def reset_phase3_after_invalidation(state: Phase3State) -> None:
    state.stage = "ldp_retouch_pending"
    state.ldp_retouched = False
    state.behaviour_candle = None
    state.behaviour_candle_close = None
    state.behaviour_candle_time = None
    state.behaviour_protection_level = None
    state.hh_candles_checked = 0
    state.hh_candles_buffer = []
    state.hh_last_evaluated_15m_bucket = None
    state.hh_candle = None
    state.hh_candle_close = None
    state.hh_is_15min = False
    state.signal_type = None
    state.parameter_level = None
    state.target_level = None
    state.param_crossing_candle = None
    state.param_crossing_candle_high = None
    state.manipulation_reset_until_low = None
    state.manipulation_candle_time = None
    state.manipulation_prev_candle_time = None
    state.manipulation_marker_times.clear()
    state.skip_manipulation_triplets = False
    state.manipulation_initial_check_done = False
    state.manipulation_detected_once = False
    state.rule1_udp_cross_ref_high = None
    state.phase3_udp_touched = False
    state.manipulation_initial_check_candle_time = None
    # Reset retirement phase
    state.retirement_phase_active = False
    state.retirement_udp_at_activation = None
    state.retirement_threshold = None
    state.retirement_low = None
    state.retirement_activated_time = None
    state.retirement_crossing_candle = None
    state.retirement_crossing_candle_close = None
    state.retirement_crossing_candle_time = None


def _reset_behaviour_search(state: Phase3State) -> None:
    """Reset back to behaviour search (keeps ldp_retouched=True)."""
    state.stage = "searching_behaviour"
    state.behaviour_candle = None
    state.behaviour_candle_close = None
    state.behaviour_candle_time = None
    state.behaviour_protection_level = None
    state.hh_candles_checked = 0
    state.hh_candles_buffer = []
    state.hh_last_evaluated_15m_bucket = None
    state.hh_candle = None
    state.hh_candle_close = None
    state.hh_is_15min = False
    state.signal_type = None
    state.parameter_level = None
    state.target_level = None
    state.param_crossing_candle = None
    state.param_crossing_candle_high = None
    # 15m HH escalation is tied to the behaviour candle's session; do not carry
    # slot/minute-of-day across calendar days (avoids wrong skips or mixed buffers).
    state.bc_15min_slot_end = None
    state.bc_15min_param_set = False
    state.rule1_udp_cross_ref_high = None
    # Keep manipulation_candle_time so we can ignore the triplet that contains
    # the manipulation candle during the immediate next behaviour discovery.
    # Keep manipulation_prev_candle_time for the same reason.


# ---------------------------------------------------------------------------
# Manipulation filter (Setup1/3: repeatable; each hit re-arms skip + reject-next.
# Setup2: single check per activation + optional no zone — see options_phase3.)
# ---------------------------------------------------------------------------

def update_manipulation_at_zone(
    candle: CandleLike,
    zone_upper: Optional[float],
    zone_lower: Optional[float],
    prev_high: float,
    prev_low: float,
    prev_time: datetime,
    state: Phase3State,
    *,
    require_zone_overlap: bool = True,
    loose_engulf: bool = False,
) -> bool:
    if state.manipulation_detected_once:
        return False
    # If we're already in a manipulation reset, do NOT keep re-triggering
    # and do NOT keep moving the reset low. We wait for the *first*
    # manipulative candle's low to break, then resume behaviour search.
    if state.manipulation_reset_until_low is not None:
        return False
    if require_zone_overlap and (zone_upper is None or zone_lower is None):
        return False
    # Manipulative candle = engulfs previous high/low (high > prev_high AND low < prev_low).
    # Optionally must overlap the LDP–UDP band (Setup1/3); Setup2 can disable (engulf anywhere).
    if not is_high_low_cross_candle(
        prev_high,
        prev_low,
        candle,
        require_range_expansion=not loose_engulf,
    ):
        return False
    if require_zone_overlap:
        if zone_lower is None or zone_upper is None:
            return False
        at_zone = not (candle.high < zone_lower or candle.low > zone_upper)
        if not at_zone:
            return False

    state.manipulation_candle_time = candle.time
    state.manipulation_prev_candle_time = prev_time
    state.manipulation_marker_times.add(candle.time)
    state.manipulation_marker_times.add(prev_time)
    state.skip_manipulation_triplets = True
    state.manipulation_detected_once = True

    zl_log = float(zone_lower) if zone_lower is not None else float("nan")
    zu_log = float(zone_upper) if zone_upper is not None else float("nan")
    mode = "engulf + 0.55*range gate + in zone" if require_zone_overlap else "engulf + 0.55*range gate (no zone gate)"
    logger.info(
        "Phase3 manipulation candle (%s): time=%s O=%.4f H=%.4f L=%.4f C=%.4f | "
        "prev_bar time=%s H=%.4f L=%.4f | zone LDP=%.4f UDP=%.4f | cumulative_markers=%d",
        mode,
        candle.time,
        float(candle.open),
        float(candle.high),
        float(candle.low),
        float(candle.close),
        prev_time,
        float(prev_high),
        float(prev_low),
        zl_log,
        zu_log,
        len(state.manipulation_marker_times),
    )

    # Also **reset behaviour search** immediately:
    # - clear behaviour_candle / parameter / target / HH buffers
    # - keep ldp_retouched=True so that once the reset low is broken, we
    #   resume searching for a fresh behaviour candle.
    _reset_behaviour_search(state)

    return True


def is_in_manipulation_reset(candle: CandleLike, state: Phase3State) -> bool:
    return False


def clear_manipulation_reset(state: Phase3State) -> None:
    state.manipulation_reset_until_low = None


# ---------------------------------------------------------------------------
# Level calculations
# ---------------------------------------------------------------------------

def parameter_level_from_close(close: float) -> float:
    return price_levels.parameter_from_pattern_close(close)


def target_from_close(close: float) -> float:
    return price_levels.target_from_pattern_close(close)


def zone_lower_from_close(
    close: float,
    ref_date: Optional[datetime] = None,
    *,
    setup_name: Optional[str] = None,
) -> float:
    return price_levels.ldp_from_pattern_close(close, ref_date, setup_name=setup_name)


# ---------------------------------------------------------------------------
# HH crossing check
# ---------------------------------------------------------------------------

def candle_crosses_ldp_and_udp(
    candle: CandleLike,
    zone_lower: float,
    zone_upper: float,
    buffer: float = BUFFER_ZONE_POINTS,
    require_ldp: bool = True,
) -> bool:
    """
    Check if a candle crosses the decision box.

    By default we require a full box cross (LDP and UDP):
      - low <= LDP + buffer AND high >= UDP - buffer

    If require_ldp is False, only the UDP side is enforced:
      - high >= UDP - buffer
    """
    if require_ldp:
        return candle.low <= zone_lower + buffer and candle.high >= zone_upper - buffer
    return candle.high >= zone_upper - buffer


def fifteen_min_bucket_start(dt: datetime) -> datetime:
    """Left edge of the calendar 15m bucket containing dt (e.g. 9:20 -> 9:15)."""
    mins = dt.hour * 60 + dt.minute
    b = (mins // 15) * 15
    h, m = divmod(b, 60)
    return dt.replace(hour=h, minute=m, second=0, microsecond=0)


def fifteen_min_bucket_end_exclusive(bucket_start: datetime) -> datetime:
    return bucket_start + timedelta(minutes=15)


def is_close_bar_of_calendar_15m_bucket(candle_time: datetime) -> bool:
    """
    True on the last 5m bar of a calendar 15m bucket (bars at +0, +5, +10 min
    from bucket start; the final bar opens at bucket_start + 10 minutes).
    """
    bucket_start = fifteen_min_bucket_start(candle_time)
    last_segment_open = bucket_start + timedelta(minutes=10)
    return candle_time >= last_segment_open


def filter_candles_in_fifteen_min_bucket(
    option_candles: List[CandleLike],
    day,
    bucket_start: datetime,
    session_filter: Optional[Callable[[CandleLike], bool]] = None,
) -> List[CandleLike]:
    """All option bars with time in [bucket_start, bucket_start + 15min), same day."""
    end = fifteen_min_bucket_end_exclusive(bucket_start)
    out = [
        c
        for c in option_candles
        if c.time.date() == day
        and bucket_start <= c.time < end
        and (session_filter is None or session_filter(c))
    ]
    out.sort(key=lambda c: c.time)
    return out


def build_calendar_15m_bar_from_series(
    option_candles: List[CandleLike],
    day,
    bucket_start: datetime,
    session_filter: Optional[Callable[[CandleLike], bool]] = None,
) -> Optional[CandleLike]:
    """OHLC for one calendar 15m bucket from 5m history (same as pandas resample left label)."""
    bars = filter_candles_in_fifteen_min_bucket(option_candles, day, bucket_start, session_filter)
    return aggregate_to_15min(bars, bucket_start=bucket_start) if bars else None


def aggregate_to_15min(
    candles: list,
    *,
    bucket_start: Optional[datetime] = None,
) -> Optional[CandleLike]:
    """Create a virtual 15min candle from 5m bars in the same calendar bucket."""
    if not candles:
        return None

    @dataclass
    class VirtualCandle:
        time: datetime
        open: float
        high: float
        low: float
        close: float

    ts = bucket_start if bucket_start is not None else candles[0].time
    return VirtualCandle(
        time=ts,
        open=candles[0].open,
        high=max(c.high for c in candles),
        low=min(c.low for c in candles),
        close=candles[-1].close,
    )


# ---------------------------------------------------------------------------
# Slippage helpers
# ---------------------------------------------------------------------------

def apply_entry_slippage(price: float) -> float:
    """Entry slippage: buy at slightly higher price."""
    return price * (1 + SLIPPAGE_PCT)


def apply_exit_slippage(price: float) -> float:
    """Exit slippage: sell at slightly lower price."""
    return price * (1 - SLIPPAGE_PCT)


# Kept for backward compat with imports; no longer used by engine
def is_behaviour_candle(candle: CandleLike) -> bool:
    r = candle.high - candle.low
    if r <= 0:
        return False
    body = abs(candle.open - candle.close)
    body_ratio = body / r
    return body_ratio <= 0.30

def is_parameter_valid_cross_and_close_above(candle: CandleLike, parameter_level: float) -> bool:
    return candle.high >= parameter_level and candle.close > parameter_level

def is_parameter_rejection(candle: CandleLike, parameter_level: float) -> bool:
    return candle.high >= parameter_level and candle.close < parameter_level

PARAMETER_MAX_CANDLES_STRONG = 3

def candles_since(since_time: Optional[datetime], current_time: datetime, option_candles: List[CandleLike]) -> int:
    if since_time is None:
        return 0
    count = 0
    for c in option_candles:
        if c.time <= since_time:
            continue
        if c.time > current_time:
            break
        count += 1
    return count

def check_delayed_break_protection(
    pattern_type: int,
    behaviour_candle: Optional[CandleLike],
    buyer_candle_open: Optional[float],
    current_low: float,
) -> tuple[Optional[float], bool]:
    if behaviour_candle is None:
        return None, False
    if pattern_type == 1:
        is_red = behaviour_candle.close < behaviour_candle.open
        level = behaviour_candle.low if is_red else behaviour_candle.open
    else:
        level = behaviour_candle.open
    if level is None:
        return None, False
    return level, current_low >= level

# Alias kept for backward compat
def target_from_behaviour_close(behaviour_close: float) -> float:
    return target_from_close(behaviour_close)
