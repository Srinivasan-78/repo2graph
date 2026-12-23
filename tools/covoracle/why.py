"""Usage: <worktree venv python> why.py INDEX_DIR sym_id... : incoming edges of each node."""
import sys
from repo2graph.query import Index
ix = Index(sys.argv[1])
rev = {}
for e in ix.edges:
    rev.setdefault(e["dst"], []).append(e)
for a in sys.argv[2:]:
    hits = [n for n in ix.nodes if n.endswith(a)]
    for n in hits[:4]:
        print("##", n)
        for e in rev.get(n, []):
            print("   ", e["type"], e["src"], {k: v for k, v in e.items() if k in ("confidence", "call_kind", "ambiguous", "capped_candidates", "untyped_receiver")})
