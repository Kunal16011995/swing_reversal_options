#!/usr/bin/env python3
"""
State persistence: save/load live setup records to SQLite.

Allows recovery after crash, audit trail, and performance analysis.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from swing_reversal_system.live.setup_tracker import LiveSetup

logger = logging.getLogger(__name__)


class SetupDB:
    """SQLite persistence for live setups."""

    def __init__(self, db_path: str = "./trade_setups.db"):
        self.db_path = Path(db_path)
        self._ensure_schema()

    @staticmethod
    def _clean_dict_for_json(d: dict) -> dict:
        """Recursively convert non-JSON-serializable types in dict."""
        from datetime import datetime
        cleaned = {}
        for k, v in d.items():
            if isinstance(v, datetime):
                cleaned[k] = v.isoformat()
            elif isinstance(v, dict):
                cleaned[k] = SetupDB._clean_dict_for_json(v)
            elif isinstance(v, (list, tuple)):
                cleaned[k] = [
                    c.isoformat() if isinstance(c, datetime) else c
                    for c in v
                ]
            else:
                cleaned[k] = v
        return cleaned

    def _ensure_schema(self) -> None:
        """Create tables if they don't exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS setups (
                    setup_id TEXT PRIMARY KEY,
                    setup_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    swing_direction TEXT,
                    move_points REAL,
                    move_start REAL,
                    move_end REAL,
                    swing_time TEXT,
                    extreme_time TEXT,
                    first_leg_time TEXT,
                    activation_time TEXT,
                    activation_price REAL,
                    active_side TEXT,
                    selected_strike INTEGER,
                    leg_id TEXT,
                    signal TEXT,
                    end_reason TEXT,
                    updated_at TEXT NOT NULL,
                    calculations TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_setup_status
                ON setups(status, updated_at DESC)
                """
            )
            conn.commit()
        logger.debug(f"Schema ensured at {self.db_path}")

    def save(self, setup: LiveSetup) -> None:
        """Save setup to database."""
        # Convert calculations dict to JSON-serializable format
        calculations_clean = self._clean_dict_for_json(setup.calculations or {})
        calculations_json = json.dumps(calculations_clean)

        # Convert signal dict to JSON-serializable format
        signal_json = None
        if setup.signal:
            signal_clean = self._clean_dict_for_json(setup.signal)
            signal_json = json.dumps(signal_clean)

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO setups (
                    setup_id, setup_name, created_at, status,
                    swing_direction, move_points, move_start, move_end,
                    swing_time, extreme_time, first_leg_time,
                    activation_time, activation_price, active_side,
                    selected_strike, leg_id, signal, end_reason,
                    updated_at, calculations
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    setup.setup_id,
                    setup.setup_name,
                    setup.created_at.isoformat(),
                    setup.status,
                    setup.swing_direction,
                    setup.move_points,
                    setup.move_start,
                    setup.move_end,
                    setup.swing_time.isoformat() if setup.swing_time else None,
                    setup.extreme_time.isoformat() if setup.extreme_time else None,
                    setup.first_leg_time.isoformat() if setup.first_leg_time else None,
                    setup.activation_time.isoformat() if setup.activation_time else None,
                    setup.activation_price,
                    setup.active_side,
                    setup.selected_strike,
                    setup.leg_id,
                    signal_json,
                    setup.end_reason,
                    setup.updated_at.isoformat(),
                    calculations_json,
                ),
            )
            conn.commit()

    def get(self, setup_id: str) -> Optional[LiveSetup]:
        """Load setup from database."""
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM setups WHERE setup_id = ?",
                (setup_id,),
            ).fetchone()

        if not row:
            return None

        return self._row_to_setup(row)

    def get_active(self) -> List[LiveSetup]:
        """Load all active setups."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM setups
                WHERE status IN ('swing_detected', 'activated')
                ORDER BY created_at DESC
                """
            ).fetchall()

        return [self._row_to_setup(row) for row in rows]

    def get_recent(self, limit: int = 100) -> List[LiveSetup]:
        """Get most recently updated setups."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM setups
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [self._row_to_setup(row) for row in rows]

    def get_signals(self, limit: int = 100) -> List[LiveSetup]:
        """Get setups that generated signals."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM setups
                WHERE status = 'signaled'
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [self._row_to_setup(row) for row in rows]

    @staticmethod
    def _row_to_setup(row: tuple) -> LiveSetup:
        """Convert database row to LiveSetup object."""
        (
            setup_id,
            setup_name,
            created_at_str,
            status,
            swing_direction,
            move_points,
            move_start,
            move_end,
            swing_time_str,
            extreme_time_str,
            first_leg_time_str,
            activation_time_str,
            activation_price,
            active_side,
            selected_strike,
            leg_id,
            signal_str,
            end_reason,
            updated_at_str,
            calculations_str,
        ) = row

        def parse_dt(s: Optional[str]) -> Optional[datetime]:
            return datetime.fromisoformat(s) if s else None

        return LiveSetup(
            setup_id=setup_id,
            setup_name=setup_name,
            created_at=datetime.fromisoformat(created_at_str),
            status=status,
            swing_direction=swing_direction,
            move_points=move_points,
            move_start=move_start,
            move_end=move_end,
            swing_time=parse_dt(swing_time_str),
            extreme_time=parse_dt(extreme_time_str),
            first_leg_time=parse_dt(first_leg_time_str),
            activation_time=parse_dt(activation_time_str),
            activation_price=activation_price,
            active_side=active_side,
            selected_strike=selected_strike,
            leg_id=leg_id,
            signal=json.loads(signal_str) if signal_str else None,
            end_reason=end_reason,
            updated_at=datetime.fromisoformat(updated_at_str),
            calculations=json.loads(calculations_str) if calculations_str else {},
        )

    def export_csv(self, output_path: str) -> None:
        """Export all setups to CSV for analysis."""
        import csv

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM setups ORDER BY updated_at DESC")

            if not rows:
                logger.warning("No setups to export")
                return

            with open(output_path, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=[col[0] for col in conn.description])
                writer.writeheader()
                for row in rows:
                    writer.writerow(dict(row))

        logger.info(f"Exported {len(rows)} setups to {output_path}")

    def stats(self) -> Dict[str, int]:
        """Get statistics on stored setups."""
        with sqlite3.connect(self.db_path) as conn:
            stats = {}
            for status in ["swing_detected", "activated", "signaled", "closed"]:
                count = conn.execute(
                    "SELECT COUNT(*) FROM setups WHERE status = ?",
                    (status,),
                ).fetchone()[0]
                stats[status] = count
            stats["total"] = conn.execute("SELECT COUNT(*) FROM setups").fetchone()[0]

        return stats
