import json, re, collections, sys
tot=collections.Counter()
for n in ["flask","httpx","starlette","click"]:
    rows=json.load(open(f"res/base/{n}.json"))
    norm=lambda i: re.sub(r"\[.*$","",i)
    allids=collections.defaultdict(set)
    for i in json.load(open(f"ids-{n}.json")): allids[i.split("::")[0]].add(norm(i))
    fn={(x["path"],x["qual"],x["line"]):{norm(t) for t in x["tests"]} for x in json.load(open(f"fn-{n}.json")) if x["kind"]=="func"}
    c=collections.Counter()
    for r in rows:
        truth=fn[(r["path"],r["qual"],r["line"])]; tf=set(r["tests"]); sel=set(r["selected"])
        c["f_sel"]+=len(sel); c["f_tp"]+=len(sel&tf); c["f_need"]+=len(tf)
        for f in sel:
            ids=allids.get(f,set())
            c["t_sel"]+=len(ids)
            if f in tf: c["t_tp"]+=len(ids&truth); c["t_gran"]+=len(ids-truth)
            else: c["t_fpfile"]+=len(ids)
        c["t_need"]+=len(truth)
        # walk-reached test functions
        vis=set()
        for s in r["visited_tests"]:
            p,q=s[4:].split("::",1)
            vis.add(p+"::"+q.split("@")[0].replace(".","::"))
        vis_t={i for f in sel for i in allids.get(f,()) if i in vis}
        c["v_sel"]+=len(vis_t); c["v_tp"]+=len(vis_t&truth)
    tot+=c
    for name,cc in ((n,c),("TOTAL",tot) if n=="click" else (n,None)):
        if cc is None: continue
        print(f"{name}: file prec {cc['f_tp']/cc['f_sel']:.3f} recall {cc['f_tp']/cc['f_need']:.3f} | all tests in selected files: prec {cc['t_tp']/cc['t_sel']:.4f} (sel {cc['t_sel']}, right {cc['t_tp']}, not-running-in-right-file {cc['t_gran']/cc['t_sel']:.3f}, in-wrong-file {cc['t_fpfile']/cc['t_sel']:.3f}) recall {cc['t_tp']/cc['t_need']:.3f} | walk-reached test fns: prec {cc['v_tp']/max(cc['v_sel'],1):.3f} recall {cc['v_tp']/cc['t_need']:.3f}")
