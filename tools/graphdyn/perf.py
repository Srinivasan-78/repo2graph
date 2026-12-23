import sys, tempfile, time, pathlib
from repo2graph.graph import build
def run(kind, n):
    d = pathlib.Path(tempfile.mkdtemp())
    for i in range(n):
        if kind == "namesake":   # many same-named methods, each file calls on an unknown value
            (d / f"m{i}.js").write_text(f"export class K{i} {{ get() {{}} }}\nexport function get() {{}}\nexport function run{i}(x) {{ return x.get(); }}\n")
        elif kind == "lua":
            (d / f"m{i}.lua").write_text(f"local M = {{}}\nfunction M.f{i}() end\nreturn M\n")
        elif kind == "members":
            (d / f"m{i}.js").write_text(f"const u{i} = require('./u');\nconst {{ up: a{i} }} = u{i};\nfunction run{i}() {{ a{i}(); }}\n")
    if kind == "lua":
        (d / "main.lua").write_text("local m = require('m0')\n" + "".join(f"local function r{i}() m.f0() end\n" for i in range(n)))
    if kind == "onefile":
        (d / "u.js").write_text("exports.up = function () {};\n")
        (d / "a.js").write_text("const u = require('./u');\n" + "".join(f"const {{ up: a{i} }} = u;\n" for i in range(n * 5)))
    t = time.process_time(); build(d, jobs=1); return time.process_time() - t
for kind in ("namesake", "lua", "members", "onefile"):
    a, b = run(kind, 100), run(kind, 400)
    print(kind, round(a, 2), round(b, 2), "ratio", round(b / max(a, 0.01), 1))
