import repo2graph.graph as G
R=G._CallResolver
o=R._decide
def g(self,rel,sym,sid,cal,facts,in_type):
    d=o(self,rel,sym,sid,cal,facts,in_type)
    if (cal=='seek' and sym.name=='commonNext') or (cal=='symlinkTarget' and 'NonMacosX64' in rel):
        print(sym.qualname, sym.parent, facts.details.get(cal), d.res_kind, d.chosen, d.unknown, 'all', d.all_cands, 'oor', self._out_of_reach(rel,sym,cal,facts.details.get(cal),d.all_cands), self._doubtful, self.parsed[rel].imports[:40] and [i for i in self.parsed[rel].imports if cal in i])
    return d
R._decide=g
G.build('/home/user/corpus/okio',jobs=1)
