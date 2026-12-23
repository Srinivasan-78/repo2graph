import sys,json,hashlib,random,collections
from pathlib import Path
from repo2graph.query import Index
S=Path('SCRATCH/r14-uncovered')
out={}
for r in ['flask','gin','zod','ripgrep']:
    idx=Index(S/f'idx_{r}', **({'store':__import__('repo2graph.store',fromlist=['x']).SqliteGraphStore} if False else {}))
    if sys.argv[1]=='sqlite':
        from repo2graph.store import open_store
        idx=Index(S/f'idx_{r}',store=open_store(S/f'idx_{r}','sqlite'))
    R=random.Random(9); names=[c['name'] for c in idx.chunks if c.get('name')]
    for t in range(60):
        q=' '.join(R.sample(names,2))
        p=idx.pack_context(q,budget_chars=6000,k=5,hops=2)
        out[r+q+str(t)]=[c['id'] for c in p['chunks']]+[hashlib.md5(p['markdown'].encode('utf8','surrogateescape')).hexdigest()]
json.dump(out,sys.stdout)
