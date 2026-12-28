#!/usr/bin/env python3
"""
Legacy swing reversal engine — verbatim copy of options_strategy/strategies/swing_reversal_engine.py.

Used by the backtest in this package so the new folder is self-contained and produces
the same activations as BacktestV2.csv without depending on options_strategy.

Original docstring:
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

# ---------------------------------------------------------------------------
# Pattern Type Constants for Higher High / Lower Low detection
# ---------------------------------------------------------------------------
# These describe the relationship between the swing candle and the hammer candle
# in Phase 2 pattern detection.

PATTERN_SWING_IS_HAMMER = 1      # The hammer candle itself IS the swing low/high
PATTERN_SWING_BEFORE_HAMMER = 2  # The swing low/high is a candle BEFORE the hammer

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
    setup_breaker_low: Optional[float] = None
    setup_breaker_time: Optional[datetime] = None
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
    # For Phase 2 re-search after invalidation: where to start scanning for the next pattern
    phase2_search_from: Optional[datetime] = None
    # Futures-level structure classification (mirrors options Phase 2 pattern type):
    #   1 → ODR  (Open Defence Rally)   – swing candle IS first higher-high
    #   2 → STR  (Seller Trap Reversal) – swing BEFORE first higher-high
    structure_pattern_type: Optional[int] = None
    structure_pattern_label: Optional[str] = None  # "ODR" or "STR"
    # Part 8: 9:15 first-candle absorption info (for analysis / activation context)
    first_candle_55_absorption_ok: bool = False
    first_candle_direction: Optional[str] = None  # "up" (bullish) or "down" (bearish)
    first_candle_absorption_ratio: float = 0.0  # buyer/seller body vs previous opposite body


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

    def __init__(self, min_move_points: float = 100.0):
        self.min_move_points = min_move_points
        self.setup = SetupState()
        self.futures_candles: List[Candle] = []
        self.option_candles: List[Candle] = []

    @property
    def state(self) -> SetupState:
        """Current setup state (read-only). Use for display and live decisions."""
        return self.setup

    def reset_setup(self) -> None:
        """Reset setup state and option buffer."""
        self.setup = SetupState()
        self.option_candles.clear()

    def feed_futures_candle(self, candle: Candle) -> Optional[FuturesEvent]:
        """
        Process one completed futures candle. Updates move detection and activation.
        Returns an event if something notable happened (move_detected, seller_activated, buyer_activated).
        """
        self.futures_candles.append(candle)
        if len(self.futures_candles) > 100:
            self.futures_candles.pop(0)

        # Detect new trading day and apply gap filter:
        # If today's first candle gaps more than 200 points from yesterday's close,
        # we disable setups for the entire day.
        if len(self.futures_candles) >= 2:
            prev_candle = self.futures_candles[-2]
            if prev_candle.time.date() != candle.time.date():
                # New day: reset intraday setup state
                self.reset_setup()

                # Part 8: 9:15 first-candle 55% absorption (special case for 9:15; legacy engine).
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
                        if ratio >= 0.55:
                            absorption_ok = True
                    self.setup.first_candle_55_absorption_ok = absorption_ok
                    self.setup.first_candle_direction = direction
                    self.setup.first_candle_absorption_ratio = ratio

                gap_points = abs(candle.open - prev_candle.close)
                if gap_points > 200:
                    self.setup.setup_disallowed = True
                    return None

        # If this day is disallowed (large gap), skip all processing.
        if self.setup.setup_disallowed:
            return None

        # Step 1: Detect move (do not return yet — check activation on same candle)
        move_detected_this_candle = None  # (direction, move_points, move_start, move_end, swing_time, extreme_time) if just detected
        if not self.setup.move_detected:
            result = self._detect_move()
            if result is not None:
                direction, move_points, move_start, move_end, swing_time, extreme_time = result
                self.setup.move_detected = True
                self.setup.move_direction = direction
                self.setup.move_start_price = move_start
                self.setup.move_end_price = move_end
                self.setup.move_points = move_points
                self.setup.swing_time = swing_time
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
                move_detected_this_candle = (direction, move_points, move_start, move_end, swing_time, extreme_time)

        # Step 2: Update extreme (track highest/lowest candle) and check activation (same candle as move_detected if applicable)
        if self.setup.move_detected and self.setup.active_side is None:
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
            # Retracement required to activate: 10% of the move *so far*
            seller_ok = False
            buyer_ok = False
            if (
                self.setup.move_direction == "up"
                and self.setup.topmost_point is not None
                and self.setup.move_start_price is not None
            ):
                current_move = self.setup.topmost_point - self.setup.move_start_price
                if current_move > 0:
                    required_move = current_move * 0.10
                    # For UP move, activation is based on the candle LOW breaching the retracement level.
                    seller_ok = candle.low <= (self.setup.topmost_point - required_move)

            if (
                self.setup.move_direction == "down"
                and self.setup.bottom_most_point is not None
                and self.setup.move_start_price is not None
            ):
                current_move = self.setup.move_start_price - self.setup.bottom_most_point
                if current_move > 0:
                    required_move = current_move * 0.10
                    # For DOWN move, activation is based on the candle HIGH breaching the retracement level.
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
                return FuturesEvent(
                    kind="seller_activated",
                    direction="up",
                    move_points=self.setup.move_points,
                    topmost_point=self.setup.topmost_point,
                    strike=self.setup.selected_strike_ce,
                    activation_price=current_price,
                    activation_time=candle.time,
                    swing_time=self.setup.swing_time,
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
                return FuturesEvent(
                    kind="buyer_activated",
                    direction="down",
                    move_points=self.setup.move_points,
                    bottom_most_point=self.setup.bottom_most_point,
                    strike=self.setup.selected_strike_pe,
                    activation_price=current_price,
                    activation_time=candle.time,
                    swing_time=self.setup.swing_time,
                    candle_time=candle.time,
                )
        if move_detected_this_candle is not None:
            direction, move_points, move_start, move_end, swing_time, extreme_time = move_detected_this_candle
            return FuturesEvent(
                kind="move_detected",
                direction=direction,
                move_points=move_points,
                move_start=move_start,
                move_end=move_end,
                swing_time=swing_time,
                extreme_time=extreme_time,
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
                required_move = current_move * 0.10
                # Mirror feed_futures_candle: use LOW for trigger on UP move.
                seller_ok = low <= (topmost - required_move)

        if (
            self.setup.move_direction == "down"
            and bottom_most != float("inf")
            and self.setup.move_start_price is not None
        ):
            current_move = self.setup.move_start_price - bottom_most
            if current_move > 0:
                required_move = current_move * 0.10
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
                candle_time=time,
            )
        return None

    def feed_option_candle(self, candle: Candle) -> Optional[dict]:
        """
        Process one option candle (for the active strike).

        - Phase 1 (Setup 1): day-low protection is anchored from `swing_time`
          where the initial futures move started, NOT from activation time.
        - Phase 2 (Setup 2): higher-high detection (same for CE and PE, since we're
          buying options in both cases) also looks from `swing_time`.

        Returns signal dict when setup is complete (upper level reached); None otherwise.
        Can trigger Phase 1 breach → reset_setup() is called; caller should check state after.
        """
        # We must at least know which side/strike we are analysing, and where the swing started.
        if self.setup.active_side is None or self.setup.swing_time is None:
            return None
        # Ignore option candles that occurred before the futures swing time.
        if candle.time < self.setup.swing_time:
            return None

        self.option_candles.append(candle)
        if len(self.option_candles) > 100:
            self.option_candles.pop(0)

        # Phase 1: day-low protection in options.
        # - If not yet set, we set `setup_breaker_low` to the *day's low so far* in option prices
        #   for this strike (min low of all option candles for this calendar date).
        # - Once set, we NEVER change it again (can carry across multiple days).
        if self.setup.setup_breaker_low is None:
            day = candle.time.date()
            day_lows = [c.low for c in self.option_candles if c.time.date() == day]
            if day_lows:
                self.setup.setup_breaker_low = min(day_lows)

        # Phase 1 breach: day low broken → full reset. Until then we keep the setup and keep searching for Phase 2.
        if self.setup.setup_breaker_low is not None and candle.low < self.setup.setup_breaker_low:
            self.reset_setup()
            return None

        if self.setup.options_setup_active and self.setup.pending_15min_close_time is not None:
            if candle.time >= self.setup.pending_15min_close_time:
                zone_ref = candle.close
                ref_date = candle.time
                self.setup.zone_upper = price_levels.udp_from_pattern_close(
                    zone_ref, ref_date, setup_name="setup1"
                )
                self.setup.zone_lower = price_levels.ldp_from_pattern_close(
                    zone_ref, ref_date, setup_name="setup1"
                )
                self.setup.pending_15min_close_time = None

        if not self.setup.options_setup_active:
            # Phase 2: Keep searching for (hammer + higher high) as long as Phase 1 is not broken.
            # We look from `phase2_search_from` (initially swing_time). When a pattern is invalidated
            # (protected broken), we advance `phase2_search_from` and keep searching; we only stop when
            # Phase 1 (day low) is broken above.
            if self.setup.phase2_search_from is None:
                self.setup.phase2_search_from = self.setup.swing_time

            result = self._detect_option_move()
            if result is not None:
                first_c, second_c, pattern_type, swing_candle = result
                if not self._is_hammer(first_c):
                    return None
                
                # Determine protected level based on hammer candle (first_c) — ODR rules
                # Red candle ODR: protect low (not open/close). Green hammer: protect open
                is_red = first_c.close < first_c.open
                if is_red:
                    protected_level = first_c.low   # red candle ODR: protect low
                else:
                    protected_level = first_c.open
                
                # Check if second candle (higher high) breaks the protected level
                # If it does, reject this pattern and skip past it so we can try the next pair
                if second_c.low < protected_level:
                    self.setup.phase2_search_from = second_c.time
                    return None  # Pattern invalid - protected broken immediately; search from next candle
                
                # Pattern is valid - activate Phase 2
                self.setup.higher_high_first_candle = first_c
                self.setup.higher_high_second_candle = second_c
                self.setup.higher_high_pattern_type = pattern_type  # 1=hammer is swing, 2=prev candle is swing
                self.setup.option_swing_candle = swing_candle       # The actual swing low/high candle
                # Futures structure classification mirrored from options pattern:
                # pattern_type 1 → ODR (Open Defence Rally)
                # pattern_type 2 → STR (Seller Trap Reversal)
                self.setup.structure_pattern_type = pattern_type
                self.setup.structure_pattern_label = "ODR" if pattern_type == PATTERN_SWING_IS_HAMMER else "STR"
                self.setup.options_setup_active = True
                self.setup.upper_level_reached = False
                self.setup.protected_open = protected_level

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
                        zone_ref, ref_date, setup_name="setup1"
                    )
                    self.setup.zone_lower = price_levels.ldp_from_pattern_close(
                        zone_ref, ref_date, setup_name="setup1"
                    )

        if self.setup.options_setup_active and self.setup.protected_open is not None:
            if candle.low < self.setup.protected_open:
                if not self.setup.upper_level_reached:
                    # Phase 2 invalidated (protected broken). Clear Phase 2 only; Phase 1 still holds.
                    # Advance search so we keep looking for a new Phase 2 pattern on subsequent candles.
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
                    return None

            if (self.setup.zone_upper is not None and not self.setup.upper_level_reached
                    and candle.high >= self.setup.zone_upper):
                self.setup.upper_level_reached = True
                pattern_type = self.setup.higher_high_pattern_type
                pattern_label = None
                pattern_name = None
                if pattern_type == PATTERN_SWING_BEFORE_HAMMER:
                    pattern_label = "SLSTR"
                    pattern_name = "Swing low Seller Trap Reversal"
                elif pattern_type == PATTERN_SWING_IS_HAMMER:
                    pattern_label = "SLODR"
                    pattern_name = "Swing low Open defence rally"
                return {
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
                    # Pattern type:
                    #   1 = swing candle IS hammer  → SLODR
                    #   2 = swing candle BEFORE hammer → SLSTR
                    "higher_high_pattern_type": pattern_type,
                    "higher_high_pattern_label": pattern_label,
                    "higher_high_pattern_name": pattern_name,
                    # The actual swing low/high candle in options
                    "option_swing_candle_time": self.setup.option_swing_candle.time if self.setup.option_swing_candle else None,
                    "option_swing_candle_low": self.setup.option_swing_candle.low if self.setup.option_swing_candle else None,
                    "option_swing_candle_high": self.setup.option_swing_candle.high if self.setup.option_swing_candle else None,
                    # Hammer candle details
                    "hammer_candle_time": self.setup.higher_high_first_candle.time if self.setup.higher_high_first_candle else None,
                    "hammer_candle_ohlc": (
                        self.setup.higher_high_first_candle.open,
                        self.setup.higher_high_first_candle.high,
                        self.setup.higher_high_first_candle.low,
                        self.setup.higher_high_first_candle.close
                    ) if self.setup.higher_high_first_candle else None,
                }
        return None

    def _candles_from_920_today(self) -> List[Candle]:
        """Session open (9:15) through now, max 60. Includes 9:15 so swings can anchor there."""
        if not self.futures_candles:
            return []
        last = self.futures_candles[-1]
        day = last.time.date()
        from_open = [
            c for c in self.futures_candles
            if c.time.date() == day
            and (c.time.hour > 9 or (c.time.hour == 9 and c.time.minute >= 15))
        ]
        return from_open[-60:] if len(from_open) > 60 else from_open

    def _candles_from_915_today(self) -> List[Candle]:
        """Candles from 9:15 (first candle) of the current day up to now, max 60."""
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

    def _detect_move(self) -> Optional[Tuple[str, float, float, float, datetime, datetime]]:
        """
        Measure move from swing low (UP) or swing high (DOWN). Returns (direction, move_points, base, extreme, swing_time, extreme_time).

        **Swings:** Session open onward (9:15 included). Special case: if lookback[0] is not 9:15
        but stored first-candle range is more extreme, reject stale candidate.
        ODR: Move from swing HIGH (down) / swing LOW (up), not open.
        When both DOWN and UP are valid, returns the one with the **later** swing_time.
        """
        recent = self._candles_from_920_today()
        n = len(recent)
        if n < 5:
            return None
        first_candle = self._first_candle_low_high_today()
        if first_candle is None and recent:
            first_candle = (recent[0].low, recent[0].high)
        down_result = None
        up_result = None

        # --- DOWN: Start from swing high (highest point) ---
        highest_idx = 0
        highest_high = recent[0].high
        for i in range(1, n):
            if recent[i].high > highest_high:
                highest_high = recent[i].high
                highest_idx = i

        # 9:15 special case: if swing high is at 9:20 (index 0) but 9:15 has higher high, reject
        if not (highest_idx == 0 and first_candle is not None and first_candle[1] > highest_high):
            swing_time = recent[highest_idx].time
            # ODR: Base for DOWN move is the swing candle's HIGH (not open)
            swing_high = recent[highest_idx].high
            swing_open = recent[highest_idx].open
            for j in range(highest_idx, n - 1):
                first_c, second_c = recent[j], recent[j + 1]
                if second_c.low >= first_c.low:
                    continue
                base = swing_high
                low_extreme = first_c.low
                extreme_idx = j  # Start with first_c as potential extreme
                for k in range(j + 1, n):
                    if recent[k].low < low_extreme:
                        low_extreme = recent[k].low
                        extreme_idx = k
                move_down = base - low_extreme
                if move_down < self.min_move_points:
                    continue
                swing_high_not_broken = all(recent[k].high <= highest_high for k in range(highest_idx, n))
                base_open_protected = all(recent[k].high <= swing_open for k in range(highest_idx + 1, n))
                if swing_high_not_broken or base_open_protected:
                    extreme_time = recent[extreme_idx].time
                    down_result = ("down", move_down, base, low_extreme, swing_time, extreme_time)
                    break

        # --- UP: Start from swing low ---
        lowest_idx = 0
        lowest_low = recent[0].low
        for i in range(1, n):
            if recent[i].low < lowest_low:
                lowest_low = recent[i].low
                lowest_idx = i

        # 9:15 special case: if swing low is at 9:20 (index 0) but 9:15 has lower low, reject
        if not (lowest_idx == 0 and first_candle is not None and first_candle[0] < lowest_low):
            swing_time = recent[lowest_idx].time
            # ODR: Base for UP move is the swing candle's LOW (not open)
            swing_low = recent[lowest_idx].low
            swing_open = recent[lowest_idx].open  # still used for open-protection
            for j in range(lowest_idx, n - 1):
                first_c, second_c = recent[j], recent[j + 1]
                if second_c.high <= first_c.high:
                    continue
                base = swing_low
                high_extreme = first_c.high
                extreme_idx = j  # Start with first_c as potential extreme
                for k in range(j + 1, n):
                    if recent[k].high > high_extreme:
                        high_extreme = recent[k].high
                        extreme_idx = k
                move_up = high_extreme - base
                if move_up < self.min_move_points:
                    continue
                swing_low_not_broken = all(recent[k].low >= lowest_low for k in range(lowest_idx, n))
                base_open_protected = all(recent[k].low >= swing_open for k in range(lowest_idx + 1, n))
                if swing_low_not_broken or base_open_protected:
                    extreme_time = recent[extreme_idx].time
                    up_result = ("up", move_up, base, high_extreme, swing_time, extreme_time)
                    break

        # Prefer the move with the later swing time (more recent structure)
        if down_result and up_result:
            down_swing = down_result[4]
            up_swing = up_result[4]
            return down_result if down_swing >= up_swing else up_result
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
        return [c for c in self.option_candles if c.time >= start_time]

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
        if len(from_swing) < 5:
            return None
        
        recent = from_swing[-60:] if len(from_swing) > 60 else from_swing
        n = len(recent)
        
        if self.setup.move_direction == "up":
            # UP move: Find swing low, then look for higher high (two consecutive candles)
            lowest_idx = 0
            lowest_low = recent[0].low
            for i in range(1, n):
                if recent[i].low < lowest_low:
                    lowest_low = recent[i].low
                    lowest_idx = i
            
            # Check if swing low is not broken
            if any(recent[k].low < lowest_low for k in range(lowest_idx + 1, n)):
                return None
            
            swing_candle = recent[lowest_idx]  # The actual swing low candle
            
            # Look for two consecutive candles where:
            # - second has higher high, and
            # - first candle is a hammer (per _is_hammer)
            for j in range(lowest_idx, n - 1):
                first_c, second_c = recent[j], recent[j + 1]
                if second_c.high > first_c.high and self._is_hammer(first_c):
                    # Determine pattern type:
                    # SWING_IS_HAMMER: Hammer IS the swing low candle (j == lowest_idx)
                    # SWING_BEFORE_HAMMER: Swing low is a candle before the hammer (j > lowest_idx)
                    pattern_type = PATTERN_SWING_IS_HAMMER if j == lowest_idx else PATTERN_SWING_BEFORE_HAMMER
                    return (first_c, second_c, pattern_type, swing_candle)
            return None
        
        else:  # DOWN move (PE)
            # DOWN move (PE): Same logic as UP move - we're buying the option, so look for higher highs
            # Find swing low, then look for higher high (two consecutive candles)
            lowest_idx = 0
            lowest_low = recent[0].low
            for i in range(1, n):
                if recent[i].low < lowest_low:
                    lowest_low = recent[i].low
                    lowest_idx = i
            
            # Check if swing low is not broken
            if any(recent[k].low < lowest_low for k in range(lowest_idx + 1, n)):
                return None
            
            swing_candle = recent[lowest_idx]  # The actual swing low candle
            
            # Look for two consecutive candles where:
            # - second has higher high, and
            # - first candle is a hammer (per _is_hammer)
            for j in range(lowest_idx, n - 1):
                first_c, second_c = recent[j], recent[j + 1]
                if second_c.high > first_c.high and self._is_hammer(first_c):
                    # Determine pattern type:
                    # SWING_IS_HAMMER: Hammer IS the swing low candle (j == lowest_idx)
                    # SWING_BEFORE_HAMMER: Swing low is a candle before the hammer (j > lowest_idx)
                    pattern_type = PATTERN_SWING_IS_HAMMER if j == lowest_idx else PATTERN_SWING_BEFORE_HAMMER
                    return (first_c, second_c, pattern_type, swing_candle)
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

    def _prev_candle_to(self, first_c: Candle) -> Optional[Candle]:
        """Return the option candle immediately before first_c by time, or None."""
        for i in range(len(self.option_candles) - 1, -1, -1):
            if self.option_candles[i].time < first_c.time:
                return self.option_candles[i]
        return None

    def _use_15min_zone_for_higher_high(self, first_c: Candle) -> bool:
        """
        15min zone rule:
          Pattern type 1 (SWING_IS_HAMMER):
            - Seller candle (prev) drop = |open - close| / open
            - Hammer candle (first_c) range = (high - low) / high
            - Recovery = hammer_range / seller_drop
          Pattern type 2 (SWING_BEFORE_HAMMER):
            - Seller candle: use full range (high - low) / high
            - Buyer (hammer): use body |open - close| / open
            - Recovery = buyer_body / seller_range
          If recovery <= 55%, we use the 15min close for the zone.
        """
        prev = self._prev_candle_to(first_c)
        if prev is None or prev.open <= 0:
            return False
        pattern_type = self.setup.higher_high_pattern_type

        # Pattern 2: swing before hammer – use seller RANGE vs buyer BODY
        if pattern_type == PATTERN_SWING_BEFORE_HAMMER:
            # Seller range ratio (high→low)
            if prev.high <= 0:
                return False
            seller_range = prev.high - prev.low
            if seller_range <= 0:
                return False
            seller_range_ratio = seller_range / prev.high
            # Buyer (hammer) body ratio (open→close)
            if first_c.open <= 0:
                return False
            buyer_body = abs(first_c.open - first_c.close)
            if buyer_body <= 0:
                return False
            buyer_body_ratio = buyer_body / first_c.open
            recovery = buyer_body_ratio / seller_range_ratio
        else:
            # Default / Pattern 1: swing IS hammer – seller BODY vs hammer RANGE
            # Seller candle drop ratio (open→close body)
            prev_drop_ratio = abs(prev.open - prev.close) / prev.open
            if prev_drop_ratio <= 0:
                return False
            if first_c.high <= 0:
                return False
            # Hammer candle range ratio (high→low)
            first_c_range = first_c.high - first_c.low
            if first_c_range <= 0:
                return False
            first_c_ratio = first_c_range / first_c.high
            recovery = first_c_ratio / prev_drop_ratio
        return recovery <= 0.55

    def _get_protected_level(self, c: Candle) -> float:
        if self._is_hammer(c):
            return c.close
        if c.close < c.open:
            return c.close
        return c.open

    def _get_zone_reference_price(self, c: Candle) -> float:
        if self._is_hammer(c):
            return c.close
        if c.close < c.open:
            return c.close
        return c.open
