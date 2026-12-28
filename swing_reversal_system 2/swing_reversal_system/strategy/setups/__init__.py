from __future__ import annotations

from typing import Optional, Protocol

from ..market_setups import BaseSetupRules, Setup1Rules, Setup2Rules, Setup3Rules


class SetupImpl(Protocol):
    def feed_futures_candle(self, engine, candle): ...
    def feed_option_candle(self, engine, candle, option_candles): ...


def get_setup_impl(rules: BaseSetupRules) -> SetupImpl:
    """
    Map setup rules to an implementation.

    For now, Setup2/Setup3 implementations reuse Setup1 logic until you
    introduce true regime-specific branching.
    """
    # Local imports to avoid circular dependencies.
    from .setup1.impl import Setup1Impl
    from .setup2.impl import Setup2Impl
    from .setup3.impl import Setup3Impl

    if isinstance(rules, Setup3Rules):
        return Setup3Impl()
    if isinstance(rules, Setup2Rules):
        return Setup2Impl()
    return Setup1Impl()

