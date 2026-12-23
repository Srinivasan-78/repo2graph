import repo2graph.graph as G, pathlib, tempfile
R=G._CallResolver
for n in ["_out_of_reach","_kotlin_unimported","_choose","_named_target","_claimed_call","_imported_extension"]:
    o=getattr(R,n)
    def f(self,*a,_o=o,_n=n):
        r=_o(self,*a); print(_n, r); return r
    setattr(R,n,f)
d=pathlib.Path(tempfile.mkdtemp(dir='.'))
for n,t in {"h/E.kt": "package x.internal\ninternal fun Bytes.commonArray() = data\n","a/B.kt": "package x\nimport x.internal.commonArray\nclass Bytes {\n  fun array() = commonArray()\n}\n"}.items():
    (d/n).parent.mkdir(parents=True,exist_ok=True); (d/n).write_text(t)
for e in G.build(d,jobs=1).edges:
    if e['type'].startswith('CALL'): print(e)
