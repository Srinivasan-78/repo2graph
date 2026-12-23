"""Compare the edges two repo2graph versions build on every corpus repo.

usage: python compare.py OLD_VENV_PYTHON NEW_VENV_PYTHON CORPUS_DIR [repo ...]
(for this PR the frozen "before" is /home/user/wt/rev-base/.venv/bin/python; run under nice)
Writes dumps to ./out/{old,new}/<repo>.json beside this script (reused if present; delete
to rebuild), prints counts per repo and language, and writes out/changes.json: every
removed/added/re-scored edge with the source line of its evidence. Two repos at a time.
"""
import json
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPOS = (
    "gin viper cobra flask starlette framework monolog jsoup leveldb serde ripgrep zod "
    "express Dapper MediatR okio moshi Alamofire swift-argument-parser"
).split()
here = Path(__file__).resolve().parent
old_py, new_py, corpus = sys.argv[1], sys.argv[2], Path(sys.argv[3])
repos = sys.argv[4:] or REPOS


def dump(job):
    side, py, repo = job
    out = here / "out" / side / f"{repo}.json"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [py, "-P", str(here / "dump.py"), str(corpus / repo), str(out)]
        subprocess.run(cmd, check=True, timeout=1800)


with ThreadPoolExecutor(2) as pool:
    list(pool.map(dump, [(s, p, r) for r in repos for s, p in (("old", old_py), ("new", new_py))]))


def index(edges):
    out = {}
    for e in edges:
        ev = e.get("evidence") or {}
        out[(e["type"], e["src"], e["dst"])] = (e.get("confidence", 1.0), ev.get("path"), ev.get("line"))
    return out


def source(repo, path, line):
    if not path or not line:
        return ""
    try:
        return (corpus / repo / path).read_text("utf8", "replace").split("\n")[line - 1].strip()[:200]
    except (OSError, IndexError):
        return ""


changes, total = [], Counter()
for repo in repos:
    a, b = (json.loads((here / "out" / s / f"{repo}.json").read_text()) for s in ("old", "new"))
    ia, ib = index(a["edges"]), index(b["edges"])
    counts = Counter()
    for k in ia.keys() | ib.keys():
        x, y = ia.get(k), ib.get(k)
        if x and y and x[0] == y[0]:
            continue
        kind = "added" if not x else "removed" if not y else "demoted" if y[0] < x[0] else "promoted"
        conf, path, line = x or y
        lang = b["lang"].get(path) or a["lang"].get(path) or "?"
        counts[(lang, k[0], kind)] += 1
        total[(lang, k[0], kind)] += 1
        changes.append(
            dict(repo=repo, lang=lang, kind=kind, type=k[0], src=k[1], dst=k[2], old=x and x[0],
                 new=y and y[0], path=path, line=line, text=source(repo, path, line))
        )
    print(f"{repo}: edges {len(ia)} -> {len(ib)}  cpu {a['cpu']:.1f}s -> {b['cpu']:.1f}s  "
          f"cached==clean old {a['cache_same']} new {b['cache_same']}")
    for key, n in sorted(counts.items()):
        print("    ", *key, n)
print("total")
for key, n in sorted(total.items()):
    print("    ", *key, n)
(here / "out" / "changes.json").write_text(json.dumps(changes, indent=0))
