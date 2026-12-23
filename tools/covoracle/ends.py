"""Usage: <worktree venv python> ends.py REPO INDEX_DIR RESULT.json : for each silent miss, what the walk reached."""
import json, sys
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index
repo, ix = sys.argv[1], Index(sys.argv[2])
for r in json.load(open(sys.argv[3])):
    if not r["tests"] or r["truncated"] or set(r["tests"]) <= set(r["selected"]):
        continue
    res = find_affected_tests(ix, repo_path=repo, modified_spans={r["path"]: [(r["line"], r["line"])]})
    print(r["qual"], "| mod", res["modified_symbols"], "| impacted", [i.split("/")[-1] for i in res["impacted_callers"]][:14], "| sel", len(res["affected_tests"]))
