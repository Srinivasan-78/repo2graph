import json,re,sys,os,glob
sys.path.insert(0,'.')
from rs import keys
R="repos/commander"
# A: test files on disk the index does not hold
p=glob.glob("idx/commander/**/nodes.jsonl",recursive=True)[0]
ids={json.loads(l)["id"] for l in open(p)}
unidx=[f"tests/{f}" for f in os.listdir(R+"/tests") if re.search(r"\.test\.[cm]?[jt]s$",f) and f"file:tests/{f}" not in ids]
# B: tests naming a script file under the tree (string literal resolving to a file that imports repo code)
def imports_code(f): 
    s=open(f,errors="ignore").read()
    return re.search(r"(?:from|require\(|import\()\s*['\"](?:\.\./)+(?:index\.js|lib/|\.\.)",s) is not None or "../../index" in s
B=[]
for f in glob.glob(R+"/tests/*.test.*js"):
    s=open(f).read()
    for lit in re.findall(r"['\"]([./\w-]*fixtures[\w./-]*)['\"]",s)+[f"./fixtures/{m}" for m in re.findall(r"['\"]fixtures['\"],\s*['\"]([\w./-]+)['\"]",s)]:
        t=os.path.normpath(os.path.join(os.path.dirname(f),lit))
        c=[t] if os.path.isfile(t) else ([t+".js"] if os.path.isfile(t+".js") else [])
        if os.path.isdir(t): c=glob.glob(t+"/*")
        if any(os.path.isfile(x) and imports_code(x) for x in c): B.append(os.path.relpath(f,R)); break
print("unindexed",unidx); print("script-running",len(B),B)
for d in sys.argv[1:]:
    rows=json.load(open(f"{d}/commander.json"))
    for label,add in (("A",unidx),("A+B",unidx+B)):
        miss=[r for r in rows if set(r["truth"])-set(r["sel"])-set(add if r["sel"] else [])]
        nm=sum(1 for r in rows if set(keys(r["reason"]))-{"module_holds"})
        silent=[r for r in miss if not set(keys(r["reason"]))-{"module_holds"}]
        import collections
        c=collections.Counter(t for r in miss for t in set(r["truth"])-set(r["sel"])-set(add))
        extra=sum(len(set(add)-set(r["sel"])) for r in rows if r["sel"])/len(rows)
        print(d,label,"miss",len(miss),"flag(without module_holds)",nm,"silent",len(silent),"added/edit %.1f"%extra,"sel/edit %.0f"%(sum(len(r['sel']) for r in rows)/len(rows)),c.most_common(6))
