from __future__ import annotations

import uuid
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime
from typing import Any, Dict, Optional

import pytz

from swing_reversal_system.strategy import FuturesEvent, SwingReversalEngine

IST = pytz.timezone('Asia/Kolkata')


def _serialize_value(value: Any) -> Any:
    """Keep setup snapshots readable without tying callers to dataclass internals."""
    if value is None or isinstance(value, (str, int, float, bool, datetime)):
        return value
    if is_dataclass(value):
        return {
            f.name: _serialize_value(getattr(value, f.name))
            for f in fields(value)
        }
    if isinstance(value, (list, tuple)):
        return [_serialize_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    return value


def snapshot_engine_setup(engine: SwingReversalEngine) -> Dict[str, Any]:
    """Capture the engine's current SetupState as a plain dictionary."""
    setup = engine.setup
    return {
        f.name: _serialize_value(getattr(setup, f.name))
        for f in fields(setup)
    }


@dataclass
class LiveSetup:
    """
    Live paper-trading lifecycle for one detected futures swing.

    This is intentionally separate from ``strategy.SetupState``. The strategy
    state remains the calculation engine; this object is the live/paper record
    that lets callers inspect each setup from swing detection onward.
    """

    setup_id: str
    setup_name: str
    created_at: datetime
    status: str = "swing_detected"

    swing_direction: Optional[str] = None
    move_points: Optional[float] = None
    move_start: Optional[float] = None
    move_end: Optional[float] = None
    swing_time: Optional[datetime] = None
    extreme_time: Optional[datetime] = None
    first_leg_time: Optional[datetime] = None

    activation_time: Optional[datetime] = None
    activation_price: Optional[float] = None
    active_side: Optional[str] = None
    selected_strike: Optional[int] = None
    leg_id: Optional[str] = None

    signal: Optional[dict] = None
    end_reason: str = ""
    last_event_kind: Optional[str] = None
    updated_at: datetime = field(default_factory=lambda: datetime.now(IST))
    calculations: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_move_detected(
        cls,
        *,
        setup_name: str,
        event: FuturesEvent,
        engine: SwingReversalEngine,
        setup_id: Optional[str] = None,
    ) -> "LiveSetup":
        created_at = event.candle_time or event.extreme_time or datetime.utcnow()
        setup = cls(
            setup_id=setup_id or f"{created_at.date().isoformat()}_{uuid.uuid4().hex[:8]}",
            setup_name=setup_name,
            created_at=created_at,
            swing_direction=event.direction,
            move_points=event.move_points,
            move_start=event.move_start,
            move_end=event.move_end,
            swing_time=event.swing_time,
            extreme_time=event.extreme_time,
            first_leg_time=event.first_leg_time,
            last_event_kind=event.kind,
            updated_at=created_at,
        )
        setup.update_from_engine(engine, event=event)
        return setup

    def update_from_engine(
        self,
        engine: SwingReversalEngine,
        *,
        event: Optional[FuturesEvent] = None,
    ) -> None:
        st = engine.setup
        self.updated_at = (event.candle_time if event else None) or datetime.now(IST)
        self.calculations = snapshot_engine_setup(engine)
        self.swing_direction = st.move_direction or self.swing_direction
        self.move_points = st.move_points or self.move_points
        self.move_start = st.move_start_price or self.move_start
        self.move_end = st.move_end_price or self.move_end
        self.swing_time = st.swing_time or self.swing_time
        self.first_leg_time = st.first_leg_time or self.first_leg_time
        self.activation_time = st.activation_time or self.activation_time
        self.activation_price = st.activation_price or self.activation_price
        self.active_side = st.active_side or self.active_side
        self.selected_strike = st.selected_strike or self.selected_strike
        if event is not None:
            self.last_event_kind = event.kind
            self.extreme_time = event.extreme_time or self.extreme_time

    def mark_activated(
        self,
        *,
        event: FuturesEvent,
        engine: SwingReversalEngine,
        leg_id: Optional[str] = None,
    ) -> None:
        self.status = "activated"
        self.leg_id = leg_id or self.leg_id
        self.activation_time = event.activation_time
        self.activation_price = event.activation_price
        self.active_side = "CE" if event.kind == "seller_activated" else "PE"
        self.selected_strike = event.strike
        self.update_from_engine(engine, event=event)

    def mark_signal(self, signal: dict, engine: SwingReversalEngine) -> None:
        self.status = "signaled"
        self.signal = signal
        self.update_from_engine(engine)

    def close(self, reason: str, engine: Optional[SwingReversalEngine] = None) -> None:
        self.status = "closed"
        self.end_reason = reason
        self.updated_at = datetime.now(IST)
        if engine is not None:
            self.calculations = snapshot_engine_setup(engine)
