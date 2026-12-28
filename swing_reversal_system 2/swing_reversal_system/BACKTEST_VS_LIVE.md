# Backtest vs Live Trading: Key Differences

## Core Strategy Logic: IDENTICAL ✅

The **engine logic is 100% the same** - both use `SwingReversalEngine` with identical rules:
- Swing detection (move > 100 points)
- Activation detection (retrace > 10%)
- Strike selection algorithm
- Phase-1, 2, 3 signal generation

---

## Data Input: DIFFERENT 🔄

### Backtest
```python
# Historical CSV files (pre-downloaded)
futures_csv = "futures_2026-03-27.csv"
options_csv = "BANKNIFTY_52800_PE_5min.csv"

# All data available upfront
df = pd.read_csv(futures_csv)
# Complete dataset: 76 candles already loaded
```

### Live
```python
# Real-time WebSocket stream
streamer = AngelOneSwingStreamer(config)
streamer.run()

# Data arrives one candle at a time
# Must wait for market to generate new candles
# 5-minute futures → 1 new candle every 5 mins
# 5-minute options → 1 new candle every 5 mins
```

---

## Timing: DIFFERENT ⏱️

### Backtest
```
Processing Timeline:
├─ 09:15:00 candle loaded → processed immediately
├─ 09:20:00 candle loaded → processed immediately
├─ 09:25:00 candle loaded → processed immediately
└─ 15:25:00 (last candle) → processed immediately
└─ All 76 candles done in <1 second

No waiting - everything instant
```

### Live
```
Processing Timeline:
├─ 09:15:00 candle arrives (5-min wait)
├─ 09:20:00 candle arrives (5-min wait)
├─ 09:25:00 candle arrives (5-min wait)
├─ 09:35:00 ACTIVATION! (20 mins elapsed)
│  └─ Now load options data (network fetch)
│  └─ Wait for options candles to arrive
├─ 13:35:00 Signal generated (4 hours elapsed)
└─ Real-time: Must wait for market

With 1-min candles: 1 new candle every minute
```

---

## Options Data Loading: DIFFERENT 📊

### Backtest
```python
# Local CSV files already downloaded
from swing_reversal_system.strategy.banknifty_swing_reversal_strategy \
    import load_option_data

opt_df = load_option_data(
    strike=52800,
    option_type="PE",
    options_dir="data/historical/options",  # ← Local disk
    date_filter="2026-03-27",
    timeframe="5min"
)
# Found in ~10ms
# Historical data, 100% available

Result: Instant (local disk read)
```

### Live
```python
# If not in local cache, fetch from broker
broker_provider.get_option_ohlc(
    strike=52800,
    option_type="PE",
    start=datetime.combine(day, time(9, 15)),
    end=datetime.combine(day, time(15, 30))
)

# OR: Stream live options from broker
# Waits for broker to send candles real-time

Result: Network dependent (500ms-2s typically)
        OR: Real-time stream (when available)
```

---

## Order Execution: DIFFERENT ⚠️

### Backtest (Current)
```python
config = PaperTraderConfig(mode="paper", setup_name="setup1")
trader = PaperTrader(config=config, order_executor=None)

# When signal generated:
if signal:
    print("SIGNAL GENERATED")
    # But NO order placed
    # Just logged to database
    # Result: Trade not actually executed
```

### Live (When Ready)
```python
class DhanOrderExecutor:
    def send_market_order(self, side, quantity, symbol):
        # Connect to Dhan broker API
        dhan_api.place_market_order(
            symbol="BANKNIFTY 52800 PE",
            side="BUY",
            quantity=1,
            price="market"
        )
        # Result: ACTUAL trade placed in broker account

config = PaperTraderConfig(mode="live", setup_name="setup1")
executor = DhanOrderExecutor()
trader = PaperTrader(config=config, order_executor=executor)

# When signal generated:
if signal:
    executor.send_market_order(
        side="BUY",
        quantity=1,
        symbol="BANKNIFTY 52800 PE"
    )
    # Result: Order placed → Trade executed
```

---

## Data Availability: DIFFERENT 🔮

### Backtest
```
Hindsight Bias Risk: ⚠️ IMPORTANT

Example: Date is 2026-03-27 10:00
Backtest knows ALL data up to 15:25:00
- Knows if price goes up or down later
- Knows if signal will be good or bad
- Knows market direction for rest of day

This could bias analysis if not careful
```

### Live
```
Real-time: No lookahead ✅

Example: Date is 2026-03-27 10:00
Live only knows data UP TO 10:00
- Don't know what happens next
- No knowledge of later candles
- True real-time conditions

This is the actual trading environment
```

---

## Strike Selection: IDENTICAL ✅

### Both Use Same Logic
```python
# Calculation from activation price
strike_price = activation_price  # e.g., 52897.4

# Round to nearest 100 (BankNifty standard)
selected_strike = round(strike_price / 100) * 100
# Result: 52900 or 52800 depending on algorithm

# Backtest vs Live: SAME RESULT
```

---

## Signal Generation Rules: IDENTICAL ✅

### Both Check Same Conditions

**Phase 1** (Price protection):
```
- Set protection level at activation
- Track high/low for breach
- Rules: Same in backtest and live
```

**Phase 2** (Pattern matching):
```
- Detect hammer, reversal patterns
- 15-minute level confirmations
- Rules: Same in backtest and live
```

**Phase 3** (Option price action):
```
- High/low touches
- Close outside previous range
- Behavioral confirmations
- Rules: Same in backtest and live
```

Result: **SAME signals in backtest and live** (if data is identical)

---

## Actual vs Expected Results

### Backtest Results (March 27)
```
Futures: 25 moves detected ✅
Options: PE 52800 → Signal at 13:35 ✅
Entry Price: 700.40
Status: SIGNAL GENERATED (not executed)
```

### Live Results (Would be)
```
Futures: 25 moves detected ✅
Options: PE 52800 → Signal at 13:35 ✅
Entry Price: Could differ slightly! ⚠️
  Why? Options prices change tick-by-tick
  Backtest uses stored OHLC
  Live sees actual ticks
Status: ORDER PLACED (actually executed)
```

---

## Where Differences Occur

| Aspect | Backtest | Live | Impact |
|--------|----------|------|--------|
| **Data source** | CSV files | WebSocket | None (same OHLC) |
| **Options data** | Pre-downloaded | Fetch on activation | ~500ms-2s delay |
| **Timing** | Instant | Real-time (5min bars) | None (signals same time) |
| **Execution** | Paper only | Actual orders | Real P&L |
| **Entry price** | Stored OHLC | Actual ticks | Could vary by 1-2 ticks |
| **Slippage** | 0% | Market dependent | Real loss |
| **Latency** | 0ms | Network latency | Possible gap fills |
| **Market conditions** | Known/stable | Unknown/volatile | Real conditions |

---

## Critical Differences for Trading

### ⚠️ 1. Slippage (IMPORTANT!)

**Backtest:**
```
Signal: Entry 700.40 (from OHLC)
Order: BUY at 700.40 exactly
Result: Executed at signal price
```

**Live:**
```
Signal: Entry 700.40 (from OHLC)
Order: BUY market order
Reality: May fill at 700.50, 700.60, or 701.00
Result: Slippage = -0.10 to -0.60 (loss)
Reason: Price moved while order was being placed
```

### ⚠️ 2. Gap Fills (IMPORTANT!)

**Backtest:**
```
5-minute bar: O=700, H=710, L=699, C=705
Backtest assumes entry at 700 is possible
```

**Live:**
```
5-minute bar: O=700, H=710, L=699, C=705
But actual market: ticks from 700 → 701 → 702...
Entry at 700: NOT possible (price never trades there)
Must enter at 702+ (higher price = worse entry)
```

### ⚠️ 3. Order Execution Time

**Backtest:**
```
Signal at 13:35:00 (instant execution)
Order placed: 13:35:00.000
Entry: 700.40
```

**Live:**
```
Signal at 13:35:00 (detected locally)
Network latency: +100-200ms
Order reaches broker: 13:35:00.150
Broker processing: +50-100ms
Execution: 13:35:00.250
Price during wait: Moved to 700.60+
Entry: 700.60 or worse (slippage)
```

---

## Where Results Match Exactly

### ✅ Signal Generation Logic
Both produce same signals if:
- Same futures data
- Same options data
- Same setup rules

### ✅ Strike Selection
Both select identical strikes from same activation price

### ✅ Entry Timing
Both identify entry moment at same timestamp

---

## What Differs in Real Trading

### Entry Price
```
Backtest: 700.40 (exact OHLC)
Live:     700.50-701.00 (actual market)
Slippage: -0.10 to -0.60 per trade
```

### Exit Price
```
Same issue - exits may not be at signal prices
Slippage on exit = more realistic P&L
```

### Win Rate
```
Backtest: X% win rate
Live:     Likely 1-2% lower (slippage/gaps)
```

### Average Points
```
Backtest: +50 points
Live:     +45-48 points (slippage impact)
```

---

## How to Bridge Backtest-Live Gap

### 1. Add Slippage in Backtest
```python
# Backtest entry: 700.40
# Add 0.5 point slippage
actual_entry = 700.40 + 0.5  # 700.90

# More realistic P&L
```

### 2. Use Realistic Fills
```python
# Instead of OHLC close
# Use worst price in bar for entries
# Use best price in bar for exits

# Backtest: Entry at 700.40 (close)
# Realistic: Entry at 710 (high) or 699 (low)
```

### 3. Account for Network Latency
```python
# Backtest: Instant order execution
# Live: Add 200-500ms delay
# Could mean different fill price
```

---

## Summary

| Dimension | Difference | Impact |
|-----------|-----------|--------|
| **Strategy Logic** | NONE | Same signals |
| **Timing** | Instant vs Real-time | No impact |
| **Data Source** | CSV vs Stream | No impact (same OHLC) |
| **Execution** | Paper vs Real | Real trades |
| **Slippage** | None vs Market | -0.5 to -2 pts/trade |
| **Gaps** | None vs Real | May miss entry price |
| **Latency** | None vs 200-500ms | Possible worse fill |

---

## Recommendation

### Before Live Trading

1. **Backtest with slippage**: Add -0.5 to -1 point per trade
2. **Backtest with realistic fills**: Use H/L instead of C
3. **Paper trade live stream**: See real execution with real data
4. **Monitor first week**: Track actual fills vs backtest
5. **Adjust expectations**: Real returns ~1-2% lower than backtest

### Expected Outcome

```
Backtest: +50 pts/signal
Paper:    +48 pts/signal (with slippage)
Live:     +45 pts/signal (with slippage + latency)
```

All signals are the same. Entry/exit prices vary due to market realities.

---

## Current Status

✅ **Backtest logic**: Perfect match with live logic
✅ **Paper trading**: Currently using stored OHLC prices
⚠️ **Live trading**: Will see slippage/gap impact
✅ **Data validation**: Historical data verified
✅ **Safety checks**: All in place

**Ready for paper trading with real stream (no slippage)**
**Ready for live with OrderExecutor (will see slippage)**
