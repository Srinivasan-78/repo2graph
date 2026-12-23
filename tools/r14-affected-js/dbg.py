import repo2graph.graph as G, sys, subprocess
C = [c for c in vars(G).values() if isinstance(c, type) and "tier3_imported" in vars(c)][0]
o = C.__init__
def init(self, *a, **k):
    o(self, *a, **k)
    print("methods:", sorted(m for m in self.methods if m.endswith(("up", "paint"))))
C.__init__ = init
from repo2graph.cli import main
for n in ["destructure", "d-obj-shorthand", "proto-paint"]:
    print(n); sys.argv = ["repo2graph", "build", n, "-o", "SCRATCH/r14-affected-js/dbg-out-" + n]
    import contextlib, io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try: main()
        except SystemExit: pass
    print([l for l in buf.getvalue().splitlines() if l.startswith("methods")])
