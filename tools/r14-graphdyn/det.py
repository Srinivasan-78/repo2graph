import pathlib, sys, random, json
import repo2graph.graph as G, repo2graph.discovery as D
orig=G.discover
def snap(shuf):
    def f(*a,**k):
        r=orig(*a,**k)
        if shuf:
            if isinstance(r,tuple):
                l=list(r[0]); random.Random(shuf).shuffle(l); r=(l,*r[1:])
            else:
                r=list(r); random.Random(shuf).shuffle(r)
        return r
    G.discover=f
    g=G.build(pathlib.Path(sys.argv[1]),jobs=1)
    return sorted(json.dumps([e["type"],e["src"],e["dst"],e.get("confidence")]) for e in g.edges)
a=snap(0)
for s in (1,2):
    b=snap(s); print("shuffle",s,len(a),len(set(a)^set(b)), sorted(set(a)^set(b))[:4])
