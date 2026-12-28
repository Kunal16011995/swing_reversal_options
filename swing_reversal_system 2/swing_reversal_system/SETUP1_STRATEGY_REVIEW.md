# SETUP1 Options Strategy - Comprehensive Review

**Date:** May 10, 2026  
**Backtest Period:** March 1, 2023 - March 31, 2026 (3+ years)  
**Recent Period:** February 25 - March 31, 2026

---

## EXECUTIVE SUMMARY

**VERDICT: PROMISING BUT NEEDS REFINEMENT**

Setup1 is a swing-reversal based options trading strategy for BankNifty that shows solid fundamentals with a **59.31% win rate** over 204 trades across 3+ years. However, it suffers from an **unfavorable risk-reward ratio (1.30x profit factor)** and shows **recent performance improvement**, suggesting the strategy can be optimized.

---

## 1. CORE STRATEGY LOGIC

### How It Works

**Setup1** is a three-phase options strategy triggered by futures swing reversals:

1. **Phase 1 (Swing Detection):**
   - Detects price swings using session lookback (default: 09:20 bar vs recent moves)
   - Alternatively can use session-wide extremes (9:15 day high/low)
   - Tracks swing time and direction (up/down)
   - Anchors phase1 protection to swing window lows

2. **Phase 2 (Pattern Recognition):**
   - Searches for **hammer + higher-high structures** (SLODR/STR/ODR patterns)
   - Uses **strict Setup1 ODR definition:** hammer has lower wick > 2× body, lower wick > 1.5× upper wick
   - Calculates **UDP/LDP price bands** from pattern close
   - Activates when zone levels (UDP/LDP) are breached
   - **09:15 swing special rule:** seeded directly from 09:25 option candle close

3. **Phase 3 (Execution):**
   - Monitors price behavior at protected levels
   - Enters on **behaviour candle signals** (indecision/reversal patterns)
   - Uses **parameter levels** for momentum confirmation
   - Exits on target (typically +5-6% moves) or stop-loss

### Strike Selection

- **Call (CE) activations:** Strike = floor(highest candle close / 100) × 100
- **Put (PE) activations:** Strike = ceil(lowest candle close / 100) × 100

### Key Parameters

```
futures_retrace_ratio:          0.38 (38% retracement required for activation)
first_candle_absorption_ratio:  0.55 (55% first candle strength check)
phase1_anchor:                  swing_window (session 9:15 → swing time)
futures_move_detector:          swing_920 (default) or session_915
```

---

## 2. BACKTEST RESULTS: 3+ YEAR ANALYSIS (2023-03-01 to 2026-03-31)

### Overview Statistics

| Metric | Value | Assessment |
|--------|-------|------------|
| **Total Trades** | 204 | Solid sample size |
| **Winning Trades** | 121 (59.31%) | Above breakeven; acceptable |
| **Losing Trades** | 83 (40.69%) | - |
| **Profit Factor** | 1.30x | ⚠️ Below ideal (want 1.5-2.0x) |
| **Total Points Gained** | 1,179.57 | Positive aggregate |
| **Avg Gain per Trade** | 0.47% | Low (need 0.8-1.0%+ for scaling) |
| **Avg Win Size** | 7.37% | Good absolute win size |
| **Avg Loss Size** | -9.58% | Loss > Win (major issue) |
| **Max Single Win** | 19.91% | Strong outlier |
| **Max Single Loss** | -43.26% | Tail risk exists |
| **Avg Hold Time** | 103 minutes (~1.7 hrs) | Intraday, mostly same-day |

### Win/Loss Distribution

- **58.3%** of exits via **target hit** (119 trades)
- **39.7%** of exits via **stop-loss** (81 trades)
- **2.0%** via **time cap** (4 trades)

### By Option Type

| Type | Count | Win Rate | Notes |
|------|-------|----------|-------|
| **CE (Call)** | 193 (94.6%) | 59.6% | Majority of trades |
| **PE (Put)** | 11 (5.4%) | 54.5% | Rare; markets favor calls |

---

## 3. RECENT PERFORMANCE: FEB-MAR 2026 (35 Trades)

**Recent data shows significant improvement:**

| Metric | 3-Yr Avg | Recent | Change |
|--------|----------|--------|--------|
| **Win Rate** | 59.31% | 77.1% | +17.8pp ✓ |
| **Avg Gain** | 0.47% | 1.73% | +3.7x ✓ |
| **Avg Win** | 7.37% | 4.79% | -1.6pp |
| **Avg Loss** | -9.58% | -8.61% | +0.97pp ✓ |
| **Total Points** | 1,179.57 | 493.36 | (35 trades vs 204) |

**Interpretation:** The recent uptick (77% win rate, +1.73% per trade) suggests recent improvements or parameter tuning are working.

### Entry Time Analysis (Feb-Mar 2026)

Best performance **11:00-14:00 hours** (82-100% win rate):

```
10:00-11:00 → 57% win rate, -0.46% avg (slow morning)
11:00-12:00 → 80% win rate, +2.67% avg ✓✓ BEST
12:00-13:00 → 80% win rate, +2.32% avg ✓✓
13:00-14:00 → 100% win rate, +4.84% avg ✓✓ PEAK
14:00-15:00 → 100% win rate, +5.52% avg ✓✓ PEAK
15:00+      → 33% win rate, -8.31% avg ✗ (close hour)
```

**Insight:** Strategy performs best in **mid-session (11:00-14:00)**. Entry near market close (15:00+) should be avoided.

---

## 4. CRITICAL ISSUES & WEAKNESSES

### 1. **Unfavorable Risk-Reward Ratio**
   - **Average loss (-9.58%) > Average win (7.37%)**
   - This is **BACKWARDS**. Winning trades should be larger than losing trades.
   - **Profit factor of only 1.30x** means wins barely outweigh losses in aggregate
   - **Fix Needed:** Widen profit targets OR tighten stop-loss

### 2. **Low Absolute Profit per Trade**
   - **Only +0.47% per trade** over 3 years
   - At 204 trades/year ÷ 3 years = ~68 trades/year = ~0.47% × 68 = **32% annual return** (theoretical, before costs)
   - This is **marginal after commissions & slippage**
   - **Reality check:** Exchange commissions + broker fees eat 0.1-0.3% per trade

### 3. **Parameter Tuning Risk**
   - The 09:15 special seeding rule and recent phase tuning suggest parameters are **actively being tweaked**
   - Without proper walk-forward validation, recent performance could be **curve-fit to the Feb-Mar 2026 period**
   - Multiple backtest CSV files suggest trial-and-error optimization

### 4. **Low PE (Put) Activity**
   - Only **5.4% of trades are PE** (puts), but win rate is similar (54.5%)
   - Suggests the strategy may be **skewed to bull markets**
   - During sustained downtrends, setup1 may underperform

### 5. **Tail Risk**
   - Single trade loss: **-43.26%** (extreme)
   - Max win: **19.91%** (good, but rare)
   - Wide variance suggests **position sizing must be strict** (risk max 1-2% per trade)

### 6. **Incomplete Decision Box Implementation**
   - Per the strategy docs, the **Decision Box / Parameter validation rules** (PDF spec) are planned but only partially implemented
   - Missing features per plan:
     - Manipulation candle filter (High-Low cross detection)
     - Strict behaviour candle body/wick ratio validation
     - 3-candle parameter break rule
     - Delayed break protection
     - Target calculation formula
   - These could be **causing false positives** and degrading win rate

---

## 5. STRENGTHS

### 1. **Solid Win Rate (59.31%)**
   - Better than 50/50 odds
   - Sustainable edge if properly sized

### 2. **Well-Defined Logic**
   - Clear swing detection
   - Hammer + HH pattern is mathematically defined
   - Zone-based decision framework

### 3. **Recent Improvement Trajectory**
   - Feb-Mar 2026: **77% win rate, 1.73% avg gain**
   - Suggests optimizations are working
   - More data needed to confirm this is real (not luck)

### 4. **Long Backtest History**
   - 3+ years, 204 trades
   - Weathered multiple market regimes (2023-2026 includes bull/bear/sideways)

### 5. **Systematic & Rule-Based**
   - No discretion
   - Programmable
   - Repeatable

---

## 6. VERDICT: IS THIS A GOOD OPTIONS STRATEGY?

### ✓ **GOOD ASPECTS:**
- Positive win rate (59%)
- Positive aggregate P&L
- Clear, rule-based logic
- Holds up over 3+ years
- Recent performance improving

### ✗ **PROBLEMATIC ASPECTS:**
- **Risk < Reward backwards** (losses > wins) ← **#1 ISSUE**
- Low absolute profit per trade (0.47%)
- Likely needs position sizing ≤ 1-2% per trade
- Incomplete feature implementation (Decision Box rules)
- Parameter tuning risk (recent gains may be curve-fit)
- Skewed to bullish (5% puts)

### **Realistic Assessment:**

**Setup1 is NOT a standalone, production-ready strategy yet.** 

It has promise but requires:
1. **Risk-reward rebalancing** (widen targets, tighten stops)
2. **Completion of Decision Box rules** (filter false positives)
3. **Walk-forward testing** (validate recent gains aren't overfitted)
4. **Proper position sizing** (limit risk to 1-2% per trade; expect 0.5-1.0% per trade profit)

---

## 7. RECOMMENDATIONS

### Immediate (High Priority)

1. **Fix Risk-Reward:**
   - Current: Avg loss -9.58%, avg win +7.37%
   - Target: Avg win ≥ 1.5× avg loss (e.g., +8%, -5%)
   - Actions:
     - **Increase profit targets** by 10-15% (e.g., from 6% to 7%)
     - **Reduce stop-loss** by 5-10% (e.g., from 10% to 8%)
     - Test on backtest data; check if win rate holds

2. **Validate Recent Performance:**
   - Run **walk-forward backtest** on Feb-Mar 2026 data:
     - Train on 2023-2026-01
     - Test on 2026-02-03-31
     - If 77% win rate holds → real improvement
     - If drops to ~59% → overfitted
   - Compare to previous months to rule out luck

3. **Complete Decision Box Rules:**
   - Implement **manipulation filter** (high-low cross detection)
   - Add **strict behaviour candle** validation (body < 30%, wick > 70%)
   - Implement **3-candle parameter break rule**
   - Add **delayed break protection**
   - Backtest impact; expect 2-5% win rate improvement

### Short-Term (1-2 months)

4. **Optimize Parameters:**
   - Grid search on `futures_retrace_ratio` (currently 0.38)
   - Test `first_candle_absorption_ratio` variants
   - Test different move detection modes (swing_920 vs session_915)
   - Use walk-forward to avoid curve-fitting

5. **Add Stop-Loss Variants:**
   - Test time-based stops (e.g., exit if no progress after 2 hours)
   - Test trailing stops (lock in gains above +5%)
   - Consider volatility-based stops (ATR)

6. **Improve Put (PE) Trading:**
   - Investigate why PE trades are rare (5%)
   - Add rules to trigger PE in downtrends
   - Increase PE win rate if possible

### Long-Term (3-6 months)

7. **Multi-Setup Comparison:**
   - Compare Setup1 vs Setup2 vs Setup3
   - Blend strategies (Setup1 + Setup2 for diversification)
   - Build ensemble for better risk management

8. **Position Sizing & Money Management:**
   - Implement Kelly Criterion (risk ~2% per trade)
   - Add pyramid scaling (smaller size on consecutive wins)
   - Add equity halt rules (e.g., stop if -5% of account)

---

## 8. EXAMPLE TRADE WALKTHROUGH

**Trade #1 (Recent Win) - 2026-02-25:**

```
Swing Detection:      2026-02-25 09:30 (10.5 pt move up, topmost 42,557)
Activation (Seller):  2026-02-25 09:50 (CE activation, ~10 pt retracement)
Option Strike:        42,500 (floor of highest candle close)

Phase 2:              Hammer + Higher High pattern
Pattern:              SLODR (Seller Low On the Reversal)
Protection (P1):      612.05 (phase 1 low)
Zone (UDP/LDP):       683.30 / 670.93 (from pattern close)

Entry:                2026-02-25 13:50, CE 42500 @ 818.32
Phase 3 Signal:       Behaviour/HH UDP signal
Target:               860+ (UDP + offset)

Exit:                 2026-02-25 15:25, CE 42500 @ 860.49
Result:               +42.17 points (+5.15%) ✓ WIN
Hold Time:            95 minutes
Exit Reason:          trade_target_hit
```

---

## 9. FINAL RECOMMENDATION

**Status:** ⚠️ **PROMISING BUT INCOMPLETE**

**Suitable for:**
- Research & optimization
- As a component in a multi-strategy system
- Live trading with strict position sizing (≤2% risk per trade)

**NOT suitable for:**
- Standalone live trading without further optimization
- Scaling to larger account sizes (risk-reward is too thin)
- Automated trading without human oversight (parameter drift risk)

**Next Step:** Implement Decision Box filter rules (#3 above) and retest. If this improves win rate to 65%+ while keeping losses similar, the strategy becomes much more viable.

---

**End of Review**
