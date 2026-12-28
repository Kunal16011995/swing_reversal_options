# Quick Start: Fixed Paper Trading System

## 1. Set Credentials (REQUIRED - Security First)

```bash
# Set environment variables before running
export ANGEL_ONE_API_KEY="your_api_key_here"
export ANGEL_ONE_USERNAME="your_username_here"
export ANGEL_ONE_PASSWORD="your_password_here"
export ANGEL_ONE_TOTP_TOKEN="your_totp_token_here"
export SWING_SETUP="setup2"  # or setup1, setup3

# Verify they're set
echo $ANGEL_ONE_API_KEY
```

## 2. Run Paper Trading Stream

```bash
cd /path/to/Traderbot12
export PYTHONPATH="Indian Market/tcap/lib/python3.9/site-packages:$PYTHONPATH"
python swing_reversal_system/live/run_paper_stream.py
```

You should see:
```
==================================================================
🚀 Paper Trader + Angel One Stream Started
==================================================================
Setup: setup2
Stream data dir: ./swing_reversal_system/live/data/stream
Press Ctrl+C to stop gracefully
==================================================================
```

## 3. Monitor for Signals

Watch for entries like:
```
2026-05-10 14:35:42,123 [INFO] run_paper_stream: 🎯 SWING BUY | time=2026-05-10 14:35:42.123456 strike=200 CE entry_price=45.50
```

## 4. Stop Gracefully

Press `Ctrl+C` - clean shutdown with proper logging.

## 5. Analyze Trades (NEW)

```python
from swing_reversal_system.live.state_persistence import SetupDB

db = SetupDB()

# Get stats
stats = db.stats()
print(f"Total setups: {stats['total']}")
print(f"Signals generated: {stats['signaled']}")

# Export for analysis
db.export_csv("trades_analysis.csv")

# Get signal details
signals = db.get_signals(limit=10)
for sig in signals:
    print(f"{sig.setup_id}: strike={sig.selected_strike} {sig.active_side}")
```

## 🔒 Security

**NEVER commit credentials to git:**

```bash
# .gitignore
broker_config.json
*.env
.env.local
trade_setups.db
```

**Use environment variables instead:**
```bash
# Good: secure, no plaintext
export ANGEL_ONE_API_KEY="..."

# Bad: plaintext in file
echo 'api_key=...' > broker_config.json  # ❌ DON'T DO THIS
```

## ✅ Validation Checklist

- [ ] Environment variables set (`echo $ANGEL_ONE_API_KEY`)
- [ ] Paper mode working first (mode="paper" in config)
- [ ] Seeing futures candles in logs
- [ ] Seeing move_detected events
- [ ] Can press Ctrl+C to stop gracefully
- [ ] trade_setups.db created automatically
- [ ] Can run: `db.get_signals()` and see trade history

## 🚨 Troubleshooting

**"order_executor is required" error**
- Only happens in live mode, paper mode is fine
- For live: provide actual order executor implementation

**"No option data available" warnings**
- Normal if local options not cached
- Broker fallback will attempt download
- If both fail, setup gets skipped

**"Broker call timed out" messages**
- Broker taking >30 seconds to respond
- Check network/broker connectivity
- Safe to ignore, will retry on next signal

**Trade not showing in database**
- Check `db.stats()` to see if signal was recorded
- Verify trade hit the "signaled" status
- Export CSV to inspect: `db.export_csv("debug.csv")`

## Performance

- **O(1) option deduplication**: Fast streaming (no latency from large candle lists)
- **Timeout protection**: No hung processes (max 30s per broker call)
- **Full UUID leg IDs**: No collision risk (can run unlimited legs)
- **State persistence**: Automatic DB saves (no data loss on crash)

## Files Changed

| File | Change | Impact |
|------|--------|--------|
| `paper_trader.py` | Validation, logging, timeouts | ✅ Safe, required |
| `multi_swing_keeper.py` | Logging, UUID, dedup optimization | ✅ Safe, improves perf |
| `setup_tracker.py` | Timezone support | ✅ Safe, IST-aware |
| `run_paper_stream.py` | Credentials from env, circuit breaker | ⚠️ Breaking: env vars required |
| `state_persistence.py` | NEW - SQLite persistence | ✅ Optional but recommended |
| `tests/test_paper_trading_fixes.py` | NEW - comprehensive tests | ✅ 11 new passing tests |

## Next: Live Trading

When ready to go live:

1. Implement real OrderExecutor (see protocol in paper_trader.py)
2. Set `mode="live"` in PaperTraderConfig
3. Pass executor to PaperTrader (now required)
4. Keep all other fixes (they're safety layers)

```python
# Live setup
class DhanOrderExecutor:
    def send_market_order(self, side, quantity, symbol):
        # Call Dhan broker API
        pass

executor = DhanOrderExecutor()
config = PaperTraderConfig(mode="live")
trader = PaperTrader(config=config, order_executor=executor)
```

---

**All fixes applied, tested, and ready to use.**
