import repo2graph.graph as G
R=G._CallResolver
o=R._decide
def g(self,rel,sym,sid,cal,facts,in_type):
    d=o(self,rel,sym,sid,cal,facts,in_type)
    if (cal=='seek' and sym.name=='commonNext') or (cal=='symlinkTarget' and 'NonMacosX64' in rel):
        print(sym.qualname, d.res_kind, d.chosen, 'oor', self._kotlin_unreachable(rel,sym,cal,facts.details.get(cal),d.all_cands), self._kotlin_unimported(rel,cal,facts.details.get(cal),d.all_cands))
    return d
R._decide=g
G.build('/home/user/corpus/okio',jobs=1)
