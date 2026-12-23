import sys, re, collections, pickle
sys.path.insert(0,"/home/user/wt/rev-sec")
from repo2graph.security import redact_content, _is_secret_path
from gen import *
cells=[]
def cell(fid,k,sname,fn_shape):
    h,t=frag("qJ"),frag("zX")
    v=fn_shape(h,t)
    fn,make=FM[fid]
    text=make(k,v)
    if text is None: return
    if sname.startswith("digits"): frags=[v]
    elif sname=="uuid": frags=[v[:8], v[-12:]]
    elif sname=="hex40": frags=[v[:16]]
    elif sname.startswith("letters") or sname=="LettersMixed": frags=[v]
    elif sname=="short6": frags=[v]
    else: frags=[h,t]
    cells.append(dict(f=fid,k=k,s=sname,v=v,fn=fn,text=text,frags=frags))
for fid in FM:
    for sname,sf in SHAPES:
        cell(fid,"password",sname,sf)
    for k in KEYS:
        cell(fid,k,"mixed",SHAPES[0][1])
for i,c in enumerate(cells):
    path=f"c{i:05d}/{c['fn']}"
    c["path"]=path
    c["skip"]=_is_secret_path(path)
    if not c["skip"]:
        out,_=redact_content(c["text"],path=path)
        c["out"]=out
        c["leak"]=[f for f in c["frags"] if f in out]
    else: c["leak"]=[]
pickle.dump(cells,open("cells.pkl","wb"))
print(len(cells), "formats",len(FM),"shapes",len(SHAPES),"keys",len(KEYS), "skipped",sum(c['skip'] for c in cells), "leaking",sum(bool(c['leak']) for c in cells))
