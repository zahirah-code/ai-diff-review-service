# AI Diff Review Service

A small async HTTP service that takes a unified diff and returns structured
code review findings, via a `mock` (deterministic) or `llm` (real model)
provider behind the same pipeline.

## Run locally

```bash
pip install -r requirements.txt
API_TOKEN=your-secret-token uvicorn main:app --host 0.0.0.0 --port 8000
```

## Environment variables

| Variable      | Required | Purpose                                              |
|---------------|----------|-------------------------------------------------------|
| `API_TOKEN`   | yes      | Bearer token clients must send for all `/v1/*` routes  |
| `LLM_API_KEY` | only for `llm` provider | Anthropic API key, used server-side only |
| `LLM_MODEL`   | no       | Defaults to `claude-sonnet-4-6`                        |

The `mock` provider needs no configuration — it's fully deterministic and
implements the MOCK-* rule table exactly.

## Endpoints

See `main.py` — implements the full contract: `/health`, `/spec`,
`POST /v1/reviews`, `GET /v1/reviews/{id}`, `GET /v1/reviews/{id}/stream` (SSE).

## Tests

```bash
# start the server first (see above), then in another terminal:
python3 test_integration.py   # caching + idempotency
python3 test_sse.py           # SSE streaming + replay
python3 test_extra.py         # injection inertness, chunking, truncation, concurrency
python3 test_rate_limit.py    # rate limiting
```

See `SUBMISSION.md` for architecture notes and design decisions.
