import sys,random,time,collections
from pathlib import Path
S=Path('SCRATCH/r14-uncovered')
sys.path[:0]=[str(S/'deps'),str(S/'pb')]
import scip_pb2 as P
from repo2graph.scip import decode_index,ScipError,parse_descriptors
R=random.Random(1)
# differential
n=0;bad=0
for t in range(1500):
    idx=P.Index(); exp={}
    for i in range(R.randint(0,4)):
        d=idx.documents.add(); d.relative_path=f'd{i}.py'; e=exp[d.relative_path]=[]
        for _ in range(R.randint(0,8)):
            o=d.occurrences.add(); l=R.randint(0,1000);c=R.randint(0,100)
            kind=R.choice(['r3','r4','single','multi'])
            if kind=='r3': o.range.extend([l,c,c+1])
            elif kind=='r4': o.range.extend([l,c,l+1,c])
            elif kind=='single': o.single_line_range.line=l;o.single_line_range.start_character=c;o.single_line_range.end_character=c+1
            else: o.multi_line_range.start_line=l;o.multi_line_range.start_character=c;o.multi_line_range.end_line=l+2
            o.symbol=R.choice(['a b c d X#','local 1','é 😀']);o.symbol_roles=R.randint(0,7)
            e.append((l+1,c,o.symbol,o.symbol_roles))
    got=decode_index(idx.SerializeToString())
    for p,e in exp.items():
        n+=len(e)
        if got.documents[p].occurrences!=e: bad+=1
print('differential occurrences',n,'mismatching docs',bad)
base=idx.SerializeToString() or b'\x12\x00'
c=collections.Counter()
for t in range(100000):
    b=bytearray(base if R.random()<.8 else R.randbytes(R.randint(0,60)))
    for _ in range(R.randint(1,5)):
        if b: b[R.randrange(len(b))]=R.randrange(256)
    try: decode_index(bytes(b));c['ok']+=1
    except ScipError: c['ScipError']+=1
    except Exception as ex: c[type(ex).__name__]+=1
print(c)
for t in range(100000):
    s=''.join(R.choice(' `#./():![]ab') for _ in range(R.randint(0,30)))
    parse_descriptors(s)
print('descriptors ok')
