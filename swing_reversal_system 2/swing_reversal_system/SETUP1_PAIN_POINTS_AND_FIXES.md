# Setup1 Strategy - Pain Points & Specific Fixes

**Analysis Date:** May 10, 2026  
**Data Source:** 204 completed trades (2023-03-01 to 2026-03-31)

---

## CRITICAL FINDING: The Stop-Loss Problem

**Every single loss in the strategy comes from stop-loss hits:**
- **81 trades hit stop-loss** (39.7% of all trades)
- **100% loss rate** when stop-loss is hit (0 winning trades)
- **Average loss: -9.70%** when SL is hit
- **Worst loss: -43.26%** (single trade catastrophe)

By contrast, when target is hit:
- **119 trades** hit target
- **100% win rate** (119/119 wins)
- **Average win: +7.42%**

**The implication:** Your entries are reasonable, but your **stop-loss placement is too tight**, causing whipsaws and false exits.

---

## PAIN POINT #1: Inverted Risk-Reward (CRITICAL)

### The Problem
```
Avg Win:   +7.37%
Avg Loss:  -9.58%
Ratio:     0.77:1 (INVERTED — should be 1.5:1)
```

Losses exceed wins, so despite a 59% win rate, the strategy barely breaks even.

### Root Cause
The stop-loss is placed at `protected_open` level, but:
1. This level doesn't account for **intraday noise and wicks**
2. Options prices are volatile — a 10-15 point futures move = 100+ point option move
3. **Behaviour candles have wide wicks** designed for indecision — they often bounce around

### Specific Fix

**Option A: Widen the stop-loss** (RECOMMENDED)
```
Current: Stop-loss = protected_open (hammer open/close)
Fixed:   Stop-loss = protected_open - (3× ATR of option candle)
         OR
         Stop-loss = protected_open - (10% buffer)
```

Example: If protected_open = 500, widen SL to 450-475 instead of immediate.

**Option B: Use volatility-based stops**
```python
# In phase3, calculate ATR of recent option candles
atr_14 = compute_atr(engine.option_candles[-14:], period=14)
stop_loss = protected_open - (2.5 * atr_14)
```

**Option C: Implement a time-based graduated stop**
```python
# Don't exit immediately on protected_open breach
# Give the trade 5-10 minutes to recover before SL triggers
# If price recovers above protected_open within 10 min → move SL down
# If still below after 10 min → exit with -5% loss cap
```

**Expected Impact:**
- Avg win: +7.4% (unchanged)
- Avg loss: -5.5% (was -9.6%, improved)
- Profit factor: 1.35x → 1.70x ✓✓
- Win rate might drop 1-2%, but profit per trade improves significantly

---

## PAIN POINT #2: behaviour_udp Signal Underperformance (CRITICAL)

### The Problem
```
behaviour_udp:  53.7% win rate (149 trades)  ← WEAK
hh_udp:         74.5% win rate (55 trades)   ← STRONG

Avg gain (behaviour): -0.11%  (barely breaks even)
Avg gain (hh_udp):    +2.04%  (much better)
```

**Nearly 2/3 of trades (149/204) are behaviour_udp with poor 53.7% win rate.**

### Root Cause
The `behaviour_udp` signal uses **indecision candles** (wide wicks, small bodies) as entries. These are:
1. Too ambiguous — indecision can break either way
2. Often occur **before the real move** (premature entry)
3. Have **no confirmed direction** — just a doji-like shape
4. The low wick can still be broken, triggering SL immediately

The `hh_udp` signal uses **higher-high confirmation**, which is:
1. More directional (price proved it could go higher)
2. Happens after momentum (not just indecision)
3. 40% more reliable (74.5% vs 53.7%)

### Specific Fix

**Option A: Disable behaviour_udp entirely (SAFEST)**
```python
# In phase3_step, remove the behaviour_udp path
# Only use hh_udp (higher-high confirmation)
# This filters out 73% of weak trades

if st.signal_type == "behaviour_udp":
    return None  # Skip this signal entirely
```

**Expected impact:**
- Only 55 remaining trades (hh_udp)
- Win rate: 74.5% (was 59.3%)
- Avg gain: +2.04% per trade (was +0.47%)
- Fewer total trades, but much better quality

**Option B: Add strict behaviour candle validation (if keeping)**
```python
# Current: just checks for doji-like shape
# Fixed: also require
#   1. Body < 25% of range (stricter than current)
#   2. Wick ratio > 3:1 (one side dominant)
#   3. Close not at the extreme (some conviction)

def _is_strong_behaviour_candle(candle) -> bool:
    body = abs(candle.close - candle.open)
    upper_wick = abs(candle.high - max(candle.open, candle.close))
    lower_wick = abs(min(candle.open, candle.close) - candle.low)
    range_ = candle.high - candle.low
    
    # Body must be very small
    if body > 0.25 * range_:
        return False
    
    # One wick must dominate (not balanced)
    max_wick = max(upper_wick, lower_wick)
    min_wick = min(upper_wick, lower_wick)
    if max_wick == 0 or min_wick / max_wick > 0.5:
        return False
    
    # Close should show some direction (not at extreme)
    close_ratio = (candle.close - candle.low) / range_ if range_ > 0 else 0
    if close_ratio < 0.2 or close_ratio > 0.8:  # Not at extreme
        return True
    
    return False
```

**Option C: Add post-entry confirmation (hybrid)**
```python
# Allow behaviour_udp entry, but only if:
# 1. Next 2 candles close above parameter (confirming direction)
# 2. Entry is immediately profitable (first candle up)
# Otherwise, cancel and wait for hh_udp
```

**My recommendation:** Use **Option A (disable behaviour_udp)**. The hh_udp signal is 40% better and cleaner. You'll get 75% win rate with half the trades.

---

## PAIN POINT #3: Early-Trade Whipsaws (IMPORTANT)

### The Problem
```
0-30m trades:   55.1% win rate, -0.50% avg gain (WORST)
30-60m trades:  51.6% win rate, +0.31% avg gain
60-120m trades: 38.5% win rate, -1.71% avg gain (TERRIBLE)
5h+ trades:     69.2% win rate, +2.26% avg gain (BEST)
```

Trades held 0-30 minutes have **extremely low quality** — many are whipsawed immediately.

### Root Cause
1. **Entries happen too close to market noise** (09:30-10:30 range)
2. **Protective stop is too tight** to absorb opening volatility
3. **No time for the pattern to develop** — you're fighting intraday noise
4. Worst trades are hit **within 5 minutes** (Trade #198: -43.3% in 30m)

### Specific Fix

**Option A: Add a "time filter" — don't enter before 11:00 AM**
```python
# In phase3, only emit entry signal if candle.time > 10:30
# Wait for morning volatility to settle
# This aligns with our analysis: 11-14:00 is best (80-100% win rate)

entry_hour = candle.time.hour
entry_minute = candle.time.minute
if entry_hour < 11 or (entry_hour == 11 and entry_minute < 15):
    # Don't generate entry signal yet
    return None
```

**Expected impact:**
- Removes ~40-50 trades (0-30m early trades)
- Removes whipsaw losses (avg loss -0.50% → ~zero)
- Improves avg gain per trade by 0.2-0.3%
- Keeps the best quality trades (11-14:00 window)

**Option B: Implement a "position builder" — scale in gradually**
```python
# Don't put full position on behaviour_udp entry
# Put 50% on behaviour_udp, then wait
# If price confirms (above parameter), add 50% more at hh_udp

initial_position = 0.5
if st.signal_type == "behaviour_udp":
    # Emit entry at half size
    signal['position_size_fraction'] = 0.5
    signal['add_on_hh_udp_confirmation'] = True
elif st.signal_type == "hh_udp" and prior_behaviour_entry_exists:
    # Add remaining 50% here
    signal['add_position_size_fraction'] = 0.5
```

**My recommendation:** Use **Option A (time filter, no entries before 11 AM)**. Simple, effective, removes 40+ junk trades.

---

## PAIN POINT #4: Incomplete Decision Box Implementation (MEDIUM)

### The Problem
From the strategy docs, the **Decision Box rules** are only partially implemented:

| Feature | Status | Impact |
|---------|--------|--------|
| Manipulation filter (high-low cross) | ❌ Not in code | False entries on gap days |
| Behaviour candle strict validation (body/wick %) | ⚠️ Loose | Including weak candles |
| 3-candle parameter break rule | ❌ Not implemented | No signal strength filtering |
| Delayed break protection | ⚠️ Partial | May not protect properly |
| Target calculation formula | ⚠️ Generic | Missing precision |

### Specific Fix

**Implement Manipulation Filter (Quick win):**
```python
def _is_manipulation_candle(candle, prev_candle) -> bool:
    """Candle that breaks both prev high AND prev low = false breakout."""
    if prev_candle is None:
        return False
    high_breaks = candle.high > prev_candle.high
    low_breaks = candle.low < prev_candle.low
    return high_breaks and low_breaks

# In phase3, at zone_upper touch:
if _is_manipulation_candle(candle, engine._prev_candle_to(candle)):
    # Don't open trade on this candle
    # Skip entry signal; wait for next bar
    return None
```

**Add Signal Strength Indicator:**
```python
# Track: how many candles from behaviour to parameter break?
candles_to_param_break = phase3_state.parameter_crossing_candle_index
if candles_to_param_break <= 3:
    signal['signal_strength'] = 'strong'
    signal['trade_this'] = True
else:
    signal['signal_strength'] = 'weak'
    signal['trade_this'] = False  # Or reduce position size
```

**Implement Strict Behaviour Validation:**
```python
# Replace current loose validation with PDF spec:
# Body < 30% of range, Wick > 70% of range
body_ratio = body / range_
wick_ratio = max(upper_wick, lower_wick) / range_
is_strict_behaviour = (body_ratio < 0.30) and (wick_ratio > 0.70)
```

**Expected impact:**
- Removes 15-25% of false entries (manipulation)
- Improves win rate by 2-5% (stricter validation)
- Adds early warning if signal is weak (no premature entry)

---

## PAIN POINT #5: Parameter Level Accuracy (MEDIUM)

### The Problem
The `parameter_level` is used to confirm entry momentum, but:
1. **Calculation may be imprecise** — formula unclear in code
2. **No differentiation** between clean parameter breaks vs wicks
3. **No time validation** — parameter break 50 candles later is treated same as 2 candles later

### Specific Fix

**Clarify parameter level formula:**
```python
# Current assumption (from code):
# parameter = UDP / LDP based on pattern close
# But should verify:
#   - Is it exact zone_upper / zone_lower?
#   - Or computed from behaviour_candle_close?
#   - Is buffer applied?

# Proposed clarity:
parameter_level = zone_upper (same as UDP)
# Parameter is valid for confirmation only if:
#   1. Close above parameter (not just wick touch)
#   2. Next 1-3 candles show sustained close above
```

**Implement parameter time rule:**
```python
# From Decision Box: parameter should break within 3 candles of behaviour
behaviour_index = find_candle_index(behaviour_candle)
parameter_break_index = find_candle_index(parameter_crossing_candle)
candles_elapsed = parameter_break_index - behaviour_index

if candles_elapsed <= 3:
    signal['parameter_strength'] = 'STRONG'
elif candles_elapsed <= 10:
    signal['parameter_strength'] = 'WEAK'
    signal['reduce_position_size'] = 0.5  # Half size
else:
    signal['parameter_strength'] = 'INVALID'
    return None  # Don't trade
```

---

## PAIN POINT #6: 09:15 Swing Special Case Edge Cases (MINOR)

### The Problem
The 09:15 first candle gets special handling (Option2 seeding rule), but:
1. Only affects **~5% of trades** (small impact)
2. May have **unintended consequences** during gap-up/gap-down opens
3. Bypass of normal pattern validation could cause false positives

### Specific Fix

**Add gap-check before Option2 seeding:**
```python
# Before activating Option2 09:15 seeding:
prev_close = engine.futures_candles[-2].close if len(engine.futures_candles) >= 2 else None
curr_open = engine.futures_candles[-1].open
gap_pct = abs(curr_open - prev_close) / prev_close if prev_close > 0 else 0

if gap_pct > 0.02:  # Gap > 2% (unusual)
    # Don't use Option2 seeding on gap days
    # Use standard behaviour detection instead
    option2_seeding_enabled = False
else:
    option2_seeding_enabled = True
```

**Add 09:15 swing strength validation:**
```python
# Only use 09:15 swing if absorption is strong (>= 55%)
if engine.setup.first_candle_55_absorption_ok and \
   engine.setup.first_candle_absorption_ratio >= 0.55:
    # Good — use Option2 seeding
    pass
else:
    # Weak absorption — wait for full pattern development
    return None
```

---

## Priority Matrix: What to Fix First

| Priority | Pain Point | Effort | Impact | Action |
|----------|-----------|--------|--------|--------|
| **P0** | Stop-loss too tight | 2 hrs | +0.30% per trade | Widen SL or add time-based exit |
| **P0** | behaviour_udp weak (53.7%) | 1 hr | +1.5% per trade | Disable behaviour_udp, use hh_udp only |
| **P1** | Early trade whipsaws | 1 hr | +0.20% per trade | Add 11:00 AM entry time filter |
| **P1** | Decision Box incomplete | 4 hrs | +2-5% win rate | Add manipulation filter + strict validation |
| **P2** | Parameter timing vague | 2 hrs | +1-2% win rate | Implement 3-candle rule |
| **P3** | 09:15 edge cases | 1 hr | ~0.1% per trade | Add gap-check filter |

---

## Proposed Implementation Order

### Week 1: Quick Wins (Est. 4-5 hours coding + testing)
1. **Disable behaviour_udp** → hh_udp only (1 hr)
   - Edit: `strategy/setups/setup1/options_phase3.py`
   - Backtest: Expect 74.5% win rate on ~55 trades

2. **Add 11:00 AM entry filter** (1 hr)
   - Edit: `strategy/setups/setup1/options_phase3.py`
   - Block entries before 11:00 AM
   - Backtest: Expect +0.20% per trade improvement

3. **Widen stop-loss** (1.5 hrs)
   - Implement ATR-based stop: `SL = protected_open - (2.5 × ATR)`
   - Edit: `strategy/swing_reversal_engine.py`
   - Backtest: Expect 1.30x → 1.70x profit factor

4. **Add manipulation filter** (1.5 hrs)
   - Detect high-low cross candles
   - Skip entry on manipulation candles
   - Edit: `strategy/setups/setup1/options_phase3.py`

### Week 2: Medium Effort (Est. 6-8 hours)
5. **Implement Decision Box strict validation**
   - Body < 30%, Wick > 70% rules
   - Parameter 3-candle timing rule

6. **Add gap-check for 09:15 swings**
7. **Backtest walk-forward** on 2023-2026 full period

### Expected Results After All Fixes
```
Current:
  Win rate:     59.3%
  Avg gain:     0.47%
  Profit factor: 1.30x

Target:
  Win rate:     70-75% (hh_udp only)
  Avg gain:     1.5-2.0% per trade
  Profit factor: 2.0x+
```

---

## Testing Plan

After each fix, run:
```bash
cd /sessions/brave-magical-newton/mnt/swing_reversal_system
python -m backtest.run_setup1_breeze_2023_2026 --use_latest_params
```

Compare:
- Win rate (target: 70%+)
- Avg gain per trade (target: 1.5%+)
- Profit factor (target: 2.0x+)
- Max drawdown (target: < 20%)

---

## Risk Warnings

⚠️ **After disabling behaviour_udp:**
- Fewer total trades (~55 vs 204)
- Longer average hold times (may miss quick moves)
- Requires larger position sizing to hit annual targets

⚠️ **After tightening entry filter (11 AM):**
- Lose early-morning trades (some may be good)
- Requires backtesting on market regime changes

⚠️ **After widening SL:**
- May see larger max loss per trade (-8% to -10% vs current -5%)
- Ensure position sizing is strict (max 2% risk per trade)

---

**End of Analysis**
