import pickle,collections
c=pickle.load(open("cells.pkl","rb"))
L=[x for x in c if x['leak']]
tot=collections.Counter(x['f'] for x in c); lf=collections.Counter(x['f'] for x in L)
for f,n in lf.most_common():
    ss=[x['s'] for x in L if x['f']==f and x['k']=="password" and x['s']!="mixed" or x['f']==f and x['s']!="mixed"]
    ks=[x['k'] for x in L if x['f']==f and x['s']=="mixed"]
    print(f, n,"/",tot[f], "| shapes", len(ss), " ".join(dict.fromkeys(ss))[:400], "| keys", len(ks), " ".join(ks)[:300])
print("skipped", collections.Counter(x['f'] for x in c if x['skip']))
