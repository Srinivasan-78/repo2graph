import pathlib, tempfile, shutil, logging
logging.disable(logging.WARNING)
import repo2graph.graph as G
base={"I.php":"<?php\nnamespace X;\ninterface I { public function setFmt(); }\n","T.php":"<?php\nnamespace X;\ntrait T { public function setFmt() {} }\n","A.php":"<?php\nnamespace X;\nabstract class A implements I {\n    use T;\n}\n","M.php":"<?php\nnamespace X;\nclass M extends A {}\n","Other.php":"<?php\nnamespace X;\nclass Other { public function setFmt() {} }\n"}
for name,run in {"param":"function f(A $a) { $a->setFmt(); }","sub":"function f(M $a) { $a->setFmt(); }","ret":"class C { function mk() : M { return new M(); } function f() { $a = $this->mk(); $a->setFmt(); } }","new":"function f() { $a = new M(); $a->setFmt(); }","this":"class K extends A { function f() { $this->setFmt(); } }"}.items():
    d=pathlib.Path(tempfile.mkdtemp(dir='.'))
    for f,t in {**base,"R.php":"<?php\nnamespace X;\n"+run+"\n"}.items(): (d/f).write_text(t)
    g=G.build(d,jobs=1)
    print(name,[(e['dst'].split('::')[-1],e['confidence']) for e in g.edges if e['type']=='CALLS' and e['src'].startswith('sym:R.php') and 'setFmt' in e['dst']])
    shutil.rmtree(d)
