"""Non-function-body edits on express: delete a top-level function statement, or edit a
top-level literal / package.json.  Usage: <venv python> -I nonfunc.py
Truth for a deletion = test files whose run executed any probe inside the statement."""
import json, random, subprocess, sys, shutil
from pathlib import Path
from repo2graph.graphdiff import find_affected_tests
S = Path(__file__).resolve().parent
repo, idx = S / "idx/express-del-repo", S / "idx/express-del"
shutil.rmtree(repo, ignore_errors=True); shutil.copytree(S / "repos/express", repo)
units = json.loads((S / "units-express.json").read_text())
truth = {}
for line in (S / "hits-express.tsv").read_text().splitlines():
    t, ph, i = line.split("\t")
    if ph != "load": truth.setdefault(int(i), set()).add(t)
cases = []
for f in ["lib/utils.js", "lib/response.js", "lib/request.js", "lib/application.js", "lib/view.js"]:
    src = (repo / f).read_text()
    for st in json.loads(subprocess.check_output(["node", S / "toplevel.js", repo / f])):
        if st["fn"]:
            t = set().union(*[truth.get(u["id"], set()) for u in units if u["path"] == f and st["start"] <= u["pos"] <= st["end"]], set())
            if t: cases.append((f, st, t))
random.Random(14).shuffle(cases)
rows = []
for f, st, t in cases[:30]:
    p = repo / f; orig = p.read_text()
    try:
        p.write_text(orig[: st["start"]] + orig[st["end"]:])
        subprocess.run([str(Path(sys.executable).parent / "repo2graph"), "build", str(repo), "-o", str(idx)], check=True, capture_output=True)
        r = find_affected_tests(idx, base_commit="HEAD", repo_path=repo)
    finally:
        p.write_text(orig)
    miss = t - set(r["affected_tests"])
    rows.append((r["truncated"], len(t), len(miss), f, st["head"]))
print("deletions", len(rows), "flagged", sum(x[0] for x in rows), "recall", round(1 - sum(x[2] for x in rows) / sum(x[1] for x in rows), 3))
for x in rows:
    if not x[0] and x[2]: print("  silent", x[3], x[4], f"missed {x[2]}/{x[1]}")
