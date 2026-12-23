"""Usage: python reasons.py RESULT.json... : how often each incomplete reason appears, and
definitions missing tests whether flagged or not."""
import json, re, sys
from collections import Counter

for f in sys.argv[1:]:
    rows = [r for r in json.load(open(f)) if r["kind"] == "func" and r["tests"]]
    c = Counter()
    for r in rows:
        for part in (r.get("reason") or "").split("; "):
            key = re.sub(r"\(.*?\)|\d+", "", part)[:90]
            if key:
                c[key] += 1
    print(f, "n", len(rows), "missing-any", sum(not set(r["tests"]) <= set(r["selected"]) for r in rows))
    for k, v in c.most_common(12):
        print("   ", v, k)
