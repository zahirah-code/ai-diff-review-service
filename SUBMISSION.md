# SUBMISSION.md

## Architecture (10 lines)

Single-process FastAPI app. `rules_engine.py` is a pure, framework-free
module that parses a unified diff into per-file blocks and applies the
MOCK-* rules on added (`+`) lines only — kept separate from the web layer
so it's independently testable. `main.py` wires this into the HTTP contract:
jobs are stored in an in-memory dict guarded by a lock; submission enqueues
work onto a `ThreadPoolExecutor(max_workers=4)`, which gives "≥4 concurrent
jobs, 5th queues" for free — the executor's internal queue absorbs excess
submissions without rejecting them. Each job keeps an append-only `events`
list (status/finding/done) that both the poll endpoint and the SSE endpoint
read from, which is what makes stream replay trivial: reconnecting just
means "read the same list from index 0 again." Caching and idempotency are
both keyed off a SHA-256 hash of `{diff, options}`; idempotency additionally
tracks the key -> (hash, jobId) mapping to distinguish reuse from conflict.

## Provider design

Both providers share the exact same pipeline (parse -> chunk -> scan ->
order -> dedup -> truncate -> emit events); only the "scan a file block"
step differs. `mock` is pure regex/string matching per the rules table —
fully deterministic, no network calls, which is what makes it safe to score.
`llm` calls the Anthropic Messages API directly via `urllib` (no SDK
dependency, one less thing to fail) using `LLM_API_KEY`/`LLM_MODEL` read
from environment variables on my server at request time. If the key is
missing, the model call times out, or the response isn't parseable JSON,
`run_llm_provider` raises, which `process_job`'s try/except catches and
turns into a `failed` job with a clear `error` message — never a crash or
a 5xx. I intentionally did *not* try to make the LLM's output match the
mock's finding shape exactly beyond the required fields, since the contract
only requires the mock path to be scored exactly.

## How I verified the cross-cutting behaviors

I wrote small standalone Python scripts (`test_integration.py`,
`test_sse.py`, `test_extra.py`, `test_rate_limit.py`) rather than relying on
manual curl, because several of these behaviors only show up across
multiple requests:
- **Chunking**: built a synthetic multi-file diff >64KiB, asserted
  `usage.chunks > 1` and that findings across chunk boundaries were
  duplicate-free and identically ordered to a single-file scan.
- **Caching/idempotency**: submitted the same key+different body (expect
  409), same key+same body (expect same jobId), and byte-identical
  body with no key at all (expect same jobId, and `cacheHit: true` on the
  next poll).
- **SSE replay**: read the stream for a job twice after it finished and
  asserted the event list was byte-for-byte identical.
- **Injection inertness**: submitted a diff containing an injection phrase
  and asserted the job still completed normally and the phrase only
  surfaced as a `MOCK-INJ` finding, nothing else changed.
- **Rate limiting**: fired 35 submissions back-to-back, asserted exactly
  the declared burst succeeded and the rest got 429 with `Retry-After`,
  never a 5xx.
- **Concurrency**: fired 6 submissions concurrently via a thread pool and
  asserted none of them failed.

## AI tools used

Used Claude (this conversation) to scaffold the FastAPI app, the diff
parser/rule engine, and all the test scripts, with me directing the
architecture decisions (in-memory store, ThreadPoolExecutor for
concurrency, event-log approach for SSE replay) and reviewing/running
every test myself before trusting it.

## An AI suggestion I rejected

The first draft of the empty-catch-block detector (MOCK-004) counted `{`/`}`
across the *entire* added line, including whatever came before the `catch`
keyword. This silently broke on the very common pattern of a `}` closing
the preceding `try` block on the same line as `catch (e) {` — the brace
count would net to zero immediately and the detector would think the catch
body was already closed, missing genuinely empty catch blocks that span
multiple lines. I caught this by writing `test_rules_manual.py` with a
realistic try/catch sample before trusting the engine, and fixed it by
anchoring brace-depth counting to start only from the `catch(...)` match
itself, not the whole line.

## What I'd do next with more time

- Move job/cache/idempotency state out of an in-memory dict into Redis or
  Postgres so the service survives a restart and can scale past one process.
- Add a proper token-bucket (rather than fixed-window) rate limiter, and
  make it per-token instead of global, once there's more than one client.
- Add structured request logging and a metrics endpoint for observability.
- Expand the `llm` provider to also flag its own confidence and let the
  mock rules run *alongside* it as a safety net, rather than either/or.
- Add unit tests around diff-parsing edge cases (renamed files, binary
  file diffs, files with no trailing newline) that I didn't have time to
  craft test cases for.
