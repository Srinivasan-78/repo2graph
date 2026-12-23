"""Check that an incremental build after edits equals a clean one, for the new version.

usage: python incremental.py OLD_VENV_PYTHON NEW_VENV_PYTHON CORPUS_DIR [repo ...]
Needs affected.py's out/aff/<repo>/ (source copy and edits.json); OLD and CORPUS_DIR unused.
Applies all the edits of a repo at once on top of an index of the unedited tree.
"""
import json
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
new_py = sys.argv[2]
for edits in sorted((here / "out" / "aff").glob("*/edits.json")):
    work = edits.parent
    if sys.argv[4:] and work.name not in sys.argv[4:]:
        continue
    src = work / "src"

    def build(out, *extra):
        cmd = [new_py, "-P", "-m", "repo2graph", "build", str(src), "-o", str(work / out),
               "--formats", "jsonl", "--jobs", "1", *extra]
        subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
        files = list((work / out).rglob("edges.jsonl"))
        return sorted(files[0].read_text().splitlines())

    build("inc")
    done = {}
    for rel, at, statement in sorted(json.loads(edits.read_text()), key=lambda e: (e[0], -e[1])):
        done.setdefault(rel, (src / rel).read_bytes())
        lines = (src / rel).read_bytes().split(b"\n")
        lines.insert(at, statement.encode())
        (src / rel).write_bytes(b"\n".join(lines))
    try:
        a, b = build("inc", "--incremental"), build("clean")
        print(work.name, "incremental == clean", a == b, len(a), len(b), flush=True)
    finally:
        for rel, data in done.items():
            (src / rel).write_bytes(data)
