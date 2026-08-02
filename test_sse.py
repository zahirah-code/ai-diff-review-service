import json
import time
import urllib.request

BASE = "http://localhost:8000"
TOKEN = "test-token"

def post_review(diff):
    r = urllib.request.Request(
        BASE + "/v1/reviews",
        data=json.dumps({"diff": diff}).encode(),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(r) as resp:
        return json.loads(resp.read().decode())

def read_stream(job_id):
    r = urllib.request.Request(
        BASE + f"/v1/reviews/{job_id}/stream",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    events = []
    with urllib.request.urlopen(r) as resp:
        buf = ""
        for line in resp:
            line = line.decode()
            buf += line
            if line.strip() == "" and buf.strip():
                events.append(buf.strip())
                buf = ""
    return events

diff = """diff --git a/a.ts b/a.ts
--- a/a.ts
+++ b/a.ts
@@ -1,1 +1,2 @@
 context
+eval(x);
"""

res = post_review(diff)
job_id = res["jobId"]
print("job_id:", job_id)

print("\n== first stream read (job may still be running) ==")
events1 = read_stream(job_id)
for e in events1:
    print(e)

print("\n== second stream read on the SAME finished job (must replay identically) ==")
events2 = read_stream(job_id)
for e in events2:
    print(e)

assert events1 == events2, "replay must be identical!"
print("\n== SSE REPLAY TEST PASSED ==")
