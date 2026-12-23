import pickle,re,json,collections,tomllib,xml.dom.minidom
from gen import jd,xm,esc,ys
c=pickle.load(open("cells.pkl","rb"))
M=re.compile(r"\[REDACTED:[A-Za-z0-9_]+\]")
bad=collections.defaultdict(list); lines=collections.Counter()
for x in c:
    if x['skip'] or x['out']==x['text']: continue
    t,o,v=x['text'],x['out'],x['v']
    if t.count("\n")!=o.count("\n"): lines[x['f']]+=1
    pieces=M.split(o)
    pos=0;gaps=[]
    for i,p in enumerate(pieces):
        j=t.find(p,pos) if i<len(pieces)-1 or i==0 else len(t)-len(p)
        if j<0: gaps.append("??"); break
        if i: gaps.append(t[pos:j])
        pos=j+len(p)
    encs=[v,jd(v),xm(v),esc(v),ys(v),v.replace('"','""'),v.replace("\\","\\\\"),jd(jd(v)), jd(esc(v))]
    for g in gaps:
        if not any(g in e for e in encs): bad[x['f']].append((x['s'],x['k'],g,v,o)); break
print("linecount changed",lines)
for f,l in sorted(bad.items(),key=lambda kv:-len(kv[1])):
    print(f,len(l), collections.Counter(s for s,*_ in l).most_common(6))
    print("    gap",repr(l[0][2][:80]),"v",repr(l[0][3]),"out",repr(l[0][4][-120:]))
