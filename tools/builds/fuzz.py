import contextlib, io, json, os, random, re, shutil, sys, tempfile, time
from pathlib import Path
from repo2graph.cli import main

PY = lambda r,n: f"from {r.choice(['pkg.a','pkg.b','.a','b','lib.util','pkg'])} import {r.choice(['f','g','C','a','b'])}\n\nclass {r.choice('CDE')}({r.choice(['object','C','Base',''])}):\n    \"\"\"doc {n}\"\"\"\n    def {r.choice(['run','f','g'])}(self):\n        return {r.choice(['f','g','self.run','C','helper'])}()\n\ndef {r.choice(['f','g','helper','test_f'])}(x={n}):\n    return {r.choice(['f','g','helper','C().run'])}()\n"
JS = lambda r,n: f"import {{ {r.choice(['f','g','h'])} }} from '{r.choice(['./util','../util','@/util','@lib/util','mylib','mylib/util','#int','./index','..'])}';\nexport function {r.choice(['f','g','h'])}() {{ return {r.choice(['f','g','h'])}({n}); }}\nexport class {r.choice('CDE')} extends {r.choice(['C','Base','D'])} {{ run() {{ this.run(); g(); }} }}\n"
GO = lambda r,n: f"package {r.choice(['main','util','a'])}\nimport \"{r.choice(['example.com/m/util','example.com/n/util','fmt','util'])}\"\ntype {r.choice('TS')} struct{{}}\nfunc (t *{r.choice('TS')}) Run() {{ {r.choice(['F','G','util.F'])}() }}\nfunc {r.choice(['F','G'])}() int {{ return {n} }}\n"
RS = lambda r,n: f"use {r.choice(['crate::util','my_core::util','other::util','super::util'])}::{r.choice(['f','g'])};\npub struct {r.choice('ST')};\nimpl {r.choice('ST')} {{ pub fn run(&self) {{ {r.choice(['f','g','util::f'])}(); }} }}\npub fn {r.choice(['f','g'])}() -> u32 {{ {n} }}\n"
JA = lambda r,n: f"package {r.choice(['com.a','com.b'])};\nimport {r.choice(['com.a.C','com.b.D','com.a.*'])};\npublic class {r.choice('CDE')} extends {r.choice('CDE')} {{ public void run() {{ run(); new {r.choice('CDE')}().run(); f({n}); }} static void f(int x) {{}} }}\n"
RB = lambda r,n: f"require_relative '{r.choice(['util','./a','../util'])}'\nclass {r.choice('CD')} < {r.choice('CD')}\n  def run\n    helper({n})\n  end\nend\ndef helper(x)\nend\n"
CS = lambda r,n: f"#include \"{r.choice(['util.h','a.h','../util.h','inc/util.h'])}\"\nint {r.choice(['f','g'])}(void) {{ return {r.choice(['f','g','h'])}() + {n}; }}\n"
CSH = lambda r,n: f"using {r.choice(['A.B','A','N'])};\nnamespace {r.choice(['A.B','N'])} {{ public class {r.choice('CD')} : {r.choice('CD')} {{ public void Run() {{ Run(); new {r.choice('CD')}().Run(); F({n}); }} static void F(int x) {{}} }} }}\n"
PHP = lambda r,n: f"<?php\nnamespace {r.choice(['App','Lib'])};\nuse {r.choice(['App','Lib'])}\\{r.choice('CD')};\nclass {r.choice('CD')} extends {r.choice('CD')} {{ function run() {{ $this->run(); helper({n}); }} }}\nfunction helper($x) {{}}\n"
KT = lambda r,n: f"package {r.choice(['com.a','com.b'])}\nimport {r.choice(['com.a.f','com.b.*','com.a.C'])}\nclass {r.choice('CD')} : {r.choice('CD')}() {{ fun run() {{ run(); f({n}) }} }}\nfun f(x: Int) {{}}\n"
CFG = {
 "package.json": lambda r: json.dumps({"name": r.choice(["mylib","other"]), "main": r.choice(["src/util.js","index.js","dist/index.js"]), "imports": {"#int": r.choice(["./src/util.ts","./web/util.ts"])}, **({"exports": {".": "./src/util.ts", "./*": "./src/*.ts"}} if r.random()<.5 else {})}),
 "web/package.json": lambda r: json.dumps({"name": r.choice(["web","mylib"]), "imports": {"#int": "./util.ts"}, "scripts": {"test": r.choice(["jest","vitest run","mocha spec/*.js"])}}),
 "tsconfig.json": lambda r: json.dumps({"compilerOptions": {"baseUrl": r.choice([".","src","web"]), "paths": {"@/*": [r.choice(["src/*","web/*","*"])], "@lib/*": ["lib/*"]}}, **({"extends": "./tsconfig.base.json"} if r.random()<.4 else {})}),
 "tsconfig.base.json": lambda r: json.dumps({"compilerOptions": {"paths": {"@lib/*": [r.choice(["src/*","web/*"])]}}}),
 "web/tsconfig.json": lambda r: json.dumps({"compilerOptions": {"paths": {"@/*": [r.choice(["./*","../src/*"])]}}}),
 "go.mod": lambda r: f"module example.com/{r.choice('mn')}\n",
 "Cargo.toml": lambda r: f"[package]\nname = \"{r.choice(['my-core','other'])}\"\n",
 "crates/c/Cargo.toml": lambda r: f"[package]\nname = \"{r.choice(['my-core','other'])}\"\n",
 ".repo2graph.toml": lambda r: r.choice(['', 'exclude = ["web/**"]\n', 'reference-edges = true\n', 'framework-edges = true\n']),
 ".gitignore": lambda r: r.choice(["", "web/\n", "*.rb\n"]),
}
DIRS = ["", "src/", "pkg/", "web/", "lib/", "util/", "com/a/", "com/b/", "crates/c/src/", "inc/", "tests/", "vendor/", ".hid/", "build/"]
STEMS = ["a","b","util","index","main","mod","lib","C","D","test_a","a_test","a.test", "conftest", "__init__"]
GEN = {".py":PY, ".ts":JS, ".js":JS, ".tsx":JS, ".go":GO, ".rs":RS, ".java":JA, ".rb":RB, ".c":CS, ".h":CS, ".cs":CSH, ".php":PHP, ".kt":KT}

def rand_path(r): return r.choice(DIRS)+r.choice(STEMS)+r.choice(list(GEN))
def sources(repo): return sorted(p for p in repo.rglob("*") if p.is_file() and not p.is_symlink() and ".git" not in p.parts)
def content(r, path):
    g = GEN.get(path.suffix)
    return g(r, r.randrange(100)) if g else "x\n"
def write(r, repo, rel, text):
    p = repo/rel
    if p.is_dir() or any(q.is_file() for q in p.parents): return
    p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)

def edit(r, repo, stash):
    files = sources(repo)
    ops = ["add","add","delete","rename","move","body","body","body","import","config","config","case","break","restore","touch","dup","ext","big","empty","bom","delcfg"]
    op = r.choice(ops)
    code = [f for f in files if f.suffix in GEN]
    if op=="add" or not code:
        rel = rand_path(r); write(r, repo, rel, content(r, Path(rel))); return op, rel
    f = r.choice(code); rel = f.relative_to(repo).as_posix()
    if op=="delete": f.unlink()
    elif op in ("rename","move","ext","case"):
        if op=="rename": new = f.with_name(r.choice(STEMS)+f.suffix)
        elif op=="move": new = repo/(r.choice(DIRS)+f.name)
        elif op=="ext": new = f.with_suffix(r.choice(list(GEN)))
        else: new = f.with_name(f.stem.swapcase()+f.suffix) if r.random()<.7 else f.with_suffix(f.suffix.upper())
        if not new.exists() and not any(q.is_file() for q in new.parents):
            new.parent.mkdir(parents=True, exist_ok=True); f.rename(new)
        rel += " -> "+new.relative_to(repo).as_posix()
    elif op=="body": f.write_text(f.read_text(errors="replace")+content(r,f) if r.random()<.5 else content(r,f))
    elif op=="import":
        lines = f.read_text(errors="replace").split("\n"); new = content(r,f).split("\n")
        k = 2 if f.suffix in (".java",".kt",".php") else 0
        if len(lines)>k and len(new)>k: lines[k] = new[k]
        f.write_text("\n".join(lines))
    elif op in ("config","delcfg"):
        name = r.choice(list(CFG)); rel = name
        if op=="delcfg": 
            if (repo/name).is_file(): (repo/name).unlink()
        else: write(r, repo, name, CFG[name](r))
    elif op=="break":
        stash[rel] = f.read_bytes(); f.unlink()
        r.choice([lambda: f.mkdir(), lambda: os.symlink("/nonexistent", f), lambda: f.write_bytes(b"\0\1binary"), lambda: os.mkfifo(f)])()
    elif op=="restore":
        if stash:
            rel = r.choice(sorted(stash)); p = repo/rel
            if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
            elif os.path.lexists(p): p.unlink()
            if not any(q.is_file() for q in p.parents):
                p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(stash.pop(rel))
    elif op=="touch": os.utime(f, (1,1))
    elif op=="dup":
        rel = rand_path(r); 
        if Path(rel).suffix==f.suffix: write(r, repo, rel, f.read_text(errors="replace"))
    elif op=="big": f.write_text(content(r,f)+"\n"*1+("# pad\n" if f.suffix in (".py",".rb") else "// pad\n")*300)
    elif op=="empty": f.write_text("")
    elif op=="bom": f.write_bytes(b"\xef\xbb\xbf"+content(r,f).replace("\n","\r\n").encode())
    return op, rel

VOLATILE = re.compile(rb'("(?:built_at|generated_at|build_id|created_at|timestamp|duration_seconds|elapsed_seconds|build_seconds)"\s*:\s*)("[^"]*"|[0-9.e+-]+)')
def snapshot(out):
    snap = {}
    for p in sorted(out.rglob("*")):
        if not p.is_file(): continue
        rel = p.relative_to(out).as_posix()
        if rel in ("local.json","human/CHANGELOG.md") or rel.startswith("graph.sqlite") : continue
        raw = p.read_bytes()
        if rel.endswith("manifest.json") or rel.endswith("stats.json"):
            def strip(x):
                return {k: strip(v) for k, v in x.items() if k != "parse_cache_invalidated"} if isinstance(x, dict) else x
            d = strip(json.loads(raw))
            for k in ("performance","timings","build_id","built_at","generated_at","incremental"): d.pop(k, None)
            if "checksums" in d:
                for k in list(d["checksums"]):
                    if k.endswith(("CHANGELOG.md","manifest.json","stats.json")): d["checksums"].pop(k)
            if "written" in d: d["written"] = [w for w in d["written"] if not w.endswith("CHANGELOG.md")]
            if isinstance(d.get("files"), dict): d["files"].pop("CHANGELOG.md", None)
            raw = json.dumps(d, indent=1, sort_keys=True).encode()
        snap[rel] = VOLATILE.sub(rb'\1"-"', raw)
    return snap

def build(repo, out, extra):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = main(["build", str(repo), "-o", str(out), "--jobs", "1", "--parse-timeout", "0", *extra])
    return rc, buf.getvalue()

def run(seed, steps, work, verbose=False):
    r = random.Random(seed)
    base = Path(work)/f"s{seed}"; shutil.rmtree(base, ignore_errors=True)
    repo, inc, clean = base/"repo", base/"inc", base/"clean"
    repo.mkdir(parents=True)
    for _ in range(14): 
        rel = rand_path(r); write(r, repo, rel, content(r, Path(rel)))
    for name in r.sample(list(CFG), 5): write(r, repo, name, CFG[name](r))
    opts = r.choice([[], ["--reference-edges","--framework-edges"], ["--formats","jsonl,overview,html,graphml,cypher"], ["--git-history","20"], ["--chunk-large-files","--max-file-mb","0.1"]])
    git = seed % 3 == 0
    def g(cmd): os.system(f"cd {repo} && {cmd} >/dev/null 2>&1")
    if git: g("git init -q . && git add -A && git -c user.name=t -c user.email=t@t commit -qm 0")
    stash, history, bad = {}, [], 0
    build(repo, inc, ["--incremental", *opts])
    for step in range(steps):
        for _ in range(r.choice([1,1,1,2,4])): history.append((step, *edit(r, repo, stash)))
        if git and r.random()<.3: g("git add -A; git -c user.name=t -c user.email=t@t commit -qm c")
        a = build(repo, inc, ["--incremental", *opts])
        shutil.rmtree(clean, ignore_errors=True)
        b = build(repo, clean, opts)
        if a[0] != b[0]: print(f"seed {seed} step {step}: rc {a[0]} vs {b[0]}\n{a[1][-600:]}\n{b[1][-600:]}"); return 1, history
        if a[0] != 0: continue
        x, y = snapshot(inc), snapshot(clean)
        diff = [k for k in sorted(x.keys()|y.keys()) if x.get(k)!=y.get(k)]
        if diff:
            print(f"seed {seed} step {step} opts {opts} git {git}: differ {diff}")
            k = next((k for k in diff if k.endswith(("nodes.jsonl","edges.jsonl","chunks.jsonl"))), diff[0])
            import difflib
            print("\n".join(list(difflib.unified_diff(x.get(k,b'').decode('utf8','replace').split('\n'), y.get(k,b'').decode('utf8','replace').split('\n'), 'inc','clean', n=0, lineterm=""))[:12])[:1800])
            print(history[-6:])
            return 1, history
    shutil.rmtree(base, ignore_errors=True)
    return 0, history

if __name__ == "__main__":
    lo, hi, steps = map(int, sys.argv[1:4])
    work = tempfile.mkdtemp(dir=os.environ.get("SCR"))
    total = bad = 0; t = time.time()
    for seed in range(lo, hi):
        rc, hist = run(seed, steps, work); bad += rc; total += steps
        print(f". seed {seed} done, {len(hist)} edits, bad={bad}, {time.time()-t:.0f}s", flush=True)
    print("steps", total, "failing seeds", bad)
