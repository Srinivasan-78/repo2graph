import json, os, shutil, subprocess, sys, time, collections
S="SCRATCH/speed"
sys.path.insert(0,S); import mcpclient as M
pkg, tag = sys.argv[1], sys.argv[2]
repos = sys.argv[3].split(",")
os.environ["PYTHONPATH"]=pkg
os.environ["PYTHONDONTWRITEBYTECODE"]="" ; os.environ.pop("PYTHONDONTWRITEBYTECODE")
EDIT={"flask":"src/flask/helpers.py","gin":"context.go","express":"lib/response.js","zod":"packages/zod/src/v4/core/util.ts",
"jsoup":"src/main/java/org/jsoup/Jsoup.java","serde":"serde_core/src/lib.rs","ripgrep":"crates/core/main.rs",
"Alamofire":"Source/Core/Session.swift","framework":"src/Illuminate/Support/Str.php"}
def cpu(args, cwd):
    p=subprocess.Popen(args,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    import threading
    err=[]; t=threading.Thread(target=lambda: err.append(p.stderr.read())); t.start()
    out=p.stdout.read(); t.join()
    _,st,ru=os.wait4(p.pid,0); p.returncode=os.waitstatus_to_exitcode(st)
    return ru.ru_utime+ru.ru_stime, out.decode(), err[0].decode(), p.returncode
def r2g(repo,*a):
    return cpu([sys.executable,"-m","repo2graph",*a],repo)
def best(n,f):
    vals=[f(i) for i in range(n)]
    return min(vals,key=lambda v:v[0])
for r in repos:
    repo=f"{S}/repos/{r}"; out=f"{S}/out/{tag}/{r}"
    edit=f"{repo}/{EDIT[r]}"
    subprocess.run(["git","-C",repo,"checkout","-q","--","."],check=True)
    orig=open(edit,"rb").read()
    res={}; answers={}
    def rec(k,v):
        res[k]=round(v[0],3); answers[k]=(v[3],v[1],v[2])
        if v[3] not in (0,1): print(r,k,v[3],v[2][-1500:],flush=True)
        print(tag,r,k,res[k],flush=True)
    build=["build",".","-o",out,"--jobs","2"]
    def clean(i):
        shutil.rmtree(out,ignore_errors=True); return r2g(repo,*build)
    try:
        rec("build",best(3,clean))
        rec("noop",best(3,lambda i:r2g(repo,*build,"--incremental")))
        def one(i):
            open(edit,"ab").write(b"\n// bench %d\n"%i if not edit.endswith(".py") else b"\n# bench %d\n"%i)
            return r2g(repo,*build,"--incremental")
        rec("edit",best(3,one))
        nodes=[json.loads(l) for l in open(f"{out}/agent/nodes.jsonl")]
        deg=collections.Counter()
        for l in open(f"{out}/agent/edges.jsonl"):
            e=json.loads(l)
            if e.get("type")=="CALLS": deg[e["dst"]]+=1
        fn=sorted((n for n in nodes if n["id"] in deg),key=lambda n:(-deg[n["id"]],n["id"]))
        nid=fn[0]["id"] if fn else nodes[0]["id"]
        rec("status",best(3,lambda i:r2g(repo,"index-status","-o",out)))
        rec("query",best(3,lambda i:r2g(repo,"query","how are errors handled","-o",out)))
        rec("rag",best(3,lambda i:r2g(repo,"rag","-o",out,"how is configuration loaded")))
        rec("explain_node",best(3,lambda i:r2g(repo,"explain","node",nid,"-o",out)))
        rec("explain_retr",best(3,lambda i:r2g(repo,"explain","retrieval","how are errors handled","-o",out)))
        rec("affected",best(3,lambda i:r2g(repo,"diff","--affected-tests","--base-commit","HEAD","-r",".","-o",out)))
        calls=[("repo_search",{"query":"how are errors handled"}),("repo_search",{"query":"how is configuration loaded"}),("repo_neighbours",{"node_id":nid})]
        for n,k in ((0,"mcp_start"),(1,"mcp_1call"),(3,"mcp_3calls")):
            vals=[M.run(repo,out,calls[:n]) for i in range(3)]
            res[k]=round(min(v[0] for v in vals),3)
            answers[k]=json.dumps(vals[0][1]).replace(out,"OUT")
            print(tag,r,k,res[k],flush=True)
    finally:
        subprocess.run(["git","-C",repo,"checkout","-q","--","."],check=True)
    os.makedirs(f"{S}/res/{tag}",exist_ok=True)
    json.dump(res,open(f"{S}/res/{tag}/{r}.json","w"))
    json.dump(answers,open(f"{S}/res/{tag}/{r}.answers.json","w"))
def plain():
    for k,code in (("py","pass"),("import_pkg","import repo2graph"),("import_cli","import repo2graph.cli"),("import_query","import repo2graph.query"),("import_mcp","import repo2graph.mcp")):
        print(tag,k,round(min(cpu([sys.executable,"-c",code],S)[0] for i in range(7)),3))
    print(tag,"help",round(min(cpu([sys.executable,"-m","repo2graph","--help"],S)[0] for i in range(7)),3))
plain()
