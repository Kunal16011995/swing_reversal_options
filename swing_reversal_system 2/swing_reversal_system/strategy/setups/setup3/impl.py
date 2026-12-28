from __future__ import annotations

# Setup3 uses a custom futures path and Setup3 options path.
from .futures import feed_futures_candle as _feed_futures_candle
from .options import feed_option_candle as _feed_option_candle


class Setup3Impl:
    def feed_futures_candle(self, engine, candle):
        return _feed_futures_candle(engine, candle)

    def feed_option_candle(self, engine, candle, option_candles):
        return _feed_option_candle(engine, candle, option_candles)

