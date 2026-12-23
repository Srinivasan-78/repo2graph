import pickle,sys
c=pickle.load(open("cells.pkl","rb"))
def show(f,s,k="password"):
    for x in c:
        if x['f']==f and x['s']==s and x['k']==k:
            print(f"--- {f} {s} {k} leak={bool(x['leak'])} skip={x['skip']}")
            print(x['text'].rstrip()[:300]); print("  =>", x.get('out','')[:300].rstrip().replace("\n","\\n"))
for a in sys.argv[1:]: show(*a.split("|"))
