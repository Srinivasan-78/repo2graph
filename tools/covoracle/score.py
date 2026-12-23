"""Score `diff --affected-tests` selection (in-process) against oracle.py's output.

Usage:  <worktree venv python> score.py REPO_DIR ORACLE.json RESULT.json [--only substr]
Builds REPO_DIR's index into <RESULT>.r2g (REPO_DIR stays clean), then for every oracle item
asks `find_affected_tests` about a one-line span. A silent miss: a test file that executes
the definition is not selected and the selection is not flagged incomplete.
`cli_check.py` confirms in-process equals the CLI. `summarize.py` prints the table.
"""
import json, subprocess, sys, time
from pathlib import Path

from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index

repo, oracle, result = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve()
only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else ""
out = result.with_suffix(".r2g")
subprocess.run([sys.executable, "-m", "repo2graph", "build", str(repo), "-o", str(out), "--formats", "jsonl",
                "--force", "--parse-timeout", "600"], check=True, capture_output=True)
index = Index(out)
rows, t0 = [], time.process_time()
for item in json.loads(Path(oracle).read_text()):
    if only and only not in f"{item['path']}::{item['qual']}":
        continue
    r = find_affected_tests(index, repo_path=repo, modified_spans={item["path"]: [(item["line"], item["line"])]})
    sel = set(r["affected_tests"])
    rows.append({**item, "selected": sorted(sel), "truncated": r["truncated"], "reason": r.get("incomplete_reason")})
result.write_text(json.dumps(rows))
print(len(rows), "items,", round(time.process_time() - t0, 1), "cpu s")
