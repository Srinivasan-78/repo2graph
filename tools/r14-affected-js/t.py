import json, subprocess, sys, shutil, os
from pathlib import Path
B = Path(__file__).parent / "rep"
def case(name, files, edit, old, new, pkg=None):
    d = B / name; shutil.rmtree(d, ignore_errors=True)
    files = {"package.json": pkg or '{"name":"x","devDependencies":{"mocha":"1"},"scripts":{"test":"mocha"}}', ".gitignore": ".r2g\n", **files}
    for p, s in files.items():
        (d / p).parent.mkdir(parents=True, exist_ok=True); (d / p).write_text(s)
    g = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=a", "-c", "user.email=a@b", *a], check=True, capture_output=True)
    g("init", "-q"); g("add", "-A"); g("commit", "-qm", "i")
    if old is None: (d / edit).write_text(new); g("add", edit)
    elif old == "RM": (d / edit).unlink()
    elif old == "MV": g("mv", edit, new)
    else:
        s = (d / edit).read_text(); assert old in s; (d / edit).write_text(s.replace(old, new, 1))
    subprocess.run(["repo2graph", "build", d, "-o", d / ".r2g"], check=True, capture_output=True)
    r = subprocess.run(["repo2graph", "diff", "-r", d, "-o", d / ".r2g", "--base-commit", "HEAD", "--affected-tests", "--format", "json"], capture_output=True, text=True)
    try: j = json.loads(r.stdout); print(f"{name}: tests={j['affected_tests']} incomplete={j['truncated']} {j['incomplete_reason'][:110]}")
    except Exception: print(name, r.returncode, r.stdout[:200], r.stderr[-400:])
