"""
AI Diff Review Service
-----------------------
See SUBMISSION.md for architecture notes.

Design (kept deliberately simple / in-memory, single process — see
SUBMISSION.md "what I'd do next" for how this would change for real prod use):

- jobs: dict[jobId] -> job record (status, findings, usage, events log for SSE)
- cache: dict[sha256(diff+options)] -> jobId          (byte-identical resubmission)
- idempotency_store: dict[Idempotency-Key] -> (body_hash, jobId)
- ThreadPoolExecutor(max_workers=4) processes jobs -> gives us "at least 4
  concurrent" for free; a 5th job just queues in the executor, never fails.
- Rate limiting: simple fixed-window counter (30 requests / rolling 60s),
  applied only to POST /v1/reviews per the contract.
"""
import hashlib
import json
import os
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from fastapi import FastAPI, Request, Header
from fastapi.responses import JSONResponse, StreamingResponse

from rules_engine import review_diff, is_parseable_unified_diff

APP_VERSION = "1.0.0"
START_TIME = time.time()
API_TOKEN = os.environ.get("API_TOKEN", "change-me-token")
MAX_PAYLOAD_BYTES = 1_048_576
CHUNK_BYTES = 65536
MAX_CONCURRENT_JOBS = 4
RATE_LIMIT_PER_MINUTE = 30

app = FastAPI()
executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS)

jobs = {}                # jobId -> job dict
jobs_lock = Lock()
cache_index = {}          # bodyHash -> jobId
idempotency_store = {}    # idemKey -> (bodyHash, jobId)
rate_lock = Lock()
rate_window = deque()     # timestamps of recent POST /v1/reviews requests


# ---------- helpers ----------

def error_response(status_code: int, code: str, message: str, extra_headers=None):
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=extra_headers or {},
    )


def body_hash(diff: str, options: dict) -> str:
    normalized = json.dumps({"diff": diff, "options": options}, sort_keys=True)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def check_auth(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        return False
    token = authorization[len("Bearer "):]
    return token == API_TOKEN


def check_rate_limit() -> bool:
    """Returns True if the request is allowed, False if it should be 429'd."""
    now = time.time()
    with rate_lock:
        while rate_window and now - rate_window[0] > 60:
            rate_window.popleft()
        if len(rate_window) >= RATE_LIMIT_PER_MINUTE:
            return False
        rate_window.append(now)
        return True


def add_event(job, event_type, data):
    with jobs_lock:
        job["events"].append({"type": event_type, "data": data})


def process_job(job_id: str, diff: str, options: dict):
    job = jobs[job_id]
    job["status"] = "running"
    add_event(job, "status", {"status": "running"})
    try:
        provider = options.get("provider", "mock")
        max_findings = options.get("maxFindings", 100)

        if provider == "llm":
            findings, chunks = run_llm_provider(diff)
        else:
            findings, chunks = review_diff(diff)

        full_count = len(findings)
        truncated = findings[:max_findings]

        for f in truncated:
            add_event(job, "finding", f)

        job["findings"] = truncated
        job["usage"] = {
            "inputBytes": len(diff.encode("utf-8")),
            "chunks": chunks,
            "cacheHit": False,
        }
        job["fullFindingCount"] = full_count
        job["status"] = "done"
        add_event(job, "done", {"total": len(truncated), "usage": job["usage"]})
    except Exception as e:  # noqa: BLE001 - must never crash the process
        job["status"] = "failed"
        job["error"] = str(e)
        add_event(job, "status", {"status": "failed", "error": str(e)})


def run_llm_provider(diff: str):
    """
    Real-LLM code path behind the same pipeline. Configured entirely via
    environment variables on this server (LLM_API_KEY, LLM_MODEL).
    Falls back to a graceful failure (raises) if unreachable/misconfigured
    so process_job() marks the job 'failed' rather than crashing.
    """
    api_key = os.environ.get("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("llm provider not configured on this server (missing LLM_API_KEY)")

    import urllib.request

    model = os.environ.get("LLM_MODEL", "claude-sonnet-4-6")
    prompt = (
        "You are a static code reviewer. Given this unified diff, return ONLY a JSON array "
        "of findings, each with fields: path, line, severity (critical|high|medium|low), "
        "category (security|correctness|performance|style), title, evidence. "
        "No other text.\n\nDIFF:\n" + diff
    )
    payload = json.dumps({
        "model": model,
        "max_tokens": 2000,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"llm provider unreachable: {e}") from e

    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    try:
        raw_findings = json.loads(text)
    except Exception as e:
        raise RuntimeError(f"llm provider returned unparseable output: {e}") from e

    findings = []
    for rf in raw_findings:
        path = rf.get("path", "unknown")
        line = rf.get("line", 0)
        rule_id = "LLM-001"
        findings.append({
            "id": f"{rule_id}:{path}:{line}",
            "ruleId": rule_id,
            "path": path,
            "line": line,
            "severity": rf.get("severity", "low"),
            "category": rf.get("category", "style"),
            "title": rf.get("title", "LLM finding"),
            "evidence": rf.get("evidence", ""),
        })
    findings.sort(key=lambda f: (f["path"], f["line"], f["ruleId"]))
    return findings, 1


# ---------- public routes ----------

@app.get("/health")
def health():
    return {"status": "ok", "version": APP_VERSION, "uptimeSeconds": int(time.time() - START_TIME)}


@app.get("/spec")
def spec():
    return {
        "specVersion": "1.0",
        "providers": ["mock", "llm"],
        "limits": {
            "maxPayloadBytes": MAX_PAYLOAD_BYTES,
            "chunkBytes": CHUNK_BYTES,
            "maxConcurrentJobs": MAX_CONCURRENT_JOBS,
            "rateLimitPerMinute": RATE_LIMIT_PER_MINUTE,
        },
    }


# ---------- /v1 routes (auth required) ----------

@app.post("/v1/reviews")
async def create_review(
    request: Request,
    authorization: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not check_auth(authorization):
        return error_response(401, "unauthorized", "Access denied - a valid beare token is required for this endpoint")

    if not check_rate_limit():
        return error_response(
            429, "rate_limited", "Too many requests, please slow down",
            extra_headers={"Retry-After": "10"},
        )

    raw_body = await request.body()
    if len(raw_body) > MAX_PAYLOAD_BYTES:
        return error_response(413, "payload_too_large", "Request body exceeds 1 MiB limit")

    try:
        parsed = json.loads(raw_body)
    except Exception:
        return error_response(400, "invalid_json", "Request body is not valid JSON")

    diff = parsed.get("diff")
    options = parsed.get("options") or {}
    normalized_options = {
        "provider": options.get("provider", "mock"),
        "maxFindings": options.get("maxFindings", 100),
    }

    if not diff or not isinstance(diff, str) or not is_parseable_unified_diff(diff):
        return error_response(422, "invalid_diff", "diff is missing, empty, or not a parseable unified diff")

    h = body_hash(diff, normalized_options)

    # Idempotency check
    if idempotency_key:
        with jobs_lock:
            existing = idempotency_store.get(idempotency_key)
            if existing:
                existing_hash, existing_job_id = existing
                if existing_hash == h:
                    return JSONResponse(status_code=202, content={"jobId": existing_job_id, "status": jobs[existing_job_id]["status"]})
                else:
                    return error_response(409, "idempotency_conflict", "Idempotency-Key reused with a different request body")

    # Cache check (byte-identical diff+options, regardless of key)
    with jobs_lock:
        cached_job_id = cache_index.get(h)
    if cached_job_id:
        with jobs_lock:
            if idempotency_key:
                idempotency_store[idempotency_key] = (h, cached_job_id)
            jobs[cached_job_id]["usage"]["cacheHit"] = True
        return JSONResponse(status_code=202, content={"jobId": cached_job_id, "status": jobs[cached_job_id]["status"]})

    # New job
    job_id = str(uuid.uuid4())
    job = {
        "jobId": job_id,
        "status": "queued",
        "findings": [],
        "usage": {"inputBytes": len(diff.encode("utf-8")), "chunks": 0, "cacheHit": False},
        "events": [{"type": "status", "data": {"status": "queued"}}],
    }
    with jobs_lock:
        jobs[job_id] = job
        cache_index[h] = job_id
        if idempotency_key:
            idempotency_store[idempotency_key] = (h, job_id)

    executor.submit(process_job, job_id, diff, normalized_options)

    return JSONResponse(status_code=202, content={"jobId": job_id, "status": "queued"})


@app.get("/v1/reviews/{job_id}")
def get_review(job_id: str, authorization: str | None = Header(default=None)):
    if not check_auth(authorization):
        return error_response(401, "unauthorized", "Access denied - a valid bearer token is required for this endpoint")

    job = jobs.get(job_id)
    if not job:
        return error_response(404, "not_found", "No job with that id")

    result = {
        "jobId": job["jobId"],
        "status": job["status"],
        "usage": job["usage"],
    }
    if job["status"] == "done":
        result["findings"] = job["findings"]
    elif job["status"] == "failed":
        result["error"] = job.get("error", "unknown error")
    return result


@app.get("/v1/reviews/{job_id}/stream")
def stream_review(job_id: str, authorization: str | None = Header(default=None)):
    if not check_auth(authorization):
        return error_response(401, "unauthorized", "Access denied - a valid bearer token is required for this endpoint")

    job = jobs.get(job_id)
    if not job:
        return error_response(404, "not_found", "No job with that id")

    def event_gen():
        sent = 0
        while True:
            with jobs_lock:
                events = list(job["events"])
            while sent < len(events):
                ev = events[sent]
                yield f"event: {ev['type']}\ndata: {json.dumps(ev['data'])}\n\n"
                sent += 1
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.2)

    return StreamingResponse(event_gen(), media_type="text/event-stream")
