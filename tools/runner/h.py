import json, os, shutil, tempfile, sys, contextlib, io
from pathlib import Path
from repo2graph.graphdiff import find_affected_tests
from repo2graph.cli import main

def affected(files, path, new=None, build_args=(), tag="r"):
    top = Path(tempfile.mkdtemp(prefix="run", dir=os.environ.get("TMPD", None)))
    d = top / tag
    for k, v in files.items():
        p = d / k; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(v)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        main(["build", str(d), "-o", str(top / "i"), *build_args])
    (d / path).write_text(new if new is not None else files[path] + "\n// x\n")
    r = find_affected_tests(top / "i", modified_files=[path], repo_path=d)
    shutil.rmtree(top)
    return r
def show(label, *a, **k):
    r = affected(*a, **k)
    print(f"{label}: {r['affected_tests']} {'FLAG ' + r['incomplete_reason'][:250] if r['truncated'] else ''}")
