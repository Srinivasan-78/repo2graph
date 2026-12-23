from t import case
import json
G = {"go.mod": "module x\ngo 1.22\n", "a/new.go": "package a\nfunc New() int { return 1 }\n",
 "a/run.go": "package a\nimport \"x/b\"\nfunc Run() int { b.Init(); return New() }\n", "b/b.go": "package b\nfunc New() int { return 7 }\nfunc Init() {}\n",
 "a/run_test.go": "package a\nimport \"testing\"\nfunc TestRun(t *testing.T){ Run() }\n"}
case("go-new", G, "a/new.go", "return 1", "return 2", pkg="{}")
print([(e["src"], e["dst"], e["confidence"], e.get("resolution_kind")) for e in map(json.loads, open("rep/go-new/.r2g/agent/edges.jsonl")) if e["type"]=="CALLS" and "run.go" in e["src"]])
G["a/direct_test.go"] = "package a\nimport \"testing\"\nfunc TestNew(t *testing.T){ New() }\n"
case("go-new-silent", G, "a/new.go", "return 1", "return 2", pkg="{}")
