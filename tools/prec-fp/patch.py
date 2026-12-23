from pathlib import Path
p=Path('exp/repo2graph/graphdiff.py'); s=p.read_text()
def rep(old,new,n=1):
    global s
    assert s.count(old)==n,(old,s.count(old))
    s=s.replace(old,new)
rep('class _TestWalk:\n', 'ABL: set = set()\nCTX = [("seed", None)]\n\n\nclass _TestWalk:\n')
rep('    def record_test_path(self, path: str) -> None:\n        parent, _, base',
    '''    def record_test_path(self, path: str) -> None:
        if path not in self.tprov:
            self.tprov[path] = CTX[-1]
        parent, _, base''')
rep('        self.tests: set[str] = set()\n        # Files a runner', '''        self.tests: set[str] = set()
        self.tprov: dict = {}
        self.nprov: dict = {}
        # Files a runner''')
rep('        self.visited.add(src)\n        src_path = self._path_of(src)\n', '''        if src not in self.nprov:
            self.nprov[src] = CTX[-1]
        self.visited.add(src)
        src_path = self._path_of(src)
''')
rep('''        etype = e.get("type")
        if etype not in _WALKED_EDGE_TYPES:
            return False
''', '''        etype = e.get("type")
        if etype not in _WALKED_EDGE_TYPES:
            return False
        if ABL and edge_label(e) in ABL:
            return False
        if "capconf1" in ABL and etype == "CALLS" and float(e.get("confidence", 1.0)) < 1:
            return False
''')
rep('''    def note_test_importers(self, path: str) -> None:
        """Record the test files that import `path`."""
''', '''    def note_test_importers(self, path: str, why: str = "other") -> None:
        """Record the test files that import `path`."""
        why = self.why or why
        if "imp_" + why in ABL:
            return
        prev, self.why = self.why, why
        CTX.append(("import:" + why, path))
        try:
            self._nti(path)
        finally:
            CTX.pop()
            self.why = prev

    def _nti(self, path: str) -> None:
''')
rep('        self.tprov: dict = {}\n', '        self.tprov: dict = {}\n        self.why = ""\n')
# run loop
rep('''                    if (
                        e.get("type") == "TESTS"
                        or src not in self.visited
                        or src not in self.expanded
                    ):
                        self.note(src)''', '''                    if (
                        e.get("type") == "TESTS"
                        or src not in self.visited
                        or src not in self.expanded
                    ):
                        CTX.append((edge_label(e) + ("+capped" if e.get("dst") != u else ""), u))
                        self.note(src)
                        CTX.pop()''')
rep('for e in [*self.reverse_edges.get(u, []), *capped]:', 'for e in [*self.reverse_edges.get(u, []), *([] if "capped" in ABL else capped)]:')
rep('''                    self.note(cls)  # `Client()`''', '''                    self.note(cls)  # `Client()`''') 
rep('''                cls = constructor_class(u, self.index.store.node) or self._uncalled_owner(u)
''', '''                cc = None if "ctor" in ABL else constructor_class(u, self.index.store.node)
                cls = cc or (None if "owner" in ABL else self._uncalled_owner(u))
                CTX.append(("ctor" if cc else "owner", u))
''')
rep('''                if self._registered_handler(u) or self._framework_class(u):''', '''                CTX.pop()
                CTX.append(("handler", u))
                if "handler" not in ABL and (self._registered_handler(u) or self._framework_class(u)):''')
rep('''                for f in self.factories(u):''', '''                CTX.pop()
                CTX.append(("factory", u))
                for f in [] if "factory" in ABL else self.factories(u):''')
rep('''                for base_m in self.overridden(u):''', '''                CTX.pop()
                CTX.append(("override", u))
                for base_m in [] if "override" in ABL else self.overridden(u):''')
rep('''                u_path = self._path_of(u)
                if u_path:
                    self.note_test_importers(u_path)''', '''                CTX.pop()
                u_path = self._path_of(u)
                if u_path:
                    self.note_test_importers(u_path, "walked")''')
rep('self.note_test_importers(src)\n', 'self.note_test_importers(src, "handler")\n')
# held values
for name, call in [("value_users","_value_users(index, walk, pending, root, looked)"),("load_time","_load_time_members(index, pending, root)"),("class_attr","_class_attr_readers(index, walk, pending, root, spans, modified)"),("dynimport","_dynamic_importers(index, pending)")]:
    old = ("raw = " if name=="value_users" else "raw |= ") + call + (" | attr_users" if name=="value_users" else "")
    var = "x_"+name
    new = f'{var} = set() if "{name}" in ABL else {call}\n        for x in {var}:\n            walk.nprov.setdefault(x, ("{name}", None))\n        ' + ("raw = " if name=="value_users" else "raw |= ") + var + (' | (set() if "attr_readers" in ABL else attr_users)' if name=="value_users" else "")
    rep(old,new)
rep('''            for f in [f for f in files if walk._test_like(f)]:
                walk.record_test_path(f)''', '''            for f in [f for f in files if walk._test_like(f)]:
                CTX.append(("heldmod", None))
                walk.record_test_path(f)
                CTX.pop()''')
rep('walk.note_test_importers(f)\n            users -= walk.visited', 'walk.note_test_importers(f, "held")\n            users -= walk.visited')
rep('''                if walk._test_like(u_path := walk._path_of(u)):
                    walk.record_test_path(u_path)''', '''                if walk._test_like(u_path := walk._path_of(u)):
                    CTX.append(("heldvalue:" + walk.nprov.get(u, ("importer_of_holder",))[0], u))
                    walk.record_test_path(u_path)
                    CTX.pop()''')
# seeds
rep('''        ):
            walk.record_test_path(rel_norm)''', '''        ):
            walk.record_test_path(rel_norm)''')
rep('importers = _importer_symbols(index, walk, module_level) - modified_sym_ids\n', 'importers = set() if "modlevel_importers" in ABL else _importer_symbols(index, walk, module_level) - modified_sym_ids\n    for x in importers:\n        walk.nprov[x] = ("modlevel_importers", None)\n')
for name,var in [("trait","_trait_impl_users(index, modified_sym_ids) - modified_sym_ids"),("mocked","_mocked_module_users(index, walk, spans) - modified_sym_ids"),("type_users","_type_users(index, walk, modified_sym_ids, repo_path or index.repo_root)")]:
    rep("importers |= "+var, f'importers |= set() if "{name}" in ABL else {var}')
rep('walk.note_test_importers(rel_path.replace("\\\\", "/"))\n', 'walk.note_test_importers(rel_path.replace("\\\\", "/"), "edited")\n')
rep('''    for t in _tests_naming_classes(index, walk, near, root) | url_tests:
        walk.record_test_path(t)''', '''    for t in set() if "urls" in ABL else _tests_naming_classes(index, walk, near, root) | url_tests:
        CTX.append(("url/class", None))
        walk.record_test_path(t)
        CTX.pop()''')
rep('''    walk.tests.update(_doctest_modules(walk, spans))''', '''    walk.tests.update(_doctest_modules(walk, spans))
    LAST.clear()
    LAST.append(walk)''')
rep('ABL: set = set()\n', '''ABL: set = set()
LAST: list = []


def edge_label(e):
    t = e.get("type")
    if t != "CALLS":
        return str(t)
    c = float(e.get("confidence", 1.0))
    tag = "CALLS1" if c >= 1 else ("CALLSamb" if e.get("ambiguous") else "CALLSlow")
    if e.get("untyped_receiver"):
        tag += "_untyped"
    return tag
''')
# caches: keep across runs
rep('''    _source.cache_clear()  # the files may have changed since the last run''', '''    if 0:
     _source.cache_clear()''')
i=s.index('     _source.cache_clear()'); j=s.index('    index = index_or_dir if isinstance', i)
s=s[:i]+s[i:j].replace('\n    _','\n     _')+s[j:]
rep('    pytest_options.cache_clear()\n','')
p.write_text(s)
