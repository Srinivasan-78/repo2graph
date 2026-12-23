from pathlib import Path
p=Path('exp/repo2graph/graphdiff.py'); s=p.read_text()
def rep(old,new,n=1):
    global s
    assert s.count(old)==n,(old,s.count(old))
    s=s.replace(old,new)
rep('found = {"runtime": 0, "typed": 0, "whole": False, "names": set()}', 'found = {"runtime": 0, "typed": 0, "whole": False, "names": set(), "local": set()}')
rep('''                if a.name == mod or a.name.startswith(mod + "."):
                    hit = True''', '''                if a.name == mod or a.name.startswith(mod + "."):
                    found["local"].add(a.asname or a.name.split(".")[0])
                    hit = True''')
rep('''                if full == mod:
                    hit = True''', '''                if full == mod or base == mod:
                    found["local"].add(a.asname or a.name)
                if full == mod:
                    hit = True''')
rep('''    found["typeonly"] = not found["runtime"]
''', '''    found["typeonly"] = not found["runtime"]

    class Strip(ast.NodeTransformer):
        def visit_arg(self, n):
            n.annotation = None
            return n

        def visit_FunctionDef(self, n):
            n.returns = None
            self.generic_visit(n)
            return n

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_AnnAssign(self, n):
            n.annotation = ast.Constant(None)
            self.generic_visit(n)
            return n

    used = {x.id for x in ast.walk(Strip().visit(tree)) if isinstance(x, ast.Name)}
    used |= {e.value for x in ast.walk(tree) if isinstance(x, ast.Assign) and any(getattr(t, "id", "") == "__all__" for t in x.targets)
             for e in getattr(x.value, "elts", []) if isinstance(e, ast.Constant)}
    found["annot"] = "*" not in found["local"] and bool(found["local"]) and not (found["local"] & used) and not importer.endswith("__init__.py")
''')
rep('''                if "typeonly" in ABL and info is not None and info["typeonly"]:
                    continue''', '''                if "typeonly" in ABL and info is not None and info["typeonly"]:
                    continue
                if "annot" in ABL and info is not None and info.get("annot"):
                    continue
                if "annotfwd" in ABL and info is not None and info.get("annot") and not Path(imp_path).name.startswith("test_"):
                    continue''')
p.write_text(s)
