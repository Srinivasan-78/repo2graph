from pathlib import Path
p=Path('exp/repo2graph/graphdiff.py'); s=p.read_text()
def rep(old,new,n=1):
    global s
    assert s.count(old)==n,(old,s.count(old))
    s=s.replace(old,new)
rep('''                    self.note_test_importers(u_path, "walked")''', '''                    self.cur = (str((self.index.store.node(u) or {}).get("qualname") or "").split(".")[0], u)
                    if not ("sureimp" in ABL and self._has_code_caller(u)):
                        self.note_test_importers(u_path, "walked")
                    self.cur = None''')
rep('        self.why = ""\n', '        self.why = ""\n        self.cur = None\n')
rep('''    def _nti(self, path: str) -> None:
        file_id''', '''    def _names_of(self, path):
        if self.cur and self.cur[1] is not None and self._path_of(self.cur[1]) == path:
            return {self.cur[0]}
        if self.why == "edited":
            return {str((self.index.store.node(n) or {}).get("qualname") or "").split(".")[0] for n in self.visited
                    if n.startswith("sym:") and self._path_of(n) == path} or None
        return None

    def _nti(self, path: str) -> None:
        names = self._names_of(path) if ("bind" in ABL or "ref" in ABL) else None
        file_id''')
rep('''            imp_path = imp_path.replace("\\\\", "/")
            if imp_path and self._test_like(imp_path):
                self.record_test_path(imp_path)''', '''            imp_path = imp_path.replace("\\\\", "/")
            if imp_path and imp_path.endswith(".py"):
                info = imports_of(str(self.root), imp_path, path)
                if "typeonly" in ABL and info is not None and info["typeonly"]:
                    continue
                if "bind" in ABL and names and info is not None and not info["whole"] and not (info["names"] & names):
                    continue
            if imp_path and names and "ref" in ABL and not (_words(self.root, imp_path) & names):
                continue
            if "nohelper" in ABL and imp_path and self._test_like(imp_path) and path != imp_path and self._test_like(path):
                continue
            if imp_path and self._test_like(imp_path):
                self.record_test_path(imp_path)''')
rep('ABL: set = set()\n', '''ABL: set = set()


@lru_cache(maxsize=None)
def imports_of(root, importer, target):
    """How python `importer` imports `target`: {typeonly, whole, names}; None if not found."""
    import ast
    try:
        tree = ast.parse(Path(root, importer).read_text("utf8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None
    mod = target[:-3].removeprefix("src/").replace("/", ".").removesuffix(".__init__")
    pkg = importer[:-3].removeprefix("src/").split("/")[:-1]
    found = {"runtime": 0, "typed": 0, "whole": False, "names": set()}

    def visit(node, typed):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
            for c in node.body:
                visit(c, True)
            for c in node.orelse:
                visit(c, typed)
            return
        hit = False
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == mod or a.name.startswith(mod + "."):
                    hit = True
                    found["whole"] = True
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(pkg[: len(pkg) - node.level + 1] + ([node.module] if node.module else []))
            for a in node.names:
                full = f"{base}.{a.name}" if base else a.name
                if full == mod:
                    hit = True
                    found["whole"] = True
                elif base == mod:
                    hit = True
                    if a.name == "*":
                        found["whole"] = True
                    found["names"].add(a.name)
        if hit:
            found["typed" if typed else "runtime"] += 1
        for c in ast.iter_child_nodes(node):
            visit(c, typed)

    visit(tree, False)
    if not found["runtime"] and not found["typed"]:
        return None
    found["typeonly"] = not found["runtime"]
    return found
''')
p.write_text(s)
