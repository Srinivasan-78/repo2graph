import sys, json, shutil, tempfile
from pathlib import Path
sys.path.insert(0, "/home/user/wt/runner/tests")
import test_cr14_runner as t
from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
top = Path(tempfile.mkdtemp())
for n, x in t.SOURCES.items():
    (top/"r"/n).parent.mkdir(parents=True, exist_ok=True); (top/"r"/n).write_text(x)
import contextlib, io
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    main(["build", str(top/"r"), "-o", str(top/"i")])
def run(cfg, edited):
    d = Path(tempfile.mkdtemp())/"r"; shutil.copytree(top/"r", d)
    for n, x in cfg.items():
        (d/n).parent.mkdir(parents=True, exist_ok=True); (d/n).write_text(x)
    r = find_affected_tests(top/"i", modified_files=[edited], repo_path=d)
    return r["affected_tests"], r["incomplete_reason"]
for c in ["jest --ci", "rspec --seed 1"]:
    for l, e in t.EDITED.items(): print(c, l, run(t._script(c), e))
for r in ["cypress","phpunit","pytest","rspec"]:
    lang = t.LANG.get(r, "js")
    for i,(rr,f,k) in enumerate(t.MATRIX):
        if rr != r: continue
        o, what, extra = t._value(r, f, k)
        ed = t.SETUP[lang] if what=="setup" else t.EDITED[lang]
        want = t.PLAIN[lang] if what=="setup" else t.HIDDEN[lang]
        sel, why = run(t._script(f"{t.COMMAND[r]} {o}") | extra, ed)
        if want not in sel and not why: print("SILENT", r, o, k)
