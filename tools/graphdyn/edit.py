import re
def sub(path, old, new, count=1):
    s = open(path).read()
    assert s.count(old) == count, (path, old, s.count(old))
    open(path, "w").write(s.replace(old, new))

I = "repo2graph/imports.py"
G = "repo2graph/graph.py"

# two requires under one name: neither is certain
sub(I, '''    for name, module in _CJS_REQUIRE_RE.findall(code):
        if name not in imports and not defs.get(name):
            imports[name].append(ImportDetail("", module, "="))
''', '''    required: dict[str, set[str]] = defaultdict(set)
    for name, module in _CJS_REQUIRE_RE.findall(code):
        required[name].add(module)
    for name, modules in required.items():
        if name not in imports and not defs.get(name):
            imports[name] = [ImportDetail("", module, "=") for module in sorted(modules)]
''')
# `module.exports = require('./x')` forwards x's exports
sub(I, '''    found: dict[str, set[str]] = defaultdict(set)
    aliases = set()
''', '''    found: dict[str, set[str]] = defaultdict(set)
    forwards: dict[str, list[ImportDetail]] = defaultdict(list)
    aliases = set()
''')
sub(I, '''        if named := _CJS_CLASS_RE.match(code, at) or _CJS_NAME_RE.match(code, at):
''', '''        if forward := _CJS_FORWARD_RE.match(code, at):
            forwards[key].append(ImportDetail("", forward[1], forward[2] or "="))
        elif named := _CJS_CLASS_RE.match(code, at) or _CJS_NAME_RE.match(code, at):
''')
sub(I, '''    for key, names in found.items():
        if key not in exports:
            exports[key] = [ImportDetail("", "", n) for n in sorted(names)]
''', '''    for key in {*found, *forwards}:
        if key not in exports:
            local = [ImportDetail("", "", n) for n in sorted(found.get(key, ()))]
            exports[key] = [*local, *forwards.get(key, ())]
''')
sub(I, '''_CJS_NAME_RE = re.compile(r"(?!require\\b)([\\w$]+)[ \\t\\r]*(?:;|$)", re.M)
''', '''_CJS_NAME_RE = re.compile(r"(?!require\\b)([\\w$]+)[ \\t\\r]*(?:;|$)", re.M)
_CJS_FORWARD_RE = re.compile(rf"{_REQUIRE}(?:\\.([\\w$]+))?[ \\t\\r]*(?:;|$)", re.M)

# A module-level `name = value`, at column 0; `{n}` is the escaped name.
_PY_VALUE = (
    r"^(?:[\\w.]+[ \\t]*,[ \\t]*)*\\(?[ \\t]*{n}(?![\\w.])[ \\t]*(?:,[ \\t]*\\*?[\\w.]+[ \\t]*)*,?\\)?"
    r"[ \\t]*(?::[^=\\n]*)?=(?!=)"
)
_JS_VALUE = (
    r"^(?:export[ \\t]+)?(?:const|let|var)\\s+(?:{n}(?![\\w$])[ \\t]*(?::[^=\\n]+)?"
    r"|\\{{[^}}=]*(?<![\\w$]){n}(?![\\w$])[^}}=]*\\}}|\\[[^\\]=]*(?<![\\w$]){n}(?![\\w$])[^\\]=]*\\])"
    r"\\s*=(?![=>])|^(?:module\\.)?exports\\.{n}[ \\t]*=(?![=>])"
)
_JS_DEFAULT_VALUE = (
    r"^export[ \\t]+default[ \\t]+(?!(?:async[ \\t]+)?function\\b|(?:abstract[ \\t]+)?class\\b)"
    r"(?=[\\w$.]+[ \\t]*\\()"
)
_JS_WHOLE_VALUE = r"^module\\.exports[ \\t]*=(?![=>])(?=[ \\t]*[\\w$.]+[ \\t]*\\()"
# A module that can make up names at run time.
_DYNAMIC_PY = re.compile(r"\\b__getattr__\\b|\\bglobals\\(\\)|\\bsetattr\\(|\\bsys\\.modules\\b")
_DYNAMIC_JS = re.compile(r"\\bexports\\[|Object\\.(?:assign|defineProperty)\\(\\s*(?:module\\.)?exports")


def _value_of(text: str, pattern: str, name: str) -> str | None:
    """The right side of the module-level statement `pattern` finds for `name`: its first
    line and the indented or closing lines after it."""
    found = re.search(pattern.replace("{{", "{").replace("}}", "}").replace("{n}", re.escape(name)), text, re.M)
    if found is None:
        return None
    first, *rest = text[found.end() : found.end() + 2000].split("\\n")
    for line in rest:
        if line and line[0] not in " \\t)]}":
            break
        first += "\\n" + line
    return first
''')

# the walk
sub(I, '''    # ---- expressions ----
    def step(''', '''    # ---- what an import can reach ----
    def imported(self, rel: str, name: str) -> tuple[list[str], bool] | None:
        """For a `name` that `rel` imports from a repository file and does not define:
        (the definitions that import can reach, whether an empty list is proof that no
        definition is meant). None when the question does not arise."""
        pf = self.parsed.get(rel)
        if pf is None or pf.lang not in BINDING_LANGS:
            return None
        self._load(rel)
        imports = self._imports[rel].get(name, [])
        if self._defs[rel].get(name) or not any(self._import_file(rel, d) for d in imports):
            return None
        found: list[str] = []
        closed = True
        seen: set[tuple[str, str]] = set()
        todo: list[tuple[str, str]] = []
        for d in imports:
            closed &= self._follow(rel, name, d, todo, found)
        while todo and len(seen) < 200:
            key = todo.pop()
            if key not in seen:
                seen.add(key)
                closed &= self._binding(*key, todo, found)
        return sorted(set(found)), closed and not todo

    def _import_file(self, rel: str, d: ImportDetail) -> str | None:
        """The repository file an import statement of `rel` reads."""
        lang = self.parsed[rel].lang
        if not d.module:
            return None
        if lang != "python":
            return resolve_import(d.module, rel, lang, self.files, self.ctx)
        return self.module_file(rel, d.module)

    def _follow(
        self,
        rel: str,
        name: str,
        d: ImportDetail,
        todo: list[tuple[str, str]],
        found: list[str],
    ) -> bool:
        """Queue what one import of `name` in `rel` reads; False if that cannot be told."""
        python = self.parsed[rel].lang == "python"
        if not d.module:  # `export { a as b }`: a name of this file
            todo.append((rel, d.name or name))
            return True
        if python and d.raw.startswith("import"):
            return True  # a module is no function
        path = self._import_file(rel, d)
        if path is None:
            if python:
                return not d.module.startswith(".") and self._is_outside(d.module)
            return name in self.external_names.get(rel, ())
        if python:
            sub = f"{d.module}{d.name}" if d.module.endswith(".") else f"{d.module}.{d.name}"
            self._load(path)
            bound = self._defs[path].get(d.name or "") or self._imports[path].get(d.name or "")
            if bound or self.module_file(rel, sub) is None:
                todo.append((path, d.name or name))
            return True
        if d.name in (None, "*"):
            return True
        self._load(path)
        if d.name == "=" and "=" not in self._exports[path]:
            todo.append((path, "="))
            return _value_of(self.text(path) or "", _JS_WHOLE_VALUE, "=") is not None
        todo.append((path, d.name or name))
        return True

    def _binding(
        self, rel: str, name: str, todo: list[tuple[str, str]], found: list[str]
    ) -> bool:
        """One step of `imported`: what `rel` binds to `name`. False if that cannot be told."""
        self._load(rel)
        pf = self.parsed.get(rel)
        if pf is None:
            return False
        python = pf.lang == "python"
        text = self.text(rel) or ""
        defs = self._defs[rel].get(name, [])
        found.extend(f"sym:{rel}::{symbol_key(s)}" for s in defs)
        bound, closed = bool(defs), True
        for d in self._imports[rel].get(name, []):
            bound = True
            closed &= self._follow(rel, name, d, todo, found)
        exports = [] if python else self._exports[rel].get(name, [])
        for d in exports:
            if d.module:
                bound = True
                closed &= self._follow(rel, name, d, todo, found)
            elif d.name and d.name != name:
                bound = True
                todo.append((rel, d.name))
        value = None
        if python:
            value = _value_of(text, _PY_VALUE, name)
        elif name == "default":
            value = _value_of(text, _JS_DEFAULT_VALUE, name)
        elif name == "=":
            value = _value_of(text, _JS_WHOLE_VALUE, name)
        else:
            value = _value_of(text, _JS_VALUE, name)
        if value is not None:
            bound = True
            # `f = wraps(other.f)` may hand out that very function.
            again = rf"(?<![\\w$]){re.escape(name)}(?![\\w$])|\\brequire\\(|\\bimport\\("
            closed &= re.search(again, value) is None
        if not defs and not exports:
            stars = self._stars[rel] if python else self._exports[rel].get("*", [])
            for d in stars:
                path = self._import_file(rel, d)
                if path is not None:
                    todo.append((path, name))
                elif not (python and self._is_outside(d.module)):
                    closed = False
            if stars and not bound:
                return closed  # the star targets answer
        if not bound:
            return False
        dynamic = _DYNAMIC_PY if python else _DYNAMIC_JS
        return closed and (bool(defs) or dynamic.search(text) is None)

    # ---- expressions ----
    def step(''')
sub(I, '''        text: Callable[[str], str | None],
    ) -> None:
        self.text = text
''', '''        text: Callable[[str], str | None],
        external_names: Mapping[str, set[str]],
    ) -> None:
        self.text = text
        self.external_names = external_names
''')

sub(G, '''            g, parsed, file_index, ctx, self.members, self.match_bases, self._file_text
        )
''', '''            g,
            parsed,
            file_index,
            ctx,
            self.members,
            self.match_bases,
            self._file_text,
            self.external_names,
        )
''')
sub(G, '''        choice = None
        # Rust callers only''', '''        choice = None
        unproven = False
        sites = facts.details.get(callee, [])
        # `from .mod import f; f()` is what `mod` calls `f`, never a namesake elsewhere.
        if sites and all(cd.get("receiver") == "none" and not cd.get("local") for cd in sites):
            if (reach := self.receivers.imported(rel, callee)) is not None:
                found, proof = reach
                if targets := [c for c in found if c in self.sym_order]:
                    aliased = callee in self.import_aliases.get(rel, {})
                    kind = "import_alias" if aliased else "imported_symbol"
                    choice = targets, kind, 2, False
                elif proof and not found:
                    choice = [], "", 0, False
                else:
                    unproven = True
        # Rust callers only''')
sub(G, '''            and (
                borrowed
                or self._past_external_base(''', '''            and (
                borrowed
                or unproven
                or self._past_external_base(''')

sub(G, '''        if shadowed and any(
            self.g.nodes[c].get("path") == rel''', '''        sibling = bool(cd.get("local")) and sym.qualname.startswith(f"{head}.")
        if (shadowed or sibling) and any(
            self.g.nodes[c].get("path") == rel''')
