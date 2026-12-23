import os, sys, shutil, subprocess, tempfile
from pathlib import Path
sys.argv.append("")
exec(open("matrix.py").read().split('if __name__')[0])
def setup():
    d = Path(tempfile.mkdtemp(dir=os.environ["SCR"]))
    for k,v in SRC.items():
        (d/k).parent.mkdir(exist_ok=True); (d/k).write_text(v)
    subprocess.run("git init -q . && git add -A && git commit -qm x",shell=True,cwd=d,check=True)
    return d
d=setup(); base=Path(str(d)+".base")
r=run(["build",str(d),"-o",str(base),"--jobs","1","--incremental"],d); assert r is None, r
arts=sorted(str(p.relative_to(base)) for p in base.rglob("*") if not p.is_dir())
print(arts, flush=True)
def one(a):
    art,kind=a
    out=Path(tempfile.mkdtemp(dir=os.environ["SCR"]))/"o"
    shutil.copytree(base,out,symlinks=True)
    res=[]
    def corrupt():
        p=out/art
        if p.is_symlink() or p.is_file(): p.unlink()
        if not os.path.lexists(p): mk(p,kind)
    corrupt()
    for cmd in (["index-status",str(out),"--repo",str(d)],["stats",str(out)],["query","f","-o",str(out)],["diff","--affected-tests","--base-commit","HEAD","-r",str(d),"-o",str(out)],["doctor",str(d),"-o",str(out)] if False else ["map",str(out)],["build",str(d),"-o",str(out),"--incremental","--jobs","1"],["build",str(d),"-o",str(out),"--jobs","1"]):
        if cmd[0]=="build": 
            shutil.rmtree(out); shutil.copytree(base,out,symlinks=True); corrupt()
        r=run(cmd,d)
        if r and (r.startswith("TB") or r=="HANG"): res.append((cmd[0],r))
    shutil.rmtree(out.parent,ignore_errors=True)
    return res
from multiprocessing.pool import ThreadPool
kinds=sys.argv[1].split()
cases=[(a,k) for a in arts for k in kinds]
with ThreadPool(2) as pool:
    for c,res in zip(cases,pool.imap(one,cases)):
        for cmd,r in res: print(c[0],c[1],cmd,r[:220],flush=True)
