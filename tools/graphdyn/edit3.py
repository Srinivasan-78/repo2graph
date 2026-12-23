def sub(path, old, new, n=1):
    s=open(path).read(); assert s.count(old)==n,(old,s.count(old)); open(path,"w").write(s.replace(old,new))
I="repo2graph/imports.py"; G="repo2graph/graph.py"
sub(I,'".d.ts", ".vue", ".svelte")\n\n\ndef js_alias','".d.ts", ".vue", ".svelte", ".mts", ".cts", ".cjs")\n\n\ndef js_alias')
sub(I,'for js in (".js", ".jsx", ".mjs", ".cjs"):\n        if base.endswith','for js in (".js", ".jsx", ".mjs", ".cjs"):\n        if base.endswith')
sub(I,'def imported(self, rel: str, sym: Symbol, name: str)','def imported(self, rel: str, sym: Symbol | None, name: str)')
sub(I,'        imports = self.own_imports(rel, sym, name)\n','        own = self.own_imports(rel, sym, name) if sym is not None else []\n        imports = own\n')
sub(I,'''            if pf.lang == "python":
                return None
            missing''','''            if pf.lang == "python":
                # `def f(): from ext import Base`: that package's, not the module's `Base`.
                gone = own and all(
                    not d.module.startswith(".") and self._is_outside(d.module) for d in own
                )
                return ([], True) if gone else None
            missing''')

# graph
sub(G,'''            self.external_names,
        )
''','''            self.external_names,
            _package_names(Path(g.root), file_index),
        )
        self._js_member_memo: dict[str, bool] = {}
        self._shell_groups: dict[str, set[str]] | None = None
''')
sub(G,'''            if self.g.nodes[c].get("kind") == "function"
            and self._nested_in_function(c)
            and not (self.g.nodes[c].get("path") == rel and self._in_scope(sym, [c]))
        }''','''            if self.g.nodes[c].get("kind") == "function"
            and self._nested_in_function(c)
            and not (self.g.nodes[c].get("path") == rel and self._in_scope(sym, [c]))
        }
        if self.parsed[rel].lang in _JS_LANGS:
            hidden |= {c for c in cands if self._js_member(c)}''')
sub(G,'''    def _out_of_scope(''','''    def _js_member(self, nid: str) -> bool:
        """An object literal's or a class's method, or `inst.f = function`: a property, never
        what a bare `f()` or `import {f}` names."""
        if nid not in self._js_member_memo:
            node = self.g.nodes[nid]
            found = node.get("kind") == "method" and node.get("lang") in _JS_LANGS
            name, qualname = str(node.get("name") or ""), str(node.get("qualname") or "")
            if not found and node.get("lang") in _JS_LANGS and qualname.endswith(f".{name}"):
                lines = (self._file_text(str(node.get("path") or "")) or "").split("\\n")
                start = int(node.get("start_line") or 0)
                line = lines[start - 1] if 0 < start <= len(lines) else ""
                n = re.escape(name)
                found = (
                    re.search(rf"\\.{n}\\s*=(?!=)", line) is not None
                    # `const f = o.f = function`, `function f`, `window.f =`: bare names too.
                    and not re.search(rf"\\b(?:const|let|var|function\\s*\\*?)\\s*{n}(?![\\w$])", line)
                    and qualname.partition(".")[0] not in ("window", "globalThis", "self", "global")
                )
            self._js_member_memo[nid] = found
        return self._js_member_memo[nid]

    def _value_owners(
        self, rel: str, sym: Symbol, sites: Sequence[Record], cands: list[str]
    ) -> tuple[set[str], bool]:
        """(candidates that are members of a namesake of an imported value, whether such a
        name may or may not be that class). `Client = make()` elsewhere, imported here:
        `Client.send()` is no call of some other `class Client`."""
        if self.parsed[rel].lang not in BINDING_LANGS:
            return set(), False
        roots: set[str] = set()
        for cd in sites:
            if cd.get("receiver") != "other":
                return set(), False
            head = str(cd.get("receiver_head") or "").strip("()! ")
            if m := re.match(r"(?:new\\s+)?([A-Za-z_$][\\w$]*)", head):
                roots.add(m[1])
            roots.add(str(cd.get("receiver_type") or "").partition(":")[2].partition(".")[0])
        excluded: set[str] = set()
        unsure = False
        for root in roots - {""}:
            owned = {
                c
                for c in cands
                if _owner_name(self.g.nodes[c]) == root and self.g.nodes[c].get("path") != rel
            }
            if owned and (reach := self.receivers.imported(rel, sym, root)) is not None:
                if reach[0]:
                    continue
                if reach[1]:
                    excluded |= owned
                else:
                    unsure = True
        return excluded, unsure

    def _property_guess(
        self, rel: str, callee: str, chosen: list[str], sites: Sequence[Record]
    ) -> bool:
        """`this.f()` reaching another file's `obj.f = function`: only a guess when this file
        does not import that one, or keeps data of its own in `this.f`."""
        if (
            self.parsed[rel].lang not in _JS_LANGS
            or not sites
            or not all(cd.get("receiver") == "self" for cd in sites)
        ):
            return False
        others = [
            c
            for c in chosen
            if self.g.nodes[c].get("path") != rel
            and self.g.nodes[c].get("kind") == "function"
            and self._js_member(c)
        ]
        if not others:
            return False
        data = re.search(
            rf"\\bthis\\.{re.escape(callee)}\\s*=(?!=)(?!\\s*(?:async\\s+)?(?:function\\b|\\([^()]*\\)\\s*=>))",
            self._file_text(rel) or "",
        )
        imported = self.imported_files.get(rel, set())
        return bool(data) or any(self.g.nodes[c].get("path") not in imported for c in others)

    def _shell_group(self, rel: str) -> set[str]:
        """The scripts joined to `rel` by `source`, either way round."""
        if self._shell_groups is None:
            near: dict[str, set[str]] = defaultdict(set)
            for src, targets in self.imported_files.items():
                for dst in targets:
                    near[src].add(dst)
                    near[dst].add(src)
            self._shell_groups = {}
            for start in near:
                if start in self._shell_groups:
                    continue
                group, todo = {start}, [start]
                while todo:
                    for other in near[todo.pop()] - group:
                        group.add(other)
                        todo.append(other)
                self._shell_groups.update(dict.fromkeys(group, group))
        return self._shell_groups.get(rel, {rel})

    def _out_of_scope(''')

# choose
sub(G,'''        excluded |= hidden
        recurse_ok = recurse_ok and sid not in hidden
        all_cands''','''        excluded |= hidden
        recurse_ok = recurse_ok and sid not in hidden
        excluded |= self._value_owners(rel, sym, sites, all_cands)[0]
        all_cands''')

# decide
sub(G,'''        sites = facts.details.get(callee, [])
        # `from .mod''','''        sites = facts.details.get(callee, [])
        lang = getattr(self.parsed.get(rel), "lang", None)
        if lang == "lua":
            all_cands, choice, unproven = self._lua_choice(rel, sym, callee, sites, all_cands)
        elif self._value_owners(rel, sym, sites, all_cands)[1]:
            unproven = True
        # `from .mod''')
sub(G,'''        chosen, res_kind, scope_dist, uncertain_base = choice
        borrowed = False''','''        chosen, res_kind, scope_dist, uncertain_base = choice
        if self._property_guess(rel, callee, chosen, sites):
            unproven = True
        if lang == "bash" and chosen:
            group = self._shell_group(rel)
            if not any(self.g.nodes[c].get("path") in group for c in chosen):
                # A script nothing sources: `git`, `test` there are the commands.
                if callee in _SHELL_COMMANDS:
                    chosen = []
                unproven = True
        borrowed = False''')
sub(G,'''        if getattr(self.parsed.get(rel), "lang", None) == "lua":
            chosen = self._lua_reachable(''','''        if lang == "lua" and res_kind != "imported_symbol":
            chosen = self._lua_reachable(''')

# lua
sub(G,'''    def _lua_reachable(''','''    @cached_property
    def _lua_modules(self) -> list[str]:
        return [rel for rel, pf in self.parsed.items() if pf.lang == "lua"]

    def _lua_module(self, spec: str) -> str | None:
        stem = spec.replace(".", "/")
        ends = (f"{stem}.lua", f"{stem}/init.lua")
        found = [p for p in self._lua_modules if p in ends or p.endswith(tuple(f"/{e}" for e in ends))]
        return found[0] if len(found) == 1 else None

    def _lua_exports(self, module: str, name: str) -> list[str]:
        """What `require` of `module` calls `name`: `function M.name`, `M.name = f` or
        `return { name = f }`; with no name, the function the module returns."""
        text = self._file_text(module) or ""
        returned = re.findall(r"^return[ \\t]+(\\w+)[ \\t]*$", text, re.M)
        table = returned[-1] if returned else ""
        if not name:
            wanted = {table}
        else:
            n = re.escape(name)
            wanted = {f"{table}.{name}", f"{table}:{name}"} if table else set()
            if table:
                wanted |= set(
                    re.findall(rf"^{re.escape(table)}\\.{n}[ \\t]*=[ \\t]*(\\w+)[ \\t]*$", text, re.M)
                )
            for body in re.findall(r"^return[ \\t]*\\{([^{}]*)\\}", text, re.M):
                wanted |= set(re.findall(rf"(?<![\\w.]){n}[ \\t]*=[ \\t]*(\\w+)", body))
        return [
            f"sym:{module}::{symbol_key(s)}"
            for s in self.parsed[module].symbols
            if s.qualname in wanted and f"sym:{module}::{symbol_key(s)}" in self.g.nodes
        ]

    def _lua_is_local(self, nid: str) -> bool:
        node = self.g.nodes[nid]
        lines = (self._file_text(str(node.get("path") or "")) or "").split("\\n")
        start = int(node.get("start_line") or 0)
        return 0 < start <= len(lines) and lines[start - 1].lstrip().startswith("local ")

    def _lua_choice(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], cands: list[str]
    ) -> tuple[list[str], tuple[list[str], str, int, bool] | None, bool]:
        """(candidates, the choice if the file's own text settles it, whether what is left is
        only a guess) for a Lua call: locals are the file's own, `require` names a file."""
        text = self._file_text(rel) or ""
        lines = text.split("\\n")
        tables = {str(cd.get("lua_table") or "") for cd in sites}
        head = tables.pop() if len(tables) == 1 else ""
        name = callee.rpartition(":")[2]
        requires = {
            m[1]: (m[2], m[3] or "")
            for m in re.finditer(
                r"""^[ \\t]*local[ \\t]+(\\w+)[ \\t]*=[ \\t]*require[ \\t]*\\(?[ \\t]*['"]([\\w./-]+)['"]"""
                r"""[ \\t]*\\)?(?:\\.(\\w+))?""",
                text,
                re.M,
            )
        }
        params = re.search(
            r"function\\b[^(\\n]*\\(([^)\\n]*)\\)", "\\n".join(lines[sym.start_line - 1 : sym.start_line])
        )
        parameters = set(re.findall(r"\\w+", params[1])) if params else set()
        # A local function is its file's alone.
        cands = [
            c for c in cands if self.g.nodes[c].get("path") == rel or not self._lua_is_local(c)
        ]
        word = head or callee
        if word in parameters:
            # A parameter is whatever was passed in.
            return cands, None if head else ([], "", 0, False), bool(head)
        if word in requires and requires[word][1] == "" or (not head and word in requires):
            spec, attr = requires[word]
            module = self._lua_module(spec)
            if module is None:
                return cands, ([], "", 0, False), False  # a module from outside
            if found := self._lua_exports(module, name if head else attr):
                return cands, (found, "imported_symbol", 2, False), False
            return [c for c in cands if self.g.nodes[c].get("path") == module], None, True
        here = self.by_name_path
        if head:
            own = [
                c for q in (f"{head}.{name}", f"{head}:{name}") for c in here.get((q, rel), ())
            ]
            if own:
                return cands, (own, "same_file", 1, False), False
            # `M.go()` is no call of a global `go`, short of proof.
            tableless = any(
                self.g.nodes[c].get("qualname") == self.g.nodes[c].get("name") for c in cands
            )
            return cands, None, head != "_G" and tableless
        if not here.get((callee, rel)) and re.search(
            rf"^[ \\t]*local[ \\t]+{re.escape(callee)}[ \\t]*=", text, re.M
        ):
            return cands, ([], "", 0, False), False  # `local log = ngx.log`
        return cands, None, False

    def _lua_reachable(''')

# bases
sub(G,'''        # `urllib.request.Request` names the package's class, never a repo `Request`.''','''        # `Base = declarative_base()` elsewhere, imported here: no other file's `Base`.
        if (
            (pf := self.parsed.get(rel)) is not None
            and pf.lang in BINDING_LANGS
            and (simple := re.split(r"[\\[<(]", base)[0].strip()).isidentifier()
            and self.receivers.imported(rel, None, simple) == ([], True)
        ):
            return [], base_cands
        # `urllib.request.Request` names the package's class, never a repo `Request`.''')
sub(G,'''            matched_base, base_cands = self.match_bases(rel, base, sym.parent, exclude_sid=sid)''','''            reach = None
            if (simple := re.split(r"[\\[<(]", base)[0].strip()).isidentifier():
                reach = self.receivers.imported(rel, sym, simple)
            if reach == ([], True):
                self.g.stats["unresolved_bases"] += 1
                continue
            guess = reach is not None and not reach[0]
            matched_base, base_cands = self.match_bases(rel, base, sym.parent, exclude_sid=sid)''')
sub(G,'''                    confidence=round(1.0 / len(matched_base), 3) if len(matched_base) > 1 else 1.0,
                    ambiguous=len(matched_base) > 1,''','''                    confidence=round((0.5 if guess else 1.0) / len(matched_base), 3),
                    ambiguous=guess or len(matched_base) > 1,''')

# ruby super in a module
sub(G,'''        found, _ = self._resolve_super_sites(rel, sym, cls_id, cd["name"], [cd])
        return Verdict''','''        if self.g.nodes.get(cls_id, {}).get("kind") == "module":
            found = self._ruby_mixed_super(cls_id, cd["name"])
        else:
            found, _ = self._resolve_super_sites(rel, sym, cls_id, cd["name"], [cd])
        return Verdict''')
sub(G,'''    @staticmethod
    def _merge_evidence(''','''    def _ruby_mixed_super(self, module_id: str, callee: str) -> list[str]:
        """`super` in a module runs what comes after it in each includer: another module or
        the superclass, or for a `prepend` the class's own method."""
        found: dict[str, None] = {}
        for cls_id, (crel, bases) in sorted(self.class_bases.items()):
            if not any(module_id in self.match_bases(crel, b, exclude_sid=cls_id)[0] for b in bases):
                continue
            text = self._file_text(crel) or ""
            name = re.escape(str(self.g.nodes[module_id].get("name") or ""))
            if re.search(rf"\\bprepend[ \\t(]+(?:[\\w:]*::)?{name}\\b", text):
                found.update(dict.fromkeys(self._scope_methods(cls_id, callee)))
            for base in bases:
                for bid in self.match_bases(crel, base, exclude_sid=cls_id)[0]:
                    if bid != module_id:
                        found.update(
                            dict.fromkeys(
                                self._scope_methods(bid, callee)
                                or self._base_methods_with_uncertainty(bid, callee)[0]
                            )
                        )
        return list(found)

    @staticmethod
    def _merge_evidence(''')

sub(G,'''_LOCAL_CALL_LANGS = ''','''# Shell names that are the system's unless a sourced script redefines them.
_SHELL_COMMANDS = frozenset(
    "apt awk basename cat cd chmod chown cp curl cut date diff dirname docker echo env exec "
    "exit export find git grep gzip head install kill kubectl ln ls make mkdir mktemp mv node "
    "npm pip printf ps pwd python python3 read rm rmdir sed sleep sort ssh stat sudo tail tar "
    "tee test touch tr trap uname uniq wait wc wget which xargs".split()
)
_LOCAL_CALL_LANGS = ''')

# JS: keep the specifier of a long import
P="repo2graph/parse.py"
sub(P,'''            imports.append(raw[: 4000 if lang == "rust" else 300])''','''            # A JS/TS `from '...'` comes after the names, however many.
            imports.append(raw[: {"rust": 4000, "javascript": 20000, "typescript": 20000, "tsx": 20000}.get(lang, 300)])''')
