#!/usr/bin/env python3
"""
Multi-swing keeper: one discovery engine finds new activations; each activation
spawns an independent SwingLegKeeper with a forked engine and its own option
buffer. Futures history is shared (append-only) so post-fork bars stay visible to
all legs without calling feed_futures_candle on leg engines (avoids duplicate
append / re-activation).

Discovery is reset after each spawn so the next session move can be detected
while earlier legs keep running on their forked state.
"""

from __future__ import annotations

import copy
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from swing_reversal_system.strategy import Candle, FuturesEvent, SwingReversalEngine
from swing_reversal_system.strategy.setups import get_setup_impl
from swing_reversal_system.live.setup_tracker import LiveSetup

if TYPE_CHECKING:
    from swing_reversal_system.backtest.providers import BrokerDataProvider
    from swing_reversal_system.live.paper_trader import OrderExecutor, PaperTraderConfig

logger = logging.getLogger(__name__)


def fork_engine_from_discovery(discovery: SwingReversalEngine) -> SwingReversalEngine:
    """Clone engine state at activation; share futures_candles with discovery."""
    leg = SwingReversalEngine(setup_rules=discovery.rules)
    leg.min_move_points = discovery.min_move_points
    leg.use_phase3 = discovery.use_phase3
    leg.swing_lookback_candles = discovery.swing_lookback_candles
    leg.setup = copy.deepcopy(discovery.setup)
    leg.futures_candles = discovery.futures_candles
    leg.option_candles = list(discovery.option_candles)
    leg._phase3_state = copy.deepcopy(discovery._phase3_state) if discovery._phase3_state else None
    leg._setup_impl = get_setup_impl(leg.rules)
    return leg


@dataclass
class SwingLegKeeper:
    """One activated swing leg: own engine, strike/side, lifecycle."""

    leg_id: str
    engine: SwingReversalEngine
    strike: int
    side: str
    swing_time: Optional[datetime]
    activation_time: Optional[datetime]
    setup_id: Optional[str] = None
    status: str = "active"
    end_reason: str = ""
    option_times: Set[datetime] = field(default_factory=set)

    @classmethod
    def spawn(
        cls,
        discovery: SwingReversalEngine,
        leg_id: str,
        setup_id: Optional[str] = None,
    ) -> "SwingLegKeeper":
        eng = fork_engine_from_discovery(discovery)
        st = eng.setup
        strike = int(st.selected_strike or 0)
        side = (st.active_side or "").upper()
        return cls(
            leg_id=leg_id,
            engine=eng,
            strike=strike,
            side=side,
            swing_time=st.swing_time,
            activation_time=st.activation_time,
            setup_id=setup_id,
        )

    def close(self, reason: str) -> None:
        self.status = "closed"
        self.end_reason = reason
        logger.debug(f"Leg {self.leg_id} closed: {reason}")


@dataclass
class MultiSwingPaperTrader:
    """
    Discovery engine + N leg keepers. Use with a streamer that routes option
    candles to all legs matching (strike, side).
    """

    config: "PaperTraderConfig"
    order_executor: Optional["OrderExecutor"] = None
    broker_provider: Optional["BrokerDataProvider"] = None
    max_open_legs: Optional[int] = None
    on_exit: Optional[Callable[[Dict[str, Any]], None]] = None

    discovery: SwingReversalEngine = field(init=False)
    legs: Dict[str, SwingLegKeeper] = field(default_factory=dict)
    setups: Dict[str, LiveSetup] = field(default_factory=dict)
    active_discovery_setup_id: Optional[str] = None

    def __post_init__(self) -> None:
        from swing_reversal_system.live.paper_trader import setup_rules_from_config

        self.discovery = SwingReversalEngine(
            setup_rules=setup_rules_from_config(self.config)
        )
        from swing_reversal_system.backtest.providers import NoopBrokerDataProvider

        if self.broker_provider is None:
            self.broker_provider = NoopBrokerDataProvider()

    @property
    def engine(self) -> SwingReversalEngine:
        """Backward compat: UI/stream code that expects `.engine` for discovery."""
        return self.discovery

    def get_leg(self, leg_id: str) -> Optional[SwingLegKeeper]:
        return self.legs.get(leg_id)

    def active_legs(self) -> Iterator[SwingLegKeeper]:
        for k in self.legs.values():
            if k.status == "active":
                yield k

    def active_setup(self) -> Optional[LiveSetup]:
        if self.active_discovery_setup_id is None:
            return None
        return self.setups.get(self.active_discovery_setup_id)

    def active_setups(self) -> Iterator[LiveSetup]:
        for setup in self.setups.values():
            if setup.status in ("swing_detected", "activated"):
                yield setup

    def _record_move_detected(self, ev: FuturesEvent) -> None:
        prev_setup = self.active_setup()
        if prev_setup is not None and prev_setup.status == "swing_detected":
            prev_setup.close("superseded_by_new_swing", self.discovery)
        setup = LiveSetup.from_move_detected(
            setup_name=self.config.setup_name,
            event=ev,
            engine=self.discovery,
        )
        self.setups[setup.setup_id] = setup
        self.active_discovery_setup_id = setup.setup_id

    def _record_invalidation_if_needed(self) -> None:
        setup = self.active_setup()
        if (
            setup is not None
            and setup.status == "swing_detected"
            and not self.discovery.setup.move_detected
            and self.discovery.setup.active_side is None
        ):
            setup.close("futures_setup_invalidated", self.discovery)
            self.active_discovery_setup_id = None

    def on_futures_candle(
        self,
        ts: datetime,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: float = 0.0,
    ) -> Tuple[Optional[FuturesEvent], Optional[str]]:
        """
        Feed discovery only. On activation, fork a leg and reset discovery.
        Returns (event, new_leg_id) where new_leg_id is set when a leg was spawned.
        """
        candle = Candle(
            time=ts,
            open=open_price,
            high=high,
            low=low,
            close=close,
            volume=volume,
        )
        ev = self.discovery.feed_futures_candle(candle)
        new_leg_id: Optional[str] = None
        if ev is None:
            self._record_invalidation_if_needed()
            return ev, new_leg_id
        if ev.kind == "move_detected":
            self._record_move_detected(ev)
            return ev, new_leg_id
        if ev and ev.kind in ("seller_activated", "buyer_activated"):
            if self.max_open_legs is not None:
                n_active = sum(1 for _ in self.active_legs())
                if n_active >= self.max_open_legs:
                    setup = self.active_setup()
                    logger.warning(
                        "Activation rejected: max_open_legs (%d) reached. "
                        "strike=%d, side=%s, active=%d",
                        self.max_open_legs,
                        ev.strike,
                        "CE" if ev.kind == "seller_activated" else "PE",
                        n_active,
                    )
                    if setup is not None:
                        setup.close("activation_rejected_max_open_legs", self.discovery)
                    self.discovery.reset_setup()
                    self.active_discovery_setup_id = None
                    return ev, None
            # Use full UUID to avoid collisions
            leg_id = f"{ts.date().isoformat()}_{uuid.uuid4().hex}"
            logger.info(
                "Spawning leg: id=%s, strike=%d, side=%s, time=%s",
                leg_id,
                ev.strike,
                "CE" if ev.kind == "seller_activated" else "PE",
                ts.isoformat(),
            )
            setup = self.active_setup()
            setup_id = setup.setup_id if setup is not None else None
            if setup is None:
                setup = LiveSetup.from_move_detected(
                    setup_name=self.config.setup_name,
                    event=ev,
                    engine=self.discovery,
                )
                self.setups[setup.setup_id] = setup
                setup_id = setup.setup_id
            setup.mark_activated(event=ev, engine=self.discovery, leg_id=leg_id)
            keeper = SwingLegKeeper.spawn(self.discovery, leg_id, setup_id=setup_id)
            self.legs[leg_id] = keeper
            new_leg_id = leg_id
            self.discovery.reset_setup()
            self.active_discovery_setup_id = None
        return ev, new_leg_id

    def _already_has_option_bar(self, keeper: SwingLegKeeper, ts: datetime) -> bool:
        """Check if option bar timestamp already processed (O(1) lookup)."""
        return ts in keeper.option_times

    def feed_option_candle_to_leg(
        self,
        leg_id: str,
        ts: datetime,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: float = 0.0,
    ) -> Optional[dict]:
        keeper = self.legs.get(leg_id)
        if not keeper or keeper.status != "active":
            return None
        if self._already_has_option_bar(keeper, ts):
            return None

        # Track timestamp for O(1) deduplication
        keeper.option_times.add(ts)

        candle = Candle(
            time=ts,
            open=open_price,
            high=high,
            low=low,
            close=close,
            volume=volume,
        )
        sig = keeper.engine.feed_option_candle(candle, keeper.engine.option_candles)
        if keeper.engine.setup.active_side is None:
            keeper.close("engine_reset")
            if keeper.setup_id and keeper.setup_id in self.setups:
                setup = self.setups[keeper.setup_id]
                setup.close("engine_reset", keeper.engine)
                logger.info(
                    "Setup %s closed: engine_reset (leg %s)",
                    keeper.setup_id,
                    leg_id,
                )
                if self.on_exit is not None:
                    entry_price = None
                    entry_time = None
                    if setup.signal is not None:
                        entry_price = setup.signal.get("entry_price")
                        entry_time = setup.signal.get("entry_time")
                    pnl_points = None
                    pnl_pct = None
                    if entry_price is not None:
                        try:
                            pnl_points = round(float(close) - float(entry_price), 2)
                            if float(entry_price) != 0:
                                pnl_pct = round((pnl_points / float(entry_price)) * 100.0, 2)
                        except Exception:
                            pass
                    self.on_exit({
                        "setup_id": setup.setup_id,
                        "leg_id": leg_id,
                        "strike": keeper.strike,
                        "active_side": keeper.side,
                        "entry_price": entry_price,
                        "entry_time": entry_time,
                        "exit_price": close,
                        "exit_time": ts,
                        "end_reason": keeper.end_reason,
                        "pnl_points": pnl_points,
                        "pnl_pct": pnl_pct,
                    })
        if sig and self.order_executor and self.config.mode == "live":
            sym = f"{self.config.instrument} {sig.get('strike', keeper.strike)} {sig.get('active_side', keeper.side)}"
            self.order_executor.send_market_order(side="BUY", quantity=1, symbol=sym)
            logger.info(
                "BUY order placed: %s (leg %s)",
                sym,
                leg_id,
            )
        if sig and keeper.setup_id and keeper.setup_id in self.setups:
            self.setups[keeper.setup_id].mark_signal(sig, keeper.engine)
            logger.info(
                "Signal generated for setup %s: strike=%s, price=%s, side=%s",
                keeper.setup_id,
                sig.get("strike"),
                sig.get("entry_price"),
                sig.get("active_side"),
            )
        elif keeper.setup_id and keeper.setup_id in self.setups and keeper.status == "active":
            self.setups[keeper.setup_id].update_from_engine(keeper.engine)
        return sig

    def on_option_candle_for_strike(
        self,
        ts: datetime,
        strike: int,
        side: str,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: float = 0.0,
    ) -> List[Tuple[str, Optional[dict]]]:
        """
        Fan-out one option bar to every active leg on this strike and CE/PE side.
        Returns (leg_id, signal_or_none) per leg; signal set when that leg emitted BUY.
        """
        side_u = side.upper()
        out: List[Tuple[str, Optional[dict]]] = []
        for keeper in list(self.active_legs()):
            if keeper.strike != int(strike) or keeper.side != side_u:
                continue
            sig = self.feed_option_candle_to_leg(
                keeper.leg_id, ts, open_price, high, low, close, volume
            )
            out.append((keeper.leg_id, sig))
        return out
