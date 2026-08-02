import json
import time
import urllib.request

BASE = "http://localhost:8000"
TOKEN = "test-token"

def post_review(i):
    diff = f"""diff --git a/r{i}.ts b/r{i}.ts
--- a/r{i}.ts
+++ b/r{i}.ts
@@ -1,1 +1,2 @@
 context
+console.log("{i}");
"""
    r = urllib.request.Request(
        BASE + "/v1/reviews",
        data=json.dumps({"diff": diff}).encode(),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, dict(resp.getheaders())
    except urllib.error.HTTPError as e:
        return e.code, dict(e.getheaders())

codes = []
for i in range(35):
    code, headers = post_review(i)
    codes.append(code)

print("codes:", codes)
n_429 = codes.count(429)
n_202 = codes.count(202)
print(f"202s: {n_202}, 429s: {n_429}")
assert n_202 <= 30, "should not allow more than 30 successful submits per minute"
assert n_429 >= 1, "expected at least one 429 after burst"
print("PASS: rate limiting enforced")
