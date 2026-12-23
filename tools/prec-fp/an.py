import json, collections, sys
for n in ["flask","httpx","starlette"]+(["click"] if len(sys.argv)>1 else []):
    rows = json.load(open(f"res/base/{n}.json"))
    lab = collections.Counter(); first = collections.Counter(); via = collections.Counter(); ex = {}
    fp_total = 0
    for r in rows:
        for t in r["selected"]:
            if t in r["tests"]: continue
            fp_total += 1
            c = r["prov"].get(t, [["?", None]])
            labs = [a for a, _ in c if a != "in"]
            first[labs[0]] += 1
            for a in set(labs): lab[a] += 1
            if labs[0].startswith("import:"):
                via[(labs[0], c[0][1])] += 1
    print("##", n, "FP", fp_total, "\n first", first.most_common(15), "\n any", lab.most_common(20), "\n import via", via.most_common(8))
