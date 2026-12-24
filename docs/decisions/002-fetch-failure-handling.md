# 002: Fetch failure handling

- **Date:** 2026-12-14
- **Status:** accepted (amended 2026-12-14, pre-implementation clarifications; point 2 superseded by 007)

## Context
A fetch can fail by timeout, HTTP error, or a 200 response with malformed XML. The tool will
run repeatedly (manually now, scheduled later), so a failed run is followed by another run.

## Decision
1. **Log and skip:** a failed fetch logs the error (feed URL, error type, message) and the
   process continues with the next feed. One bad feed never stops the others.
2. **Retry later = next run.** No retry loop inside a run for Stage 1. Fetches are idempotent
   (see 001), so the next run picks up anything missed with no duplicates.
3. **All-or-nothing per feed:** parse the whole document before writing anything, then write
   all entries in one transaction. Malformed XML means zero rows written for that feed.
4. **Classify errors in the log:**

| Error | Class | Why it matters |
|---|---|---|
| Timeout, connection error, HTTP 5xx | transient | Next run will likely succeed |
| HTTP 429, 403 | transient (rate limited) | Retrying sooner makes it worse. GitHub uses 403 for some rate limits |
| HTTP 404, 410 | permanent | Wrong or removed URL; retrying never helps |
| Other HTTP 4xx (400, 401, ...) | permanent | The request itself is wrong |
| Any other non-2xx status | unknown | Not expected after redirects are followed |
| Malformed XML | unknown | Could be a temporary glitch or a changed format |
| Well-formed XML, invalid Atom (wrong root, entry missing `id`/`updated`/`content`/release link) | unknown | Treated as malformed: whole feed rejected |

5. **Exit code:** non-zero if any feed failed, so a scheduler or CI can notice.

6. **Timeout:** 10 s per request. Requests send `User-Agent: source-monitor/0.1`.
7. **Database errors are not feed failures.** A locked or full database affects every feed, so
   it is not logged and skipped: the run stops with a traceback and a non-zero exit.

## Alternatives considered
- **Crash on first error:** simple, but one broken feed blocks all others.
- **In-process retries with backoff now:** correct eventually, but premature for one feed run
  by hand. Planned for Stage 4.
- **Save partially parsed entries:** risks storing truncated content as a "new version" and
  polluting history.

## Consequences
- A permanently broken feed only shows up in logs; nothing escalates it yet.
- Stage 4 revisits: backoff, retry budget, honoring `Retry-After`, and marking feeds dead
  after N permanent failures.
- No conditional GET yet, although GitHub sends an `ETag`. Every run downloads the full feed.
