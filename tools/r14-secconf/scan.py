import pickle,os,re,collections,sys
c=pickle.load(open("cells.pkl","rb"))
blob=[]
for d,_,fs in os.walk(sys.argv[1]):
    for f in fs: blob.append(open(os.path.join(d,f),"rb").read().decode("utf-8","replace")); 
    for f in fs: print(f, os.path.getsize(os.path.join(d,f)), end="; ")
print()
toks=set(); 
for b in blob:
    toks.update(re.findall(r"(?:qJ|zX)[A-Za-z0-9]{2,5}",b))
    toks.update(re.findall(r"8317\d{4,8}",b))
big="\n".join(blob)
leak=collections.Counter(); extra=[]; missing=[]
for i,x in enumerate(c):
    def present(f):
        if f.startswith(("qJ","zX","8317")) and len(f)<=12: return f in toks or (len(f)>7 and f in big)
        return None
    res=[]
    for f in x["frags"]:
        r=present(f)
        if r is None: r=None
        res.append(r)
    if any(r is None for r in res): continue
    a=any(res); b=bool(x["leak"])
    if a and not b: extra.append(i)
    if b and not a: missing.append(i)
    leak[a]+=1
print("build-leak counts", leak, "in build but not in-process", len(extra), "in-process only", len(missing))
for i in extra[:40]: print("EXTRA", c[i]["f"], c[i]["s"], c[i]["k"], c[i]["skip"], c[i]["path"])
print(collections.Counter(c[i]['f'] for i in extra).most_common(30))
print(collections.Counter(c[i]['f'] for i in missing).most_common(30))
