# Deploy to VPS (157.20.183.78) — Minimal binary-only

Deploy only the essential source code to the VPS. The script builds the bot
binary there and installs **only** the compiled binary + dashboard files + `.env`
placeholder into production. No CSVs, no `__pycache__`, no `.venv`, no tests, and
no strategy source remains in `/home/Harry_bot_testing/Swing_Reversal_Harry`.

## What gets deployed

- Linux user `Harry_bot_testing`
- Production directory `/home/Harry_bot_testing/Swing_Reversal_Harry` containing only:
  - `dist/run_dhan_paper_stream` — compiled bot binary
  - `dashboard.py` + `dashboard.html` — dashboard backend
  - `.env` — credential placeholder
  - `venv/` — minimal Python runtime for the dashboard
- `systemd` services for the bot and dashboard backend
- Firewall allowing only SSH (dashboard accessed via SSH tunnel)

## 1. Create the deployment package locally

From your local PowerShell:

```powershell
cd C:\Algos\NSE\FnO\Swing_Reversal_Harry
python package_for_vps.py
```

This creates `vps_deploy_package.zip` (~0.3 MB, only `.py` source + dashboard + build script).

## 2. Upload to VPS

```powershell
scp vps_deploy_package.zip root@157.20.183.78:/tmp/
scp deploy_to_vps.sh root@157.20.183.78:/tmp/
```

## 3. Run deployment script on VPS

```bash
ssh root@157.20.183.78
bash /tmp/deploy_to_vps.sh
```

The script will:
- Extract the zip to `/tmp/Swing_Reversal_Harry_build`
- Create user `Harry_bot_testing`
- Install Python, venv, dependencies
- Build the PyInstaller binary
- Copy only the binary + dashboard + `.env` to `/home/Harry_bot_testing/Swing_Reversal_Harry`
- Create systemd services and configure firewall

The build source stays at `/tmp/Swing_Reversal_Harry_build`. Remove it later:

```bash
rm -rf /tmp/Swing_Reversal_Harry_build
```

## 4. Dhan credentials (managed by another bot)

The deployment creates a placeholder `.env`:

```text
/home/Harry_bot_testing/Swing_Reversal_Harry/.env
```

Your credential bot should write the live Dhan credentials there, for example:

```env
DHAN_CLIENT_ID=your_actual_client_id
DHAN_ACCESS_TOKEN=your_actual_access_token
SWING_SETUP=setup1
SWING_MODE=paper
```

Then restart the bot so it picks up the new token:

```bash
systemctl restart swing-bot
```

## 5. Start services

```bash
systemctl start swing-bot
systemctl start swing-dashboard
```

Check status:

```bash
systemctl status swing-bot
systemctl status swing-dashboard
```

View logs:

```bash
journalctl -u swing-bot -f
journalctl -u swing-dashboard -f
```

## 6. Access dashboard locally

```powershell
ssh -L 8050:localhost:8050 root@157.20.183.78
```

Then open `http://localhost:8050` in your browser.

## Useful VPS commands

```bash
# Restart bot after credential update
systemctl restart swing-bot

# Restart dashboard
systemctl restart swing-dashboard

# Stop bot
systemctl stop swing-bot

# Enable auto-start on boot
systemctl enable swing-bot swing-dashboard

# Rebuild binary after source changes
# 1. Re-run package_for_vps.py locally and re-upload, OR edit source in /tmp/Swing_Reversal_Harry_build
cd /tmp/Swing_Reversal_Harry_build
source venv/bin/activate
python build_binary.py
cp dist/run_dhan_paper_stream /home/Harry_bot_testing/Swing_Reversal_Harry/dist/
systemctl restart swing-bot

# Check DB
sudo -u Harry_bot_testing sqlite3 /home/Harry_bot_testing/Swing_Reversal_Harry/trade_setups.db "SELECT * FROM setups ORDER BY updated_at DESC LIMIT 5;"
```

## Security notes

- Port `8050` is **not** exposed to the internet. Use the SSH tunnel.
- Dhan credentials live only in `/home/Harry_bot_testing/Swing_Reversal_Harry/.env` with `600` permissions.
- The PyInstaller binary deters casual source reading but is not strong obfuscation.
- For HTTPS/public access, use a reverse proxy + basic auth (not included).
