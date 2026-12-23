"""One harness for the Python, JS and Go oracles.

Usage: <venv python with repo2graph> bench.py OUTDIR NAME [N]
  NAME   flask httpx starlette click (../covoracle, ../affected) or
         express express-validator commander zod tanstack gin cobra viper (../covoracle-js)
  N      only the first N of a seeded shuffle (default: all the stored sample)
Writes OUTDIR/NAME.json; `python bench.py report DIR...` prints the tables side by side."""
import json, random, shutil, subprocess, sys, time
from pathlib import Path

S = Path(__file__).resolve().parent
ROOT = S.parent
PY = ("flask", "httpx", "starlette", "click")
NAMES = (*PY, "express", "express-validator", "commander", "zod", "tanstack", "gin", "cobra", "viper")


def report(dirs):
    print(f"{'repo':18} " + " | ".join(f"{Path(d).name:^38}" for d in dirs))
    print(f"{'':18} " + " | ".join(f"{'n':>4} {'recall':>6} {'prec':>6} {'flag':>5} {'sel':>6} {'sil':>3}" for _ in dirs))
    for name in NAMES:
        files = [Path(d) / f"{name}.json" for d in dirs]
        if not any(f.exists() for f in files):
            continue
        cols, keys = [], None
        for f in files:
            if f.exists():
                k = {(r["path"], r["qual"], r["line"]) for r in json.loads(f.read_text())}
                keys = k if keys is None else keys & k
        for f in files:
            if not f.exists():
                cols.append(f"{'-':^38}")
                continue
            rows = [r for r in json.loads(f.read_text())
                    if r.get("kind", "func") == "func" and r["truth"] and (r["path"], r["qual"], r["line"]) in keys]
            need = sum(len(r["truth"]) for r in rows)
            hit = sum(len(set(r["truth"]) & set(r["sel"])) for r in rows)
            sel = sum(len(r["sel"]) for r in rows)
            silent = sum(not r["trunc"] and not set(r["truth"]) <= set(r["sel"]) for r in rows)
            cols.append(f"{len(rows):4} {hit / max(need, 1):6.1%} {hit / max(sel, 1):6.1%} "
                        f"{sum(r['trunc'] for r in rows) / max(len(rows), 1):5.0%} {sel / max(len(rows), 1):6.1f} {silent:3}")
        print(f"{name:18} " + " | ".join(cols))


if sys.argv[1] == "report":
    report(sys.argv[2:])
    sys.exit()

from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index

outdir, name = Path(sys.argv[1]).resolve(), sys.argv[2]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 0
outdir.mkdir(exist_ok=True)
repo = ROOT / "affected" / name if name in PY else outdir / "repos" / name
if name not in PY:  # JS/Go units are edited in place: a private copy per run
    shutil.rmtree(repo, ignore_errors=True)
    shutil.copytree(ROOT / "covoracle-js" / "repos" / name, repo, symlinks=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "."], check=True)
idx = outdir / f"{name}.idx"
subprocess.run([sys.executable, "-m", "repo2graph", "build", str(repo), "-o", str(idx), "--formats", "jsonl",
                "--force", "--parse-timeout", "0"], check=True, capture_output=True)
index = Index(idx)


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


rows, t0 = [], time.process_time()


def run(**kw):
    r = find_affected_tests(index, repo_path=repo, **kw)
    return {"trunc": r["truncated"], "sel": r["affected_tests"], "reason": r.get("incomplete_reason") or ""}


if name in PY:
    items = [i for i in json.loads((ROOT / "covoracle" / f"oracle-{name}.json").read_text())
             if i["kind"] == "func" and i["tests"]]
    random.Random(1).shuffle(items)
    for it in items[: N or None]:
        rows.append({"path": it["path"], "qual": it["qual"], "line": it["line"], "truth": it["tests"],
                     **run(modified_spans={it["path"]: [(it["line"], it["line"])]})})
else:
    C = ROOT / "covoracle-js"
    old = [o for o in json.loads((C / "out" / f"{name}.json").read_text()) if o["truth"]]
    units = json.loads((C / f"units-{name}.json").read_text())
    for o in old[: N or None]:
        u = units[o["id"]]
        path = repo / u["path"]
        orig = path.read_bytes()
        try:
            path.write_bytes(edited(u, orig.decode()).encode())
            got = run(base_commit="HEAD")
        finally:
            path.write_bytes(orig)
        rows.append({"path": u["path"], "qual": f"{u['encl']}>{u['name']}", "line": u["line"], "truth": o["truth"], **got})
(outdir / f"{name}.json").write_text(json.dumps(rows))
print(name, len(rows), "cpu", round(time.process_time() - t0), flush=True)
