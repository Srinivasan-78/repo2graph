import sys, shutil, pathlib, tempfile
from repo2graph.graph import build
def run(files, types=("CALLS","CALLS_EXTERNAL","IMPORTS","INHERITS"), show=True, keep=False):
    d = pathlib.Path(tempfile.mkdtemp(dir="SCRATCH/r14-graphdyn"))
    for p, t in files.items():
        f = d / p; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(t)
    g = build(d, jobs=1)
    out = []
    for e in g.edges:
        if e["type"] in types:
            out.append((e["type"], e["src"].replace("sym:",""), e["dst"].replace("sym:",""), e.get("confidence"), e.get("resolution")))
    out.sort(key=str)
    if show:
        for o in out: print("  ", *o)
    if not keep: shutil.rmtree(d)
    return out
def case(name, files, **kw):
    print("==", name); return run(files, **kw)
