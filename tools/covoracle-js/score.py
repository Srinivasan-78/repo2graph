"""Score `diff --affected-tests` against a runtime oracle, in-process.
Usage: <venv python with repo2graph> -I score.py NAME [N=170] [SEED=14]
Needs repos/NAME (pristine git copy), units-NAME.json, hits-NAME.tsv, work/NAME prefix in hits.
Builds idx/NAME once, then per sampled function: edits its first body line in place (no line
shift), runs find_affected_tests(base_commit="HEAD"), restores.  Writes out/NAME.json.
Truth = test files that executed the body during a test (phase run/child); load-only
(import / collection) execution is kept apart as `load`.  Silent miss = truth file not
selected and the selection not flagged incomplete."""
import json, random, subprocess, sys
from collections import Counter
from pathlib import Path

from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index

S = Path(__file__).resolve().parent
name = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 170
seed = int(sys.argv[3]) if len(sys.argv) > 3 else 14
repo, out = S / "repos" / name, S / "idx" / name
if not out.exists():
    subprocess.run([str(Path(sys.executable).parent / "repo2graph"), "build", str(repo), "-o", str(out), "--parse-timeout", "0"], check=True, capture_output=True)
index = Index(out)
units = json.loads((S / f"units-{name}.json").read_text())
truth, load = {}, {}
prefix = str(S / "work" / name) + "/"
for line in (S / f"hits-{name}.tsv").read_text().splitlines():
    t, ph, i = line.split("\t")
    t = t.removeprefix(prefix)
    (load if ph == "load" else truth).setdefault(int(i), set()).add(t)


def edited(u, src):
    if "bytepos" in u:  # Go
        b = src.encode()
        return (b[: u["bytepos"]] + b"_ = 0; " + b[u["bytepos"]:]).decode()
    b = src.encode("utf-16-le")
    p, e = 2 * u["pos"], 2 * u["end"]
    w = lambda s: s.encode("utf-16-le")
    if u["expr"]:
        return (b[:p] + w("(void 0, ") + b[p:e] + w(")") + b[e:]).decode("utf-16-le")
    return (b[:p] + w("void 0; ") + b[p:]).decode("utf-16-le")


ids = sorted(u["id"] for u in units)
random.Random(seed).shuffle(ids)
rows = []
for i in ids[:N]:
    u = units[i]
    path = repo / u["path"]
    orig = path.read_bytes()
    try:
        path.write_bytes(edited(u, orig.decode()).encode())
        r = find_affected_tests(index, base_commit="HEAD", repo_path=repo)
    finally:
        path.write_bytes(orig)
    sel, t = set(r["affected_tests"]), truth.get(i, set())
    rows.append({**{k: u[k] for k in ("id", "path", "name", "encl", "line", "method")}, "truth": sorted(t),
                 "load": sorted(load.get(i, ())), "sel": sorted(sel), "trunc": r["truncated"],
                 "reason": r["incomplete_reason"], "mod": r["modified_symbols"]})
(S / "out").mkdir(exist_ok=True)
(S / "out" / f"{name}.json").write_text(json.dumps(rows))
ex = [r for r in rows if r["truth"]]
tp = sum(len(set(r["truth"]) & set(r["sel"])) for r in ex)
nt = sum(len(r["truth"]) for r in ex)
ns = sum(len(r["sel"]) for r in ex)
silent = [r for r in rows if not r["trunc"] and set(r["truth"]) - set(r["sel"])]
full = [r for r in ex if not set(r["truth"]) - set(r["sel"])]
print(f"{name}: sampled {len(rows)}/{len(units)} executed {len(ex)} | recall {tp/max(nt,1):.3f} (macro {sum(len(set(r['truth'])&set(r['sel']))/len(r['truth']) for r in ex)/max(len(ex),1):.3f}) "
      f"precision {tp/max(ns,1):.3f} | full-recall {len(full)}/{len(ex)} | flagged {sum(r['trunc'] for r in rows)/len(rows):.0%} | silent-miss functions {len(silent)}, "
      f"recall on unflagged {sum(len(set(r['truth'])&set(r['sel'])) for r in ex if not r['trunc'])}/{sum(len(r['truth']) for r in ex if not r['trunc'])}")
