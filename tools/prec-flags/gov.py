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
