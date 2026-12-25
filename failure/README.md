# Failure tests

Design, predictions and results are in `docs/decisions/011-failure-testing.md`. Experiment 3 is
`tests/test_failures.py` and runs with the other tests. The rest run here, by hand.

They use a separate Compose project on other ports (Postgres 15433, API 18000, Prometheus 19090), so
the development stack keeps running. Each run starts by deleting that project's volumes. Run from the
repository root, and keep the Mac awake (`caffeinate -i`).

**Write your predictions in the decision record before the first full run.**

| # | Command | Takes about |
|---|---|---|
| 1 | `uv run python failure/run.py postgres-stop` | 8 min |
| 2 | `uv run python failure/run.py postgres-pause` | 10 min |
| 4 | `uv run python failure/run.py worker-crash` | 1 min |

`--outage 20` or `--kills 1` makes a short run that only checks the script.

Each run prints a timeline (API status, alerts, worker restarts) and then the invariants. Every count
should be 0, except `dead feed` after six kills. The stack stays up afterwards, for logs:

```bash
docker compose -f compose.yaml -f failure/compose.failure.yaml logs worker api
```

Remove it when done:

```bash
docker compose -f compose.yaml -f failure/compose.failure.yaml down -v
```
