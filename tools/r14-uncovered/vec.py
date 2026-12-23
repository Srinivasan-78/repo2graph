import math,random,subprocess,contextlib,io,sys,shutil
from pathlib import Path
from repo2graph.query import Index
from repo2graph.embed import make_embedder,load_vectors,embed_text
S=Path('SCRATCH/r14-uncovered')
import sentence_transformers as F
def cos(a,b):
    n=math.sqrt(sum(x*x for x in a))*math.sqrt(sum(y*y for y in b))
    return sum(x*y for x,y in zip(a,b))/n if n else 0
for args in [[],['--quantize','int8'],['--dim','8'],['--embed-view','compact']]:
    subprocess.run(['repo2graph','embed','-o',str(S/'idxv'),'--force',*args],check=True,capture_output=True)
    idx=Index(S/'idxv'); E=make_embedder(None)
    ok,why=idx.fuse_ok(E)
    n=mism=0; 
    by_id,meta=load_vectors(S/'idxv/agent/vectors.npy')
    for t in range(60):
        q=random.Random(t).choice(['url_for','blueprint register','session cookie','config from file','json dumps'])+str(t)
        qv,_,_=idx._vectors_for(q,[],idx.vectors,E)
        got=idx._dense_top_k(qv,idx.vectors,limit=20)
        want=sorted(((cos(qv,v),i) for i,v in idx.vectors.items()),key=lambda x:(-x[0],x[1]))[:20]
        n+=len(got); mism+=sum(1 for g,w in zip(got,want) if abs(g[0]-w[0])>1e-4)
    # stored vs fresh
    bad=0
    for c in idx.chunks:
        v=E.encode([embed_text(c,view=meta.get('embed_view','full'))])[0]
        d=meta.get('dim_truncate',0)
        if d: v=v[:d]; nn=math.sqrt(sum(x*x for x in v)); v=[x/nn for x in v]
        if cos(v,by_id[c['id']])<0.999: bad+=1
    print(args,ok,why,'topk compared',n,'mismatch',mism,'rows',len(by_id),'stored!=fresh',bad)
