# 010: CI/CD pipeline

- **Date:** 2026-12-25
- **Status:** accepted

## Context
Every check is run by hand, so nothing stops a change that was never checked from reaching `main`.
The repository has no remote, the tests need a real Postgres, the `Dockerfile` can break while the
tests pass, and nothing is deployed: `compose.yaml` is local only and the API has no auth (006).

## Decision
1. **Host:** a public GitHub repository, with GitHub Actions. `main` is protected: a pull
   request and passing gates are required to merge, and administrators cannot bypass this.
2. **Triggers:** checks run on every pull request and every push to `main`. Changes go through
   pull requests, though only one person works on the project.
3. **Gates**, all of which must pass:
   - `uv sync --locked`, `ruff check` and `ruff format --check`
   - `pytest` against a `postgres:17` service whose database name ends in `_test`
   - `promtool test rules`, with the Prometheus version pinned in `compose.yaml`
   - image build, then `source-monitor migrate` from that image against an empty database
   - no migration file that already exists on `main` is changed, renamed or deleted (for a push,
     compared with the commit `main` pointed to before it)
4. **Delivery:** after all gates pass on a push to `main`, push the image to GitHub Container
   Registry, tagged with the commit SHA. Nothing is deployed.
5. **Rollback:** roll forward only. Revert the commit, let the pipeline build a new image, and
   correct the schema with a new migration (004).
6. **Proof:** before this is accepted, one deliberately broken pull request for each of these goes
   red and cannot be merged: a failing test, an edited `0001_baseline.sql`, a broken `Dockerfile`,
   a broken alert rule. Done on 2026-12-25 (pull requests 2 to 5: each red, reported as blocked,
   closed unmerged).

## Alternatives considered
- **Private repository:** keeps the code and author email private, but GitHub Free offers
  protected branches only on public repositories, so a red build could not block a merge.
- **Push straight to `main`:** less ceremony for one person, but `main` is then checked only after
  it has changed.
- **Load test in the pipeline:** slow, and shared runners would give noisy numbers (009).
- **Type checker:** a new dependency; left for a separate decision.
- **Deploy on merge:** there is no environment to deploy to, and the API has no auth.
- **Redeploy the previous image:** `ensure_current` refuses a database that is ahead of the code.
  Relaxing that is not enough: code older than `0002` or `0004` does not fill the `NOT NULL`
  columns they added.
- **Expand/contract migrations:** the old image keeps working on the new schema, at the cost of
  splitting schema changes into steps. Worth revisiting once something is deployed (004).

## Consequences
- The code, its history and the author email are public. Making the repository private again
  does not recall copies already taken.
- Anyone can open a pull request, which runs the checks on their code. The workflow must give
  pull requests no secrets and no write token; only a push to `main` publishes.
- A failed check on `main` stops the image being published, but leaves the commit on `main`.
- Recovery from a bad release takes a full pipeline run.
- Actions minutes on standard runners and public packages are free. The container package's
  visibility is set separately from the repository's and must be checked after the first push.
- Migrations are tested only against an empty database, so one that fails on existing rows passes.
- Type hints remain a project rule that nothing enforces.
- The published image is never pulled or run, so this is continuous delivery of an artifact, not
  deployment.
