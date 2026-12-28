# swing_reversal_system: Python app with all runtime deps.
# Build from repo root: docker build -f swing_reversal_system/Dockerfile -t swing-reversal-app .
# Or use docker compose from swing_reversal_system/: docker compose build

FROM python:3.11-slim

WORKDIR /app

# Install Python deps (Postgres + ClickHouse clients, pandas, etc.)
COPY swing_reversal_system/requirements.txt /app/swing_reversal_system/requirements.txt
RUN pip install --no-cache-dir -r /app/swing_reversal_system/requirements.txt

# Copy the whole swing_reversal_system tree so "swing_reversal_system" is importable with PYTHONPATH=/app
COPY swing_reversal_system /app/swing_reversal_system

ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

# Default: keep container running so you can exec in and run backtest/ingest/chart_server
# Override with: docker compose run --rm app python -m swing_reversal_system.backtest.banknifty_swing_reversal_backtest
CMD ["sleep", "infinity"]
