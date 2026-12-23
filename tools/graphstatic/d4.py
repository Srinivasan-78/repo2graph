import repo2graph.graph as G, sys, shutil, pathlib
root, rel_want, callee = sys.argv[1], sys.argv[2], sys.argv[3]
o=G._CallResolver._decide
def g(self,rel,sym,sid,cal,facts,in_type):
    d=o(self,rel,sym,sid,cal,facts,in_type)
    if rel==rel_want and cal==callee:
        print(sym.qualname, facts.details.get(cal), '\n ', d.res_kind, d.chosen, d.unknown, 'all=',d.all_cands[:6])
        print('  doubtful', self._doubtful, 'past', self._past_external_base(rel,sym,cal,d.chosen[0],facts.details.get(cal,[])) if d.chosen else None,
          'unk', self._unknown_receiver(rel,sym,cal,d.chosen,d.res_kind,facts.details.get(cal,[])))
    return d
G._CallResolver._decide=g
G.build(root,jobs=1)
