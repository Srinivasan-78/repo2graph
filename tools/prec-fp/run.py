"""run.py NAME [ABL=a,b,...] [N] : selection per oracle function item, with provenance."""
import json, random, subprocess, sys, time
from pathlib import Path
S = Path(__file__).resolve().parent
sys.path.insert(0, str(S / "exp"))
from repo2graph import graphdiff as g
from repo2graph.query import Index

name = sys.argv[1]
abls = sys.argv[2].split("/") if len(sys.argv) > 2 else [""]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 0
J = S.parent / "covoracle-js"
js = not (S.parent / "covoracle" / f"oracle-{name}.json").exists()
repo = J / "repos" / name if js else S.parent / "affected" / name
out = S / "idx" / name
if not out.exists():
    subprocess.run([sys.executable, "-m", "repo2graph", "build", str(repo), "-o", str(out), "--formats", "jsonl", "--force", "--parse-timeout", "600"],
                   check=True, capture_output=True, env={"PYTHONPATH": str(S / "exp"), "PATH": "/usr/bin:/bin"})
index = Index(out)
def js_items():
    truth, pre = {}, str(J / "work" / name) + "/"
    for line in (J / f"hits-{name}.tsv").read_text().splitlines():
        t, ph, i = line.split("\t")
        if ph != "load":
            truth.setdefault(int(i), set()).add(t.removeprefix(pre))
    units = json.loads((J / f"units-{name}.json").read_text())
    ids = sorted(u["id"] for u in units)
    random.Random(14).shuffle(ids)  # same order as the oracle's own sample
    out = []
    for i in ids:
        u = units[i]
        src = (repo / u["path"]).read_bytes()
        if "bytepos" in u:
            ln = src[: u["bytepos"]].count(b"\n") + 1
        else:
            ln = src.decode().encode("utf-16-le")[: 2 * u["pos"]].decode("utf-16-le").count("\n") + 1
        if i in truth:
            out.append({"path": u["path"], "qual": f"{u['encl']}>{u['name']}", "line": ln, "tests": sorted(truth[i])})
    return out


items = js_items() if js else [i for i in json.loads((S.parent / "covoracle" / f"oracle-{name}.json").read_text()) if i["kind"] == "func" and i["tests"]]
if not js:
    random.Random(1).shuffle(items)
if N:
    items = items[:N]


def chain(walk, t):
    out, (lab, par) = [], walk.tprov.get(t, ("?", None))
    for _ in range(12):
        out.append([lab, par])
        if par is None:
            break
        key = par
        if lab.startswith("import:"):
            key = next((n for n, (l, p) in walk.nprov.items() if walk._path_of(n) == par), None)
            if key is None:
                break
            out.append(["in", key])
        if key not in walk.nprov:
            break
        lab, par = walk.nprov[key]
    return out


import os
PROV = os.environ.get("PROV")
for abl in abls:
    g.ABL.clear()
    g.ABL.update(x for x in abl.split("+") if x)
    rows, t0 = [], time.process_time()
    for k, item in enumerate(items):
        g.CTX[:] = [("seed", None)]
        r = g.find_affected_tests(index, repo_path=repo, modified_spans={item["path"]: [(item["line"], item["line"])]})
        row = {**item, "selected": r["affected_tests"], "truncated": r["truncated"]}
        if not abl or PROV:
            w = g.LAST[0]
            row["prov"] = {t: chain(w, t) for t in r["affected_tests"]}
            row["visited_tests"] = sorted(n for n in w.visited if n.startswith("sym:") and w._test_like(w._path_of(n)))
        rows.append(row)
        if not abl and (k + 1) % 50 == 0:
            print(k + 1, round(time.process_time() - t0, 1), flush=True)
    d = S / "res" / ((abl or "base") + (f"_{N}" if N else ""))
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps(rows))
    need = sum(len(i["tests"]) for i in rows); sel = sum(len(i["selected"]) for i in rows)
    tp = sum(len(set(i["tests"]) & set(i["selected"])) for i in rows)
    print(name, abl or "base", len(rows), "recall %.4f prec %.4f sel %d tp %d" % (tp / need, tp / max(sel, 1), sel, tp), "cpu", round(time.process_time() - t0, 1), flush=True)
