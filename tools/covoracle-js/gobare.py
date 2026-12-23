"""CALLS edges from a Go file to another directory whose call site is a bare `name(`.
Usage: python -I gobare.py NAME  (idx/NAME, repos/NAME)"""
import json, os, re, sys
n = sys.argv[1]
bad = []
for e in map(json.loads, open(f"idx/{n}/agent/edges.jsonl")):
    if e["type"] != "CALLS" or e.get("resolution_kind") != "imported_symbol": continue
    p = e["evidence"]["path"]; d = e["dst"][4:].split("::")[0]; name = e["dst"].split("::")[1]
    if os.path.dirname(p) == os.path.dirname(d) or "." in name: continue
    line = open(f"repos/{n}/{p}").read().split("\n")[e["evidence"]["line"] - 1]
    if re.search(rf"(?<![\w.]){name}\(", line): bad.append((p, e["evidence"]["line"], name, d, e["confidence"]))
print(n, len(bad), sum(b[4] == 1.0 for b in bad), bad[:5])
