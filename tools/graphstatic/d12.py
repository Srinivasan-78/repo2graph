import repo2graph.graph as G, re
R=G._CallResolver
o=R._decide
def g(self,rel,sym,sid,cal,facts,in_type):
    if (cal=='seek' and sym.name=='commonNext') or (cal=='symlinkTarget' and 'NonMacosX64' in rel):
        print(sym.qualname, 'un', self._unreachable_members(rel,sym,cal,facts.details.get(cal),self.by_name[cal]))
        print(' closure', self._closure(set(sym.qualname.split('.'))), self._imported_owners(rel,cal), re.findall(rf"\b(\w+)(?:\.|::){cal}\b", self._file_text(rel)))
        print(' methods', [c in self.methods for c in self.by_name[cal]], [G._owner_name(self.g.nodes[c]) for c in self.by_name[cal]], [self._imported_extension(rel,self.g.nodes[c]) for c in self.by_name[cal]])
    return o(self,rel,sym,sid,cal,facts,in_type)
R._decide=g
G.build('/home/user/corpus/okio',jobs=1)
