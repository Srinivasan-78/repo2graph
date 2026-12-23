import json, collections, sys
for n in ["express","commander","express-validator","tanstack","zod","gin","viper","cobra"]:
    try: rows=json.load(open(f"res/base_100/{n}.json"))
    except OSError:
        try: rows=json.load(open(f"res/base/{n}.json"))
        except OSError: continue
    lab=collections.Counter(); first=collections.Counter(); via=collections.Counter(); fp=tp=sel=need=0
    for r in rows:
        need+=len(r["tests"]); sel+=len(r["selected"]); tp+=len(set(r["tests"])&set(r["selected"]))
        for t in set(r["selected"])-set(r["tests"]):
            fp+=1; c=r.get("prov",{}).get(t,[["?",None]]); labs=[a for a,_ in c if a!="in"]
            first[labs[0]]+=1
            for a in set(labs): lab[a]+=1
            if labs[0].startswith("import:"): via[c[0][1]]+=1
    print(f"## {n} items {len(rows)} prec {tp/max(sel,1):.3f} recall {tp/max(need,1):.3f} FP {fp}\n  first {first.most_common(8)}\n  any {lab.most_common(10)}\n  via {via.most_common(5)}")
