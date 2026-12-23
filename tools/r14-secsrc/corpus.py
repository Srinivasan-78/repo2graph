import sys, os, collections, time
sys.path.insert(0, "/home/user/wt/rev-sec")
from repo2graph.security import redact_content, _is_secret_path
from pathlib import Path
tot=0; files=0; out=[]; lc=[]; idem=[]
for repo in sorted(os.listdir("/home/user/corpus")):
    root=f"/home/user/corpus/{repo}"
    for d,ds,fs in os.walk(root):
        ds[:]=[x for x in ds if x not in (".git","node_modules","vendor")]
        for f in fs:
            p=os.path.join(d,f)
            if os.path.islink(p) or os.path.getsize(p)>400_000: continue
            try: t=open(p,encoding="utf-8").read()
            except Exception: continue
            rel=os.path.relpath(p,root)
            try:
                if _is_secret_path(Path(rel)): continue
            except TypeError: pass
            files+=1
            o,n=redact_content(t,path=rel)
            if n:
                tot+=n
                if o.count("\n")!=t.count("\n"): lc.append(p)
                if redact_content(o,path=rel)[0]!=o: idem.append(p)
                a=t.split("\n"); b=o.split("\n")
                for i,(x,y) in enumerate(zip(a,b)):
                    if x!=y: out.append((repo,rel,i+1,x.strip()[:150],y.strip()[:150]))
print("files",files,"redactions",tot,"lines",len(out),"linecount_bad",lc,"nonidem",len(idem))
for r in out: print("%s/%s:%d\n   < %s\n   > %s"%r)
for p in idem[:20]: print("IDEM",p)
