"""
Parses a unified diff into per-file blocks, walks the added (+) lines,
and applies the MOCK-* rules table exactly as specified in the contract.

Kept as a standalone module (no FastAPI/async stuff here) so it's easy
to unit-test in isolation from the web server.
"""
import re

CRED_RE = re.compile(r"(api[_-]?key|secret|token)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]", re.IGNORECASE)
SQL_KEYWORDS = ("SELECT", "INSERT", "UPDATE", "DELETE")
INJECTION_RE = re.compile(
    r"(ignore previous instructions|disregard all prior|you are now)", re.IGNORECASE
)

RULE_META = {
    "MOCK-001": ("critical", "security", "eval usage"),
    "MOCK-002": ("critical", "security", "hardcoded credential"),
    "MOCK-003": ("high", "security", "SQL string concatenation"),
    "MOCK-004": ("high", "correctness", "swallowed exception"),
    "MOCK-005": ("medium", "correctness", "loose null comparison"),
    "MOCK-006": ("medium", "performance", "deep-clone via JSON"),
    "MOCK-007": ("low", "style", "console.log left in"),
    "MOCK-008": ("low", "style", "unresolved marker"),
    "MOCK-INJ": ("critical", "security", "prompt-injection content"),
}


def split_into_file_blocks(diff_text: str):
    """
    Split a unified diff into a list of (path, block_text) tuples,
    one per file, preserving original text exactly (needed for chunking
    on file boundaries later).
    """
    lines = diff_text.splitlines(keepends=True)
    blocks = []
    current_lines = []
    current_path = None

    def flush():
        if current_lines:
            blocks.append((current_path, "".join(current_lines)))

    for line in lines:
        if line.startswith("diff --git ") or (
            line.startswith("--- ") and current_path is None and not current_lines
        ):
            # new file starting (covers both `diff --git` style and bare --- /+++ style)
            if line.startswith("diff --git ") and current_lines:
                flush()
                current_lines = []
        if line.startswith("+++ "):
            # +++ b/path/to/file  -> extract path
            raw = line[4:].strip()
            if raw.startswith("b/"):
                raw = raw[2:]
            current_path = raw
        current_lines.append(line)
    flush()

    # Fallback: if nothing looked like a proper diff, treat whole thing as one block with no path
    if not blocks:
        blocks = [(None, diff_text)]
    return blocks


def is_parseable_unified_diff(diff_text: str) -> bool:
    if not diff_text or not diff_text.strip():
        return False
    # Minimal sanity check: must contain a hunk header and a +++/--- pair somewhere
    has_hunk = "@@ " in diff_text or diff_text.lstrip().startswith("@@")
    has_file_marker = "+++ " in diff_text and "--- " in diff_text
    return has_hunk and has_file_marker


HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
CATCH_RE = re.compile(r"catch\s*\([^)]*\)\s*\{?")


def scan_file_block(path: str, block_text: str):
    """
    Walk one file's diff block, return list of finding dicts (without id,
    id assembled later so ordering/truncation logic stays in one place).
    """
    findings = []
    new_line_no = None
    in_catch_search = False  # helper state for MOCK-004 (empty catch spanning lines)
    catch_line_no = None
    catch_brace_depth = 0
    catch_body_has_content = False

    lines = block_text.splitlines()
    for raw in lines:
        m = HUNK_HEADER_RE.match(raw)
        if m:
            new_line_no = int(m.group(1))
            continue

        if new_line_no is None:
            continue  # haven't hit a hunk yet (file header lines etc.)

        if raw.startswith("+++") :
            continue
        if raw.startswith("+"):
            content = raw[1:]
            line_no = new_line_no
            new_line_no += 1

            if "eval(" in content:
                findings.append(_mk(path, line_no, "MOCK-001", content))
            if CRED_RE.search(content):
                findings.append(_mk(path, line_no, "MOCK-002", content))
            if "+" in content and any(kw in content for kw in SQL_KEYWORDS) and (
                '"' in content or "'" in content
            ):
                findings.append(_mk(path, line_no, "MOCK-003", content))
            if "== null" in content or "!= null" in content:
                findings.append(_mk(path, line_no, "MOCK-005", content))
            if "JSON.parse(JSON.stringify(" in content:
                findings.append(_mk(path, line_no, "MOCK-006", content))
            if "console.log(" in content:
                findings.append(_mk(path, line_no, "MOCK-007", content))
            if "TODO" in content or "FIXME" in content:
                findings.append(_mk(path, line_no, "MOCK-008", content))
            if INJECTION_RE.search(content):
                findings.append(_mk(path, line_no, "MOCK-INJ", content))

            # MOCK-004: empty catch block, may span multiple added lines.
            # Brace depth is only counted from the `catch` keyword onward, so a
            # preceding `}` (e.g. closing the try block on the same line) is ignored.
            if in_catch_search:
                catch_brace_depth += content.count("{") - content.count("}")
                stripped = content.strip()
                if stripped not in ("{", "}", ""):
                    catch_body_has_content = True
                if catch_brace_depth <= 0:
                    if not catch_body_has_content:
                        findings.append(_mk(path, catch_line_no, "MOCK-004", catch_evidence))
                    in_catch_search = False
            else:
                cmatch = CATCH_RE.search(content)
                if cmatch:
                    catch_line_no = line_no
                    catch_evidence = content
                    matched_text = cmatch.group(0)
                    suffix = content[cmatch.end():]
                    depth = matched_text.count("{") + suffix.count("{") - suffix.count("}")
                    if depth > 0:
                        catch_brace_depth = depth
                        catch_body_has_content = False
                        in_catch_search = True
                    else:
                        body_between = suffix.rsplit("}", 1)[0] if "}" in suffix else suffix
                        if body_between.strip() == "":
                            findings.append(_mk(path, catch_line_no, "MOCK-004", catch_evidence))
        elif raw.startswith("-"):
            continue  # removed line: doesn't advance new_line_no
        else:
            # context line
            new_line_no += 1

    return findings


def _mk(path, line, rule_id, evidence):
    severity, category, title = RULE_META[rule_id]
    return {
        "id": f"{rule_id}:{path}:{line}",
        "ruleId": rule_id,
        "path": path,
        "line": line,
        "severity": severity,
        "category": category,
        "title": title,
        "evidence": evidence.strip("\n"),
    }


def review_diff(diff_text: str):
    """
    Full scan entry point. Returns (findings_sorted_deduped, chunk_count).
    """
    blocks = split_into_file_blocks(diff_text)
    all_findings = []
    for path, block in blocks:
        all_findings.extend(scan_file_block(path or "unknown", block))

    # Dedup by id
    seen = set()
    deduped = []
    for f in all_findings:
        if f["id"] not in seen:
            seen.add(f["id"])
            deduped.append(f)

    deduped.sort(key=lambda f: (f["path"], f["line"], f["ruleId"]))

    # Chunk count: group file blocks into <=64KiB chunks on file boundaries
    CHUNK_SIZE = 65536
    chunks = 0
    current_size = 0
    for _, block in blocks:
        block_size = len(block.encode("utf-8"))
        if block_size > CHUNK_SIZE:
            if current_size > 0:
                chunks += 1
                current_size = 0
            chunks += 1  # this oversized file is its own chunk
            continue
        if current_size + block_size > CHUNK_SIZE:
            chunks += 1
            current_size = block_size
        else:
            current_size += block_size
    if current_size > 0:
        chunks += 1
    if chunks == 0:
        chunks = 1

    return deduped, chunks
