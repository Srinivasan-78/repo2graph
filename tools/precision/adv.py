"""CPU time of the new regexes at n and 4n."""
import time, re
from repo2graph import graphdiff as g, parse as p, runner_config as r
def cpu(f):
    t=time.process_time(); 
    for _ in range(3): f()
    return (time.process_time()-t)/3
cases = {
 "attr spaces": (p.JS_ATTRIBUTES_RE, lambda n: "with {}" + " "*n + "x"),
 "attr unclosed": (p.JS_ATTRIBUTES_RE, lambda n: "with {" *n),
 "attr semis": (p.JS_ATTRIBUTES_RE, lambda n: "with{};"+ "\n"*n + "x"),
 "testcall chain": (r._JS_TEST_CALL_RE, lambda n: "it."*n),
 "testcall spaces": (r._JS_TEST_CALL_RE, lambda n: "it"+" "*n),
 "coverage": (re.compile(r"coverage\s*:\s*\{[^{}]*\}"), lambda n: "coverage:{"*n),
 "coverage sp": (re.compile(r"coverage\s*:\s*\{[^{}]*\}"), lambda n: "coverage"+" "*n),
 "rootdir": (re.compile(r"\b(?:root|dir)\b['\"]?\s*:"), lambda n: "root "*n),
 "godecl": (g._GO_DECLARES_RE, lambda n: "func"+" "*n+"x"),
 "godecl paren": (g._GO_DECLARES_RE, lambda n: "func ("+"("*n),
 "js_bound sp": (g._JS_BOUND_RE, lambda n: "import"+" "*n),
 "js_bound words": (g._JS_BOUND_RE, lambda n: "import "*n),
 "js_bound req": (g._JS_BOUND_RE, lambda n: "const {"*n),
 "js_out long": (g._JS_OUT_RE, lambda n: "export default "+"a"*n),
 "js_out braces": (g._JS_OUT_RE, lambda n: "export {"*n),
 "js_out objs": (g._JS_OUT_RE, lambda n: "exports."+"a"*n),
}
n = 4000
for name,(rx,mk) in cases.items():
    a=cpu(lambda: rx.findall(mk(n)) if rx is not g._GO_DECLARES_RE else rx.match(mk(n)))
    b=cpu(lambda: rx.findall(mk(4*n)) if rx is not g._GO_DECLARES_RE else rx.match(mk(4*n)))
    print(f"{name:18} {a:.4f} {b:.4f} x{b/max(a,1e-6):.1f}")
for name,(rx,mk) in {"spec imports":(g._JS_SPECIFIER_RE, lambda n:"import "*n), "spec space":(g._JS_SPECIFIER_RE, lambda n:"require"+" "*n), "spec from":(g._JS_SPECIFIER_RE, lambda n:"import from '"*n)}.items():
    a=cpu(lambda: rx.findall(mk(n))); b=cpu(lambda: rx.findall(mk(4*n))); print(f"{name:18} {a:.4f} {b:.4f} x{b/max(a,1e-6):.1f}")
