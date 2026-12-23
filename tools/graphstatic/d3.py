import repo2graph.graph as G, sys
o=G._CallResolver._decide
def g(self,rel,sym,sid,callee,facts,in_type):
    d=o(self,rel,sym,sid,callee,facts,in_type)
    if callee in ("build","connection"): print(sym.qualname, facts.details.get(callee), d.res_kind, d.chosen, d.unknown, self.class_bases)
    return d
G._CallResolver._decide=g
exec(open('mx.py').read().split('if __name__')[0].replace('Path(__file__)', 'Path("mx.py").resolve()'))
for cid,files,exp in CASES:
    if cid==sys.argv[1]:
        run(cid,files,exp)
