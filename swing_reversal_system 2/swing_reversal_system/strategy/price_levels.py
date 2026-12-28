#!/usr/bin/env python3
"""
Centralised methods for Decision Box price level calculations.

All UDP/LDP, Parameter, and Target formulas live here so that both the
engines and backtests use the same definitions.

**Primary rule (engine / backtest):** UDP/LDP are chosen from the active **setup**
(``setup1`` / ``setup2`` / ``setup3`` on ``BaseSetupRules.name``):

  - **setup1** — UDP = close + sqrt(close) * pi / 2,  LDP = close + sqrt(close) * pi / 2.9
  - **setup2** — UDP = close + sqrt(close) * pi,     LDP = close + sqrt(close) * pi / 1.2
  - **setup3** — UDP = same as setup2 (close + sqrt(close) * pi), LDP = close + sqrt(close) * pi / 1.9

When ``setup_name`` is omitted, fall back to env + calendar (see ``_udp_ldp_mode``).
"""

from __future__ import annotations

import math
import os
from datetime import date, datetime
from typing import Optional, Union

# From this date (inclusive), default fallback uses the "new" pair when no setup/env override.
UDP_LDP_NEW_FORMULA_FROM = date(2026, 2, 25)


def _mode_from_setup_name(setup_name: str) -> Optional[str]:
    """
    Map human setup id to internal mode label (legacy / new / v3).

    Returns None if unknown.
    """
    k = (setup_name or "").strip().lower()
    if k in ("setup1", "1"):
        return "legacy"
    if k in ("setup2", "2"):
        return "new"
    if k in ("setup3", "3"):
        return "s3"
    return None


def _udp_ldp_mode(
    ref_date: Optional[Union[date, datetime]] = None,
    *,
    setup_name: Optional[str] = None,
) -> str:
    """
    Return which UDP/LDP variant to use.

    Priority:
      1. ``setup_name`` → setup1/setup2/setup3 mapping (see module docstring)
      2. ``SR_FORCE_LEGACY_UDP_LDP`` == "1"  → "legacy" everywhere
      3. ``SR_UDP_LDP_VARIANT`` in {"legacy","new","v3"}
      4. Default date-based rule (when ref_date set):
           - before 25 Feb 2026   → "legacy"
           - from 25 Feb 2026 on → "new"
      5. No ref_date → "legacy"

    Internal labels:
      - "legacy": UDP = close + sqrt(close) * pi / 2,   LDP = close + sqrt(close) * pi / 2.9
      - "new":    UDP = close + sqrt(close) * pi,      LDP = close + sqrt(close) * pi / 1.2
      - "v3":     (env-only) UDP = close + sqrt(close) * pi / 1.2, LDP = close + sqrt(close) * pi / 2
      - "s3":     setup3: UDP = same as setup2, LDP = close + sqrt(close) * pi / 1.9
    """
    if setup_name:
        m = _mode_from_setup_name(setup_name)
        if m is not None:
            return m

    if os.getenv("SR_FORCE_LEGACY_UDP_LDP") == "1":
        return "legacy"

    variant = os.getenv("SR_UDP_LDP_VARIANT")
    if variant in {"legacy", "new", "v3"}:
        return variant

    if ref_date is None:
        return "legacy"
    d = ref_date.date() if hasattr(ref_date, "date") else ref_date
    return "new" if d >= UDP_LDP_NEW_FORMULA_FROM else "legacy"


def _use_new_udp_ldp(
    ref_date: Optional[Union[date, datetime]] = None,
    *,
    setup_name: Optional[str] = None,
) -> bool:
    """True when mode is not legacy."""
    return _udp_ldp_mode(ref_date, setup_name=setup_name) != "legacy"


def udp_from_pattern_close(
    close: float,
    ref_date: Optional[Union[date, datetime]] = None,
    *,
    setup_name: Optional[str] = None,
) -> float:
    """
    Upper Decision Price (UDP) from the pattern candle close.
    Prefer passing ``setup_name`` (``setup1`` / ``setup2`` / ``setup3``) from ``engine.rules.name``.
    """
    mode = _udp_ldp_mode(ref_date, setup_name=setup_name)
    if mode == "new":
        return math.sqrt(close) * math.pi + close
    if mode == "s3":
        return math.sqrt(close) * math.pi + close
    if mode == "v3":
        return math.sqrt(close) * math.pi / 1.2 + close
    return math.sqrt(close) * math.pi / 2 + close


def ldp_from_pattern_close(
    close: float,
    ref_date: Optional[Union[date, datetime]] = None,
    *,
    setup_name: Optional[str] = None,
) -> float:
    """
    Lower Decision Price (LDP) from the pattern candle close.
    Prefer passing ``setup_name`` (``setup1`` / ``setup2`` / ``setup3``) from ``engine.rules.name``.
    """
    mode = _udp_ldp_mode(ref_date, setup_name=setup_name)
    if mode == "new":
        return math.sqrt(close) * math.pi / 1.2 + close
    if mode == "s3":
        return math.sqrt(close) * math.pi / 1.9 + close
    if mode == "v3":
        return math.sqrt(close) * math.pi / 2 + close
    return math.sqrt(close) * math.pi / 2.9 + close


def parameter_from_pattern_close(close: float) -> float:
    """
    Parameter level from the pattern candle close.

    Per spec:
        Parameter = close + sqrt(close / 2) * pi / 2.9
    """
    return math.sqrt(close / 2.0) * math.pi / 2.9 + close


def target_from_pattern_close(close: float) -> float:
    """
    Target level from the pattern candle close.

    Per spec:
        Target = close + sqrt(close) * pi
    """
    return math.sqrt(close) * math.pi + close
