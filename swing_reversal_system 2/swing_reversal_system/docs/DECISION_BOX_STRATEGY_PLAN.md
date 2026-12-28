# Decision Box Strategy – Further Development Plan

Based on the PDF: **"Decision Box Strategy – Advanced Execution Rules"** (Ab batao entry solid hai ya strong hai ya weak hai...).

---

## 1. PDF Rules Summary

| # | Rule | Description |
|---|------|--------------|
| 1 | **Zone interaction** | Decision Box has Upper & Lower price. No immediate entry on zone hit; wait for reversal/behaviour candle. |
| 2 | **False candle (manipulation) filter** | If a candle breaks **both** previous high and previous low → **High-Low Cross Candle**. Avoid trade on it. **Reset:** If such candle forms at zone, do not search for trade until that candle’s **low** is broken; then search again. |
| 3 | **Behaviour candle** | Body &lt; 30%, Wick &gt; 70% (indecision/reversal). |
| 4 | **Behaviour pattern** | **SLODR:** Zone → behaviour candle (does not cross Upper Price) → later candle breaks both Upper & Lower → valid. **SLSTR:** Seller candle at zone → buyer candle breaks both Zone Upper & Lower → valid. |
| 5 | **Parameter** | Momentum confirmation level, derived from **Behaviour Candle closing price**. |
| 6 | **Parameter validation** | **Valid:** Price crosses Parameter and candle **closes above** Parameter. **Invalid:** Touch + rejection, or close below Parameter. |
| 7 | **Parameter time rule** | Parameter should break **within 3 candles** of behaviour candle. **Strong:** break in 3 candles. **Weak:** no break in 3 → no immediate entry; wait for Parameter break again. |
| 8 | **Delayed break** | If Parameter breaks **after** 3 candles: **SLSTR** → buyer candle’s **open** must be protected. **SLODR** → behaviour candle’s **low** must be protected (if low breaks → setup invalid). |
| 9 | **Target** | Calculated from Behaviour Candle closing price. |
| 10 | **Final entry** | Zone hit + valid behaviour (SLODR/SLSTR) + no manipulation candle + Parameter crossed + candle closes above Parameter + (Parameter in 3 candles **or** delayed break with protection satisfied). |

**Trade avoid:** High-Low cross at zone, Parameter rejection, unclear behaviour, zone opposite break, protection rule break.

---

## 2. Current System vs PDF

| PDF concept | Current implementation | Gap / action |
|-------------|------------------------|--------------|
| Decision Box (Upper/Lower) | `zone_upper`, `zone_lower` (from hammer close) | Align naming; ensure zone = “decision box” in logic. |
| No immediate entry on zone hit | We wait for hammer + higher high, then zone_upper | Already “wait for behaviour”; document as Rule 1. |
| High-Low cross candle | **Not implemented** | **Add:** detect candle that breaks prev high and prev low; mark invalid, apply reset. |
| Reset rule | Phase 2 invalidation advances `phase2_search_from` | **Add:** on manipulation candle at zone, reset until candle’s low breaks. |
| Behaviour candle (body &lt; 30%, wick &gt; 70%) | Hammer: `low < min(open, close)` only | **Add:** body/wick ratio (body &lt; 30% of range) for “behaviour candle” filter. |
| SLODR / SLSTR | Pattern types 1 & 2, labels SLODR/SLSTR | Keep; ensure validation matches PDF (both zone levels broken by later candle). |
| Parameter | Currently zone is from hammer close; no separate “Parameter” | **Add:** explicit **Parameter** level from behaviour candle close; entry = price crosses Parameter + close above Parameter. |
| Parameter validation | We use zone_upper as “level reached” | **Add:** reject if Parameter touch + rejection or close below Parameter. |
| 3-candle Parameter rule | Not present | **Add:** track candle count from behaviour candle; strong = Parameter break in ≤3 candles; weak = no entry until Parameter breaks again. |
| Delayed break protection | protected_open (hammer open/close) | **Add:** SLSTR → protect **buyer candle open**; SLODR → protect **behaviour candle low** when Parameter breaks after 3 candles. |
| Target | Not computed | **Add:** target from behaviour candle closing price (formula TBD). |
| Final entry rule | Single signal when zone_upper reached | **Add:** combine all checks (manipulation, Parameter, 3-candle/delayed, protection). |

---

## 3. Implementation Plan (Phased)

### Phase 3A – Manipulation filter and behaviour candle (foundation)

1. **High-Low cross (manipulation) detection**
   - In option candle loop: detect candle where `high > prev_high` and `low < prev_low`.
   - Mark candle as manipulation; do not use it for pattern/entry.
   - **Reset rule:** When manipulation occurs at zone, set “reset until low break”: ignore new pattern until a later candle breaks that manipulation candle’s low, then resume search.

2. **Behaviour candle definition (strict)**
   - Add helper: `_is_behaviour_candle(c)` → body &lt; 30% of (high−low), wick &gt; 70%.
   - Optionally keep existing hammer check as a first screen, then apply behaviour % for “valid behaviour candle” in pattern validation.

3. **Tests**
   - Unit tests: manipulation detection, reset-until-low-break, behaviour candle filter on synthetic candles.

**Files:** `swing_reversal_system/strategy/swing_reversal_engine.py` (option phase), new tests under `tests/` or `strategy/tests/`.

---

### Phase 3B – Parameter level and validation

4. **Parameter level**
   - Define Parameter = level derived from **behaviour candle closing price** (same formula as current zone from close, or as per PDF if different).
   - Store in setup: `parameter_level`, `behaviour_candle_close`, `behaviour_candle_time`.

5. **Parameter validation**
   - Valid signal: price **crosses** Parameter (not just touch) and candle **closes above** Parameter.
   - Invalid: candle touches Parameter and closes **below** Parameter (rejection); or closes below Parameter after cross.

6. **Backtest output**
   - Add CSV/fields: `parameter_level`, `parameter_break_time`, `strong_signal` (True if break within 3 candles).

**Files:** `swing_reversal_engine.py` (SetupState, feed_option_candle), backtest CSV columns in `banknifty_swing_reversal_backtest.py`.

---

### Phase 3C – 3-candle rule and delayed break protection

7. **Parameter time rule**
   - From behaviour candle time, count candles.
   - If Parameter breaks in candle index ≤ 3 → **strong signal**; entry allowed (subject to other rules).
   - If Parameter breaks after 3 candles → **delayed break**; apply protection rules before entry.

8. **Delayed break – SLSTR**
   - Require: **buyer candle’s open** is protected (no break of that open before/at entry).

9. **Delayed break – SLODR**
   - Require: **behaviour candle’s low** is protected; if any candle breaks that low after Parameter break → setup invalid, no entry.

10. **Final entry gate**
    - Entry only when: zone hit + valid behaviour pattern + no manipulation + Parameter crossed + close above Parameter + (strong: break in 3 candles **or** delayed with SLSTR/SLODR protection satisfied).

**Files:** `swing_reversal_engine.py`, backtest to record `strong_signal`, `delayed_break`, `protection_held`.

---

### Phase 3D – Target and reporting

11. **Target**
    - Compute target from behaviour candle closing price (exact formula from PDF or product owner).
    - Store in signal/row: `target_price` or `target_level`.

12. **Backtest CSV and reports**
    - Add columns: `parameter_level`, `parameter_break_in_3`, `delayed_break`, `protection_held`, `target`, `signal_strength` (strong/weak).
    - Optional: summary stats (e.g. win rate when strong vs weak, when delayed vs in 3).

**Files:** `swing_reversal_engine.py`, `banknifty_swing_reversal_backtest.py`, any chart/report scripts.

---

### Phase 3E – Cleanup and regression

13. **Keep tillPhase2 as baseline**
    - Run existing backtest (no new rules) and compare to `tillPhase2` / BacktestV2 to ensure no regression when toggling new logic (e.g. via config flag).

14. **Config flag**
    - Add `use_decision_box_advanced_rules: bool` (or similar) so Phase 3 rules can be turned on/off and compared.

15. **Docs**
    - Update README/SETUP with: Decision Box rules summary, how to run backtest with/without advanced rules, CSV column glossary.

---

## 4. Suggested Order of Work

1. **Phase 3A** – Manipulation filter + behaviour candle (safest, no change to entry logic yet).
2. **Phase 3B** – Parameter level + validation (entry becomes “Parameter cross + close above”).
3. **Phase 3C** – 3-candle + delayed protection (strong/weak, SLSTR/SLODR protection).
4. **Phase 3D** – Target + CSV/reporting.
5. **Phase 3E** – Config flag, regression checks, docs.

---

## 5. Reference: System Logic Flow (from PDF)

```
Structure
  → Zone reaction (Decision Box)
  → Behaviour candle
  → Manipulation filter
  → Pattern validation (SLODR / SLSTR)
  → Parameter break
  → Entry confirmation (3-candle or delayed + protection)
  → Target execution
```

---

## 6. Open Points (for product owner)

- **Target formula:** Exact calculation from “Behaviour Candle Closing Price” (e.g. same as zone formula, or fixed multiple, or ATR-based).
- **Parameter formula:** Same as current zone (sqrt * pi) from behaviour close, or different?
- **Timeframe:** All rules apply on the same option timeframe (e.g. 5m) as current; confirm.
- **Futures vs options:** Decision Box / Parameter on option chain only, or also on futures? (Assumption: options only, as in current Phase 2.)

---

*Document generated from PDF “Decision Box Strategy – Advanced Execution Rules”. Frozen baseline: tillPhase2.*
