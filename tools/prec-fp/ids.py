import sys, json, coverage
d = coverage.CoverageData(sys.argv[1]); d.read()
ids = set()
for f in d.measured_files():
    for v in d.contexts_by_lineno(f).values():
        ids.update(c.split("|")[0] for c in v if "::" in c)
json.dump(sorted(ids), open(sys.argv[2], "w"))
print(len(ids), len({i.split("::")[0] for i in ids}))
