import repo2graph.graph as G, tempfile, pathlib, sys
o=G._CallResolver._decide
def g(self,rel,sym,sid,callee,facts,in_type):
    d=o(self,rel,sym,sid,callee,facts,in_type)
    if callee in ("create","Client","mm","of"): print(rel,callee, facts.details.get(callee), d.res_kind, d.chosen, self.external_names.get(rel), self.import_bound.get(rel), self.parsed[rel].imports, self.class_bases)
    return d
G._CallResolver._decide=g
exec(open('mx.py').read().split('if __name__')[0].replace('Path(__file__)', 'Path("mx.py").resolve()'))
for cid,files,exp in CASES:
    if cid==sys.argv[1]:
        print(run(cid,files,exp))
