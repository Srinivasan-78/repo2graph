import io, os, sys, subprocess, tempfile, shutil, json, random, time, signal
from pathlib import Path
from repo2graph.integrity import verify_artifacts
W=Path(tempfile.mkdtemp(dir=os.environ["SCR"]))
repo=W/"r"; shutil.copytree("/home/user/corpus/click", repo, ignore=shutil.ignore_patterns(".git"))
out=W/"o"
def start(*extra, o=out):
    return subprocess.Popen([sys.executable,"-m","repo2graph","build",str(repo),"-o",str(o),*extra],stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
def cli(*a):
    p=subprocess.run([sys.executable,"-m","repo2graph",*a],capture_output=True,timeout=300); return p.returncode,p.stderr.decode("utf8","replace"),p.stdout.decode("utf8","replace")
t=time.time(); p=start(); o,e=p.communicate(); dur=time.time()-t; assert p.returncode==0,e
print("dur",dur, flush=True)
r=random.Random(int(sys.argv[2])); bad=0
files=sorted(repo.rglob("*.py"))
for i in range(int(sys.argv[1])):
    f=r.choice(files); f.write_text(f.read_text()+f"\ndef added_{i}(): pass\n")
    first = i%7==6
    if first: shutil.rmtree(out)
    extra=r.choice([[],["--incremental"]])
    p=start(*extra)
    delay=r.uniform(0.3, dur*1.3) if r.random()<0.5 else r.uniform(dur*0.7,dur*1.1)
    try: p.wait(delay)
    except subprocess.TimeoutExpired: pass
    sig=r.choice([signal.SIGKILL,signal.SIGINT,signal.SIGTERM])
    if p.poll() is None:
        try: os.killpg(p.pid,sig) if sig!=signal.SIGTERM else p.send_signal(sig)
        except ProcessLookupError: pass
    try: o,e=p.communicate(timeout=120)
    except subprocess.TimeoutExpired: print(i,"HANG after",sig); os.killpg(p.pid,9); p.communicate(); bad+=1; continue
    e=e.decode("utf8","replace")
    if "Traceback" in e: print(i,sig.name,"TRACEBACK",e[-700:]); bad+=1
    rc,err,sout=cli("index-status",str(out),"--repo",str(repo),"--check")
    if "Traceback" in err: print(i,"status TB",err[-700:]); bad+=1
    if (out/"agent/manifest.json").exists():
        rep=verify_artifacts(out)
        if rep.status!="valid": print(i,sig.name,"integrity",rep.status,rep.errors[:3], "status rc",rc, sout[:200]); bad+=1
        if rc==0 and f"added_{i}" not in (out/"agent/nodes.jsonl").read_text(): print(i,sig.name,"reported current but stale"); bad+=1
    elif out.exists(): print(i,sig.name,"no manifest; left",sorted(x.name for x in out.rglob("*"))[:8],"status rc",rc)
    rc,err,_=cli("query","echo","-o",str(out))
    if "Traceback" in err: print(i,"query TB",err[-700:]); bad+=1
    if i%5==4 or p.returncode!=0:
        rc,err,_=cli("build",str(repo),"-o",str(out),*extra,"--lock-timeout","5")
        if rc!=0: print(i,sig.name,"rebuild failed",err[-500:]); bad+=1
        elif verify_artifacts(out).status!="valid": print(i,"rebuild invalid"); bad+=1
    left=[x.name for x in W.iterdir() if x.name not in ("r","o")]
    print(". ",i,sig.name,round(delay,1),p.returncode,left,flush=True)
print("bad",bad)
