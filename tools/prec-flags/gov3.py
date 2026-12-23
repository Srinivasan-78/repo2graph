"""hops + go_uncalled flags only a function that can have a hidden user."""
import re
STD = set("String Error Unwrap Is As Len Less Swap ServeHTTP Read Write Close Open Seek ReadFrom WriteTo WriteString Flush Hijack Push CloseNotify MarshalJSON UnmarshalJSON MarshalText UnmarshalText MarshalXML UnmarshalXML MarshalYAML UnmarshalYAML Format GoString Scan Value Set Type Handle Enabled Next Visit Stat ReadDir Name Size Mode ModTime IsDir Sys Timeout Temporary Deadline Done Err".split())
def apply(gd, last):
    gd.find_affected_tests.__kwdefaults__["max_hops"] = 100
    orig_reasons = gd._uncalled_reasons
    def reasons(index, walk):
        root = walk.root
        files = sorted({str(n.get("path")) for n in index.nodes.values() if str(n.get("path", "")).endswith(".go")})
        srcs = []
        for f in files:
            s = gd._source(root, f) or ""
            s = re.sub(r"//[^\n]*|/\*.*?\*/", "", s, flags=re.S)
            s = re.sub(r'"(?:\\.|[^"\\\n])*"|`[^`]*`', '""', s)
            srcs.append(s)
        text = "\n".join(srcs)
        ifaces = set()
        for m in re.finditer(r"\binterface\s*\{(.*?)^\s*\}", text, re.S | re.M):
            ifaces |= set(re.findall(r"(?m)^\s*(\w+)\(", m[1]))
        def hidden(nid):
            n = index.store.node(nid) or {}
            name = str(n.get("name") or "")
            if n.get("kind") == "method" and name in STD | ifaces:
                return True
            # a mention that is neither a call nor the declaration
            return re.search(rf"(?<!\bfunc )\b{re.escape(name)}\b(?!\s*[\(\w])", text) is not None
        real = gd._uncalled_go_functions
        allu = real(walk)
        keep = [n for n in allu if hidden(n)]
        walk.tests.update(gd._go_tests_naming(index, allu))
        gd._uncalled_go_functions = lambda w: keep
        try:
            return orig_reasons(index, walk)
        finally:
            gd._uncalled_go_functions = real
    gd._uncalled_reasons = reasons

    real_init = gd._go_init_tests
    def init_tests(index, walk, spans):
        root = walk.root
        syms = [n for n in index.nodes.values() if n.get("type") == "symbol" and str(n.get("path","")).endswith(".go")]
        files = sorted({str(n["path"]) for n in syms})
        text = "\n".join(gd._source(root, f) or "" for f in files)
        ifaces = set()
        for m in re.finditer(r"\binterface\s*\{(.*?)^\s*\}", text, re.S | re.M):
            ifaces |= set(re.findall(r"(?m)^\s*(\w+)\(", m[1]))
        seeds = set()
        for n in syms:
            if n.get("kind") != "method" or str(n.get("name")) not in STD | ifaces:
                continue
            if not any(a <= n["end_line"] and n["start_line"] <= b for a, b in spans.get(n["path"], ())):
                continue
            t = str(n.get("qualname","")).rpartition(".")[0]
            rx = re.compile(rf"(?<![\w\]]){re.escape(t)}\s*\{{|\bnew\(\s*{re.escape(t)}\s*\)|\b{re.escape(t)}\(")
            pkg = str(n["path"]).rpartition("/")[0]
            for o in syms:
                if o.get("kind") in ("function","method"):
                    body = "".join((gd._source(root, o["path"]) or "").splitlines(True)[o["start_line"]-1:o["end_line"]])
                    other = str(o["path"]).rpartition("/")[0] != pkg
                    if (re.search(rf"\b{re.escape(pkg.rpartition('/')[2])}\.{re.escape(t)}\s*\{{", body) if other else rx.search(body)):
                        seeds.add(o["id"])
        # uncalled edited Go functions: walk from whoever mentions them (value or `{{.Name}}`)
        funcs = [o for o in syms if o.get("kind") in ("function", "method")]
        def mentioning(rx):
            out, consts = set(), set()
            for f in files:
                if f.endswith("_test.go"):
                    continue
                lines = (gd._source(root, f) or "").splitlines()
                top = None
                for i, ln in enumerate(lines, 1):
                    m = re.match(r"(?:const|var)\s+(\w+)", ln)
                    if m: top = m[1]
                    elif ln.startswith(("func", "type", ")")): top = None
                    code = re.sub(r"//.*", "", ln)
                    if rx.search(code):
                        enc = [o for o in funcs if o["path"] == f and o["start_line"] <= i <= o["end_line"]]
                        if enc: out |= {o["id"] for o in enc}
                        elif top: consts.add(top)
            return out, consts
        for n in syms:
            if n.get("kind") not in ("function", "method") or not any(a <= n["end_line"] and n["start_line"] <= b for a, b in spans.get(n["path"], ())):
                continue
            if any(e.get("type") in gd._CALLER_EDGES for e in walk.reverse_edges.get(n["id"], ())):
                continue
            name = re.escape(str(n["name"]))
            o, consts = mentioning(re.compile(rf"(?<!\bfunc )\b{name}\b(?!\s*[\(\w])|\{{\{{[^}}]*\.{name}\b"))
            seeds |= o - {n["id"]}
            for c in consts:
                seeds |= mentioning(re.compile(rf"^(?!(?:const|var)\s).*\b{c}\b"))[0]
        new = seeds - walk.visited
        for s in new:
            if walk._test_like(walk._path_of(s)):
                walk.record_test_path(walk._path_of(s))
        walk.run(new, 100)
        for s in seeds:
            walk.note(s) if walk._test_like(walk._path_of(s)) else None
        return real_init(index, walk, spans)
    gd._go_init_tests = init_tests
