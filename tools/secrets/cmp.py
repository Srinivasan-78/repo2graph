import sys,time
sys.path.insert(0,sys.argv[1])
from repo2graph.security import redact_content
for k,text in (("define","#define " + "_auth" * 200_000),("jwt_hash_quotes","jwt.sign( #''\n" * 70_000),("line","{"+",".join(f'"password{i}": "Kx9mQ2vLpz{i:04d}"' for i in range(3000))+"}")):
    a=time.process_time(); redact_content(text); print(k,len(text),round(time.process_time()-a,2),flush=True)
