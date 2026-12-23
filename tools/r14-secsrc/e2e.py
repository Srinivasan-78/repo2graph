import os, sys, subprocess, shutil, json, base64, uuid, hashlib, pathlib, random
R=random.Random(3)
W=pathlib.Path("SCRATCH/r14-secsrc/e2e"); shutil.rmtree(W,ignore_errors=True)
repo=W/"repo"; repo.mkdir(parents=True)
m="aB3xK9"+"mQ2vL8pRt5Zn"; u=str(uuid.UUID(int=R.getrandbits(128),version=4)); b=base64.b64encode(R.randbytes(32)).decode(); pp="-".join(["correct","horse","battery","staple","42"])
vals={}
def v(k,x): vals[k]=x; return x
files={
"A.java": f'class A {{\n  void t(Cfg cfg) {{\n    assertEquals("{v("b64_assert",b)}", cfg.getPassword());\n  }}\n}}\n',
"b.py": f'def login(client):\n    client.set_password("{v("passph",pp)}")\n\ndef conn():\n    password: str = \\\n        "{v("annot_cont",m+"1")}"\n    return password\n',
"c.rs": f'const PASSWORD: &[u8] = b"{v("rust_bytes",m+"2")}";\nfn f() {{}}\n',
"d.swift": f'func t() {{\n#expect(cfg.password == "{v("swift_expect",u)}")\n}}\n',
"e.go": f'package e\nfunc f(password *string) {{\n\t*password == "{v("go_deref",u[::-1].replace("-","")[:8]+"-"+u[9:])}"\n}}\n',
"crlf.py": f'def g():\r\n    api_key = "{v("crlf",m+"3")}"\r\n    return api_key\r\n',
"big.py": "def big():\n"+"".join(f"    x{i} = {i}\n" for i in range(700))+f'    password = """\n{v("big_triple",m+"4")}\n"""\n'+"".join(f"    y{i} = {i}\n" for i in range(700)),
"long.js": "function f(){"+"var a=1;"*1200+f'const apiKey="{v("longline",m+"5")}";'+"var b=2;"*1200+"}\n",
"m.ts": f'// header\nconst secretKey = "{v("toplevel",m+"6")}";\nexport class K {{\n  private apiKey = `{v("field",m+"7")}`;\n}}\n',
"n.py": f'def n():\n    password = "sk_{"live_"+m+"abcdefghij"}"\n    return password\n',
}
for k,s in files.items(): (repo/k).write_bytes(s.encode())
env=dict(os.environ); PY="/home/user/wt/rev-sec/.venv/bin/python"
def cli(*a): 
    p=subprocess.run(["nice","-n","10",PY,"-m","repo2graph",*a],capture_output=True,text=True,timeout=300,cwd=str(W)); 
    if p.returncode: print(a,p.returncode,p.stderr[-800:])
    return p.stdout
def dump(d):
    out={}
    for f in sorted(pathlib.Path(d).rglob("*")):
        if f.is_file(): out[str(f.relative_to(d))]=f.read_bytes()
    return out
cli("build",str(repo),"-o",str(W/"out"))
D=dump(W/"out"); print(sorted(D))
for k,x in vals.items():
    hit=[f for f,c in D.items() if x.encode() in c]
    rag=cli("rag","password api_key secretKey login conn f t g n big "+k,"-o",str(W/"out"))
    print(k,"files:",hit, )
for q in ["password set_password login","secretKey apiKey K","big password","f apiKey","assertEquals getPassword","swift expect password","n password"]:
    o=cli("rag",q,"-o",str(W/"out"))
    print("RAG",q,"leaked:",[k for k,x in vals.items() if x in o], "labels:",sorted(set(__import__("re").findall(r"\[REDACTED:\w+\]",o))))
# line ranges
for l in D.get("chunks.jsonl",b"").decode().splitlines():
    c=json.loads(l)
    if c["path"] in ("big.py","crlf.py"): print(c["path"],c.get("start_line"),c.get("end_line"),c["name"])
# incremental vs clean
(repo/"b.py").write_text((repo/"b.py").read_text()+f'\ndef extra():\n    secret = "{m}8"\n')
(repo/"new.py").write_text(f'def z():\n    token = "{m}9"\n')
cli("build",str(repo),"-o",str(W/"out"),"--incremental")
cli("build",str(repo),"-o",str(W/"clean"))
A,B=dump(W/"out"),dump(W/"clean")
print("incr-vs-clean differing:",[k for k in sorted(set(A)|set(B)) if A.get(k)!=B.get(k)])
for k in ("chunks.jsonl","nodes.jsonl","edges.jsonl","graph.json"):
    if k in A and A[k]!=B.get(k):
        import difflib
        print(list(difflib.unified_diff(A[k].decode().splitlines(),B[k].decode().splitlines(),n=0))[:6])
