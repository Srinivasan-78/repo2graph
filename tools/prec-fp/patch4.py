from pathlib import Path
p=Path('exp/repo2graph/graphdiff.py'); s=p.read_text()
def rep(old,new,n=1):
    global s
    assert s.count(old)==n,(old,s.count(old))
    s=s.replace(old,new)
rep('''            hit = rx.search(ln, body.end()) if body else None
''', '''            hit = rx.search(ln, body.end()) if body else None
        if hit and "annotval" in ABL and _in_generic(ln[: hit.start() + 1 + len(hit[0]) - len(hit[0].lstrip("[(,{=: \\t"))]):
            hit = None
''')
rep('ABL: set = set()\n', '''ABL: set = set()


def _in_generic(prefix):
    """An unclosed `name[` before the match: a generic (`dict[str, Cls]`)."""
    stack = []
    for i, ch in enumerate(prefix):
        if ch in "([{":
            stack.append((ch, i))
        elif ch in ")]}" and stack:
            stack.pop()
    return bool(stack) and stack[-1][0] == "[" and stack[-1][1] > 0 and prefix[stack[-1][1] - 1].isalnum()
''')
rep('''                        out.add(str(user))
                        out |= _field_readers(index, walk, str(user), code, ln)''', '''                        fr = _field_readers(index, walk, str(user), code, ln)
                        if not ("fieldonly" in ABL and fr and f.endswith(".py")):
                            out.add(str(user))
                        out |= fr''')
rep('''        kind = (self.index.store.node(nid) or {}).get("kind")
        holder = nid.rpartition(".")[0]''', '''        kind = (self.index.store.node(nid) or {}).get("kind")
        holder = nid.rpartition(".")[0]
        if "owner2" in ABL and kind == "method" and nid not in self.decorated:
            name = nid.rpartition(".")[2]
            node = self.index.store.node(holder) or {}
            bases = _CLASS_BASES_RE.search(str(node.get("signature") or ""))
            named = [b for b in re.split(r"[\\s,]+", bases[1]) if b] if bases else []
            if (
                not (name.startswith("__") and name.endswith("__"))
                and len(named) <= len(self.bases.get(holder, ()))
                and any(e.get("type") == "CALLS" for e in self.reverse_edges.get(nid, ()))
                and not self._is_property(nid)
            ):
                return None''')
rep('''            and not self._called_only_within(nid, holder)''', '''            and ("within" in ABL or not self._called_only_within(nid, holder))''')
rep('''    def _built_at_load(self, cls: str) -> bool:''', '''    def _is_property(self, nid):
        n = self.index.store.node(nid) or {}
        lines = (_source(self.root, self._path_of(nid)) or "").split("\\n")
        i = int(n.get("start_line") or 1) - 2
        head = lines[max(i - 4, 0) : i + 3]
        return any(ln.lstrip().startswith("@") for ln in head) or str(n.get("signature") or "").lstrip().startswith(("get ", "set "))

    def _built_at_load(self, cls: str) -> bool:''')
p.write_text(s)
