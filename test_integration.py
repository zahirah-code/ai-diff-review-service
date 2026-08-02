import json
import time
import urllib.request

BASE = "http://localhost:8000"
TOKEN = "test-token"

def req(method, path, body=None, headers=None, expect_json=True):
    h = {"Authorization": f"Bearer {TOKEN}"}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r) as resp:
            code = resp.status
            payload = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        code = e.code
        payload = e.read().decode("utf-8")
    return code, (json.loads(payload) if expect_json and payload else payload)


diff_a = """diff --git a/a.ts b/a.ts
--- a/a.ts
+++ b/a.ts
@@ -1,1 +1,2 @@
 context
+console.log("x");
"""

diff_b = """diff --git a/b.ts b/b.ts
--- a/b.ts
+++ b/b.ts
@@ -1,1 +1,2 @@
 context
+console.log("y");
"""

print("== submit with Idempotency-Key A + diff_a ==")
code, r1 = req("POST", "/v1/reviews", {"diff": diff_a}, {"Idempotency-Key": "keyA"})
print(code, r1)
job1 = r1["jobId"]

print("\n== resubmit key A + diff_b (DIFFERENT body, expect 409) ==")
code, r2 = req("POST", "/v1/reviews", {"diff": diff_b}, {"Idempotency-Key": "keyA"})
print(code, r2)
assert code == 409

print("\n== resubmit diff_a again, no idempotency key (expect same jobId via cache) ==")
code, r3 = req("POST", "/v1/reviews", {"diff": diff_a})
print(code, r3)
assert r3["jobId"] == job1, "cache should return the same jobId for byte-identical body"

time.sleep(0.5)
print("\n== poll job1, expect cacheHit true now ==")
code, r4 = req("GET", f"/v1/reviews/{job1}")
print(code, r4)
assert r4["usage"]["cacheHit"] is True

print("\n== ALL CACHING/IDEMPOTENCY TESTS PASSED ==")
