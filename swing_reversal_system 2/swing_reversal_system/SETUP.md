# Database setup (PostgreSQL + ClickHouse)

PostgreSQL uses **user `postgres`**, **password `password`**. ClickHouse uses default user (no password) and database **`swing`**.

## Quick setup on a new machine

1. **Copy the repo** (including `docker-compose.yml`, `scripts/setup_databases.sh`, `.env.example`).

2. **Optional: create `.env`** (so you can override defaults):
   ```bash
   cp .env.example .env
   # edit .env if needed (e.g. different host/port)
   ```

3. **Install Python deps** (from the **parent** of `swing_reversal_system`):
   ```bash
   cd /path/to/parent/of/swing_reversal_system
   pip install -r swing_reversal_system/requirements.txt
   ```

4. **Run the setup script** (from inside `swing_reversal_system`):
   ```bash
   cd swing_reversal_system
   chmod +x scripts/setup_databases.sh
   ./scripts/setup_databases.sh --docker
   ```
   This will:
   - Start Postgres and ClickHouse in Docker (ports 5432 and 8123/9000)
   - Create the ClickHouse database `swing`
   - Create tables in both DBs (schema only)

5. **Optional: ingest CSV data**:
   ```bash
   ./scripts/setup_databases.sh --docker --ingest
   ```
   Or run ingests manually after schema is ready:
   ```bash
   cd /path/to/parent/of/swing_reversal_system
   export DATABASE_URL=postgresql://postgres:password@localhost:5432/swing_reversal
   export CLICKHOUSE_HOST=localhost CLICKHOUSE_HTTP_PORT=8123 CLICKHOUSE_DATABASE=swing
   python -m swing_reversal_system.data.ingest_csv_to_postgres
   python -m swing_reversal_system.data.ingest_csv_to_clickhouse
   ```

## Without Docker (existing Postgres / ClickHouse)

- Set **Postgres**: `DATABASE_URL=postgresql://postgres:password@host:5432/swing_reversal`  
  Ensure the database `swing_reversal` exists: `createdb -U postgres swing_reversal` (or create via your admin tool).

- Set **ClickHouse**: `CLICKHOUSE_HOST`, `CLICKHOUSE_HTTP_PORT=8123`, `CLICKHOUSE_DATABASE=swing`.  
  Create the database: `echo "CREATE DATABASE IF NOT EXISTS swing" | curl -s 'http://localhost:8123/' --data-binary @-`

Then run schema only (no `--docker`):
```bash
./scripts/setup_databases.sh
```

## Default credentials (from `.env.example`)

| Service          | User     | Password | Database(s)                         | Port  |
|------------------|----------|----------|--------------------------------------|-------|
| PostgreSQL       | postgres | password | swing_reversal                       | 5432  |
| ClickHouse (fut) | default  | (empty)\*| swing_futures                        | 8123 (HTTP), 9000 (native) |
| ClickHouse (opt) | default  | (empty)\*| swing_options                        | 8123 (HTTP), 9000 (native) |

\* If your ClickHouse server requires a password, set `CLICKHOUSE_PASSWORD` in `.env`.

## Files

- **docker-compose.yml** – Postgres 16 + ClickHouse 24 (Alpine / official image).
- **scripts/setup_databases.sh** – Starts containers (optional), creates DBs, runs schema init and optional ingest.
- **.env.example** – Copy to `.env` to override defaults.
