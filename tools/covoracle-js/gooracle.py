"""Go oracle: each Test/Fuzz/Example function run alone with coverage.
Usage: python -I gooracle.py REPO WORKDIR units.json hits.tsv   (hits: testfile, phase, unit id)
One `go test -c -cover -coverpkg=./...` binary per package; counts of a run with no test
(package init) are subtracted, so init-only execution does not count."""
import json, os, re, subprocess, sys
from pathlib import Path

repo, work, units_out, hits_out = [Path(a).resolve() for a in sys.argv[1:]]
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
info = json.loads(subprocess.check_output([here / "gofuncs.bin", repo]))
funcs = [dict(id=i, path=f["Path"], name=f["Name"], encl=f["Recv"], method=bool(f["Recv"]), line=f["Line"],
              bytepos=f["Pos"], begin=(f["BeginLine"], f["BeginCol"]), end=(f["End"], f["EndCol"]))
         for i, f in enumerate(info["funcs"])]
units_out.write_text(json.dumps(funcs))
mod = re.search(r"^module (\S+)", (repo / "go.mod").read_text(), re.M)[1]
by_file = {}
for f in funcs:
    by_file.setdefault(f["path"], []).append(f)


def covered(profile):
    counts = {}
    if not profile.exists():
        return None
    for line in profile.read_text().splitlines()[1:]:
        m = re.match(r"(.*):(\d+)\.(\d+),(\d+)\.(\d+) \d+ (\d+)$", line)
        rel = m[1][len(mod) + 1:]
        start = (int(m[2]), int(m[3]))
        for f in by_file.get(rel, ()):
            if tuple(f["begin"]) <= start <= tuple(f["end"]):
                counts[(f["id"], start)] = max(counts.get((f["id"], start), 0), int(m[6]))
    return counts


pkgs = {}
for t in info["tests"]:
    pkgs.setdefault(os.path.dirname(t["Path"]), []).append(t)
out, fails = [], []
for pkg, tests in sorted(pkgs.items()):
    binary = work / (pkg.replace("/", "_") or "root")
    r = subprocess.run(["nice", "-n", "10", "go", "test", "-c", "-p", "2", "-cover", "-covermode=count", "-coverpkg=./...",
                        "-o", str(binary), "./" + pkg], cwd=repo, capture_output=True, text=True, timeout=900)
    if not binary.exists():
        print("no binary", pkg, r.stderr[-600:]); continue

    def run(pattern):
        prof = work / "c.out"; prof.unlink(missing_ok=True)
        try:
            p = subprocess.run([str(binary), "-test.run", pattern, "-test.coverprofile", str(prof), "-test.timeout", "60s"],
                               cwd=repo / pkg, capture_output=True, timeout=90)
            if p.returncode:
                fails.append((pkg, pattern))
        except subprocess.TimeoutExpired:
            fails.append((pkg, pattern))
        return covered(prof)

    base = run("^$") or {}
    for t in tests:
        got = run("^" + t["Name"] + "$")
        if got is None:
            continue
        ran = {k[0] for k, n in got.items() if n > base.get(k, 0)}
        out += [f"{t['Path']}\trun\t{i}\n" for i in sorted(ran)]
hits_out.write_text("".join(out))
print(len(funcs), "functions", len(info["tests"]), "tests", len(out), "hits; failed runs:", len(fails), fails[:5])
