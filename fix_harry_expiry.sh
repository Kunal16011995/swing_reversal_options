#!/bin/bash
set -euo pipefail

BUILD_SRC="/tmp/Swing_Reversal_Harry_build"
PROD_DIR="/home/Harry_bot_testing/Swing_Reversal_Harry"
STREAM_PY="$BUILD_SRC/swing_reversal_system 2/swing_reversal_system/live/dhan_stream.py"

if [ ! -d "$BUILD_SRC" ]; then
    echo "ERROR: Build source not found at $BUILD_SRC"
    echo "Re-extract from /tmp/vps_deploy_package.zip first, or re-run deploy_to_vps.sh."
    exit 1
fi

echo "==> Patching dhan_stream.py ..."
sudo -u Harry_bot_testing python3 - "$STREAM_PY" <<'PY'
import sys, re
path = sys.argv[1]
with open(path, "r") as f:
    text = f.read()

if "expiry_cutoff" in text:
    print("Already patched")
    sys.exit(0)

text = re.sub(
r'''    def futures_security_id\(self, trade_date: Optional\[date\] = None\) -> Tuple\[str, str\]:\n        d = trade_date or datetime\.now\(IST\)\.date\(\)\n        for exp in self\._candidate_expiries\(d\):\n            result = self\._banknifty_fut\(exp\)\n            if result is not None:\n                logger\.info\("Resolved BANKNIFTY futures for expiry %s: %s", exp, result\[1\]\)\n                return result\n        raise RuntimeError\(f"Could not resolve BANKNIFTY futures for any expiry near {d}"\)''',
r'''    def futures_security_id(self, trade_date: Optional[date] = None) -> Tuple[str, str]:\n        d = trade_date or datetime.now(IST).date()\n        now = datetime.now(IST)\n        expiry_cutoff = dt_time(15, 30)  # BANKNIFTY F&O expires at 3:30 PM IST\n        for exp in self._candidate_expiries(d):\n            # Skip contracts that have already expired.\n            if exp < d or (exp == d and now.time() >= expiry_cutoff):\n                logger.info("Skipping expired BANKNIFTY future expiry %s", exp)\n                continue\n            result = self._banknifty_fut(exp)\n            if result is not None:\n                logger.info("Resolved BANKNIFTY futures for expiry %s: %s", exp, result[1])\n                return result\n        raise RuntimeError(f"Could not resolve BANKNIFTY futures for any expiry near {d}")''',
text)

text = re.sub(
r'''    def option_security_id\(\n        self,\n        strike: int,\n        option_type: str,\n        trade_date: Optional\[date\] = None,\n    \) -> Tuple\[str, str\]:\n        d = trade_date or datetime\.now\(IST\)\.date\(\)\n        for exp in self\._candidate_expiries\(d\):\n            result = self\._banknifty_opt\(strike, option_type, exp\)\n            if result is not None:\n                logger\.info\(\n                    "Resolved BANKNIFTY option %s %s for expiry %s: %s",\n                    strike, option_type, exp, result\[1\]\n                \)\n                return result\n        raise RuntimeError\(\n            f"Could not resolve BANKNIFTY option \{strike\} \{option_type\} for any expiry near \{d\}"\n        \)''',
r'''    def option_security_id(\n        self,\n        strike: int,\n        option_type: str,\n        trade_date: Optional[date] = None,\n    ) -> Tuple[str, str]:\n        d = trade_date or datetime.now(IST).date()\n        now = datetime.now(IST)\n        expiry_cutoff = dt_time(15, 30)\n        for exp in self._candidate_expiries(d):\n            if exp < d or (exp == d and now.time() >= expiry_cutoff):\n                logger.info("Skipping expired BANKNIFTY option expiry %s", exp)\n                continue\n            result = self._banknifty_opt(strike, option_type, exp)\n            if result is not None:\n                logger.info(\n                    "Resolved BANKNIFTY option %s %s for expiry %s: %s",\n                    strike, option_type, exp, result[1]\n                )\n                return result\n        raise RuntimeError(\n            f"Could not resolve BANKNIFTY option {strike} {option_type} for any expiry near {d}"\n        )''',
text)

with open(path, "w") as f:
    f.write(text)
print("Patched", path)
PY

echo "==> Ensuring Python venv exists ..."
cd "$BUILD_SRC"
if [ ! -d "venv" ]; then
    sudo -u Harry_bot_testing python3 -m venv venv
fi
sudo -u Harry_bot_testing bash -c '
    source venv/bin/activate
    pip install --upgrade pip
    pip install -r "swing_reversal_system 2/swing_reversal_system/requirements.txt"
    pip install dhanhq uvicorn fastapi pandas pytz websockets pyinstaller
'

echo "==> Rebuilding binary ..."
sudo -u Harry_bot_testing bash -c 'source venv/bin/activate && python build_binary.py'

echo "==> Stopping services before binary swap ..."
systemctl stop swing-bot-setup1 swing-bot-setup2 swing-bot-setup3
sleep 2

echo "==> Deploying binary ..."
cp -a "$BUILD_SRC/dist/run_dhan_paper_stream" "$PROD_DIR/dist/run_dhan_paper_stream"
chown Harry_bot_testing:Harry_bot_testing "$PROD_DIR/dist/run_dhan_paper_stream"
chmod +x "$PROD_DIR/dist/run_dhan_paper_stream"

echo "==> Restarting services ..."
systemctl start swing-bot-setup1 swing-bot-setup2 swing-bot-setup3

echo "==> Waiting 10 seconds for services to start ..."
sleep 10

echo "==> Checking expiry resolution in logs ..."
journalctl -u swing-bot-setup1 --since="1 minute ago" -n 40 | grep -E "(Resolved BANKNIFTY|Skipping expired)" || true
echo "-----"
journalctl -u swing-bot-setup2 --since="1 minute ago" -n 20 | grep -E "(Resolved BANKNIFTY|Skipping expired)" || true
echo "-----"
journalctl -u swing-bot-setup3 --since="1 minute ago" -n 20 | grep -E "(Resolved BANKNIFTY|Skipping expired)" || true

echo ""
echo "Done. Look for 'Resolved BANKNIFTY futures for expiry 2027-01-...' (not Dec 2026)."
