# Load test

Targets, predictions and results are in `docs/decisions/009-load-testing.md`.

Run everything from the repository root, in zsh. The load stack is a separate Compose project with
its own database, but it uses the same ports as the development stack.

## Setup, about 15 minutes

Define this in every new terminal tab:

```bash
load() { docker compose -f compose.yaml -f loadtest/compose.load.yaml "$@" }
```

Stop the development stack and start an empty load stack:

```bash
docker compose stop
```

```bash
load up -d --build
```

Seed 10,000 feeds and 1,000,000 old releases (about 35 s, 3.2 GB):

```bash
load exec -T postgres psql -U source_monitor -d source_monitor < loadtest/seed.sql
```

Warm up: fetch every feed once, so that later runs do not measure first-time inserts.

```bash
load exec -T postgres psql -U source_monitor -d source_monitor -v mode=drain < loadtest/schedule.sql
```

```bash
load up -d --no-deps --scale worker=8 worker
```

Wait until `due` is under 100, roughly 10 minutes:

```bash
load exec -T postgres psql -U source_monitor -d source_monitor -c "SELECT count(*) FILTER (WHERE next_run_at <= now()) AS due FROM feeds"
```

## Run A: drain, maximum throughput (10 minutes)

```bash
load stop worker
```

```bash
load exec -T postgres psql -U source_monitor -d source_monitor -v mode=drain < loadtest/schedule.sql
```

```bash
since=$(date -u +%Y-%m-%dT%H:%M:%SZ); load up -d --no-deps --scale worker=1 worker
```

After 10 minutes:

```bash
load logs --no-log-prefix --since "$since" worker | uv run python loadtest/report.py --minutes 10
```

## Run B: steady load with API traffic (30 minutes)

```bash
load stop worker
```

```bash
load exec -T postgres psql -U source_monitor -d source_monitor -v mode=spread < loadtest/schedule.sql
```

```bash
since=$(date -u +%Y-%m-%dT%H:%M:%SZ); load up -d --no-deps --scale worker=1 worker
```

This runs for 30 minutes and ends with the API results:

```bash
load run --rm --no-deps k6
```

While it runs, take CPU and memory once, from a second tab:

```bash
docker stats --no-stream
```

## Collect, straight after a run

Fetch rate and durations (use `--minutes 30` for run B):

```bash
load logs --no-log-prefix --since "$since" worker | uv run python loadtest/report.py --minutes 30
```

Oldest overdue age in seconds, the worker target (run B only):

```bash
curl -sG http://127.0.0.1:9090/api/v1/query --data-urlencode 'query=max_over_time(source_monitor_oldest_overdue_age_seconds[30m])'
```

Where the database spent its time since `schedule.sql`:

```bash
load exec -T postgres psql -U source_monitor -d source_monitor -c "SELECT calls, round(mean_exec_time::numeric, 2) AS mean_ms, round(total_exec_time::numeric) AS total_ms, left(regexp_replace(query, '\s+', ' ', 'g'), 70) AS query FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 8"
```

## Reset

```bash
load down -v
```

Without the two `-f` files (that is, plain `docker compose down -v`) this deletes development data.

## Rules that keep runs honest

- **Comparing before and after a change:** start again from `down -v` both times. What the fake
  server answers depends on how often each feed was asked before.
- **Never restart `fakefeed` alone.** It forgets its releases, and the next fetches record reverts
  that did not happen. After a reboot or a Docker restart, reset.
- **Keep the Mac awake** for the whole run: `caffeinate -i` in another tab.
- Change one thing between runs.
