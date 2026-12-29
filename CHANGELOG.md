# Changelog

All notable changes to the Swing Reversal Harry project are documented here.

## [Unreleased]

### Fixed
- `live/dhan_stream.py`
  - BANKNIFTY futures/options expiry selection now skips contracts that expired before today, or the same day after 15:30 IST. Prevents the bot from resolving the dead monthly expiry contract on expiry day.

### Changed
- `build_binary.py`
  - Switched PyInstaller spec from directory mode to single-file mode so the deployed binary matches the systemd `ExecStart` path.

### Added
- `fix_harry_expiry.sh`
  - One-shot VPS helper that patches the build source, rebuilds the binary, swaps it into production, and restarts the three setup services.

## [1.0.0] - 2026-12-28

### Added
- VPS deployment packaging and build scripts:
  - `build_binary.py` — PyInstaller executable builder
  - `deploy_to_vps.sh` — Deploys binary and config to the VPS
  - `package_for_vps.py` — Packages the project for VPS upload
  - `sync_dhan_token.py` — Copies Dhan access token and Telegram bot token from the LongTerm project `.env`
- Standalone dashboard files:
  - `dashboard.html` — Dashboard UI
  - `dashboard.py` — Dashboard server with VPS path fallback
- Documentation:
  - `README_DEPLOY.md` — VPS deployment instructions
  - `CHANGELOG.md` — This file

### Changed
- `live/dhan_stream.py`
  - Downloads the detailed Dhan instrument master and converts it to a compact lookup so BANKNIFTY F&O symbols resolve correctly.
- `live/run_dhan_paper_stream.py`
  - Moved `import time` to the top of the file.
  - Wired the `on_exit` callback so exits are reported.
- `live/multi_swing_keeper.py`
  - Added `on_exit` callback fired when a leg closes.
- `live/telegram_notifier.py`
  - Added `notify_exit()` helper that reports trade exits with P&L to Telegram.
- `dashboard.py`
  - Added graceful `PROJECT_DIR` fallback so the dashboard works both locally and on the VPS.

### Repository
- Initialized Git repository and pushed source code to `https://github.com/Kunal16011995/swing_reversal_options`.
- Added root `.gitignore` to exclude sensitive and generated files:
  - `.env`
  - `data/`, `venv/`, `dist/`, `build/`
  - `__pycache__/`, `*.pyc`
  - `*.csv`, generated backtest chart outputs
