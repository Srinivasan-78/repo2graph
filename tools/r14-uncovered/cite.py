import re,random,collections,sys
from pathlib import Path
from repo2graph.query import Index,count_tokens
S=Path('SCRATCH/r14-uncovered')
CITE=re.compile(r'^### \[cite: (.+?):(\d+)(?:-(\d+))?\](.*)$')
stats=collections.Counter(); ex=collections.defaultdict(list)
def lines_of(root,p):
    t=(Path(root)/p).read_bytes().decode('utf8','replace')
    if t.startswith('\ufeff'): t=t[1:]
    return re.split(r'\r\n|\r|\n',t)
for r in ['flask','gin','zod','ripgrep']:
    idx=Index(S/f'idx_{r}'); R=random.Random(5)
    root=f'/home/user/corpus/{r}'
    names=[c['name'] for c in idx.chunks if c.get('name') and len(c['name'])>3]
    for t in range(150):
        q=' '.join(R.sample(names,R.choice([1,2,3])))
        budget=R.choice([0,200,600,1500,4000,12000,40000])
        k=R.choice([1,3,8])
        kw=dict(k=k,hops=R.choice([0,1,2]),budget_chars=budget)
        tok=None
        if R.random()<.3: kw['budget_tokens']=R.choice([50,200,800,3000]); tok=kw['budget_tokens']
        p=idx.pack_context(q,**kw); p2=idx.pack_context(q,**kw)
        stats['packs']+=1
        if p['markdown']!=p2['markdown']: stats['nondet']+=1
        md=p['markdown']
        if budget and not tok and len(md)>budget: stats['over_budget']+=1; ex['over_budget'].append((r,q,budget,len(md)))
        if tok and count_tokens(md)>tok: stats['over_tokens']+=1; ex['over_tokens'].append((r,q,tok,count_tokens(md)))
        if p['omitted_chunk_count'] and not p['truncated']: stats['omit_not_truncated']+=1; ex['ont'].append((r,q,budget,tok,p['omitted_chunk_count'],p.get('budget_exhausted'),[len(p['chunks'])]))
        # parse blocks
        parts=re.split(r'(?m)^(?=### \[cite: )',md)
        for block in parts[1:]:
            ls=block.rstrip('\n').split('\n')
            m=CITE.match(ls[0])
            if not m: stats['badcite']+=1; ex['badcite'].append(ls[0]); continue
            stats['cites']+=1
            path,a,b=m.group(1),int(m.group(2)),int(m.group(3) or m.group(2))
            try: src=lines_of(root,path)
            except OSError: stats['nofile']+=1; continue
            if not (1<=a<=b<=len(src)): stats['range_oob']+=1; ex['oob'].append((r,ls[0],len(src))); continue
            body=[l for l in ls[1:]]
            while body and body[0].startswith('# ') and body[0].rstrip()!=src[a-1].rstrip(): body.pop(0)
            want=src[a-1:b]
            if 'header and first line only' in ls[0]:
                bl=[l for l in body if l.strip()]
                stats['headeronly' if all(x in want for x in bl) else 'headeronly_bad']+=1
                if not all(x in want for x in bl): ex['hbad'].append((r,ls[0],bl[:3]))
                continue
            if any(re.match(r'^\s*\.\.\. \(lines? ',l) for l in body):
                # every non-placeholder line must sit where the placeholders put it
                pos=a; ok=True
                while body and not body[-1]: body.pop()
                for l in body:
                    mm=re.match(r'^\s*\.\.\. \(lines? (\d+)-(\d+)',l)
                    if mm:
                        x,y=int(mm.group(1)),int(mm.group(2))
                        while pos<x and not src[pos-1].strip(): pos+=1
                        if pos!=x: ok=False; why=(pos,l); break
                        pos=y+1
                    else:
                        if not l.strip():
                            if pos<=len(src) and not src[pos-1].strip(): pos+=1
                            continue
                        while pos<b and not src[pos-1].strip(): pos+=1
                        if src[pos-1].rstrip()!=l.rstrip() and 'REDACTED' not in l: ok=False; why=(pos,l,src[pos-1]); break
                        pos+=1
                stats['outline_ok' if ok else 'outline_bad']+=1
                if not ok: ex['obad'].append((r,ls[0],why))
                continue
            # trim blank edges
            strip=lambda x:'\n'.join(x).strip('\n').rstrip()
            got=strip(body); w=strip(want)
            if got!=w:
                if 'REDACTED' in got: stats['redacted']+=1
                elif '[fragment' in ls[0] or 'truncated' in block[-200:] or got and got in w: 
                    stats['partial']+=1; ex['partial'].append((r,ls[0],got[-150:],w[-100:]))
                else: stats['mismatch']+=1; ex['mismatch'].append((r,ls[0],got[:200],w[:200]))
            else: stats['exact']+=1
        for c in p['chunks']:
            pass
print(dict(stats))
for k,v in ex.items():
    print('=====',k,len(v))
    for x in [y for y in v if "[fragment" not in str(y)][:6]: print(repr(x)[:700])
    print("non-fragment",sum("[fragment" not in str(y) for y in v))
