import sys
sys.path.insert(0,"SCRATCH/secrets/r14src")
from gen import *
n=0
for lang,fi in [("kt",2),("py",20),("py",27),("php",8),("rb",6),("cs",13),("sh",6)]:
    for name in NAMES:
        for sh,mk in SHAPES.items():
            v=mk(); src=F[lang][fi].format(v=v,**spell(name))+"\n"; o,_=redact_content(src,path="m."+EXT[lang])
            if v in o: n+=1; print(lang,repr(o)) if n<12 else None
print(n)
