# Docker: swing_reversal_system

Run the full stack (Python app + Postgres + ClickHouse) with Docker. You can run it on this machine or **transfer the project to another machine** and run it there.

## Prerequisites

- Docker and Docker Compose installed.
- From the **repo root** (parent of `swing_reversal_system`), or ensure the build context is correct (see below).

## Quick start (this machine)

```bash
# From repo root (Traderbot12)
cd swing_reversal_system

# Optional: copy env template for overrides (e.g. BREEZE_SESSION_TOKEN). If Compose errors about .env, run: touch .env
cp .env.example .env

# Build and start all services (app + Postgres + ClickHouse)
docker compose up -d

# Wait for DBs to be healthy, then run a backtest inside the app container
docker compose exec app python -m swing_reversal_system.backtest.banknifty_swing_reversal_backtest
```

## Transfer to another machine and run

1. **Copy the whole repo** (or at least the `swing_reversal_system` folder and its parent so that the Dockerfile build context works). The Dockerfile expects to be built with **context = parent directory** (repo root), so the folder structure must be:
   ```
   <repo_root>/
     swing_reversal_system/
       Dockerfile
       docker-compose.yml
       .env.example
       ...
   ```

2. On the **other machine**:
   ```bash
   cd <repo_root>/swing_reversal_system
   cp .env.example .env   # optional
   docker compose up -d
   ```

3. **Optional: transfer as images** (no need to copy source):
   - On **source machine**:
     ```bash
     cd swing_reversal_system
     docker compose build
     docker save swing-reversal-app:latest postgres:16-alpine clickhouse/clickhouse-server:24 -o swing-reversal-images.tar
     ```
   - Copy `swing-reversal-images.tar` and the **swing_reversal_system** folder (at least `docker-compose.yml`, `.env.example`, and optionally `Dockerfile` for reference).
   - On **target machine**:
     ```bash
     docker load -i swing-reversal-images.tar
     cd swing_reversal_system
     cp .env.example .env   # optional
     docker compose up -d
     ```
   - Use the same `docker-compose.yml` so service names and env vars match.

## Useful commands

| Command | Description |
|--------|-------------|
| `docker compose up -d` | Start all services in background |
| `docker compose down` | Stop and remove containers (volumes kept) |
| `docker compose exec app bash` | Shell inside the app container |
| `docker compose exec app python -m swing_reversal_system.backtest.banknifty_swing_reversal_backtest` | Run backtest |
| `docker compose exec app python -m swing_reversal_system.data.ingest_csv_to_postgres --help` | Ingest CSV to Postgres |
| `docker compose exec app python -m swing_reversal_system.data.ingest_csv_to_clickhouse --help` | Ingest CSV to ClickHouse |

## Services and ports

- **app**: Python 3.11 + dependencies; no exposed port by default. Use `docker compose exec app ...` to run scripts. For the chart server you can add a port mapping (e.g. `ports: ["8080:8080"]`) and run the server inside the container.
- **postgres**: `localhost:5432` (user `postgres`, password `password`, db `swing_reversal`).
- **clickhouse**: HTTP `localhost:8123`, native `localhost:9000`.

## Data persistence

- Postgres data: Docker volume `postgres_data`.
- ClickHouse data: Docker volume `clickhouse_data`.
- App data (backtest CSVs, etc.): bind-mounted from `./data` on the host to `/app/swing_reversal_system/data` in the container, so outputs survive container removal.

## Build context note

The **app** image is built with context set to the **parent** of `swing_reversal_system` (repo root). That way the Dockerfile can `COPY swing_reversal_system /app/swing_reversal_system` and keep `PYTHONPATH=/app` for imports. Always run `docker compose` from the `swing_reversal_system` directory.
