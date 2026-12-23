"""Usage: python jsreasons.py OUT.json... : flag reasons of covoracle-js results, with how
often each is the ONLY reason."""
import json, re, sys
from collections import Counter

for f in sys.argv[1:]:
    rows = json.load(open(f))
    every, only, sample = Counter(), Counter(), {}
    for r in rows:
        parts = [p for p in re.split(r"; (?=[a-z0-9])", r.get("reason") or "") if p]
        keys = []
        for p in parts:
            k = re.sub(r"\(.*?\)|\d+", "", p)[:70]
            if k in ("every importer of them was walked",) or k.startswith("a test that reaches one through"):
                continue
            keys.append(k)
            sample.setdefault(k, p[:230])
        every.update(set(keys))
        if len(set(keys)) == 1:
            only[keys[0]] += 1
    print(f"== {f}: {sum(r['trunc'] for r in rows)}/{len(rows)} flagged")
    for k, v in every.most_common(9):
        print(f"  {v:4} (only {only[k]:3}) {sample[k]}")
