"""Build one repo's graph and write it as JSON. Run with the venv python under test.

usage: <venv>/bin/python -P dump.py REPO OUT.json
Also rebuilds with the build's own parse cache (after a JSON round trip) and records
whether the cached edges equal the clean ones.
"""
import json
import sys
import time

from repo2graph.graph import build


def main():
    root, out = sys.argv[1], sys.argv[2]
    t = time.process_time()
    g = build(root, jobs=1)
    cpu = time.process_time() - t
    key = lambda e: json.dumps(e, sort_keys=True)
    again = build(root, jobs=1, cache=json.loads(json.dumps(g.parse_cache)))
    json.dump(
        {
            "edges": g.edges,
            "lang": {n["path"]: n["lang"] for n in g.nodes.values() if n.get("path") and n.get("lang")},
            "symbols": [
                [i, n["path"], n["start_line"], n["end_line"]]
                for i, n in g.nodes.items()
                if i.startswith("sym:") and n.get("kind") in ("function", "method")
            ],
            "cpu": cpu,
            "cache_same": sorted(map(key, g.edges)) == sorted(map(key, again.edges)),
        },
        open(out, "w"),
    )


if __name__ == "__main__":  # parse workers re-import this file
    main()
