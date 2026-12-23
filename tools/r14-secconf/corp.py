import sys,os,re
sys.path.insert(0,"/home/user/wt/rev-sec")
from repo2graph.security import redact_content,_is_secret_path,_file_kind,scan_content_secrets
n=0;hits=[]
for d,ds,fs in os.walk("/home/user/corpus"):
    ds[:]=[x for x in ds if x not in(".git","node_modules")]
    for f in fs:
        p=os.path.join(d,f); rel=p[len("/home/user/corpus/"):]
        kind=_file_kind(rel)
        if not (kind or os.path.splitext(f)[1] in (".json",".lock",".gradle",".kts",".plist",".tf",".hcl")): continue
        if _is_secret_path(rel.split("/",1)[1]) or os.path.getsize(p)>1500000: continue
        t=open(p,errors="replace").read(); n+=1
        for k,a,b in scan_content_secrets(t,rel):
            ls=t.rfind("\n",0,a)+1
            hits.append((kind,rel,k,t[ls:b+30].split("\n")[0][-160:],t[a:b][:60]))
print("files",n,"hits",len(hits))
for h in hits: print(h[0],h[1],h[2],"|",h[3].strip(),"| =>",h[4])
