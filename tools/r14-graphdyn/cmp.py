import json,collections
for r in ["flask","click"]:
    g=json.load(open(f"g_{r}.json")); tr=json.load(open(f"tr_{r}.json"))
    N=g["nodes"]
    at=collections.defaultdict(set)
    for (f,_,line),callees in tr:
        at[(f,line)]|={tuple(c) for c in callees}
    have={(e["s"],e["d"]):e["c"] for e in g["edges"] if e["t"]=="CALLS"}
    ok=wrong=unobs=0; W=[]
    for e in g["edges"]:
        if e["t"]!="CALLS" or e["c"]!=1 or e["d"] not in N: continue
        s=N.get(e["s"]); d=N[e["d"]]
        if not s or not e["l"]: unobs+=1; continue
        obs=[c for c in at.get((s["path"],e["l"]),()) if c[0]==d["name"] or (c[0]=="__init__" and d["kind"]=="class")]
        if not obs: unobs+=1; continue
        if any(c[1]==d["path"] and d["start_line"]-10<=c[2]<=d["end_line"] for c in obs): ok+=1
        else: wrong+=1; W.append((e["s"][4:],e["d"][4:],e["r"],e["l"],obs[:2]))
    print(r,"1.0 observed ok",ok,"wrong",wrong,"unobserved",unobs)
    for w in W[:25]: print("  ",w)
    # missing: observed direct calls between graph functions
    bydef=collections.defaultdict(list)
    for i,n in N.items():
        if n["kind"] in("function","method"): bydef[n["path"],n["name"]].append((n["start_line"],n["end_line"],i))
    def enc(f,l):
        c=[(n["end_line"]-n["start_line"],i) for i,n in N.items() if n["path"]==f and n["kind"] in("function","method") and n["start_line"]<=l<=n["end_line"]]
        return min(c)[1] if c else None
    import re,pathlib
    src={}
    exp=one=low=0; M=collections.Counter(); ex=[]; seen=set()
    for (f,line),cs in at.items():
        if f not in src:
            try: src[f]=pathlib.Path(f"/home/user/corpus/{r}/{f}").read_text().split("\n")
            except Exception: src[f]=[]
        if not src[f] or line>len(src[f]): continue
        c_id=enc(f,line)
        if not c_id: continue
        for name,df,fl in cs:
            if name.startswith("<") or name.startswith("__") or not re.search(r"(?<![\w])"+name+r"\s*\(",src[f][line-1]): continue
            t=[i for a,b,i in bydef.get((df,name),()) if a-10<=fl<=b and a>=fl-1]
            if not t or (c_id,t[0]) in seen: continue
            seen.add((c_id,t[0])); exp+=1; c=have.get((c_id,t[0]))
            if c==1: one+=1
            elif c: low+=1
            else: ex.append((c_id[4:],t[0][4:],line,src[f][line-1].strip()[:70]))
    print(r,"runtime pairs",exp,"at1.0",one,"lower",low,"missing",len(ex))
    for x in ex[:25]: print("  M",x)
