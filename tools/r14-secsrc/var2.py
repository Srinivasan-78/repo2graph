exec(open("var.py").read().split("# whitespace variants")[0].split("# S4-S9")[0])
def run(tr):
    R.seed(11); s=set(); lc=0; n=0
    for lang,forms in F.items():
        for fi,t in enumerate(forms):
            for name in NAMES[:1]:
                for sh,mk in SHAPES.items():
                    v=mk(); src=tr(t.format(v=v,**spell(name))+"\n"); out,_=redact_content(src,path="m."+EXT[lang]); n+=1
                    if out.count("\n")!=src.count("\n"): lc+=1
                    if v in out: s.add((lang,fi,sh))
    return s,lc,n
base,lc,n=run(lambda s:s)
for nm,tr in {"longafter":lambda s:s.rstrip("\n")+" ; "+"y "*4000+"\n","uniline":lambda s:"# é\u2028 İ\n"+s}.items():
    s,lc,_=run(tr); print(nm,n,"new",len(s-base),"lc_bad",lc,sorted({(a,b) for a,b,c in s-base})[:12])
