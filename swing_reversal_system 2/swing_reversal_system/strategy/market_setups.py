from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from . import phase3


@dataclass
class BaseSetupRules:
    """
    Market-regime ruleset.

    `Setup1Rules` / `Setup2Rules` / `Setup3Rules` differ in futures/options behaviour
    (see setup modules). **UDP/LDP** (decision box) are driven by ``name`` via
    ``strategy.price_levels`` (setup1 vs setup2 vs setup3 formulas).
    """

    # Engine-level behaviour toggles
    min_move_points: float = 100.0
    use_phase3: bool = True
    swing_lookback_candles: int = 60

    # Futures move / activation rules
    futures_retrace_ratio: float = 0.10

    # Option/phase2 protection/breach offsets (same tolerance for multiple checks)
    protected_breach_offset: float = 1.5

    # Phase 1 option window: 09:15→swing_time (Setup1) vs session day→bar (Setup2)
    phase1_anchor: Literal["swing_window", "day_session"] = "swing_window"

    # Options Phase2: k in ODR/STR recovery (absolute body/range). If recovery fails,
    # UDP/LDP use 15m aggregate close of the slot containing second_c (see engine).
    recovery_threshold_15min_zone: float = 0.55

    # Part 8: 9:15 first-candle 55% absorption special case threshold.
    first_candle_absorption_ratio_threshold: float = 0.55

    # Pattern strictness knobs
    ster_lower_wick_body_multiplier: float = 2.0

    # Phase3 knobs that the engine applies in its own comparisons.
    phase3_buffer_points: float = phase3.BUFFER_POINTS
    # UDP/LDP box crossing and zone-touch only (not parameter wick / target touch).
    phase3_zone_buffer_points: float = phase3.BUFFER_ZONE_POINTS

    # Setup2 optional trigger: allow Phase3 to start from reverse hammer
    # even before UDP touch. Keep OFF by default.
    phase3_enable_reverse_hammer_trigger: bool = False

    # Setup2 Phase3: on the calendar-15m HH path (waiting_hh_crossing), if True use the
    # 15m aggregate bar's close for parameter + target; if False use the 5m behaviour close.
    phase3_use_15min_close_for_levels: bool = False

    # Setup2 Phase3: if True, parameter may be "touched" by high (with buffer) even when
    # close is not above parameter; entry still requires a later high break of that bar.
    phase3_parameter_wick_cross_without_close: bool = False

    # Slippage is applied inside phase3.py helpers; kept here for future wiring.
    phase3_slippage_pct: float = phase3.SLIPPAGE_PCT

    # HH candle aggregation limit; kept here for future wiring.
    phase3_max_hh_candles: int = phase3.MAX_HH_CANDLES

    name: str = "base"


class Setup1Rules(BaseSetupRules):
    """
    Futures leg uses **swing high / swing low** inside the last ``swing_lookback_candles`` bars
    from 9:15 (session open) — see ``SwingReversalEngine._detect_move_swing_lookback`` — unless
    ``setup1_futures_move_detector`` is ``"session_915"``, in which case anchors match Setup2
    (session day high / low from 9:15), see ``_detect_move_day_session_extreme``.

    Options Phase3 matches Setup2 (decision box, 15m escalation, manipulation guards) including
    **RHBU** (reverse hammer before UDP) when ``phase3_enable_reverse_hammer_trigger`` is True
    (default for Setup1).

    When ``setup1_odr_str_from_first_15m_at_925`` is True, Setup1 freezes ODR/STR from the
    **aggregated first calendar 15m futures bar** (9:15–9:30) once the 09:25 5m exists in that slot
    (wick rule on the synthetic 15m candle). If 09:25 is the session day-low anchor over 09:15–09:25,
    Phase2 UDP/LDP still use the **09:25 5m close**. Futures strikes at activation match Setup2 rounding.

    When ``setup1_futures_require_higher_high_leg`` is False (default for Setup1), swing move
    detection does **not** require the next 5m bar to print a higher high (up) / lower low (down);
    the leg is measured from the swing extreme to the best high/low from that bar through the
    end of the lookback (ODR-style only for that leg).

    ``setup1_phase2_pattern_source`` controls where Phase2 STR/ODR/STER structure is detected:
    ``"5m"`` = native option-bar triplets only; ``"15m"`` = calendar 15m aggregates only;
    ``"auto"`` = try 5m first, then 15m fallback, plus same-bucket 15m ODR preference (legacy).
    """

    name: str = "setup1"

    def __init__(
        self,
        min_move_points: float = 100.0,
        use_phase3: bool = True,
        swing_lookback_candles: int = 60,
        phase3_enable_reverse_hammer_trigger: bool = True,
        phase3_use_15min_close_for_levels: bool = False,
        phase3_parameter_wick_cross_without_close: bool = True,
        setup1_futures_move_detector: str = "swing_920",
        setup1_odr_str_from_first_15m_at_925: bool = False,
        setup1_futures_require_higher_high_leg: bool = False,
        setup1_phase2_pattern_source: Literal["auto", "5m", "15m", "dual_5m_15m"] = "auto",
    ):
        super().__init__(
            min_move_points=min_move_points,
            use_phase3=use_phase3,
            swing_lookback_candles=swing_lookback_candles,
            phase3_enable_reverse_hammer_trigger=phase3_enable_reverse_hammer_trigger,
            phase3_use_15min_close_for_levels=phase3_use_15min_close_for_levels,
            phase3_parameter_wick_cross_without_close=phase3_parameter_wick_cross_without_close,
        )
        self.setup1_futures_move_detector = setup1_futures_move_detector
        self.setup1_odr_str_from_first_15m_at_925 = setup1_odr_str_from_first_15m_at_925
        self.setup1_futures_require_higher_high_leg = setup1_futures_require_higher_high_leg
        self.setup1_phase2_pattern_source = setup1_phase2_pattern_source
        # BaseSetupRules is a dataclass, and inherited dataclass fields can keep
        # the base default for `name` ("base") even if subclasses override the
        # class attribute. We must set it explicitly so price_levels can pick the
        # correct UDP/LDP formulas (setup1 vs setup2 vs setup3).
        self.name = "setup1"


class Setup2Rules(BaseSetupRules):
    """
    Futures leg uses **session day high / day low** (9:15+) as move anchors — not the short
    swing lookback used by Setup1. Implemented in ``SwingReversalEngine._detect_move_day_session_extreme``.

    Options Phase1 (``phase1_anchor="day_session"``): window is all bars from **activation date**
    9:15 through the current bar (spans next calendar session). CE and PE both protect the
    **option premium low** in that window (floor invalidation), so levels stay coherent on
    overnight charts.
    """

    name: str = "setup2"

    def __init__(
        self,
        min_move_points: float = 100.0,
        use_phase3: bool = True,
        swing_lookback_candles: int = 60,
        phase3_enable_reverse_hammer_trigger: bool = False,
        phase3_use_15min_close_for_levels: bool = False,
        phase3_parameter_wick_cross_without_close: bool = True,
    ):
        super().__init__(
            min_move_points=min_move_points,
            use_phase3=use_phase3,
            swing_lookback_candles=swing_lookback_candles,
            phase1_anchor="day_session",
            phase3_enable_reverse_hammer_trigger=phase3_enable_reverse_hammer_trigger,
            phase3_use_15min_close_for_levels=phase3_use_15min_close_for_levels,
            phase3_parameter_wick_cross_without_close=phase3_parameter_wick_cross_without_close,
        )
        # See Setup1Rules.__init__ comment.
        self.name = "setup2"


class Setup3Rules(Setup2Rules):
    """
    Like Setup2 for options (day_session Phase1, Setup3 option modules).

    **Futures:** same day high / low *move detection* as Setup2, but **no retracement
    activation** — after move detection, the next bar activates immediately.
    **CE strike** = floor(close of the session **low** bar / 100) * 100.
    **PE strike** = ceil(close of the session **high** bar / 100) * 100.

    **UDP/LDP:** see ``price_levels`` — UDP matches Setup2; LDP uses ``pi / 1.9``.
    """

    name: str = "setup3"

    def __init__(
        self,
        min_move_points: float = 100.0,
        use_phase3: bool = True,
        swing_lookback_candles: int = 60,
        phase3_enable_reverse_hammer_trigger: bool = False,
        phase3_use_15min_close_for_levels: bool = False,
        phase3_parameter_wick_cross_without_close: bool = True,
    ):
        # Setup3: Setup2 options + custom futures (see setups/setup3/futures.py).
        super().__init__(
            min_move_points=min_move_points,
            use_phase3=use_phase3,
            swing_lookback_candles=swing_lookback_candles,
            phase3_enable_reverse_hammer_trigger=phase3_enable_reverse_hammer_trigger,
            phase3_use_15min_close_for_levels=phase3_use_15min_close_for_levels,
            phase3_parameter_wick_cross_without_close=phase3_parameter_wick_cross_without_close,
        )
        # See Setup1Rules.__init__ comment.
        self.name = "setup3"


def setup_for_regime(regime: str, **engine_overrides) -> BaseSetupRules:
    """
    Simple factory for convenience.
    Example:
      rules = setup_for_regime("setup2", min_move_points=120)
    """
    key = (regime or "").strip().lower()
    if key in ("1", "setup1", "bull", "trend"):
        return Setup1Rules(**engine_overrides)
    if key in ("2", "setup2", "range", "mean_reversion"):
        return Setup2Rules(**engine_overrides)
    if key in ("3", "setup3", "volatile", "breakout"):
        return Setup3Rules(**engine_overrides)
    # Fallback to setup1.
    return Setup1Rules(**engine_overrides)

