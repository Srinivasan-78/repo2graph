import sys, re
exec(open('mx.py').read().split('if __name__')[0].replace('Path(__file__)', 'Path("mx.py").resolve()'))
import repo2graph.graph as G
o=G._CallResolver._declared_target
def f(self, rel, sym, callee, chosen, sites, all_cands):
    r=o(self, rel, sym, callee, chosen, sites, all_cands)
    heads=[c.get("receiver_head") for c in sites]
    if re.search(sys.argv[2], callee): print(' DT', callee, heads, [self._receiver_types(rel,h,sym) for h in heads], chosen, '->', r)
    return r
G._CallResolver._declared_target=f
o2=G._CallResolver._decide
def g(self,*a):
    d=o2(self,*a)
    if re.search(sys.argv[2], a[3]): print(' DECIDE', a[3], d.res_kind, d.chosen, d.unknown)
    return d
G._CallResolver._decide=g
for cid,files,exp in CASES:
    if cid==sys.argv[1]:
        print(run(cid,files,exp))
