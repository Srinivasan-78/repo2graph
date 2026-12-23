"""Upper bound on static precision: ideal resolved call graph, no knowledge of branches.
For edited function f: G = functions with a line naming f (class name for __init__) that some
test ran together with f's body (a real call site). Ideal static selection = files of tests
running f, plus files of tests running any line of any g in G (they can reach the call).
Transitive static over-selection is ignored, so this is an UPPER bound."""
import ast, json, re, sys, collections
from pathlib import Path
import coverage
repo, cov, pkg, name = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3], sys.argv[4]
d = coverage.CoverageData(cov); d.read()
meas = {Path(f).resolve(): f for f in d.measured_files()}
funcs, lines_of = [], {}
for p in sorted((repo / pkg).rglob("*.py")):
    rel = p.relative_to(repo).as_posix()
    src = p.read_text("utf8"); ctx = d.contexts_by_lineno(meas[p]) if p in meas else {}
    ctx = {k: {c.split("|")[0] for c in v if "::" in c} for k, v in ctx.items()}
    lines_of[rel] = src.splitlines()
    def walk(node, qual):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = ch.body
                ran = {l: ctx[l] for l in range(body[0].lineno, ch.end_lineno + 1) if ctx.get(l)} if body[0].lineno > ch.lineno else {}
                funcs.append((rel, ".".join(qual + [ch.name]), ch.name, qual, ran))
                walk(ch, qual + [ch.name])
            elif isinstance(ch, ast.ClassDef):
                walk(ch, qual + [ch.name])
            else:
                walk(ch, qual)
    walk(ast.parse(src), [])
files = lambda ids: {i.split("::")[0] for i in ids}
byq = collections.defaultdict(list)
for f in funcs:
    byq[(f[0], f[1])].append(f)
tot = collections.Counter()
for item in json.loads(Path(f"fn-{name}.json").read_text()):
    if item["kind"] != "func" or not item["tests"]:
        continue
    mine = byq[(item["path"], item["qual"])]
    f = min(mine, key=lambda x: min((abs(l - item["line"]) for l in x[4]), default=10**9))
    truth_ids = set().union(*f[4].values()) if f[4] else set()
    truth = files(truth_ids)
    word = f[3][-1] if f[2] in ("__init__", "__new__") and f[3] else f[2]
    rx = re.compile(rf"\b{re.escape(word)}\b")
    sel_ids, ncall = set(truth_ids), 0
    for g in funcs:
        if g is f:
            continue
        for l, c in g[4].items():
            if rx.search(lines_of[g[0]][l - 1]) and c & truth_ids:
                sel_ids |= set().union(*g[4].values()); ncall += 1
                break
    sel = files(sel_ids)
    tot.update(n=1, tp=len(truth), sel=len(sel), ttp=len(truth_ids), tsel=len(sel_ids), dyn=not ncall, perfect=sel == truth)
json.dump(tot, open(f"ceil-{name}.json", "w"))
print(name, "file-level ceiling %.3f  test-fn ceiling %.3f  items %d, exact %d, no visible call site %d" % (tot["tp"]/tot["sel"], tot["ttp"]/tot["tsel"], tot["n"], tot["perfect"], tot["dyn"]), dict(tot))
