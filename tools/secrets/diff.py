import pickle, re, sys, collections
n,old=pickle.load(open("old.pkl","rb")); _,new=pickle.load(open(sys.argv[1],"rb"))
rows=[]
for k in sorted(set(old)|set(new)):
    src=open("/home/user/corpus/%s/%s"%k,encoding="utf-8",newline="").read()
    a=old.get(k,src).split("\n"); b=new.get(k,src).split("\n"); s=src.split("\n")
    assert len(a)==len(b)==len(s),k
    for i,(x,y) in enumerate(zip(a,b)):
        if x!=y:
            d="NEW" if y.count("[REDACTED")>x.count("[REDACTED") else "GONE" if y.count("[REDACTED")<x.count("[REDACTED") else "CHG"
            rows.append((d,k[0],k[1],i+1,s[i],x,y))
pickle.dump(rows,open("rows.pkl","wb"))
print(len(rows), len({(r[1],r[2]) for r in rows}), collections.Counter(r[0] for r in rows))
