#!/usr/bin/env python3
"""
Swing Reversal Engine — feed-based core logic for backtest and live.

Feed futures candles and option candles; get move detection, activation, and signals.
No I/O (no pandas, no files). Same logic for historical replay and live streaming.

Backtest:
  for candle in futures_candles:
      ev = engine.feed_futures_candle(candle)
      if ev: ...  # move_detected / seller_activated / buyer_activated
  if engine.state.active_side and engine.state.selected_strike:
      for candle in option_candles:
          signal = engine.feed_option_candle(candle)
          if signal: ...  # BUY signal

Live:
  On each new 5m futures candle from your stream:
      ev = engine.feed_futures_candle(candle)
      if ev and ev.kind == "seller_activated":  # or buyer_activated
          # Start streaming option for engine.state.selected_strike, engine.state.active_side
  Optionally, on every tick/update of the current bar:
      ev = engine.evaluate_current_futures(open, high, low, close, time)
      # If ev is set, activation would trigger at this close (no state change)
  Read engine.state for: move_detected, move_direction, topmost_point, bottom_most_point,
  activation_time, selected_strike, active_side, zone_upper, zone_lower, etc.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, List, Tuple

from . import price_levels

from . import phase3
from .candle_utils import (
    is_green,
    is_red,
    body,
    lower_wick,
    infer_bar_interval,
    is_consecutive_triplet,
    is_hammer,
)
from .patterns import (
    PATTERN_SWING_IS_HAMMER,
    PATTERN_SWING_BEFORE_HAMMER,
    PATTERN_SWING_IS_STER,
    is_odr,
    is_str,
    is_ster,
)
from .market_setups import BaseSetupRules, Setup1Rules, Setup3Rules

# ---------------------------------------------------------------------------
# Pattern Type Constants for Higher High / Lower Low detection
# ---------------------------------------------------------------------------
# These describe the relationship between the swing candle and the hammer candle
# in Phase 2 pattern detection.
#
# Mapping (used for post-signal analysis):
#   PATTERN_SWING_IS_HAMMER = 1      → Swing low Open defence rally (SLODR)
#   PATTERN_SWING_BEFORE_HAMMER = 2  → Swing low Seller Trap Reversal (SLSTR)
#   PATTERN_SWING_IS_STER = 3        → Swing low Seller Exhaustion Reversal (SLER/STER)

PATTERN_SWING_IS_HAMMER = 1      # The hammer candle itself IS the swing low/high
PATTERN_SWING_BEFORE_HAMMER = 2  # The swing low/high is a candle BEFORE the hammer
PATTERN_SWING_IS_STER = 3        # The first_c is a red exhaustion candle at swing low


# ---------------------------------------------------------------------------
# Data types (shared by backtest and live)
# ---------------------------------------------------------------------------


@dataclass
class Candle:
    """OHLCV candle representation."""
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass
class SetupState:
    """Tracks the current setup state (read-only view for consumers)."""
    setup_breaker_low: Optional[float] = None  # deprecated: use phase1_protected_low/high
    setup_breaker_time: Optional[datetime] = None
    # Phase 1 option structure (updated each bar): CE → protect low; PE → protect high
    phase1_protected_low: Optional[float] = None
    phase1_protected_high: Optional[float] = None
    # Setup3: optional Phase1 low-repair workflow after late breach.
    phase1_low_repair_pending: bool = False
    phase1_low_repair_midpoint: Optional[float] = None
    phase1_low_repair_min_low: Optional[float] = None
    phase1_low_repair_anchor_candle: Optional[Candle] = None
    move_detected: bool = False
    move_direction: Optional[str] = None
    move_start_price: Optional[float] = None
    move_end_price: Optional[float] = None
    move_points: float = 0.0
    swing_time: Optional[datetime] = None  # Time of swing low (UP) or swing high (DOWN) candle
    topmost_point: Optional[float] = None
    topmost_time: Optional[datetime] = None
    topmost_candle: Optional[Candle] = None  # Highest candle (for CE strike = floor(close))
    bottom_most_point: Optional[float] = None
    bottom_most_time: Optional[datetime] = None
    bottom_most_candle: Optional[Candle] = None  # Lowest candle (for PE strike = floor(close))
    seller_activated: bool = False
    buyer_activated: bool = False
    activation_price: Optional[float] = None
    activation_time: Optional[datetime] = None
    active_side: Optional[str] = None
    selected_strike: Optional[int] = None
    selected_strike_ce: Optional[int] = None
    selected_strike_pe: Optional[int] = None
    options_setup_active: bool = False
    higher_high_first_candle: Optional[Candle] = None
    higher_high_second_candle: Optional[Candle] = None
    # Pattern type (see constants at top of file):
    #   PATTERN_SWING_IS_HAMMER (1) = hammer candle itself IS the swing low
    #   PATTERN_SWING_BEFORE_HAMMER (2) = swing low is on a candle BEFORE the hammer
    higher_high_pattern_type: Optional[int] = None
    option_swing_candle: Optional[Candle] = None  # The actual swing low candle in options (same for CE and PE)
    protected_open: Optional[float] = None
    zone_upper: Optional[float] = None
    zone_lower: Optional[float] = None
    upper_level_reached: bool = False
    setup_disallowed: bool = False
    pending_15min_close_time: Optional[datetime] = None
    # When True, pending 15m zone uses aggregate close of the 15m slot containing second_c (not feed candle).
    phase2_zone_from_second_c_15min: bool = False
    # For Phase 2 re-search after invalidation: where to start scanning for the next pattern
    phase2_search_from: Optional[datetime] = None
    # Phase 3: when UDP is touched we start Phase 3 and only BUY after Parameter + 3-candle/delayed rules
    phase3_active: bool = False
    zone_breaking_candle: Optional[Candle] = None  # candle that first touched UDP (for SLSTR protection)
    # Setup2 pre-Phase3 alternate matcher (reversal upper-wick hammer before UDP touch).
    pre_phase3_revhammer_time: Optional[datetime] = None
    pre_phase3_revhammer_high: Optional[float] = None
    pre_phase3_revhammer_close: Optional[float] = None
    # Setup2 RHBU (reverse-hammer before UDP) tracking.
    rhbu_active: bool = False
    rhbu_candle_time: Optional[datetime] = None
    rhbu_candle_high: Optional[float] = None
    # True only if Phase3 was opened by pre-UDP RHBU (not UDP touch). Used to keep
    # manipulation / standard behaviour guards when Phase3 started on UDP even if RH flag is on.
    phase3_opened_via_rhbu: bool = False
    # Setup2+: frozen option references when Phase 3 starts (UDP touch) — used to invalidate during
    # behaviour search if session day low or prior session high is broken.
    phase3_behaviour_ref_day_low: Optional[float] = None
    phase3_behaviour_ref_prev_day_high: Optional[float] = None
    # Part 8: 9:15 first-candle absorption info (for analysis / activation context)
    first_candle_55_absorption_ok: bool = False
    first_candle_direction: Optional[str] = None  # "up" (bullish) or "down" (bearish)
    first_candle_absorption_ratio: float = 0.0  # buyer/seller body vs previous opposite body
    # Futures-level structure classification (mirrors options Phase 2 pattern type):
    #   1 → ODR  (Open Defence Rally)   – swing candle IS first higher-high
    #   2 → STR  (Seller Trap Reversal) – swing BEFORE first higher-high
    structure_pattern_type: Optional[int] = None
    structure_pattern_label: Optional[str] = None  # "ODR" or "STR"
    # First leg candle time for the current futures move (ODR/STR), used for backtest diagnostics.
    first_leg_time: Optional[datetime] = None
    # Retracement arming: require an opposite-colour candle before considering 10% move activation.
    retrace_armed_for_up: bool = False   # set after first RED candle following an UP move extreme
    retrace_armed_for_down: bool = False # set after first GREEN candle following a DOWN move extreme
    # Setup1 + ``setup1_odr_str_from_first_15m_at_925``: ODR/STR wick rule on the **aggregated**
    # first calendar 15m futures bar (9:15–9:30), once the 9:25 5m exists inside that bucket.
    futures_925_15m_pattern_type: Optional[int] = None
    # Pattern timeframe origin: "5m" or "15m" (used in dual-timeframe mode)
    pattern_origin: Optional[str] = None


@dataclass
class FuturesEvent:
    """Event emitted when a futures candle is processed (for logging/alerts)."""
    kind: str  # "move_detected" | "seller_activated" | "buyer_activated"
    direction: Optional[str] = None
    move_points: Optional[float] = None
    move_start: Optional[float] = None
    move_end: Optional[float] = None
    strike: Optional[int] = None
    activation_price: Optional[float] = None
    activation_time: Optional[datetime] = None
    swing_time: Optional[datetime] = None  # Swing low (UP/CE) or swing high (DOWN/PE) candle time in futures
    extreme_time: Optional[datetime] = None  # Time when extreme (high for UP, low for DOWN) was reached
    first_leg_time: Optional[datetime] = None  # First candle of the move (can be swing candle for ODR)
    topmost_point: Optional[float] = None
    bottom_most_point: Optional[float] = None
    candle_time: Optional[datetime] = None


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class SwingReversalEngine:
    """
    Feed-based engine: you supply futures (and optionally option) candles;
    engine updates internal state and returns events/signals.

    Use in backtest: loop over historical candles, feed_futures_candle then feed_option_candle.
    Use live: on each new 5m candle from broker/stream, feed_futures_candle; read engine.state for UI/decisions.
    """

    def __init__(
        self,
        min_move_points: float = 100.0,
        use_phase3: bool = True,
        swing_lookback_candles: int = 60,
        setup_rules: Optional[BaseSetupRules] = None,
    ):
        self.rules: BaseSetupRules = setup_rules or Setup1Rules(
            min_move_points=min_move_points,
            use_phase3=use_phase3,
            swing_lookback_candles=swing_lookback_candles,
        )
        self.min_move_points = self.rules.min_move_points
        self.use_phase3 = self.rules.use_phase3
        # How many recent futures candles (session open 9:15 onward) to consider when
        # selecting the swing high/low. Reducing this (e.g. 5) makes swings
        # more "local" rather than session-extreme.
        self.swing_lookback_candles = max(5, int(self.rules.swing_lookback_candles))
        self.setup = SetupState()
        self.futures_candles: List[Candle] = []
        self.option_candles: List[Candle] = []
        self._phase3_state: Optional[phase3.Phase3State] = None
        # Setup-regime specific implementation (futures + options Phase 1/2/3).
        # This keeps the coordinator class clean and makes regime changes
        # localized to per-setup modules.
        from .setups import get_setup_impl
        self._setup_impl = get_setup_impl(self.rules)

    @property
    def state(self) -> SetupState:
        """Current setup state (read-only). Use for display and live decisions."""
        return self.setup

    def reset_setup(self) -> None:
        """Reset setup state and option buffer."""
        self.setup = SetupState()
        self.option_candles.clear()
        self._phase3_state = None

    # -----------------------------------------------------------------------
    # Pattern classification helpers (ODR / STR / STER)
    # -----------------------------------------------------------------------

    @staticmethod
    def _is_green(c: Candle) -> bool:
        return c.close > c.open

    @staticmethod
    def _is_red(c: Candle) -> bool:
        return c.close < c.open

    @staticmethod
    def _body(c: Candle) -> float:
        return abs(c.close - c.open)

    @staticmethod
    def _lower_wick(c: Candle) -> float:
        return min(c.open, c.close) - c.low

    def _is_odr(self, prev: Candle, curr: Candle, nxt: Candle, direction: str, require_hh: bool = True) -> bool:
        """
        ODR:
          1) curr is the low between adjacent candles
          2) curr is GREEN and prev is RED
          3) higher-high: nxt.high > curr.high (curr=first_c, nxt=second_c)
        """
        if direction != "up":
            return False
        # Behaviour/Phase 2 both require a hammer-shaped first candle.
        if not self._is_hammer(curr):
            return False
        if not (curr.low <= prev.low and curr.low <= nxt.low):
            return False
        if not (self._is_green(curr) and self._is_red(prev)):
            return False
        return nxt.high > curr.high if require_hh else True

    def _is_str(self, prev: Candle, curr: Candle, nxt: Candle, direction: str, require_hh: bool = True) -> bool:
        """
        STR:
          1) prev.low < curr.low  (swing low is on prev candle)
          2) curr is GREEN and prev is RED
          3) higher-high: nxt.high > curr.high (curr=first_c, nxt=second_c)
        """
        if direction != "up":
            return False
        if not self._is_hammer(curr):
            return False
        if not (prev.low < curr.low):
            return False
        if not (self._is_green(curr) and self._is_red(prev)):
            return False
        return nxt.high > curr.high if require_hh else True

    def _is_ster(self, prev: Candle, curr: Candle, nxt: Candle, direction: str, require_hh: bool = True) -> bool:
        """
        STER:
          1) curr is the low between adjacent candles
          2) curr is RED and lower wick > 2x body
          3) higher-high: nxt.high > curr.high (curr=first_c, nxt=second_c)
        """
        if direction != "up":
            return False
        if not (curr.low <= prev.low and curr.low <= nxt.low):
            return False
        if not self._is_red(curr):
            return False
        b = self._body(curr)
        if b <= 0:
            return False
        if self._lower_wick(curr) <= self.rules.ster_lower_wick_body_multiplier * b:
            return False
        return nxt.high > curr.high if require_hh else True

    def _infer_option_bar_interval(self, candles: List[Candle]) -> timedelta:
        """
        Infer the option bar interval from recent candles.
        Defaults to 5 minutes if it cannot be inferred.
        """
        if len(candles) < 2:
            return timedelta(minutes=5)
        # Use the smallest positive delta among the last ~20 candles.
        recent = candles[-20:] if len(candles) > 20 else candles
        deltas = []
        for a, b in zip(recent, recent[1:]):
            dt = b.time - a.time
            if dt.total_seconds() > 0:
                deltas.append(dt)
        if not deltas:
            return timedelta(minutes=5)
        return min(deltas)

    def _is_consecutive_triplet(self, prev: Candle, curr: Candle, nxt: Candle, interval: timedelta) -> bool:
        """True iff prev→curr and curr→nxt match the expected interval."""
        return (curr.time - prev.time) == interval and (nxt.time - curr.time) == interval

    def feed_futures_candle(self, candle: Candle) -> Optional[FuturesEvent]:
        """
        Process one completed futures candle. Updates move detection and activation.
        Returns an event if something notable happened (move_detected, seller_activated, buyer_activated).
        """
        return self._setup_impl.feed_futures_candle(self, candle)
        # NOTE: setup-specific logic is delegated to `strategy/setups/...`.
        # Old inline implementation kept below for now (unreachable).
        self.futures_candles.append(candle)
        if len(self.futures_candles) > 100:
            self.futures_candles.pop(0)

        # Detect new trading day. We keep 9:15 absorption info but no longer
        # disable the day based on a fixed gap-size rule.
        if len(self.futures_candles) >= 2:
            prev_candle = self.futures_candles[-2]
            if prev_candle.time.date() != candle.time.date():
                # New day: reset intraday setup state
                self.reset_setup()

                # Part 8: 9:15 first-candle 55% absorption — first 5m bar vs previous session bar.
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
                        if ratio >= self.rules.first_candle_absorption_ratio_threshold:
                            absorption_ok = True
                    self.setup.first_candle_55_absorption_ok = absorption_ok
                    self.setup.first_candle_direction = direction
                    self.setup.first_candle_absorption_ratio = ratio

        # Note: we intentionally do NOT disallow days based on gap size anymore.

        # Step 1: Detect move (do not return yet — check activation on same candle)
        move_detected_this_candle = None  # (direction, move_points, move_start, move_end, swing_time, extreme_time) if just detected
        if not self.setup.move_detected:
            result = self._detect_move_swing_lookback()
            if result is not None:
                direction, move_points, move_start, move_end, swing_time, extreme_time, first_leg_time = result
                self.setup.move_detected = True
                self.setup.move_direction = direction
                self.setup.move_start_price = move_start
                self.setup.move_end_price = move_end
                self.setup.move_points = move_points
                self.setup.swing_time = swing_time
                self.setup.first_leg_time = first_leg_time
                # New move: clear retrace arming flags so they must be re-armed by opposite-colour candles.
                self.setup.retrace_armed_for_up = False
                self.setup.retrace_armed_for_down = False
                if direction == "up":
                    self.setup.topmost_point = move_end
                    self.setup.topmost_time = candle.time
                    # Find the candle that made the highest high (for strike selection)
                    for c in self.futures_candles[-20:]:
                        if c.high == move_end:
                            self.setup.topmost_candle = c
                            break
                    if self.setup.topmost_candle is None:
                        self.setup.topmost_candle = candle  # Fallback to current
                    self.setup.bottom_most_point = move_start
                    self.setup.bottom_most_time = candle.time
                else:
                    self.setup.bottom_most_point = move_end
                    self.setup.bottom_most_time = candle.time
                    # Find the candle that made the lowest low (for strike selection)
                    for c in self.futures_candles[-20:]:
                        if c.low == move_end:
                            self.setup.bottom_most_candle = c
                            break
                    if self.setup.bottom_most_candle is None:
                        self.setup.bottom_most_candle = candle  # Fallback to current
                    self.setup.topmost_point = move_start
                    self.setup.topmost_time = candle.time
                move_detected_this_candle = (direction, move_points, move_start, move_end, swing_time, extreme_time, first_leg_time)

        # Step 2: Update extreme (track highest/lowest candle) and check activation.
        # Skip activation on the same candle where the move was first detected so
        # the base-breach check gets at least one candle to fire.
        if self.setup.move_detected and self.setup.active_side is None:
            # Base breach check: if a candle after the detection candle breaks
            # above the base (DOWN) or below the base (UP), invalidate and
            # let _detect_move find a new swing on the next feed.
            if move_detected_this_candle is None and self.setup.move_start_price is not None:
                base = self.setup.move_start_price
                if self.setup.move_direction == "down" and candle.high > base:
                    self.reset_setup()
                    return None
                if self.setup.move_direction == "up" and candle.low < base:
                    self.reset_setup()
                    return None

            if self.setup.move_direction == "up":
                if candle.high > (self.setup.topmost_point or 0):
                    self.setup.topmost_point = candle.high
                    self.setup.topmost_time = candle.time
                    self.setup.topmost_candle = candle  # Track the highest candle
            else:
                if candle.low < (self.setup.bottom_most_point or float("inf")):
                    self.setup.bottom_most_point = candle.low
                    self.setup.bottom_most_time = candle.time
                    self.setup.bottom_most_candle = candle  # Track the lowest candle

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
            if self.setup.move_direction == "up" and self.setup.topmost_point is not None and self.setup.move_start_price is not None:
                current_move = self.setup.topmost_point - self.setup.move_start_price
                # Arm retracement only after we see the *first* red candle after the move extreme.
                if current_move > 0:
                    if not self.setup.retrace_armed_for_up and is_red:
                        self.setup.retrace_armed_for_up = True
                    if self.setup.retrace_armed_for_up:
                        required_move = current_move * self.rules.futures_retrace_ratio
                        seller_ok = candle.low <= (self.setup.topmost_point - required_move)

            if self.setup.move_direction == "down" and self.setup.bottom_most_point is not None and self.setup.move_start_price is not None:
                current_move = self.setup.move_start_price - self.setup.bottom_most_point
                # Arm retracement only after we see the *first* green candle after the move extreme.
                if current_move > 0:
                    if not self.setup.retrace_armed_for_down and is_green:
                        self.setup.retrace_armed_for_down = True
                    if self.setup.retrace_armed_for_down:
                        required_move = current_move * self.rules.futures_retrace_ratio
                        buyer_ok = candle.high >= (self.setup.bottom_most_point + required_move)
            if seller_ok:
                self.setup.seller_activated = True
                self.setup.active_side = "CE"
                self.setup.activation_time = candle.time
                self.setup.activation_price = current_price
                # Strike = floor(close of the highest candle)
                if self.setup.topmost_candle:
                    self.setup.selected_strike_ce = int(math.floor(self.setup.topmost_candle.close / 100)) * 100
                else:
                    self.setup.selected_strike_ce = int(math.floor(current_price / 100)) * 100
                self.setup.selected_strike = self.setup.selected_strike_ce
                self.option_candles.clear()  # Start fresh for this activation’s option series
                return FuturesEvent(
                    kind="seller_activated",
                    direction="up",
                    move_points=self.setup.move_points,
                    topmost_point=self.setup.topmost_point,
                    strike=self.setup.selected_strike_ce,
                    activation_price=current_price,
                    activation_time=candle.time,
                    swing_time=self.setup.swing_time,
                    first_leg_time=self.setup.first_leg_time,
                    candle_time=candle.time,
                )
            if buyer_ok:
                self.setup.buyer_activated = True
                self.setup.active_side = "PE"
                self.setup.activation_time = candle.time
                self.setup.activation_price = current_price
                # Strike (PE) = ceil(close of the lowest candle / 100) * 100
                if self.setup.bottom_most_candle:
                    self.setup.selected_strike_pe = int(math.ceil(self.setup.bottom_most_candle.close / 100)) * 100
                else:
                    self.setup.selected_strike_pe = int(math.ceil(current_price / 100)) * 100
                self.setup.selected_strike = self.setup.selected_strike_pe
                self.option_candles.clear()  # Start fresh for this activation’s option series
                return FuturesEvent(
                    kind="buyer_activated",
                    direction="down",
                    move_points=self.setup.move_points,
                    bottom_most_point=self.setup.bottom_most_point,
                    strike=self.setup.selected_strike_pe,
                    activation_price=current_price,
                    activation_time=candle.time,
                    swing_time=self.setup.swing_time,
                    first_leg_time=self.setup.first_leg_time,
                    candle_time=candle.time,
                )
        return None

    def evaluate_current_futures(
        self,
        open_price: float,
        high: float,
        low: float,
        close: float,
        time: datetime,
    ) -> Optional[FuturesEvent]:
        """
        Evaluate activation on the current (incomplete) bar. Does not alter engine state.
        Use in live: when you have current bar OHLC, call this to see if activation would trigger at this close.
        Returns same event shape as feed_futures_candle if activation would occur at this close; else None.
        """
        # If this day is disallowed due to a large gap, skip evaluation.
        if self.setup.setup_disallowed:
            return None

        if isinstance(self.rules, Setup3Rules):
            return self._evaluate_current_futures_setup3(open_price, high, low, close, time)

        if not self.setup.move_detected or self.setup.active_side is not None:
            return None
        # Use current bar's high/low for extreme update
        topmost = self.setup.topmost_point or 0.0
        bottom_most = self.setup.bottom_most_point if self.setup.bottom_most_point is not None else float("inf")
        if self.setup.move_direction == "up":
            topmost = max(topmost, high)
        else:
            bottom_most = min(bottom_most, low)

        # Retracement required to activate: 10% of the move *so far*
        seller_ok = False
        buyer_ok = False
        if (
            self.setup.move_direction == "up"
            and topmost > 0
            and self.setup.move_start_price is not None
        ):
            current_move = topmost - self.setup.move_start_price
            if current_move > 0:
                required_move = current_move * self.rules.futures_retrace_ratio
                # Mirror feed_futures_candle: use LOW for trigger on UP move.
                seller_ok = low <= (topmost - required_move)

        if (
            self.setup.move_direction == "down"
            and bottom_most != float("inf")
            and self.setup.move_start_price is not None
        ):
            current_move = self.setup.move_start_price - bottom_most
            if current_move > 0:
                required_move = current_move * self.rules.futures_retrace_ratio
                # Mirror feed_futures_candle: use HIGH for trigger on DOWN move.
                buyer_ok = high >= (bottom_most + required_move)
        if seller_ok:
            strike = int(math.floor(close / 100)) * 100
            return FuturesEvent(
                kind="seller_activated",
                direction="up",
                move_points=self.setup.move_points,
                topmost_point=topmost,
                strike=strike,
                activation_price=close,
                activation_time=time,
                swing_time=self.setup.swing_time,
                first_leg_time=self.setup.first_leg_time,
                candle_time=time,
            )
        if buyer_ok:
            # PE: ceil to nearest 100
            strike = int(math.ceil(close / 100)) * 100
            return FuturesEvent(
                kind="buyer_activated",
                direction="down",
                move_points=self.setup.move_points,
                bottom_most_point=bottom_most,
                strike=strike,
                activation_price=close,
                activation_time=time,
                swing_time=self.setup.swing_time,
                first_leg_time=self.setup.first_leg_time,
                candle_time=time,
            )
        return None

    def _evaluate_current_futures_setup3(
        self,
        open_price: float,
        high: float,
        low: float,
        close: float,
        time: datetime,
    ) -> Optional[FuturesEvent]:
        """
        Setup3: same-day immediate activation preview — no retracement.
        Only applies after the last *completed* bar (time must be after last fed candle).
        """
        if not self.setup.move_detected or self.setup.active_side is not None:
            return None
        if self.futures_candles and time <= self.futures_candles[-1].time:
            return None
        if self.setup.move_direction == "up" and self.setup.bottom_most_candle is not None:
            strike = int(math.floor(self.setup.bottom_most_candle.close / 100)) * 100
            return FuturesEvent(
                kind="seller_activated",
                direction="up",
                move_points=self.setup.move_points,
                topmost_point=self.setup.topmost_point,
                strike=strike,
                activation_price=close,
                activation_time=time,
                swing_time=self.setup.swing_time,
                first_leg_time=self.setup.first_leg_time,
                candle_time=time,
            )
        if self.setup.move_direction == "down" and self.setup.topmost_candle is not None:
            strike = int(math.ceil(self.setup.topmost_candle.close / 100)) * 100
            return FuturesEvent(
                kind="buyer_activated",
                direction="down",
                move_points=self.setup.move_points,
                bottom_most_point=self.setup.bottom_most_point,
                strike=strike,
                activation_price=close,
                activation_time=time,
                swing_time=self.setup.swing_time,
                first_leg_time=self.setup.first_leg_time,
                candle_time=time,
            )
        return None

    def feed_option_candle(self, candle: Candle, option_candles: List[Candle]) -> Optional[dict]:
        """
        Process one option candle (for the active strike).

        - Phase 1 (Setup 1): day-low protection is anchored from `swing_time`
          where the initial futures move started, NOT from activation time.
        - Phase 2 (Setup 2): higher-high detection (same for CE and PE, since we're
          buying options in both cases) also looks from `swing_time`.

        Returns signal dict when setup is complete (upper level reached); None otherwise.
        Can trigger Phase 1 breach → reset_setup() is called; caller should check state after.
        """
        return self._setup_impl.feed_option_candle(self, candle, option_candles)
        # NOTE: setup-specific logic is delegated to `strategy/setups/...`.
        # Old inline implementation kept below for now (unreachable).
        # We must at least know which side/strike we are analysing, and where the swing started.
        if self.setup.active_side is None or self.setup.swing_time is None:
            return None
        # Ignore option candles that occurred strictly before the futures swing time.
        # We include the candle at swing_time so triplet rules can classify a pattern
        # starting from that swing candle (e.g. 09:20-09:25-09:30).
        if candle.time < self.setup.swing_time:
            return None

        option_candles.append(candle)
        self.option_candles = option_candles
        if len(self.option_candles) > 100:
            self.option_candles.pop(0)

        # Phase 1: day-low protection in options.
        # - If not yet set, we set `setup_breaker_low` to the *day's low so far* in option prices
        #   for this strike (min low of all option candles for this calendar date).
        # - Once set, we NEVER change it again (can carry across multiple days).
        # Match options_strategy: set setup_breaker_low only when Phase 2 is activated (below),
        # so we do not breach Phase 1 before we have found a Phase 2 pattern.

        # Phase 1 breach: day low broken → full reset. Until then we keep the setup and keep searching for Phase 2.
        if self.setup.setup_breaker_low is not None and candle.low < self.setup.setup_breaker_low:
            self.reset_setup()
            return None

        if self.setup.options_setup_active and self.setup.pending_15min_close_time is not None:
            if candle.time >= self.setup.pending_15min_close_time:
                zone_ref = candle.close
                ref_date = candle.time
                self.setup.zone_upper = price_levels.udp_from_pattern_close(
                    zone_ref, ref_date, setup_name=self.rules.name
                )
                self.setup.zone_lower = price_levels.ldp_from_pattern_close(
                    zone_ref, ref_date, setup_name=self.rules.name
                )
                self.setup.pending_15min_close_time = None

        if not self.setup.options_setup_active:
            # Phase 2: Keep searching for (hammer + higher high) as long as Phase 1 is not broken.
            # We look from `phase2_search_from` (initially swing_time). When a pattern is invalidated
            # (protected broken), we advance `phase2_search_from` and keep searching; we only stop when
            # Phase 1 (day low) is broken above.
            if self.setup.phase2_search_from is None:
                # Triplet-based patterns require the bar immediately before the swing_time
                # to be available as `prev` (e.g. 10:50–10:55–11:00 when swing_time is 10:55).
                # Start Phase-2 scan from one bar before swing_time.
                interval = self._infer_option_bar_interval(self.option_candles)
                self.setup.phase2_search_from = self.setup.swing_time - interval

            result = self._detect_option_move()
            if result is not None:
                first_c, second_c, pattern_type, swing_candle = result
                if not self._is_hammer(first_c):
                    return None
                
                # Determine protected level for immediate validation.
                # - ODR: always protect LOW of first_c (per strategy)
                # - STR: protect OPEN of first_c (per existing logic)
                # - STER: protect LOW of first_c (red exhaustion candle)
                if pattern_type == PATTERN_SWING_IS_HAMMER:
                    protected_level = first_c.low
                elif pattern_type == PATTERN_SWING_BEFORE_HAMMER:
                    protected_level = first_c.open
                else:
                    protected_level = first_c.low
                
                # Check if second candle (higher high) breaks the protected level
                # If it does, reject this pattern and skip past it so we can try the next pair
                if second_c.low < protected_level - self.rules.protected_breach_offset:
                    self.setup.phase2_search_from = second_c.time
                    return None  # Pattern invalid - protected broken immediately; search from next candle
                
                # Pattern is valid - activate Phase 2
                self.setup.higher_high_first_candle = first_c
                self.setup.higher_high_second_candle = second_c
                # 1=ODR, 2=STR, 3=STER
                self.setup.higher_high_pattern_type = pattern_type
                self.setup.option_swing_candle = swing_candle       # The actual swing low/high candle
                # Futures structure classification mirrored from options pattern:
                # pattern_type 1 → ODR (Open Defence Rally)
                # pattern_type 2 → STR (Seller Trap Reversal)
                self.setup.structure_pattern_type = pattern_type
                if pattern_type == PATTERN_SWING_IS_HAMMER:
                    self.setup.structure_pattern_label = "ODR"
                elif pattern_type == PATTERN_SWING_BEFORE_HAMMER:
                    self.setup.structure_pattern_label = "STR"
                else:
                    self.setup.structure_pattern_label = "STER"
                self.setup.options_setup_active = True
                self.setup.upper_level_reached = False
                # Protection:
                # - For ODR, always protect the LOW of first_c (regardless of colour)
                # - For STR/STER, keep existing behaviour (GREEN → open, RED → low)
                if pattern_type == PATTERN_SWING_IS_HAMMER:
                    self.setup.protected_open = first_c.low
                else:
                    is_red = first_c.close < first_c.open
                    self.setup.protected_open = first_c.low if is_red else first_c.open
                if self.setup.setup_breaker_low is None:
                    day = candle.time.date()
                    day_lows = [c.low for c in self.option_candles if c.time.date() == day]
                    if day_lows:
                        self.setup.setup_breaker_low = min(day_lows)

                # Zone: if previous candle is big red and we haven't recovered 55%, use 15min close (CE and PE)
                if self._use_15min_zone_for_higher_high(first_c):
                    self.setup.pending_15min_close_time = self._get_15min_close_time(first_c.time)
                    self.setup.zone_upper = None
                    self.setup.zone_lower = None
                else:
                    self.setup.pending_15min_close_time = None
                    zone_ref = first_c.close
                    ref_date = first_c.time
                    self.setup.zone_upper = price_levels.udp_from_pattern_close(
                        zone_ref, ref_date, setup_name=self.rules.name
                    )
                    self.setup.zone_lower = price_levels.ldp_from_pattern_close(
                        zone_ref, ref_date, setup_name=self.rules.name
                    )

        if self.setup.options_setup_active and self.setup.protected_open is not None:
            if candle.low < self.setup.protected_open - self.rules.protected_breach_offset:
                if not self.setup.upper_level_reached:
                    # Phase 2 invalidated (protected broken). Clear Phase 2 and Phase 3.
                    self.setup.options_setup_active = False
                    self.setup.higher_high_first_candle = None
                    self.setup.higher_high_second_candle = None
                    self.setup.higher_high_pattern_type = None
                    self.setup.option_swing_candle = None
                    self.setup.protected_open = None
                    self.setup.zone_upper = None
                    self.setup.zone_lower = None
                    self.setup.upper_level_reached = False
                    self.setup.pending_15min_close_time = None
                    self.setup.phase2_search_from = candle.time
                    self.setup.phase3_active = False
                    self.setup.zone_breaking_candle = None
                    self._phase3_state = None
                    return None

            # ---- Phase 3 (v2): LDP re-touch → behaviour candle → HH crossing → TBS/TBF → entry ----
            def _build_buy_signal(phase3_metrics: Optional[dict] = None) -> dict:
                pattern_type = self.setup.higher_high_pattern_type
                if pattern_type == PATTERN_SWING_BEFORE_HAMMER:
                    pattern_label = "SLSTR"
                    pattern_name = "Swing low Seller Trap Reversal"
                elif pattern_type == PATTERN_SWING_IS_STER:
                    pattern_label = "SLSTER"
                    pattern_name = "Swing low Seller Exhaustion Reversal"
                else:
                    pattern_label = "SLODR"
                    pattern_name = "Swing low Open defence rally"
                bc = self._phase3_state.behaviour_candle if self._phase3_state else None
                signal = {
                    "signal": "BUY",
                    "active_side": self.setup.active_side,
                    "strike": self.setup.selected_strike,
                    "strike_ce": self.setup.selected_strike_ce,
                    "strike_pe": self.setup.selected_strike_pe,
                    "entry_time": candle.time,
                    "entry_price": candle.close,
                    "protected_open": self.setup.protected_open,
                    "zone_lower": self.setup.zone_lower,
                    "zone_upper": self.setup.zone_upper,
                    "setup_breaker_low": self.setup.setup_breaker_low,
                    "higher_high_pattern_type": pattern_type,
                    "higher_high_pattern_label": pattern_label,
                    "higher_high_pattern_name": pattern_name,
                    "option_swing_candle_time": self.setup.option_swing_candle.time if self.setup.option_swing_candle else None,
                    "option_swing_candle_low": self.setup.option_swing_candle.low if self.setup.option_swing_candle else None,
                    "option_swing_candle_high": self.setup.option_swing_candle.high if self.setup.option_swing_candle else None,
                    "hammer_candle_time": self.setup.higher_high_first_candle.time if self.setup.higher_high_first_candle else None,
                    "hammer_candle_ohlc": (
                        self.setup.higher_high_first_candle.open,
                        self.setup.higher_high_first_candle.high,
                        self.setup.higher_high_first_candle.low,
                        self.setup.higher_high_first_candle.close,
                    ) if self.setup.higher_high_first_candle else None,
                    "behaviour_candle_time": bc.time if bc else None,
                    "behaviour_candle_close": bc.close if bc else None,
                }
                if phase3_metrics:
                    signal.update(phase3_metrics)
                return signal

            if self.setup.phase3_active and self._phase3_state is not None:
                st = self._phase3_state
                zu = self.setup.zone_upper
                zl = self.setup.zone_lower
                buf = self.rules.phase3_buffer_points
                zbuf = float(getattr(self.rules, "phase3_zone_buffer_points", phase3.BUFFER_ZONE_POINTS))
                prev = self._prev_candle_to(candle)

                # Manipulation filter (unchanged)
                if prev is not None:
                    phase3.update_manipulation_at_zone(
                        candle, zu, zl, prev.high, prev.low, prev.time, st,
                    )
                if phase3.is_in_manipulation_reset(candle, st):
                    return None

                # ── Stage 1: Wait for LDP re-touch ──
                if st.stage == "ldp_retouch_pending":
                    if zl is not None and candle.low <= zl + zbuf:
                        st.ldp_retouched = True
                        st.stage = "searching_behaviour"
                    return None

                # ── Stage 2: Search for behaviour candle ──
                if st.stage == "searching_behaviour" and prev is not None and zu is not None and zl is not None:
                    not_above_udp = prev.low <= zu + zbuf
                    if not not_above_udp:
                        return None

                    prev_prev = self._prev_candle_to(prev)
                    if prev_prev is None:
                        return None
                    # Behaviour triplet must also be consecutive bars.
                    interval = self._infer_option_bar_interval(self.option_candles)
                    if not self._is_consecutive_triplet(prev_prev, prev, candle, interval):
                        return None

                    # Behaviour candle must follow the same ODR/STR/STER pattern rules
                    # as Phase 2 (options always evaluated with direction="up").
                    p2_type = self.setup.higher_high_pattern_type or PATTERN_SWING_IS_HAMMER

                    bc_matches = False
                    # For behaviour, we **do not** require the higher-high condition;
                    # we only enforce the structural + colour + hammer rules (ODR/STR/STER).
                    if p2_type == PATTERN_SWING_IS_HAMMER:
                        bc_matches = self._is_odr(prev_prev, prev, candle, "up", require_hh=False)
                    elif p2_type == PATTERN_SWING_BEFORE_HAMMER:
                        bc_matches = self._is_str(prev_prev, prev, candle, "up", require_hh=False)
                    else:
                        bc_matches = self._is_ster(prev_prev, prev, candle, "up", require_hh=False)

                    if bc_matches:
                        # For ODR/STER, prev is the swing candle; for STR, swing is prev_prev.
                        bc_is_odr = p2_type == PATTERN_SWING_IS_HAMMER
                        if bc_is_odr:
                            # Behaviour ODR must still be entirely below UDP,
                            # but *protection* is always the swing low, matching
                            # the global ODR rule (protect low irrespective of colour).
                            if prev.high >= zu:
                                return None
                            protection = prev.low
                        else:
                            protection = prev.open
                        # New constraint: behaviour candle must close BELOW UDP.
                        if prev.close >= zu - zbuf:
                            return None
                        if candle.low >= protection:
                            st.behaviour_candle = prev
                            st.behaviour_candle_close = prev.close
                            st.behaviour_candle_time = prev.time
                            st.behaviour_protection_level = protection
                            st.parameter_level = phase3.parameter_level_from_close(prev.close)
                            if candle.high >= zu - zbuf:
                                # Immediate 5m HH path: classify TBS/TBF on this candle,
                                # then start unified waiting_parameter entry logic.
                                st.hh_candles_checked = 1
                                st.hh_candles_buffer = [candle]
                                st.hh_candle = candle
                                st.hh_candle_close = candle.close
                                st.hh_is_15min = False
                                pl = st.parameter_level
                                if pl is not None and candle.high >= pl - buf:
                                    st.signal_type = "TBS"
                                    st.target_level = phase3.target_from_close(candle.close)
                                else:
                                    st.signal_type = "TBF"
                                    st.target_level = phase3.target_from_close(st.behaviour_candle_close)
                                st.stage = "waiting_parameter"
                            else:
                                # First HH candle doesn't cross → escalate to 15-min.
                                # Record the slot boundary; parameter will be
                                # recalculated once the full 15-min candle is available.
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

                # ── Stage 2b: If behaviour candle locked, verify protection ──
                if st.stage == "waiting_hh_crossing" and st.behaviour_candle is not None:
                    if st.behaviour_protection_level is not None and candle.low < st.behaviour_protection_level:
                        phase3._reset_behaviour_search(st)
                        return None

                # ── Stage 3: 15-min escalation – build two proper 15-min candles ──
                # 1st 15-min candle = behaviour candle's complete slot.
                # 2nd 15-min candle = the next 15-min slot (3 × 5-min candles).
                # Parameter is recalculated from the 1st 15-min candle close.
                if st.stage == "waiting_hh_crossing" and zu is not None:
                    if st.behaviour_candle is not None and candle.time.date() != st.behaviour_candle.time.date():
                        phase3._reset_behaviour_search(st)
                        return None

                    slot_end = st.bc_15min_slot_end
                    candle_min = candle.time.hour * 60 + candle.time.minute

                    # Candle still inside the 1st 15-min slot → skip for HH (same day only)
                    if (
                        slot_end is not None
                        and st.behaviour_candle is not None
                        and candle.time.date() == st.behaviour_candle.time.date()
                        and candle_min < slot_end
                    ):
                        return None

                    # First candle at or past the slot boundary → build the
                    # complete 1st 15-min candle and recalculate parameter.
                    if not st.bc_15min_param_set:
                        bc_15 = self._build_15min_candle_for(st.behaviour_candle.time)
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
                        self.option_candles,
                        st.behaviour_candle.time.date(),
                        bucket_start,
                        session_filter=None,
                    )
                    if hh_15 is not None and hh_15.high >= zu - zbuf:
                        st.hh_candle = hh_15
                        st.hh_candle_close = hh_15.close
                        st.hh_is_15min = True
                        pl = st.parameter_level
                        if pl is not None and hh_15.high >= pl - buf:
                            st.signal_type = "TBS"
                            st.target_level = phase3.target_from_close(hh_15.close)
                        else:
                            st.signal_type = "TBF"
                            st.target_level = phase3.target_from_close(st.behaviour_candle_close)
                        st.stage = "waiting_parameter"
                    else:
                        phase3._reset_behaviour_search(st)
                        return None

                # ── Stages 5 & 6: Parameter touch → next-bar high break entry ──
                if st.stage == "waiting_parameter":
                    pl = st.parameter_level
                    if pl is None:
                        return None

                    # Step A: first close above Parameter – mark as crossing candle.
                    if st.param_crossing_candle is None:
                        if candle.close > pl:
                            st.param_crossing_candle = candle
                            st.param_crossing_candle_high = candle.high
                        return None

                    # Step B: once we have a crossing candle, wait for next candle
                    # to break its high – confirmed entry.
                    pch = st.param_crossing_candle_high
                    if pch is not None and candle.high > pch:
                        entry_price = phase3.apply_entry_slippage(candle.open)
                        target = st.target_level

                        if target is None:
                            # Cannot trade without a target – reset crossing state.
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
                        self.setup.upper_level_reached = True
                        self.setup.phase3_active = False
                        self.setup.zone_breaking_candle = None
                        self._phase3_state = None
                        return _build_buy_signal(phase3_metrics)

                    # If current candle invalidates the crossing candle (deep pullback),
                    # forget it and wait for a new close > Parameter.
                    if candle.low < st.param_crossing_candle.low:
                        st.param_crossing_candle = None
                        st.param_crossing_candle_high = None

                return None

            if (
                self.setup.zone_upper is not None
                and not self.setup.upper_level_reached
                and candle.high >= self.setup.zone_upper
                and not self.setup.phase3_active
            ):
                if self.use_phase3:
                    self._phase3_state = phase3.init_phase3_state(use_advanced_rules=True)
                    self.setup.phase3_active = True
                    self.setup.zone_breaking_candle = candle
                    return None
                self.setup.upper_level_reached = True
                return _build_buy_signal()
        return None

    def _candles_from_920_today(self) -> List[Candle]:
        """Candles from the session open (9:15) through now, capped by ``swing_lookback_candles``.

        Name kept for callers; the window **includes** the 9:15 bar so swing_time can be 9:15
        when that bar prints the local high/low in the lookback."""
        if not self.futures_candles:
            return []
        last = self.futures_candles[-1]
        day = last.time.date()
        from_open = [
            c for c in self.futures_candles
            if c.time.date() == day
            and (c.time.hour > 9 or (c.time.hour == 9 and c.time.minute >= 15))
        ]
        n = self.swing_lookback_candles
        return from_open[-n:] if len(from_open) > n else from_open

    def _candles_from_915_today(self) -> List[Candle]:
        """Candles from 9:15 (first candle) of the current day up to now, max 60.
        For longer reference windows; swing lookback uses ``_candles_from_920_today`` (also 9:15+)."""
        if not self.futures_candles:
            return []
        last = self.futures_candles[-1]
        day = last.time.date()
        from_915 = [
            c for c in self.futures_candles
            if c.time.date() == day
            and (c.time.hour > 9 or (c.time.hour == 9 and c.time.minute >= 15))
        ]
        return from_915[-60:] if len(from_915) > 60 else from_915

    def _first_candle_low_high_today(self) -> Optional[Tuple[float, float]]:
        """If the first candle of the day (9:15) exists, return (low, high). Else None."""
        if not self.futures_candles:
            return None
        last = self.futures_candles[-1]
        day = last.time.date()
        for c in self.futures_candles:
            if c.time.date() == day and c.time.hour == 9 and c.time.minute == 15:
                return (c.low, c.high)
        return None

    def _detect_move_swing_lookback(self) -> Optional[Tuple[str, float, float, float, datetime, datetime, datetime]]:
        """
        **Setup 1 / 3 — swing high / swing low (local lookback, not full session day extreme).**

        Anchors are the **highest high** and **lowest low** within the last
        ``swing_lookback_candles`` bars from **9:15** (session open) onward today — local
        swing structure (not full-session extreme unless that bar sits in the window).

        Returns (direction, move_points, base, extreme, swing_time, extreme_time, first_leg_time).

        **9:15:** The first 5m bar is included; swing_time may be 09:15 when it is the swing high/low
        bar in the lookback.
        **Legacy special case:** We still read 9:15's (low, high) for edge checks when the lookback
        slice does not start at 9:15 (e.g. thin history).

        ODR: Move is from swing HIGH (down) / swing LOW (up), not from open.
        When both DOWN and UP moves are valid, returns the one with the **later** swing_time.

        Candle **colour** (green/red) is **not** used; only structure (lower-low / higher-high,
        swing boundary, protection) applies.

        When ``rules.setup1_futures_require_higher_high_leg`` is False (Setup1 default), the
        futures **higher-high / lower-low** step on the bar after the swing is skipped: the move
        is measured from the swing extreme to the best opposite extreme in the rest of the
        lookback (ODR-style leg only).
        """
        recent = self._candles_from_920_today()
        n = len(recent)
        if n == 0:
            return None
        # 9:15 special case: use 9:15's (low, high) to disqualify a 9:20 swing when 9:15 is more extreme
        first_candle = self._first_candle_low_high_today()
        if first_candle is None and recent:
            first_candle = (recent[0].low, recent[0].high)
        down_result: Optional[Tuple[str, float, float, float, datetime, datetime, datetime]] = None
        up_result: Optional[Tuple[str, float, float, float, datetime, datetime, datetime]] = None
        # Setup1: optional — skip the “next bar must make higher high / lower low” leg scan.
        require_leg = getattr(self.rules, "setup1_futures_require_higher_high_leg", True)

        # --- DOWN: Start from swing high (highest point) ---
        highest_idx = 0
        highest_high = recent[0].high
        for i in range(1, n):
            if recent[i].high >= highest_high:
                highest_high = recent[i].high
                highest_idx = i

        if any(recent[k].high > highest_high for k in range(highest_idx + 1, n)):
            pass
        elif highest_idx == 0 and first_candle is not None and first_candle[1] > highest_high:
            pass  # Off-window 9:15 higher than lookback[0] high (rare); reject stale candidate
        else:
            swing_time = recent[highest_idx].time
            swing_high = recent[highest_idx].high
            first_c = recent[highest_idx]
            if require_leg:
                for j in range(highest_idx, n - 1):
                    first_c, second_c = recent[j], recent[j + 1]
                    # Require a lower-low sequence to even consider this pair.
                    if second_c.low >= first_c.low:
                        continue
                    is_odr = (j == highest_idx)
                    # STR: first candle's high must not break the swing high (no colour filter).
                    if not is_odr:
                        if first_c.high > swing_high:
                            continue
                    # For ODR (swing candle itself), base is swing high.
                    # For STR, base is the open of the first leg candle after the swing.
                    base = swing_high if is_odr else first_c.open
                    low_extreme = first_c.low
                    extreme_idx = j
                    for k in range(j + 1, n):
                        if recent[k].low <= low_extreme:
                            low_extreme = recent[k].low
                            extreme_idx = k
                    move_down = base - low_extreme
                    if move_down < self.min_move_points:
                        continue
                    # Protection rules for DOWN moves:
                    # - ODR: swing (first_c) high must be >= all subsequent highs
                    # - STR: first leg HIGH must be >= all subsequent highs
                    if is_odr:
                        protection_valid = all(
                            first_c.high >= c.high for c in recent[j : n]
                        )
                    else:
                        protection_valid = all(
                            first_c.high >= c.high for c in recent[j + 1 : n]
                        )
                    if protection_valid:
                        extreme_time = recent[extreme_idx].time
                        first_leg_time = first_c.time
                        down_result = ("down", move_down, base, low_extreme, swing_time, extreme_time, first_leg_time)
                        break
            else:
                # ODR-only leg: swing high → lowest low from swing bar through end of lookback.
                seg = recent[highest_idx:n]
                extreme_idx_rel = min(range(len(seg)), key=lambda ri: seg[ri].low)
                low_extreme = seg[extreme_idx_rel].low
                extreme_idx = highest_idx + extreme_idx_rel
                base = swing_high
                move_down = base - low_extreme
                if move_down >= self.min_move_points:
                    protection_valid = all(
                        first_c.high >= c.high for c in recent[highest_idx:n]
                    )
                    if protection_valid:
                        extreme_time = recent[extreme_idx].time
                        first_leg_time = (
                            recent[highest_idx + 1].time if highest_idx + 1 < n else first_c.time
                        )
                        down_result = (
                            "down",
                            move_down,
                            base,
                            low_extreme,
                            swing_time,
                            extreme_time,
                            first_leg_time,
                        )

        # --- UP: Start from swing low ---
        lowest_idx = 0
        lowest_low = recent[0].low
        for i in range(1, n):
            if recent[i].low <= lowest_low:
                lowest_low = recent[i].low
                lowest_idx = i

        if any(recent[k].low < lowest_low for k in range(lowest_idx + 1, n)):
            pass
        elif lowest_idx == 0 and first_candle is not None and first_candle[0] < lowest_low:
            pass  # Off-window 9:15 lower than lookback[0] low (rare); reject stale candidate
        else:
            swing_time = recent[lowest_idx].time
            swing_low = recent[lowest_idx].low
            first_c = recent[lowest_idx]
            if require_leg:
                for j in range(lowest_idx, n - 1):
                    first_c, second_c = recent[j], recent[j + 1]
                    # Require a higher-high sequence to even consider this pair.
                    if second_c.high < first_c.high:
                        continue
                    is_odr = (j == lowest_idx)
                    # STR: first candle's low must not break the swing low (no colour filter).
                    if not is_odr:
                        if first_c.low < swing_low:
                            continue
                    # For ODR (swing candle itself), base is swing low.
                    # For STR, base is the open of the first leg candle after the swing.
                    base = swing_low if is_odr else first_c.open
                    high_extreme = first_c.high
                    extreme_idx = j
                    for k in range(j + 1, n):
                        if recent[k].high >= high_extreme:
                            high_extreme = recent[k].high
                            extreme_idx = k
                    move_up = high_extreme - base
                    if move_up < self.min_move_points:
                        continue
                    # Protection rules for UP moves:
                    # - ODR: swing (first_c) low must be <= all subsequent lows
                    # - STR: first leg LOW must be <= all subsequent lows
                    if is_odr:
                        protection_valid = all(
                            first_c.low <= c.low for c in recent[j : n]
                        )
                    else:
                        protection_valid = all(
                            first_c.low <= c.low for c in recent[j + 1 : n]
                        )
                    if protection_valid:
                        extreme_time = recent[extreme_idx].time
                        first_leg_time = first_c.time
                        up_result = ("up", move_up, base, high_extreme, swing_time, extreme_time, first_leg_time)
                        break
            else:
                # ODR-only leg: swing low → highest high from swing bar through end of lookback.
                seg = recent[lowest_idx:n]
                extreme_idx_rel = max(range(len(seg)), key=lambda ri: seg[ri].high)
                high_extreme = seg[extreme_idx_rel].high
                extreme_idx = lowest_idx + extreme_idx_rel
                base = swing_low
                move_up = high_extreme - base
                if move_up >= self.min_move_points:
                    protection_valid = all(
                        first_c.low <= c.low for c in recent[lowest_idx:n]
                    )
                    if protection_valid:
                        extreme_time = recent[extreme_idx].time
                        first_leg_time = (
                            recent[lowest_idx + 1].time if lowest_idx + 1 < n else first_c.time
                        )
                        up_result = (
                            "up",
                            move_up,
                            base,
                            high_extreme,
                            swing_time,
                            extreme_time,
                            first_leg_time,
                        )

        # Prefer the move with the later swing time (more recent structure)
        if down_result and up_result:
            down_swing = down_result[4]
            up_swing = up_result[4]
            return down_result if down_swing >= up_swing else up_result
        return down_result or up_result

    def _detect_move_day_session_extreme(self) -> Optional[Tuple[str, float, float, float, datetime, datetime, datetime]]:
        """
        **Setup 2 — session day high / day low as move anchors (9:15+).**

        DOWN moves anchor on the candle that printed the **session's highest high so far**
        (day high to current bar). UP moves anchor on the candle that printed the **session's
        lowest low so far** (day low to current bar). Same ODR/STR-style legs as swing lookback
        (structure only; **no** candle colour filter), but extremes are **global for the day** in
        ``futures_candles``, not a short lookback window.

        Returns the same tuple shape as ``_detect_move_swing_lookback``.
        """
        if not self.futures_candles:
            return None

        last = self.futures_candles[-1]
        day = last.time.date()
        recent = [
            c
            for c in self.futures_candles
            if c.time.date() == day
            and (c.time.hour > 9 or (c.time.hour == 9 and c.time.minute >= 15))
        ]
        n = len(recent)
        if n < 5:
            return None

        down_result = None
        up_result = None

        # DOWN move from session day-high candle.
        highest_idx = 0
        highest_high = recent[0].high
        for i in range(1, n):
            if recent[i].high >= highest_high:
                highest_high = recent[i].high
                highest_idx = i

        swing_time = recent[highest_idx].time
        swing_high = recent[highest_idx].high
        for j in range(highest_idx, n - 1):
            first_c, second_c = recent[j], recent[j + 1]
            if second_c.low >= first_c.low:
                continue

            is_odr = j == highest_idx
            if not is_odr:
                if first_c.high > swing_high:
                    continue

            base = swing_high if is_odr else first_c.open
            low_extreme = first_c.low
            extreme_idx = j
            for k in range(j + 1, n):
                if recent[k].low <= low_extreme:
                    low_extreme = recent[k].low
                    extreme_idx = k

            move_down = base - low_extreme
            if move_down < self.min_move_points:
                continue

            if is_odr:
                protection_valid = all(first_c.high >= c.high for c in recent[j:n])
            else:
                protection_valid = all(first_c.high >= c.high for c in recent[j + 1 : n])

            if protection_valid:
                extreme_time = recent[extreme_idx].time
                first_leg_time = first_c.time
                down_result = ("down", move_down, base, low_extreme, swing_time, extreme_time, first_leg_time)
                break

        # UP move from session day-low candle.
        lowest_idx = 0
        lowest_low = recent[0].low
        for i in range(1, n):
            if recent[i].low <= lowest_low:
                lowest_low = recent[i].low
                lowest_idx = i

        swing_time = recent[lowest_idx].time
        swing_low = recent[lowest_idx].low
        for j in range(lowest_idx, n - 1):
            first_c, second_c = recent[j], recent[j + 1]
            if second_c.high < first_c.high:
                continue

            is_odr = j == lowest_idx
            if not is_odr:
                if first_c.low < swing_low:
                    continue

            base = swing_low if is_odr else first_c.open
            high_extreme = first_c.high
            extreme_idx = j
            for k in range(j + 1, n):
                if recent[k].high >= high_extreme:
                    high_extreme = recent[k].high
                    extreme_idx = k

            move_up = high_extreme - base
            if move_up < self.min_move_points:
                continue

            if is_odr:
                protection_valid = all(first_c.low <= c.low for c in recent[j:n])
            else:
                protection_valid = all(first_c.low <= c.low for c in recent[j + 1 : n])

            if protection_valid:
                extreme_time = recent[extreme_idx].time
                first_leg_time = first_c.time
                up_result = ("up", move_up, base, high_extreme, swing_time, extreme_time, first_leg_time)
                break

        if down_result and up_result:
            return down_result if down_result[4] >= up_result[4] else up_result
        return down_result or up_result

    def _option_candles_from_swing_time(self) -> List[Candle]:
        """
        Get option candles from the point where we should start searching for Phase 2 patterns.

        Initially this is the futures swing time (`swing_time`). If a Phase 2 setup is found
        and then invalidated (protected_open broken before upper zone is hit), we advance the
        starting point (`phase2_search_from`) so that we only look for new patterns in
        *subsequent* candles, not reusing the invalidated hammer again.
        """
        start_time = self.setup.phase2_search_from or self.setup.swing_time
        if start_time is None:
            return self.option_candles
        # Include one candle immediately *before* start_time so that triplet-based
        # pattern rules (prev/curr/next) can evaluate the first candidate candle
        # at start_time using its true previous candle.
        before: Optional[Candle] = None
        for c in reversed(self.option_candles):
            if c.time < start_time:
                before = c
                break
        after = [c for c in self.option_candles if c.time >= start_time]
        if before is not None:
            return [before] + after
        return after

    def _detect_option_move(self) -> Optional[Tuple[Candle, Candle, int, Candle]]:
        """
        Detect higher high pattern in options for both CE and PE.
        We're buying options in both cases, so we look for the same pattern:
        - Find swing low (lowest point)
        - Look for hammer + higher high
        
        The *first* candle of the pattern must be a valid hammer.

        Looks from swing_time (when initial move started), not activation_time.
        
        Returns (first_candle, second_candle, pattern_type, swing_candle) if detected:
          - pattern_type 1 (SWING_IS_HAMMER): The hammer candle itself IS the swing low
          - pattern_type 2 (SWING_BEFORE_HAMMER): The candle BEFORE the hammer is the swing low
          - swing_candle: The actual candle that forms the swing low
        Returns None if not detected.
        """
        if self.setup.swing_time is None or self.setup.move_direction is None:
            return None
        
        from_swing = self._option_candles_from_swing_time()
        if len(from_swing) < 2:
            return None
        
        recent = from_swing[-60:] if len(from_swing) > 60 else from_swing
        n = len(recent)

        # Options always use direction="up" (we buy options for both CE and PE setups).
        direction = "up"
        if n < 3:
            return None

        interval = self._infer_option_bar_interval(recent)

        # Scan consecutive triplets; first match wins.
        for i in range(1, n - 1):
            prev_c, curr_c, next_c = recent[i - 1], recent[i], recent[i + 1]
            # Triplet must be consecutive bars (no gaps) per strategy definition.
            if not self._is_consecutive_triplet(prev_c, curr_c, next_c, interval):
                continue

            if self._is_ster(prev_c, curr_c, next_c, direction, require_hh=True):
                return (curr_c, next_c, PATTERN_SWING_IS_STER, curr_c)
            if self._is_odr(prev_c, curr_c, next_c, direction, require_hh=True):
                return (curr_c, next_c, PATTERN_SWING_IS_HAMMER, curr_c)
            if self._is_str(prev_c, curr_c, next_c, direction, require_hh=True):
                # swing low is on prev candle for STR
                return (curr_c, next_c, PATTERN_SWING_BEFORE_HAMMER, prev_c)

        return None

    def _is_hammer(self, c: Candle) -> bool:
        """
        Hammer definition (per strategy rules):
        - Candle has a *tail* on the downside, i.e. the low is below both open and close.
        - We do NOT enforce any specific wick/body ratio; any distinct lower tail qualifies.
        """
        return c.low < min(c.open, c.close)

    def _get_15min_close_time(self, t: datetime) -> datetime:
        """Return the close time of the 15min bar that contains t (e.g. 13:05 -> 13:15)."""
        mins = t.hour * 60 + t.minute
        slot = mins // 15
        bar_end_mins = (slot + 1) * 15
        if bar_end_mins >= 24 * 60:
            bar_end_mins = 24 * 60 - 1
        end_hour = bar_end_mins // 60
        end_min = bar_end_mins % 60
        return t.replace(hour=end_hour, minute=end_min, second=0, microsecond=0)

    def _build_15min_candle_for(self, t: datetime) -> Optional[Candle]:
        """Build a complete 15-min candle from option_candles for the 15-min slot containing *t*."""
        bucket_start = phase3.fifteen_min_bucket_start(t)
        day = t.date()
        candles_in_slot = phase3.filter_candles_in_fifteen_min_bucket(
            self.option_candles, day, bucket_start, session_filter=None
        )
        if not candles_in_slot:
            return None
        return phase3.aggregate_to_15min(candles_in_slot, bucket_start=bucket_start)

    def maybe_record_futures_first_15m_odr_str(self, candle: Candle) -> None:
        """
        When ``setup1_odr_str_from_first_15m_at_925`` is on, freeze ODR/STR (Setup1 wick rule)
        from the **aggregated** first calendar 15m futures bar (9:15–9:30) once the **9:25**
        5m bar exists in that bucket (so the 15m slot is complete through 9:25).

        Safe after backtest day-seed preload: runs whenever the slot is complete and not yet stored.
        """
        if not getattr(self.rules, "setup1_odr_str_from_first_15m_at_925", False):
            return
        if self.setup.futures_925_15m_pattern_type is not None:
            return
        day = candle.time.date()
        bucket_start = candle.time.replace(hour=9, minute=15, second=0, microsecond=0)
        bars = phase3.filter_candles_in_fifteen_min_bucket(
            self.futures_candles, day, bucket_start, session_filter=None
        )
        if len(bars) < 3:
            return
        last_t = bars[-1].time
        if last_t.hour != 9 or last_t.minute < 25:
            return
        agg = phase3.aggregate_to_15min(bars, bucket_start=bucket_start)
        if agg is None:
            return
        from .setups.setup1 import options_phase2 as setup1_phase2

        self.setup.futures_925_15m_pattern_type = int(
            setup1_phase2._classify_setup1_str_odr(agg)
        )

    def _prev_candle_to(self, first_c: Candle) -> Optional[Candle]:
        """Return the option candle immediately before first_c by time, or None."""
        for i in range(len(self.option_candles) - 1, -1, -1):
            if self.option_candles[i].time < first_c.time:
                return self.option_candles[i]
        return None

    def _use_15min_zone_for_higher_high(self, first_c: Candle) -> bool:
        """
        55% recovery (options only; futures 9:15 unchanged).

        **Pass** (use 5m ``first_c.close`` for UDP/LDP — caller handles):

        - **ODR** (hammer = ``first_c``, incl. STER path): ``prev_body * k < hammer_range``
          where ``prev_body = |prev.open - prev.close|``, ``hammer_range = high - low``.
        - **STR**: ``prev_range * k < hammer_body``
          where ``prev_range = prev.high - prev.low``, ``hammer_body = |first_c.open - first_c.close|``.

        ``k`` = ``recovery_threshold_15min_zone`` (default 0.55).

        **Fail** (return True → use 15m path): negate the above strict inequalities.
        If ``prev`` is missing, treat as pass (no 15m escalation).
        """
        prev = self._prev_candle_to(first_c)
        if prev is None:
            return False
        k = self.rules.recovery_threshold_15min_zone
        pattern_type = self.setup.higher_high_pattern_type

        # STR: pass when prev_range * k < hammer_body
        if pattern_type == PATTERN_SWING_BEFORE_HAMMER:
            seller_range = prev.high - prev.low
            buyer_body = abs(first_c.open - first_c.close)
            if seller_range <= 0:
                return False
            passes = seller_range * k < buyer_body
            return not passes

        # ODR / STER / default: pass when prev_body * k < hammer_range
        prev_body = abs(prev.open - prev.close)
        hammer_range = first_c.high - first_c.low
        if prev_body <= 0:
            return False
        if hammer_range <= 0:
            return True
        passes = prev_body * k < hammer_range
        return not passes

    def _apply_phase2_zone_udp_ldp(self, first_c: Candle, second_c: Candle, candle: Candle) -> None:
        """
        After Phase 2 activates: set ``zone_upper`` / ``zone_lower`` from either
        5m ``first_c.close`` or, when recovery fails, from the **15m aggregate**
        of the slot containing ``second_c`` (close of that synthetic bar).
        """
        if self._use_15min_zone_for_higher_high(first_c):
            self.setup.phase2_zone_from_second_c_15min = True
            slot_end = self._get_15min_close_time(second_c.time)
            self.setup.zone_upper = None
            self.setup.zone_lower = None
            if candle.time >= slot_end:
                agg = self._build_15min_candle_for(second_c.time)
                if agg is not None:
                    zone_ref = float(agg.close)
                    ref_date = second_c.time
                    self.setup.zone_upper = price_levels.udp_from_pattern_close(
                        zone_ref, ref_date, setup_name=self.rules.name
                    )
                    self.setup.zone_lower = price_levels.ldp_from_pattern_close(
                        zone_ref, ref_date, setup_name=self.rules.name
                    )
                    self.setup.pending_15min_close_time = None
                    self.setup.phase2_zone_from_second_c_15min = False
                else:
                    self.setup.pending_15min_close_time = slot_end
            else:
                self.setup.pending_15min_close_time = slot_end
        else:
            self.setup.phase2_zone_from_second_c_15min = False
            self.setup.pending_15min_close_time = None
            zone_ref = first_c.close
            ref_date = first_c.time
            self.setup.zone_upper = price_levels.udp_from_pattern_close(
                zone_ref, ref_date, setup_name=self.rules.name
            )
            self.setup.zone_lower = price_levels.ldp_from_pattern_close(
                zone_ref, ref_date, setup_name=self.rules.name
            )

