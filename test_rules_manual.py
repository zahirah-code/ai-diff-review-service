from rules_engine import review_diff

sample_diff = """diff --git a/src/db.ts b/src/db.ts
--- a/src/db.ts
+++ b/src/db.ts
@@ -10,6 +10,11 @@ function query(id) {
 context line unchanged
-const old = 1;
+const apiKey = "sk-ABCDEFGHIJKLMNOP1234";
+const q = "SELECT * FROM users WHERE id=" + id;
+eval(userInput);
+console.log("debug here");
+// TODO fix this later
+if (x == null) { return; }
+const copy = JSON.parse(JSON.stringify(obj));
 context line unchanged 2
diff --git a/src/util.ts b/src/util.ts
--- a/src/util.ts
+++ b/src/util.ts
@@ -1,3 +1,7 @@
 function safe() {
-  doThing();
+  try {
+    doThing();
+  } catch (e) {
+  }
 }
"""

findings, chunks = review_diff(sample_diff)
print(f"chunks={chunks}, total findings={len(findings)}\n")
for f in findings:
    print(f["id"], "-", f["title"], "-> evidence:", repr(f["evidence"]))
