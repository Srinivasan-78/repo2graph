import pickle,collections,sys
c=pickle.load(open("cells.pkl","rb"))
SPACE={"multi: ","multi #","multi ","phrase"}
L=[x for x in c if x['leak'] and x['s'] not in SPACE and x['f'] not in("helm_default","adoc_table")]
print(len(L))
by=collections.defaultdict(list)
for x in L: by[x['s']].append(x['f'])
for s,fs in sorted(by.items(), key=lambda kv:-len(kv[1])):
    print(repr(s), len(fs), " ".join(dict.fromkeys(fs))[:600])
