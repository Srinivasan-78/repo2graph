"""Compare `diff --affected-tests` between two repo2graph versions on random one-line edits.

usage: python affected.py OLD_VENV_PYTHON NEW_VENV_PYTHON CORPUS_DIR [repo ...]
Needs compare.py's out/{old,new}/<repo>.json first. Copies each repo under out/aff/ (git init),
adds one statement to a random called function (seed 12, 30 per repo, plus up to 30 targets
of edges the new version removed or demoted), builds and runs diff --affected-tests with each
version, and writes out/affected.<repo>.json. One repo at a time.
"""
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPOS = "gin serde okio Alamofire swift-argument-parser leveldb Dapper".split()
STATEMENT = {".go": "_ = 0", ".rs": "let _ = 0;", ".kt": "val zzq = 0", ".swift": "let zzq = 0",
             ".c": "(void)0;", ".cc": "(void)0;", ".cpp": "(void)0;", ".h": "(void)0;", ".cs": ";",
             ".java": "int zzq = 0;", ".scala": "val zzq = 0"}

# Runs inside the version under test: one process per (version, repo), the CLI in-process.
DRIVER = r'''
import contextlib, io, json, subprocess, sys
from pathlib import Path
from repo2graph.cli import main
root, out, edits = Path(sys.argv[1]), sys.argv[2], json.load(open(sys.argv[3]))
def cli(*args):
    o, e = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
        try:
            main(list(args))
        except SystemExit as x:
            if x.code:
                raise RuntimeError(e.getvalue())
    return o.getvalue(), e.getvalue()
# Indexed once: an added statement stays inside its function's indexed lines, and the CLI only
# adds "the index is older than the working tree" to the reasons, which is dropped here.
cli("build", str(root), "-o", out, "--formats", "jsonl", "--jobs", "1")
results = []
for rel, after, statement in edits:
    path = root / rel
    before = path.read_bytes()
    lines = before.split(b"\n")
    lines.insert(after, statement.encode())
    path.write_bytes(b"\n".join(lines))
    o, _ = cli("diff", "--affected-tests", "--format", "json", "--base-commit", "HEAD", "-r", str(root), "-o", out)
    d = json.loads(o)
    why = d.get("incomplete_reason", "").split("; ")
    why = [r for r in why if r and r != "the index is older than the working tree"]
    results.append({"tests": d["affected_tests"], "incomplete": bool(why), "reasons": why})
    path.write_bytes(before)
json.dump(results, sys.stdout)
'''

here = Path(__file__).resolve().parent
old_py, new_py, corpus = sys.argv[1], sys.argv[2], Path(sys.argv[3])


def body_line(lines, start, end):
    """0-based index to insert at: after the first line of the symbol that opens its block."""
    for i in range(start - 1, min(end - 1, start + 14)):
        if lines[i].rstrip().endswith("{"):
            return i + 1
    return None


def targets(repo, root):
    old = json.loads((here / "out" / "old" / f"{repo}.json").read_text())
    new = json.loads((here / "out" / "new" / f"{repo}.json").read_text())
    conf = {(e["src"], e["dst"]): e.get("confidence", 1.0) for e in new["edges"] if e["type"] == "CALLS"}
    called, lost = set(), set()
    for e in old["edges"]:
        if e["type"] == "CALLS":
            called.add(e["dst"])
            if conf.get((e["src"], e["dst"]), 0) < e.get("confidence", 1.0):
                lost.add(e["dst"])
    spots = {}
    for s in old["symbols"]:
        sid, rel, start, end = s
        if sid not in called or Path(rel).suffix not in STATEMENT or re.search(r"(?i)test", rel):
            continue
        lines = (root / rel).read_text("utf8", "replace").split("\n")
        at = body_line(lines, start, end)
        if at is not None:
            # Indented as the next line: diff reads an unindented declaration as package-level.
            indent = re.match(r"[ \t]*", lines[at])[0] or "    "
            spots[sid] = (rel, at, indent + STATEMENT[Path(rel).suffix])
    rng = random.Random(12)
    pick = rng.sample(sorted(spots), min(30, len(spots)))
    extra = sorted((lost & set(spots)) - set(pick))
    pick += rng.sample(extra, min(30, len(extra)))
    return pick, [spots[s] for s in pick]


def run(repo):
    root = here / "out" / "aff" / repo
    shutil.rmtree(root, ignore_errors=True)
    shutil.copytree(corpus / repo, root / "src", symlinks=True, ignore=shutil.ignore_patterns(".git"))
    root = root / "src"
    git = ["git", "-C", str(root), "-c", "user.name=x", "-c", "user.email=x@x", "-c", "core.hooksPath=/dev/null"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(git + args, check=True)
    names, edits = targets(repo, root)
    spec = root.parent / "edits.json"
    spec.write_text(json.dumps(edits))
    got = {}
    for side, py in (("old", old_py), ("new", new_py)):
        cmd = [py, "-P", "-c", DRIVER, str(root), str(root.parent / f"idx-{side}"), str(spec)]
        done = subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
        got[side] = json.loads(done.stdout)
    rows = []
    for name, a, b in zip(names, got["old"], got["new"]):
        rows.append({"symbol": name, "old": a, "new": b,
                     "lost": sorted(set(a["tests"]) - set(b["tests"])),
                     "gained": sorted(set(b["tests"]) - set(a["tests"]))})
    (here / "out" / f"affected.{repo}.json").write_text(json.dumps(rows, indent=1))
    print(f"{repo}: {len(rows)} edits, {sum(bool(r['old']['tests']) for r in rows)} with tests, "
          f"lost in {sum(bool(r['lost']) for r in rows)}, gained in {sum(bool(r['gained']) for r in rows)}, "
          f"incomplete {sum(r['old']['incomplete'] for r in rows)} -> {sum(r['new']['incomplete'] for r in rows)}",
          flush=True)


for repo in sys.argv[4:] or REPOS:  # one at a time; a repo with a saved result is skipped
    if not (here / "out" / f"affected.{repo}.json").exists():
        run(repo)
