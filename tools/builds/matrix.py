import os, sys, shutil, subprocess, tempfile, traceback, signal
from pathlib import Path
NAMES = ["go.mod","go.work","Cargo.toml","package.json","tsconfig.json","jsconfig.json","tsconfig.base.json",
 "pyproject.toml","setup.cfg","setup.py","tox.ini","pytest.ini","pytest.toml","conftest.py","composer.json","pom.xml",
 "a.csproj","a.sln","build.gradle","build.gradle.kts","settings.gradle","Gemfile","Package.swift","compile_commands.json",
 ".rspec",".gitignore",".repo2graph.toml",".repo2graphignore","CODEOWNERS","jest.config.js","jest.config.json","vitest.config.ts",
 ".mocharc.json","requirements.txt","phpunit.xml",".git","sub/package.json","sub/Cargo.toml","sub/go.mod","sub/tsconfig.json"]
def mk(p, kind):
    p.parent.mkdir(parents=True, exist_ok=True)
    if kind=="dir": p.mkdir()
    elif kind=="fifo": os.mkfifo(p)
    elif kind=="broken": os.symlink("/nonexistent/x", p)
    elif kind=="loop": os.symlink(p.name, p)
    elif kind=="devzero": os.symlink("/dev/zero", p)
    elif kind=="utf8": p.write_bytes(b"\xff\xfe\xfa{ module \x80\n[package]\nname=\"\x80\"\n")
    elif kind=="empty": p.write_bytes(b"")
    elif kind=="nul": p.write_bytes(b"\0"*100)
    elif kind=="deepjson": p.write_text('{"compilerOptions":'+"["*100000+"]"*100000+"}")
    elif kind=="deeptoml": p.write_text("a = "+"["*100000+"]"*100000)
    elif kind=="types": p.write_text('{"name":[1],"compilerOptions":[1],"references":{"a":1},"imports":[],"exports":3,"main":{},"jest":[1],"scripts":[],"dependencies":[],"extends":5}')
    elif kind=="types2": p.write_text('{"compilerOptions":{"paths":[1],"baseUrl":[]},"name":"x","exports":{".":5},"imports":{"#a":5},"scripts":{"test":5},"workspaces":3}')
    elif kind=="types3": p.write_text('{"compilerOptions":{"paths":{"@/*":5}},"references":[1,{"path":5}],"extends":["a"],"jest":{"testMatch":5,"roots":{}}}')
    elif kind=="toptype": p.write_text('[1,2,3]')
    elif kind=="hugeint": p.write_text('{"name": '+"9"*10000+'}')
    elif kind=="bare": p.write_text('module \n[package]\nname\n[workspace]\nmembers = 5\n')
    elif kind=="tomltypes": p.write_text('package = 5\ntool = 5\ntest = 5\nbin = "x"\nlib = 3\n[workspace]\nmembers = [1]\n')
    elif kind=="hexint": p.write_text('[tool.pytest.ini_options]\naddopts=[0x'+"f"*10000+']\npython_files=[0x'+"f"*10000+']\n[tool.pytest]\naddopts=[0x'+"f"*10000+']\n')
    elif kind=="long": p.write_text("x"*3_000_000)
KINDS = "dir fifo broken loop devzero utf8 empty nul deepjson deeptoml types types2 types3 toptype hugeint bare tomltypes hexint".split()
SRC = {"m.py":"import os\ndef f():\n    return 1\n","m.go":"package m\nimport \"x/y\"\nfunc F(){}\n","a.ts":"import {b} from '@/b'\nexport function a(){b()}\n","b.ts":"export function b(){}\n",
 "t.rs":"use crate::x;\nfn main(){}\n","test_m.py":"from m import f\ndef test_f():\n    assert f()\n","sub/c.ts":"import {b} from '../b'\n","sub/d.rs":"fn d(){}\n"}
def repo(name, kind, git):
    d = Path(tempfile.mkdtemp(dir=os.environ["SCR"]))
    for k,v in SRC.items():
        if k==name: continue
        (d/k).parent.mkdir(exist_ok=True); (d/k).write_text(v)
    if git and name!=".git":
        subprocess.run("git init -q . && git add -A && git commit -qm x",shell=True,cwd=d,check=True)
    mk(d/name, kind)
    return d
def run(args, cwd):
    try:
        p = subprocess.run([sys.executable,"-m","repo2graph",*args],cwd=cwd,capture_output=True,timeout=25, env={**os.environ})
    except subprocess.TimeoutExpired:
        return "HANG"
    e = p.stderr.decode(errors="replace")
    if "Traceback" in e or p.returncode<0: return "TB rc=%d "%p.returncode + " | ".join(e.strip().splitlines()[-3:])[:300]
    if p.returncode not in (0,):
        return "rc=%d "%p.returncode + e.strip()[-200:]
    return None
def case(a):
    name, kind, git = a
    d = repo(name, kind, git); out = Path(str(d)+".out")
    res=[]
    r = run(["build",str(d),"-o",str(out),"--jobs","1"], d)
    if r: res.append(("build",r))
    if out.exists():
        if git and name not in ("m.py",):
            for f in ("m.py","b.ts"):
                (d/f).write_text((d/f).read_text().replace("return 1","return 2").replace("{}","{ return 1 }"))
        for cmd in (["build",str(d),"-o",str(out),"--incremental","--jobs","1"],["index-status",str(out),"--repo",str(d)],["diff","--affected-tests","--base-commit","HEAD","-r",str(d),"-o",str(out)] if git else ["stats",str(out)],["explain-path",name,"--repo",str(d)]):
            r=run(cmd,d)
            if r: res.append((cmd[0],r))
    shutil.rmtree(d,ignore_errors=True); shutil.rmtree(out,ignore_errors=True)
    return res
if __name__=="__main__":
    from multiprocessing.pool import ThreadPool
    git = "--git" in sys.argv
    names = NAMES; kinds=KINDS
    cases=[(n,k,git) for n in names for k in kinds]
    with ThreadPool(2) as pool:
        for c,res in zip(cases, pool.imap(case,cases)):
            for cmd,r in res: print(c[0],c[1],cmd,r,flush=True)
