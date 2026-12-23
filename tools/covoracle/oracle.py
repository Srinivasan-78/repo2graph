"""Build the oracle: edited definition -> test files that execute it.

Usage:  <python with `coverage`> -I oracle.py REPO_DIR COVERAGE_FILE PKG_DIR OUT.json
  REPO_DIR       the copy of the corpus repo the tests ran in (git repo, unedited)
  COVERAGE_FILE  from `pytest --cov=<pkg> --cov-context=test` (see README in run_cov.sh)
  PKG_DIR        package folder relative to REPO_DIR, e.g. src/flask or httpx
Functions: contexts of the body lines (def line, decorators and docstring excluded), so
import-time execution of a definition never counts. Class attributes (`kind: "attr"`):
contexts of the lines in that class (or a subclass) reading `self.X` / `cls.X`: an
approximation, scored separately from functions.
"""
import ast, json, re, sys
from pathlib import Path

import coverage

repo, cov, pkg, out = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3], sys.argv[4]
data = coverage.CoverageData(cov)
data.read()
measured = {Path(f).resolve(): f for f in data.measured_files()}


def tests_of(contexts, lines):
    return {c.split("::")[0] for n in lines for c in contexts.get(n, ()) if "::" in c}


def body_of(fn):
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body


items, classes, parsed = [], {}, {}
for path in sorted((repo / pkg).rglob("*.py")):
    rel = path.relative_to(repo).as_posix()
    src = path.read_text("utf8")
    tree = ast.parse(src)
    contexts = data.contexts_by_lineno(measured[path]) if path in measured else {}
    parsed[rel] = (tree, contexts, src.splitlines())

    def walk(node, qual, in_class):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = body_of(ch)
                q = [*qual, ch.name]
                if body and body[0].lineno > ch.lineno:
                    stmts = [s for s in body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
                    trivial = all(isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) for s in body)
                    if stmts and not trivial:
                        lines = range(body[0].lineno, ch.end_lineno + 1)
                        first = stmts[0]
                        items.append({"kind": "func", "path": rel, "qual": ".".join(q), "line": first.lineno,
                                      "col": first.col_offset, "tests": sorted(tests_of(contexts, lines))})
                walk(ch, q, False)
            elif isinstance(ch, ast.ClassDef):
                q = [*qual, ch.name]
                bases = [b.id if isinstance(b, ast.Name) else getattr(b, "attr", getattr(getattr(b, "value", None), "id", "")) for b in ch.bases]
                classes[ch.name] = (rel, ch, bases)
                walk(ch, q, True)
            else:
                walk(ch, qual, in_class)

    walk(tree, [], False)


def subclasses(name):
    out, queue = {name}, [name]
    while queue:
        base = queue.pop()
        for n, (_, _, bases) in classes.items():
            if base in bases and n not in out:
                out.add(n)
                queue.append(n)
    return out


for name, (rel, node, _) in classes.items():
    for st in node.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            attr = st.targets[0].id
        elif isinstance(st, ast.AnnAssign) and st.value is not None and isinstance(st.target, ast.Name):
            attr = st.target.id
        else:
            continue
        if attr.startswith("__"):
            continue
        rx = re.compile(rf"\b(?:self|cls)\.{attr}\b(?![ \t]*=(?!=))")
        tests = set()
        for sub in subclasses(name):
            r, n, _ = classes[sub]
            _, contexts, lines = parsed[r]
            hit = [i for i in range(n.lineno, n.end_lineno + 1) if rx.search(lines[i - 1])]
            tests |= tests_of(contexts, hit)
        items.append({"kind": "attr", "path": rel, "qual": f"{name}.{attr}", "line": st.lineno,
                      "col": st.col_offset, "tests": sorted(tests)})

Path(out).write_text(json.dumps(items, indent=1))
for k in ("func", "attr"):
    sel = [i for i in items if i["kind"] == k]
    print(k, len(sel), "with tests:", sum(bool(i["tests"]) for i in sel))
