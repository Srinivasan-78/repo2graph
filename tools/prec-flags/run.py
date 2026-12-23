"""run.py NAME OUTDIR [patch.py]: rerun the stored sample in-process on the frozen code."""
import importlib.util, json, os, random, subprocess, sys, time
from pathlib import Path

S = Path(__file__).resolve().parent
ROOT = S.parent
import repo2graph.graphdiff as gd
from repo2graph.query import Index

name, outdir = sys.argv[1], Path(sys.argv[2])
outdir.mkdir(exist_ok=True)
PY = name in ("click", "flask", "httpx", "starlette")
repo = ROOT / "affected" / name if PY else S / "repos" / name
FW = os.environ.get("FW")
HALF = os.environ.get("HALF")
idx = S / "idx" / (name + ("-fw" if FW else ""))
if not idx.exists():
    subprocess.run([sys.executable, "-m", "repo2graph", "build", str(repo), "-o", str(idx), "--formats", "jsonl",
                    "--force", "--parse-timeout", "0", *(["--framework-edges"] if FW else [])], check=True, capture_output=True)
last = {}
_init = gd._TestWalk.__init__
def init(self, *a, **k):
    _init(self, *a, **k); last["walk"] = self
gd._TestWalk.__init__ = init
if len(sys.argv) > 3:
    spec = importlib.util.spec_from_file_location("patch", sys.argv[3]); m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m); m.apply(gd, last)
index = Index(idx)
t0 = time.process_time()
rows = []

BOTH = os.environ.get("BOTH")
def run(**k):
    r = gd.find_affected_tests(index, **k)
    e = extra(r)
    if BOTH:
        t = time.process_time()
        h = gd.find_affected_tests(index, max_hops=100, **k)
        e["h"] = extra(h)
    return e

def extra(r):
    w = last["walk"]
    return {"reason": r.get("incomplete_reason") or "", "trunc": r["truncated"], "sel": r["affected_tests"],
            "conftests": r["conftests_reached"], "mod": r["modified_symbols"],
            "registered": sorted(w.registered), "visited": len(w.visited)}

if PY:
    items = json.loads((ROOT / "covoracle" / f"oracle-{name}.json").read_text())
    items = [i for i in items if i["kind"] == "func" and i["tests"]]
    if HALF:
        items = items[int(HALF)::2]
    for it in items:
        e = run(repo_path=repo, modified_spans={it["path"]: [(it["line"], it["line"])]})
        rows.append({"kind": it["kind"], "path": it["path"], "qual": it["qual"], "line": it["line"],
                     "truth": it["tests"], **e})
else:
    C = ROOT / "covoracle-js"
    old = json.loads((C / "out" / f"{name}.json").read_text())
    units = json.loads((C / f"units-{name}.json").read_text())
    def edited(u, src):
        if "bytepos" in u:
            b = src.encode()
            return (b[: u["bytepos"]] + b"_ = 0; " + b[u["bytepos"]:]).decode()
        b = src.encode("utf-16-le"); p, e = 2 * u["pos"], 2 * u["end"]
        w = lambda s: s.encode("utf-16-le")
        if u["expr"]:
            return (b[:p] + w("(void 0, ") + b[p:e] + w(")") + b[e:]).decode("utf-16-le")
        return (b[:p] + w("void 0; ") + b[p:]).decode("utf-16-le")
    for o in old:
        u = units[o["id"]]; path = repo / u["path"]; orig = path.read_bytes()
        try:
            path.write_bytes(edited(u, orig.decode()).encode())
            e = run(base_commit="HEAD", repo_path=repo)
        finally:
            path.write_bytes(orig)
        rows.append({"kind": "func", "path": u["path"], "qual": f"{u['encl']}>{u['name']}", "line": u["line"],
                     "id": o["id"], "truth": o["truth"], **e})
(outdir / f"{name}{HALF or ''}.json").write_text(json.dumps(rows))
ex = [r for r in rows if r["truth"]]
print(name, len(rows), "flag", round(sum(r["trunc"] for r in rows) / len(rows), 3),
      "miss", sum(not set(r["truth"]) <= set(r["sel"]) for r in ex),
      "silent", sum(not r["trunc"] and not set(r["truth"]) <= set(r["sel"]) for r in ex),
      "cpu", round(time.process_time() - t0), flush=True)
