import json,sys,collections
sys.path.insert(0,'.')
from rs import keys
def show(n,d,lim=12):
    rows=json.load(open(f"{d}/{n}.json"))
    miss=[r for r in rows if set(r["truth"])-set(r["sel"])]
    c=collections.Counter(t for r in miss for t in set(r["truth"])-set(r["sel"]))
    f=collections.Counter(r["path"] for r in miss)
    print(n,d,len(miss),"miss-tests",c.most_common(8)); print(" files",f.most_common(8))
    for r in miss[:lim]:
        print("  ",r["path"],r["line"],r["qual"],"sel",len(r["sel"]),"miss",sorted(set(r["truth"])-set(r["sel"]))[:3],keys(r["reason"]),r["mod"][:2])
if __name__=="__main__": show(sys.argv[1],sys.argv[2],int(sys.argv[3]))
