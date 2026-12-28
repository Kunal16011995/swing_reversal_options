# Paper Trading Setup - Potential Issues & Risks

## 1. **Critical Issues**

### 1.1 Order Execution Missing in Live Mode
**File**: `paper_trader.py`, lines 201-204
```python
if self.order_executor and self.config.mode == "live":
    self.order_executor.send_market_order(...)
```
**Issue**: The order executor is optional and defaults to `None`. If `mode="live"` but no executor is provided, orders silently fail without warning.
- No validation at startup to ensure executor is set when mode is "live"
- No error/warning logged when attempting live trade without executor
- **Risk**: Could trade with paper mode accidentally in live environment

**Fix**: Add validation in `PaperTrader.__init__()`:
```python
if self.config.mode == "live" and self.order_executor is None:
    raise ValueError("order_executor required for live mode")
```

### 1.2 Broker Provider Silently Falls Back to NoOp
**File**: `paper_trader.py`, line 107
```python
self.broker_provider: BrokerDataProvider = broker_provider or NoopBrokerDataProvider()
```
**Issue**: When option data is not available locally, the code attempts to fetch from broker (lines 284-313), but if broker_provider is NoopBrokerDataProvider, it will silently return None and stop processing.
- No warning logged when broker fallback fails
- Option trading may fail without clear reason
- **Risk**: Setups reach activation but never signal because no option candles are processed

**Fix**: Log when broker fallback fails:
```python
if opt_df is None or opt_df.empty:
    logger.warning(f"No option data for strike {strike}/{side}")
```

---

## 2. **Data Integrity Issues**

### 2.1 CSV Column Name Inconsistency Handling
**File**: `paper_trader.py`, lines 223-225; `simulate_paper_from_csv.py`, lines 101-106
- Code handles both lowercase and capitalized column names (open/Open, high/High, etc.)
- But this creates silent failures if columns are misnamed
- **Risk**: Data loaded incorrectly without error

**Fix**: Add strict column validation and clear error messages:
```python
required_cols = {"timestamp", "open", "high", "low", "close"}
if not required_cols.issubset(df.columns):
    raise ValueError(f"Missing columns: {required_cols - set(df.columns)}")
```

### 2.2 Timestamp Parsing Edge Cases
**File**: `simulate_paper_from_csv.py`, lines 81-99
- Multiple fallback attempts for timestamp parsing
- If all fail, the code returns an empty dataframe (line 99) without error
- **Risk**: Silent data loss

**Fix**: Raise explicit error:
```python
if df.empty:
    raise ValueError(f"Failed to parse any valid timestamps from {path}")
```

### 2.3 No Timezone Awareness
**All files using datetime**
- Datetimes are created as naive (no timezone info)
- Paper trade timing may be inconsistent if system timezone differs from market timezone (IST)
- **Risk**: Entry/exit times off by hours in backtesting or logs

**Fix**: Explicitly use IST timezone:
```python
import pytz
IST = pytz.timezone('Asia/Kolkata')
ts = datetime.fromisoformat(timestamp).replace(tzinfo=IST)
```

---

## 3. **State Management Issues**

### 3.1 LiveSetup Calculations Snapshot Can Become Stale
**File**: `setup_tracker.py`, lines 98-119
- `calculations` field is a dict snapshot of engine state
- Updated infrequently, only on certain events
- If accessed between updates, shows old state
- **Risk**: Confused debugging, incorrect trade decisions

### 3.2 Engine Reset Not Properly Isolated Between Setups
**File**: `paper_trader.py`, lines 117-125, 189-191
- When a setup is closed, the engine isn't reset
- Same engine object processes next setup
- Previous setup's candle history remains in engine
- **Risk**: New setups may inherit state from closed setups

**Fix**: Reset engine when closing setup in paper_trader mode:
```python
def close_setup(self, setup):
    setup.close(reason, self.engine)
    self.engine.reset_setup()  # Clear state
```

### 3.3 MultiSwingKeeper Leg ID Collisions Possible
**File**: `multi_swing_keeper.py`, line 197
```python
leg_id = f"{ts.date().isoformat()}_{uuid.uuid4().hex[:8]}"
```
**Issue**: Uses 8 hex characters from UUID - collision probability is non-zero, especially if many legs spawn in microseconds
- **Risk**: Duplicate leg IDs could cause one leg to be lost

**Fix**: Use full UUID:
```python
leg_id = f"{ts.date().isoformat()}_{uuid.uuid4().hex}"
```

---

## 4. **Error Handling & Logging Issues**

### 4.1 Silent Failures in Option Data Loading
**File**: `paper_trader.py`, lines 315-316
```python
if opt_df is None or opt_df.empty:
    return signals  # Silent return
```
- No logging of why options failed
- Called function can't distinguish between "no data found" and "data fetch failed"
- **Risk**: Bugs hard to diagnose in production

### 4.2 No Timeout Protection on Data Loads
**File**: `paper_trader.py`, lines 289-294
- `broker_provider.get_option_ohlc()` call has no timeout
- If broker hangs, entire replay blocks indefinitely
- **Risk**: Hung processes in live streaming

### 4.3 Insufficient Logging in MultiSwingKeeper
**File**: `multi_swing_keeper.py`
- No logging when max_open_legs exceeded (line 188-196)
- No logging when activation rejected
- **Risk**: Hard to debug why setups don't activate

---

## 5. **Configuration Issues**

### 5.1 Inconsistent Default Configurations
**File**: `paper_trader.py`, lines 28-45
- Many optional parameters default to None, with unclear semantics
- `phase3_enable_reverse_hammer_trigger` default behavior unclear
- `setup1_futures_move_detector` accepts None but no documentation on behavior

**Fix**: Document all default behaviors in docstring or add warnings

### 5.2 Setup Selection Case Sensitivity
**File**: `paper_trader.py`, line 59
```python
setup_key = (config.setup_name or "").strip().lower()
```
- Works correctly but fragile - relies on caller passing correct casing
- No validation that setup_name is one of expected values

**Fix**: Use Enum:
```python
from enum import Enum
class SetupName(str, Enum):
    SETUP1 = "setup1"
    SETUP2 = "setup2"
    SETUP3 = "setup3"
```

---

## 6. **Performance Issues**

### 6.1 Inefficient Option Candle Deduplication
**File**: `multi_swing_keeper.py`, lines 216-220
```python
def _already_has_option_bar(self, keeper: SwingLegKeeper, ts: datetime) -> bool:
    for c in keeper.engine.option_candles:
        if c.time == ts:
            return True
    return False
```
- O(n) scan every time an option candle arrives
- For 100+ candles per day, this becomes slow
- **Risk**: Streaming latency increases over time

**Fix**: Use set for deduplication:
```python
self.option_times: Set[datetime] = set()
if ts in self.option_times:
    return True
self.option_times.add(ts)
```

### 6.2 Deep Copy of Engine State at Fork
**File**: `multi_swing_keeper.py`, lines 36-40
- Uses `copy.deepcopy()` to fork engine
- Expensive operation for large objects
- Called every time activation occurs
- **Risk**: Stream latency spike on activation

---

## 7. **Testing & Validation Issues**

### 7.1 Paper Trader Tests Don't Cover Live Mode
**File**: `tests/test_live_setup_candle_replay.py`
- All tests use `mode="paper"`
- No tests for `mode="live"` with order executor
- **Risk**: Live mode bugs undetected

**Fix**: Add test:
```python
def test_live_mode_requires_executor(self):
    with self.assertRaises(ValueError):
        PaperTrader(
            config=PaperTraderConfig(mode="live"),
            order_executor=None
        )
```

### 7.2 No End-to-End Integration Tests
- Unit tests only
- No test of full futures→activation→option signal flow with real data
- **Risk**: Integration bugs

### 7.3 Missing Boundary Case Tests
- What happens if CSV has gaps (missing candles)?
- What if option strike doesn't exist for activated side?
- What if futures and options have different timestamps?
- **Risk**: Crashes in production on edge cases

---

## 8. **Production Deployment Issues**

### 8.1 No Circuit Breaker or Kill Switch
**File**: `run_paper_stream.py`
- Once streamer starts, no graceful pause/resume
- Only way to stop is Ctrl+C
- **Risk**: Can't stop trading without killing process

**Fix**: Add pause/resume capability:
```python
class Pausable:
    def __init__(self):
        self.paused = False
    
    def pause(self):
        self.paused = True
    
    def resume(self):
        self.paused = False
```

### 8.2 Broker Config Credentials Stored in JSON
**File**: `run_paper_stream.py`, line 35
```python
BROKER_CONFIG_PATH = os.path.join(_SCRIPT_DIR, "broker_config.json")
```
- Plaintext credentials in file
- If repo leaks, credentials are exposed
- **Risk**: Account compromise

**Fix**: Use environment variables:
```python
api_key = os.environ.get("ANGEL_ONE_API_KEY")
if not api_key:
    raise ValueError("ANGEL_ONE_API_KEY not set")
```

### 8.3 No State Persistence
- If process crashes, all setup records are lost
- Can't resume from last processed candle
- **Risk**: Lost trade history

**Fix**: Periodically save to SQLite:
```python
def save_setup_to_db(setup: LiveSetup):
    db.execute("INSERT INTO setups VALUES (...)")
```

---

## 9. **Streaming-Specific Issues**

### 9.1 Angel One Stream Integration Unknown
**File**: `run_paper_stream.py`, lines 83-88
- Imports `AngelOneSwingStreamer` but implementation not reviewed
- Could have its own issues with connection handling, reconnection, etc.
- **Risk**: Unknown failure modes

### 9.2 StreamRecorder Location Not Validated
**File**: `run_paper_stream.py`, line 117
```python
recorder = StreamRecorder(base_dir=DEFAULT_STREAM_DATA_DIR)
```
- Directory creation not validated
- If directory doesn't exist and can't be created, error is unclear
- **Risk**: Data not recorded without clear error

**Fix**:
```python
os.makedirs(DEFAULT_STREAM_DATA_DIR, exist_ok=True)
```

---

## 10. **Minor Issues**

### 10.1 Inconsistent Type Hints
- Some functions use `Optional[dict]` for signals instead of typed dataclass
- Makes it hard to know what keys signal dict contains
- **Risk**: Typos in signal key access (e.g., `sig['entry_price']` vs `sig['entry_pri']`)

### 10.2 Magic Numbers Hardcoded
- `min_move_points: float = 100.0` is hardcoded
- Not clear where this value comes from or why it's correct
- **Risk**: Wrong parameter used accidentally

### 10.3 Incomplete Docstrings
- Many functions lack return type documentation
- Edge case behavior not documented
- **Risk**: Incorrect usage

---

## Recommended Priority Fixes

**High Priority (Do First)**:
1. Add validation for live mode requiring order executor (Issue 1.1)
2. Add timezone awareness (Issue 2.3)
3. Fix silent failures in option data loading (Issue 4.1)
4. Add circuit breaker / kill switch (Issue 8.1)
5. Secure credentials (Issue 8.2)

**Medium Priority**:
1. Add integration tests (Issue 7.2)
2. Fix engine reset isolation (Issue 3.2)
3. Improve error logging in MultiSwingKeeper (Issue 4.3)
4. Add state persistence (Issue 8.3)

**Low Priority**:
1. Performance optimizations (Issues 6.1, 6.2)
2. Code quality improvements (Issues 10.1, 10.2, 10.3)

---

## Testing Checklist Before Live Deployment

- [ ] Test live mode with order executor
- [ ] Test with missing option data (broker fallback)
- [ ] Test with corrupted CSV (missing columns)
- [ ] Test CSV with timestamp gaps
- [ ] Test max_open_legs limit
- [ ] Test setup closure and reset
- [ ] Test with different timezones
- [ ] Test streamer reconnection after network failure
- [ ] Test 8+ hour continuous streaming
- [ ] Verify all trades logged and traced
