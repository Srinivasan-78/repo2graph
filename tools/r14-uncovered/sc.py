import sys,json,pathlib,subprocess,shutil
S=pathlib.Path('SCRATCH/r14-uncovered')
sys.path[:0]=[str(S/'deps'),str(S/'pb')]
import scip_pb2 as P
r=S/'sc'; shutil.rmtree(r,ignore_errors=True); r.mkdir()
(r/'m.py').write_text('''import functools

class A:
    @functools.cache
    def area(self):
        return 1

class B:
    def area(self):
        return 2

def use(shape):
    return shape.area()
''')
(r/'R.java').write_text('''class X {
  @Deprecated
  public void area() {}
}
class Y {
  public void area() {}
}
class U {
  void use(Object s) {
    s.area();
  }
}
''')
idx=P.Index()
def doc(path,occ):
    d=idx.documents.add(); d.relative_path=path
    for line,col,sym,role in occ:
        o=d.occurrences.add(); o.range.extend([line-1,col,col+4]); o.symbol=sym; o.symbol_roles=role
p='scip-python python p 1 m/'
doc('m.py',[(3,6,p+'A#',1),(5,8,p+'A#area().',1),(8,6,p+'B#',1),(9,8,p+'B#area().',1),(12,4,p+'use().',1),(13,17,p+'A#area().',0)])
j='scip-java maven p 1 '
doc('R.java',[(1,6,j+'X#',1),(3,14,j+'X#area().',1),(5,6,j+'Y#',1),(6,14,j+'Y#area().',1),(8,6,j+'U#',1),(9,7,j+'U#use().',1),(10,6,j+'X#area().',0)])
(S/'i.scip').write_bytes(idx.SerializeToString())
subprocess.run(['repo2graph','build',str(r),'-o',str(S/'sci'),'--scip',str(S/'i.scip')],capture_output=True,check=True)
for l in open(S/'sci/agent/edges.jsonl'):
    e=json.loads(l)
    if e['type'].startswith('CALLS'): print(e['src'],'->',e['dst'],e['confidence'],e.get('method'))
print({k:v for k,v in json.load(open(S/'sci/agent/stats.json')).items() if 'scip' in k})
for l in open(S/'sci/agent/nodes.jsonl'):
    n=json.loads(l)
    if n['id'].startswith('sym:'): print(n['id'],n.get('start_line'))
