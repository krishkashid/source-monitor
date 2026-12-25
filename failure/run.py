"""Run one failure experiment against the failure-test stack. See README.md in this directory."""

import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parents[1]
COMPOSE = ["docker", "compose", "-f", "compose.yaml", "-f", "failure/compose.failure.yaml"]
API = "http://127.0.0.1:18000"
PROMETHEUS = "http://127.0.0.1:19090"
FEEDS = "http://fakefeed:8100"
SAMPLE_SECONDS = 10
# Longer than one slow fetch plus one poll.
SETTLE_SECONDS = 20
# Kills the worker process. `docker kill` would count as stopping the container by hand.
KILL_WORKER = """
import os, signal
for pid in filter(str.isdigit, os.listdir("/proc")):
    command = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\\0")
    if pid != "1" and command[-2:] == [b"worker", b""]:
        os.kill(int(pid), signal.SIGKILL)
"""

started = time.monotonic()


def note(message: str) -> None:
    print(f"{time.monotonic() - started:6.0f}s  {message}", flush=True)


def compose(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], cwd=ROOT, input=stdin, capture_output=True, text=True, timeout=600
    )
    if result.returncode:
        raise SystemExit(f"docker compose {' '.join(args)} failed:\n{result.stderr}")
    return result.stdout.strip()


def sql(statement: str) -> str:
    return compose(
        *("exec", "-T", "postgres", "psql", "-U", "source_monitor", "-d", "source_monitor"),
        *("-v", "ON_ERROR_STOP=1", "-tA", "-F", " | "),
        stdin=statement,
    )


def get(url: str) -> tuple[str, bytes]:
    """Status (or error name) with the duration, and the body."""
    begun = time.monotonic()
    body = b""
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            status, body = str(response.status), response.read()
    except urllib.error.HTTPError as e:
        status = str(e.code)
    except OSError as e:
        status = type(e).__name__
    return f"{status} in {time.monotonic() - begun:.1f}s", body


def alerts() -> str:
    _, body = get(f"{PROMETHEUS}/api/v1/alerts")
    if not body:
        return "unknown"
    found = json.loads(body)["data"]["alerts"]
    return ", ".join(f"{a['labels']['alertname']}={a['state']}" for a in found) or "none"


def restarts() -> str:
    container = compose("ps", "-a", "-q", "worker")
    command = ["docker", "inspect", "-f", "{{.State.Status}} {{.RestartCount}}", container]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def sample() -> None:
    repos, _ = get(f"{API}/repos")
    note(f"api {repos} | alerts {alerts()} | worker, restarts: {restarts()}")


def wait_for_success(since: str, limit: float = 600) -> None:
    """Make every feed due and wait for a success newer than `since`."""
    sql("UPDATE feeds SET next_run_at = now()")
    give_up_at = time.monotonic() + limit
    while sql(f"SELECT coalesce(bool_and(last_success_at > '{since}'), false) FROM feeds") != "t":
        if time.monotonic() > give_up_at:
            note("NOT RECOVERED")
            return
        sample()
        time.sleep(SAMPLE_SECONDS)
    note("recovered: the feed was fetched again")


def database_outage(stop: str, start: str, seconds: float) -> None:
    before = sql("SELECT now()")
    note(f"fault: {stop} postgres for {seconds:.0f}s")
    compose(stop, "postgres")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        sample()
        time.sleep(SAMPLE_SECONDS)
    note(f"fault over: {start} postgres")
    compose(start, "postgres")
    # Not `up --wait`: right after a pause the container is still marked unhealthy.
    until_ready = "until pg_isready -h 127.0.0.1 -U source_monitor; do sleep 1; done"
    compose("exec", "-T", "postgres", "sh", "-c", until_ready)
    wait_for_success(before)


def worker_crash(kills: int) -> None:
    before = sql("SELECT now()")
    sql(f"UPDATE feeds SET url = '{FEEDS}/slow', next_run_at = now()")
    for kill in range(1, kills + 1):
        claim_no = sql("SELECT claim_no FROM feeds")
        # Stands in for waiting two minutes.
        # Only a lease that exists: setting one on a free feed would add a strike at the next claim.
        sql(
            "UPDATE feeds SET next_run_at = now(),"
            " locked_until = CASE WHEN locked_until IS NOT NULL THEN now() END"
        )
        give_up_at = time.monotonic() + 120
        while sql("SELECT claim_no FROM feeds") == claim_no:
            if time.monotonic() > give_up_at:
                note("feed was not claimed again")
                return
            time.sleep(1)
        compose("exec", "-T", "worker", "python", "-c", KILL_WORKER)
        note(f"kill {kill} | strikes {sql('SELECT strikes FROM feeds')}")
    # The last kill's strike is counted by the next claim.
    sql("UPDATE feeds SET locked_until = now(), next_run_at = now()")
    time.sleep(SETTLE_SECONDS)
    note(f"strikes {sql('SELECT strikes FROM feeds')}")
    sample()
    if sql("SELECT strikes >= 5 FROM feeds") == "f":
        wait_for_success(before)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment", choices=("postgres-stop", "postgres-pause", "worker-crash"))
    parser.add_argument("--outage", type=float, default=360, help="seconds; database experiments")
    parser.add_argument("--kills", type=int, default=6, help="worker-crash only")
    args = parser.parse_args()

    # Every experiment starts from an empty database.
    compose("down", "-v")
    compose("up", "-d", "--build")
    sql(f"INSERT INTO feeds (url) VALUES ('{FEEDS}/ok')")
    wait_for_success("epoch")

    if args.experiment == "postgres-stop":
        database_outage("stop", "start", args.outage)
    elif args.experiment == "postgres-pause":
        database_outage("pause", "unpause", args.outage)
    else:
        worker_crash(args.kills)

    print("\nInvariants (violations):")
    print(sql((ROOT / "failure" / "invariants.sql").read_text()))
    print(f"\nLogs: {' '.join(COMPOSE)} logs worker api")


if __name__ == "__main__":
    main()
