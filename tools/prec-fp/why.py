import sys, json, collections
sys.argv_=sys.argv
rows=[]
res, n, key = sys.argv[1], sys.argv[2], sys.argv[3]
rows=json.load(open(f"{res}/{n}.json"))
short=lambda b: b.replace("sym:","") if b else b
fp=collections.Counter(); tp=collections.Counter()
for r in rows:
    for t,c in r["prov"].items():
        hit=[(c[i][1], c[i-1][1] if i else t) for i in range(len(c)) if c[i][0]==key]
        for par,child in hit[:1]:
            (tp if t in r["tests"] else fp)[(short(par), short(child))]+=1
for k,v in fp.most_common(14): print(v, "fp", tp[k], "tp ", k)
