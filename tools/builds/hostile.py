import io, os, sys, subprocess, tempfile, shutil, json
from pathlib import Path
def repo(files, git):
    d=Path(tempfile.mkdtemp(dir=os.environ["SCR"]))/"r"; d.mkdir()
    for k,v in files.items():
        p=os.fsencode(d)+b"/"+(k if isinstance(k,bytes) else k.encode())
        os.makedirs(os.path.dirname(p),exist_ok=True)
        open(p,"wb").write(v)
    if git: subprocess.run("git init -q . && git add -A && git -c user.name=t -c user.email=t@t commit -qm x >/dev/null",shell=True,cwd=d)
    return d
def cli(d,*a):
    p=subprocess.run([sys.executable,"-m","repo2graph",*a],cwd=d,capture_output=True,timeout=200)
    return p.returncode,p.stdout.decode("utf8","replace"),p.stderr.decode("utf8","replace")
files={b"bad\xff\xfe.py":b"def a():pass\n","new\nline.py":b"def b():pass\n","tab\t.py":b"def t(): pass\n","-rf.py":b"def c():pass\n"," sp .py":b"def d():pass\n",
 "long.js":b"var x="+b"a+"*500000+b"1;\n","longstr.py":b"x='"+b"z"*1400000+b"'\n","crlf.py":b"def e():\r\n    pass\r\n","bom.py":b"\xef\xbb\xbfdef f():\n    pass\n",
 "u16.py":"def g():\n    pass\n".encode("utf-16"),"u16be.js":"function h(){}".encode("utf-16-be"),"zero.py":b"","zero.java":b"","nul.py":b"\0"*10,"onlybom.ts":b"\xef\xbb\xbf","cr.py":b"def i():\r    pass\r","lat.py":b"# caf\xe9\ndef j(): pass\n",
 "a"*200+".py":b"def k(): pass\n","d/"*40+"deep.py":b"def l(): pass\n","x.min.js":b"a()"*100000}
for git in (False,True):
    d=repo(files,git)
    os.symlink("loopb",d/"loopa"); os.symlink("loopa",d/"loopb"); os.symlink(".",d/"self"); os.symlink("..",d/"up"); os.symlink("/etc",d/"etc"); os.symlink("loop.py",d/"loop.py")
    out=d.parent/"o"
    for cmd in (["build",str(d),"-o",str(out),"--formats","jsonl,overview,html,graphml,cypher"],["build",str(d),"-o",str(out),"--incremental"],["index-status",str(out),"--repo",str(d)],["query","def a pass","-o",str(out)],["stats",str(out)],["diff",str(out),str(out)],["map",str(out)],["build",str(d),"-o",str(out),"--chunk-large-files","--max-file-mb","0.1","--reference-edges","--framework-edges"]):
        rc,o,e=cli(d,*cmd)
        print(git,cmd[0],rc,("TRACEBACK "+e[-1500:]) if "Traceback" in e else e.strip()[-300:])
    n=[json.loads(l) for l in open(out/"agent/nodes.jsonl",encoding="utf8")]
    print(sorted(x["path"][:30] for x in n if x.get("type")=="file"))
    print(open(out/"agent/stats.json").read()[:1500]); print([x["id"] for x in n if x["id"].startswith(("sym:u16","sym:cr","sym:bom","sym:lat"))])
