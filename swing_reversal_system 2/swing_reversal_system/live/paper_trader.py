#!/usr/bin/env python3
"""
Paper-trading harness for the BankNifty swing reversal strategy.

Design goals:
  - Feed live/streamed futures and option candles into the SwingReversalEngine.
  - Mirror the exact same logic as the backtest engine.
  - Provide a simple switch from paper → live once order placement is wired.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import List, Literal, Optional, Protocol
import logging
import signal
import threading

import os
import pytz

from swing_reversal_system.strategy import Candle, SwingReversalEngine, FuturesEvent
from swing_reversal_system.strategy.market_setups import setup_for_regime
from swing_reversal_system.backtest.providers import (
    BrokerDataProvider,
    NoopBrokerDataProvider,
)
from swing_reversal_system.live.setup_tracker import LiveSetup

logger = logging.getLogger(__name__)
IST = pytz.timezone('Asia/Kolkata')


class TimeoutError(Exception):
    """Raised when an operation times out."""
    pass


def _timeout_handler(signum, frame):
    raise TimeoutError("Operation timed out")


@dataclass
class PaperTraderConfig:
  """Configuration for a paper-trading session."""

  broker: Literal["dhan"]
  instrument: str = "BANKNIFTY"
  mode: Literal["paper", "live"] = "paper"
  setup_name: Literal["setup1", "setup2", "setup3"] = "setup1"
  min_move_points: float = 100.0
  swing_lookback_candles: Optional[int] = None
  phase3_enable_reverse_hammer_trigger: bool = False
  phase3_use_15min_close_for_levels: Optional[bool] = None
  phase3_parameter_wick_cross_without_close: Optional[bool] = None
  setup1_futures_move_detector: Optional[str] = None
  setup1_odr_str_from_first_15m_at_925: Optional[bool] = None
  setup1_futures_require_higher_high_leg: Optional[bool] = None
  setup1_phase2_pattern_source: Optional[str] = None


def setup_rules_from_config(config: PaperTraderConfig):
  """Build live rules with the same override shape as the backtest runner."""
  kwargs = {"min_move_points": config.min_move_points}
  if config.swing_lookback_candles is not None:
    kwargs["swing_lookback_candles"] = config.swing_lookback_candles
  if config.phase3_enable_reverse_hammer_trigger:
    kwargs["phase3_enable_reverse_hammer_trigger"] = True
  if config.phase3_use_15min_close_for_levels is not None:
    kwargs["phase3_use_15min_close_for_levels"] = config.phase3_use_15min_close_for_levels
  if config.phase3_parameter_wick_cross_without_close is not None:
    kwargs["phase3_parameter_wick_cross_without_close"] = config.phase3_parameter_wick_cross_without_close

  setup_key = (config.setup_name or "").strip().lower()
  if setup_key in ("1", "setup1", "bull", "trend"):
    if config.setup1_futures_move_detector is not None:
      kwargs["setup1_futures_move_detector"] = config.setup1_futures_move_detector
    if config.setup1_odr_str_from_first_15m_at_925 is not None:
      kwargs["setup1_odr_str_from_first_15m_at_925"] = config.setup1_odr_str_from_first_15m_at_925
    if config.setup1_futures_require_higher_high_leg is not None:
      kwargs["setup1_futures_require_higher_high_leg"] = config.setup1_futures_require_higher_high_leg
    if config.setup1_phase2_pattern_source is not None:
      kwargs["setup1_phase2_pattern_source"] = config.setup1_phase2_pattern_source

  return setup_for_regime(config.setup_name, **kwargs)


class OrderExecutor(Protocol):
  """
  Abstract interface for placing/cancelling orders.

  A Dhan-backed implementation can be dropped in later; for now this is
  intentionally minimal to keep the engine wiring clear.
  """

  def send_market_order(
    self,
    side: Literal["BUY", "SELL"],
    quantity: int,
    symbol: str,
  ) -> None:
    ...


class PaperTrader:
  """
  Thin wrapper that connects an incoming futures/options data stream to
  the SwingReversalEngine and optionally executes paper trades.
  """

  def __init__(
    self,
    config: PaperTraderConfig,
    order_executor: Optional[OrderExecutor] = None,
    broker_provider: Optional[BrokerDataProvider] = None,
  ) -> None:
    self.config = config

    # Validate: live mode requires an order executor
    if config.mode == "live" and order_executor is None:
      raise ValueError(
        "order_executor is required when mode='live'. "
        "Paper trading mode does not execute orders."
      )

    self.engine = SwingReversalEngine(
      setup_rules=setup_rules_from_config(config)
    )
    self.order_executor = order_executor
    self.broker_provider: BrokerDataProvider = broker_provider or NoopBrokerDataProvider()
    self.setups: List[LiveSetup] = []
    self.current_setup: Optional[LiveSetup] = None

    logger.info(
      "PaperTrader initialized: setup=%s mode=%s",
      config.setup_name,
      config.mode,
    )

  def active_setup(self) -> Optional[LiveSetup]:
    """Current live setup record, created when futures swing is detected."""
    return self.current_setup

  def _record_futures_event(self, ev: Optional[FuturesEvent]) -> None:
    if ev is None:
      if (
        self.current_setup is not None
        and self.current_setup.status == "swing_detected"
        and not self.engine.setup.move_detected
        and self.engine.setup.active_side is None
      ):
        self.current_setup.close("futures_setup_invalidated", self.engine)
        self.current_setup = None
      return

    if ev.kind == "move_detected":
      self.current_setup = LiveSetup.from_move_detected(
        setup_name=self.config.setup_name,
        event=ev,
        engine=self.engine,
      )
      self.setups.append(self.current_setup)
      return

    if ev.kind in ("seller_activated", "buyer_activated"):
      if self.current_setup is None:
        self.current_setup = LiveSetup.from_move_detected(
          setup_name=self.config.setup_name,
          event=ev,
          engine=self.engine,
        )
        self.setups.append(self.current_setup)
      self.current_setup.mark_activated(event=ev, engine=self.engine)

  def on_futures_candle(
    self,
    ts: datetime,
    open_price: float,
    high: float,
    low: float,
    close: float,
    volume: float = 0.0,
  ) -> Optional[FuturesEvent]:
    """Feed a completed futures candle into the engine and return any event."""
    candle = Candle(
      time=ts,
      open=open_price,
      high=high,
      low=low,
      close=close,
      volume=volume,
    )
    ev = self.engine.feed_futures_candle(candle)
    self._record_futures_event(ev)
    return ev

  def on_option_candle(
    self,
    ts: datetime,
    open_price: float,
    high: float,
    low: float,
    close: float,
    volume: float = 0.0,
  ) -> Optional[dict]:
    """Feed a completed option candle for the currently selected strike and return any signal."""
    candle = Candle(
      time=ts,
      open=open_price,
      high=high,
      low=low,
      close=close,
      volume=volume,
    )
    option_candles = getattr(self.engine, "option_candles", None) or []
    signal = self.engine.feed_option_candle(candle, option_candles)
    if self.current_setup is not None:
      if self.engine.setup.active_side is None and self.current_setup.status != "signaled":
        self.current_setup.close("engine_reset", self.engine)
        self.current_setup = None
      else:
        self.current_setup.update_from_engine(self.engine)
    if not signal:
      return None

    if self.current_setup is not None:
      self.current_setup.mark_signal(signal, self.engine)

    # At this point a BUY signal is generated.
    if self.order_executor and self.config.mode == "live":
      side: Literal["BUY", "SELL"] = "BUY"
      symbol = f"{self.config.instrument} {signal['strike']} {signal['active_side']}"
      self.order_executor.send_market_order(side=side, quantity=1, symbol=symbol)
    return signal

  # ---------------------------------------------------------------------------
  # Historical replay helpers (mirror backtest data feeding)
  # ---------------------------------------------------------------------------

  @staticmethod
  def _load_futures_df(futures_path: str):
    import pandas as pd
    if not os.path.exists(futures_path):
      raise FileNotFoundError(f"Futures file not found: {futures_path}")
    df = pd.read_csv(futures_path)
    if "timestamp" in df.columns:
      df["timestamp"] = pd.to_datetime(df["timestamp"])
    elif "time" in df.columns:
      df["timestamp"] = pd.to_datetime(df["time"])
    else:
      df["timestamp"] = pd.to_datetime(df.iloc[:, 0])
    for col in ("open", "high", "low", "close"):
      if col not in df.columns and col.capitalize() in df.columns:
        df[col] = df[col.capitalize()]
    return df.sort_values("timestamp").reset_index(drop=True)

  def replay_historical_day(
    self,
    futures_path: str,
    options_base_dir: str,
    day: date,
  ) -> List[dict]:
    """
    Simple paper-trading replay for a single day using the same data
    feeding pattern as the backtest:

      - Stream futures candles into the engine until an activation occurs.
      - When activation fires, load the corresponding option series for the
        selected strike/side and stream its candles to generate signals.

    Returns a list of signal dicts generated during this day.
    """
    df = self._load_futures_df(futures_path)
    df = df[df["timestamp"].dt.date == day]
    if df.empty:
      return []

    self.engine.reset_setup()
    signals: List[dict] = []

    # 1) Feed futures and wait for activation.
    for _, row in df.iterrows():
      ts = row["timestamp"].to_pydatetime()
      ev = self.on_futures_candle(
        ts=ts,
        open_price=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row.get("volume", 0.0)),
      )
      if ev and ev.kind in ("seller_activated", "buyer_activated"):
        break

    if self.engine.setup.active_side is None or self.engine.setup.selected_strike is None:
      return signals

    side = self.engine.setup.active_side
    strike = self.engine.setup.selected_strike

    # 2) Load and stream option candles for the activated strike/side.
    from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import load_option_data
    import pandas as pd
    opt_df = load_option_data(
      strike=strike,
      option_type=side,
      options_dir=options_base_dir,
      date_filter=day.isoformat(),
      timeframe="5min",
      extra_calendar_days_before=1,
    )

    # If no local historical options, try to download from broker provider.
    if (opt_df is None or opt_df.empty) and self.broker_provider is not None:
      from datetime import time as _time

      start_dt = datetime.combine(day, _time(9, 15))
      end_dt = datetime.combine(day, _time(15, 30))

      fetched = None
      try:
        # Set timeout for broker call (30 seconds)
        # Use threading-based timeout since signal doesn't work reliably on all platforms
        result = [None]
        error = [None]

        def fetch_with_timeout():
          try:
            result[0] = self.broker_provider.get_option_ohlc(
              strike=strike,
              option_type=side,
              start=start_dt,
              end=end_dt,
            )
          except Exception as e:
            error[0] = e

        thread = threading.Thread(target=fetch_with_timeout, daemon=False)
        thread.daemon = True
        thread.start()
        thread.join(timeout=30.0)  # Wait max 30 seconds

        if thread.is_alive():
          logger.error(
            "Broker call timed out for %s %d (>30s)",
            side,
            strike,
          )
        elif error[0]:
          logger.error(
            "Broker fallback failed for %s %d (day=%s): %s",
            side,
            strike,
            day.isoformat(),
            str(error[0]),
          )
        else:
          fetched = result[0]

      except Exception as e:
        logger.error(
          "Broker fallback exception for %s %d (day=%s): %s",
          side,
          strike,
          day.isoformat(),
          str(e),
        )

      if fetched is not None and not fetched.empty:
        df_fetch = fetched.copy()
        if "timestamp" not in df_fetch.columns:
          if "time" in df_fetch.columns:
            df_fetch["timestamp"] = pd.to_datetime(df_fetch["time"])
          else:
            df_fetch["timestamp"] = pd.to_datetime(df_fetch.iloc[:, 0])
        for col in ("open", "high", "low", "close"):
          if col not in df_fetch.columns and col.capitalize() in df_fetch.columns:
            df_fetch[col] = df_fetch[col.capitalize()]
        df_fetch = df_fetch.sort_values("timestamp").reset_index(drop=True)

        os.makedirs(options_base_dir, exist_ok=True)
        out_path = os.path.join(
          options_base_dir,
          f"BANKNIFTY_{strike}_{side}_1min.csv",
        )
        df_fetch.to_csv(out_path, index=False)
        opt_df = df_fetch
        logger.info(
          "Fetched %d option candles for %s %d via broker",
          len(df_fetch),
          side,
          strike,
        )
      elif fetched is None or fetched.empty:
        logger.warning(
          "No option data available for %s %d (local nor broker)",
          side,
          strike,
        )

    if opt_df is None or opt_df.empty:
      logger.warning(
        "Skipping option signal generation: no candles for %s %d on %s",
        side,
        strike,
        day.isoformat(),
      )
      return signals

    for _, orow in opt_df.iterrows():
      ots = orow["timestamp"]
      if not hasattr(ots, "to_pydatetime"):
        ots = pd.to_datetime(ots)
      sig = self.on_option_candle(
        ts=ots.to_pydatetime(),
        open_price=float(orow["open"]),
        high=float(orow["high"]),
        low=float(orow["low"]),
        close=float(orow["close"]),
        volume=float(orow.get("volume", 0.0)),
      )
      if sig:
        signals.append(sig)
        # For a single setup we can stop after the first signal;
        # callers can reset/replay if they want multiple.
        break

    return signals
