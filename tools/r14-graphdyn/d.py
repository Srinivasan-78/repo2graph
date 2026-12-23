import json,sys,collections
for r in ["zod","express","flask","click"]:
    a=json.load(open(f"m_{r}.json"))["edges"]; b=json.load(open(f"g_{r}.json"))["edges"]
    K=lambda es:{(e["t"],e["s"].replace("sym:",""),e["d"].replace("sym:","")):e["c"] for e in es}
    a,b=K(a),K(b)
    lost=[k for k,c in a.items() if c==1 and b.get(k)!=1 and k[0]!="CALLS_EXTERNAL"]
    new=[k for k,c in b.items() if c==1 and a.get(k)!=1 and k[0]!="CALLS_EXTERNAL"]
    print(r,"lost1.0",len(lost),"new1.0",len(new))
    for k in lost[:12]: print("  LOST",k,"->",b.get(k))
    for k in new[:8]: print("  NEW",k,a.get(k))
    json.dump({"lost":lost,"new":new},open(f"d_{r}.json","w"))
