import repo2graph.graph as G
R=G._CallResolver
def wrap(name):
    o=getattr(R,name)
    def f(self,rel,*a):
        r=o(self,rel,*a)
        callee = next((x for x in a if isinstance(x,str)), None)
        if rel.endswith('nonJvmMain/kotlin/okio/Buffer.kt') and 'Sha256' in a: print(name, r)
        return r
    setattr(R,name,f)
for n in ["_out_of_reach","_kotlin_unimported","_go_types_on_attr","_not_a_member","_choose","_named_verdict","_bare_value","_stays_external"]:
    if hasattr(R,n): wrap(n)
G.build('/home/user/corpus/okio',jobs=1)
