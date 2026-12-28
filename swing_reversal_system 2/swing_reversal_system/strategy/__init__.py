"""
Strategy layer for the BankNifty swing reversal system.

This package now contains a **self-contained** copy of the swing reversal engine
and BankNifty strategy wrapper so the whole system can be shipped as a single
folder.
"""

from .swing_reversal_engine import (  # noqa: F401
    Candle,
    SetupState,
    SwingReversalEngine,
    FuturesEvent,
)
from .banknifty_swing_reversal_strategy import (  # noqa: F401
    BankNiftySwingReversalStrategy,
)

from .market_setups import (  # noqa: F401
    BaseSetupRules,
    Setup1Rules,
    Setup2Rules,
    Setup3Rules,
    setup_for_regime,
)

