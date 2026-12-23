"""Print silent misses of out/NAME.json.  Usage: python -I misses.py NAME [LIMIT]"""
import json, sys
from pathlib import Path
rows = json.loads((Path(__file__).parent / "out" / f"{sys.argv[1]}.json").read_text())
for r in [r for r in rows if not r["trunc"] and set(r["truth"]) - set(r["sel"])][: int(sys.argv[2]) if len(sys.argv) > 2 else 40]:
    miss = sorted(set(r["truth"]) - set(r["sel"]))
    print(f"{r['path']}:{r['line']} {r['encl']}>{r['name']} truth={len(r['truth'])} sel={len(r['sel'])} miss={len(miss)} {miss[:4]} mod={r['mod'][:3]}")
