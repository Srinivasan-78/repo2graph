import repo2graph.graph as G
o=G._CallResolver._decide
def g(self,rel,sym,sid,cal,facts,in_type):
    d=o(self,rel,sym,sid,cal,facts,in_type)
    if (rel.endswith('nonAppleMain/kotlin/okio/ByteString.kt') and cal=='commonInternalArray') or (rel.endswith('TimeoutTest.kt') and cal=='Timeout') or (rel.endswith('nonJvmMain/kotlin/okio/Buffer.kt') and cal=='Sha256'):
        print(rel,sym.qualname,cal,facts.details.get(cal)[:1], d.res_kind, d.chosen, d.all_cands, 'claimed', cal in self._claimed(rel), sorted(p for p in self._packages if 'okio' in p)[:6], self.import_bound.get(rel,{}).get(cal))
    return d
G._CallResolver._decide=g
G.build('/home/user/corpus/okio',jobs=1)
