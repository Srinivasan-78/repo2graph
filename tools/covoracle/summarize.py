"""Usage: python summarize.py RESULT.json... [--list] [--attr]
Recall/precision over (definition, test file) pairs, for definitions some test executes.
--list prints the silent misses; --attr scores class attributes instead of functions."""
import json, sys
from pathlib import Path

files = [a for a in sys.argv[1:] if not a.startswith("--")]
kind = "attr" if "--attr" in sys.argv else "func"
tot = [0] * 7
print(f"{'repo':28} {'n':>5} {'recall':>7} {'prec':>6} {'incompl':>8} {'silent':>6}")


def show(name, c):
    n, need, hit, sel, hit2, inc, silent = c
    print(f"{name:28} {n:5} {hit / max(need, 1):7.1%} {hit2 / max(sel, 1):6.1%} {inc / max(n, 1):8.1%} {silent:6}")


for f in files:
    c = [0] * 7
    for r in json.loads(Path(f).read_text()):
        if r["kind"] != kind or not r["tests"]:
            continue
        need, sel = set(r["tests"]), set(r["selected"])
        missed = need - sel
        silent = bool(missed) and not r["truncated"]
        for i, v in enumerate((1, len(need), len(need & sel), len(sel), len(need & sel), r["truncated"], silent)):
            c[i] += v
        if silent and "--list" in sys.argv:
            print(f"  SILENT {r['path']}:{r['line']} {r['qual']} missing {len(missed)}/{len(need)}: {sorted(missed)[:4]}")
    show(Path(f).stem, c)
    tot = [a + b for a, b in zip(tot, c)]
show("TOTAL", tot)
