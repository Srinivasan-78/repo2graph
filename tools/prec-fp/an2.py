import json, collections, sys
def fmt(c): return " <- ".join(f"{a}[{b.split('::')[-1] if b and '::' in b else b}]" for a,b in c)
n=sys.argv[1]; key=sys.argv[2]; k=int(sys.argv[3]) if len(sys.argv)>3 else 8
rows = json.load(open(f"res/base/{n}.json"))
seen=collections.Counter()
for r in rows:
    for t in r["selected"]:
        if t in r["tests"]: continue
        c=r["prov"].get(t,[["?",None]])
        if key in fmt(c):
            sig=(t, c[0][0], c[0][1])
            seen[sig]+=1
            if seen[sig]==1 and sum(1 for _ in seen)<=k:
                print(r["path"].split('/')[-1], r["qual"], "-> ", t, "\n    ", fmt(c))
