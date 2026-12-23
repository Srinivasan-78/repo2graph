"""Generated matrix for GS-1..7, GD13-1, GD13-4. usage: python mx.py [filter]"""
import re, sys, shutil, tempfile
from pathlib import Path
from repo2graph.graph import build

CASES = []
def case(cid, files, expect):
    """expect: list of (kind, target) ; kind in sure|edge|nosure|none ; target 'path::qual' suffix ('' = any repo sym). Prefix 'I:' for INHERITS."""
    CASES.append((cid, files, expect))

def run(cid, files, expect):
    d = Path(tempfile.mkdtemp(dir="SCRATCH/graphstatic"))
    try:
        for n, t in files.items():
            p = d / n; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(t)
        g = build(d, jobs=1)
        edges = [(e["type"], e["src"][4:], re.sub(r"@L\d+$", "", e["dst"][4:]), e["confidence"]) for e in g.edges
                 if e["type"] in ("CALLS", "INHERITS") and e["dst"].startswith("sym:")]
        bad = []
        for kind, target in expect:
            etype = "CALLS"
            if target.startswith("I:"):
                etype, target = "INHERITS", target[2:]
            found = [x for x in edges if x[0] == etype and x[2].endswith(target)]
            ok = {"sure": any(x[3] == 1.0 for x in found), "edge": bool(found),
                  "nosure": not any(x[3] == 1.0 for x in found), "none": not found}[kind]
            if not ok:
                bad.append((kind, etype, target, [(x[2], x[3]) for x in edges if x[0] == etype]))
        return bad
    finally:
        shutil.rmtree(d)

exec(Path(__file__).with_name("mx_cases.py").read_text())

if __name__ == "__main__":
    flt = sys.argv[1] if len(sys.argv) > 1 else ""
    n = fail = 0
    for cid, files, expect in CASES:
        if flt and not re.search(flt, cid):
            continue
        n += 1
        bad = run(cid, files, expect)
        if bad:
            fail += 1
            print("FAIL", cid, bad)
    print(f"{n - fail}/{n} ok, {fail} fail")
