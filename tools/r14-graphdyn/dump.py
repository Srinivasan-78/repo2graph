import sys, json, pathlib
from repo2graph.graph import build
g = build(pathlib.Path(sys.argv[1]), jobs=2)
nodes = {n: g.nodes[n] for n in g.nodes}
out = {"nodes": {i: {k: d.get(k) for k in ("path","name","qualname","kind","start_line","end_line","lang")} for i,d in nodes.items() if i.startswith("sym:")},
       "edges": [{"t":e["type"],"s":e["src"],"d":e["dst"],"c":e.get("confidence"),"r":e.get("resolution"),"l":(e.get("evidence") or {}).get("line") if isinstance(e.get("evidence"),dict) else None} for e in g.edges if e["type"] in ("CALLS","IMPORTS","INHERITS","CALLS_EXTERNAL")]}
json.dump(out, open(sys.argv[2],"w"))
