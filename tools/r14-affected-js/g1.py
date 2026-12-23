from t import case
import json
G = {"go.mod": "module x\ngo 1.22\n",
 "gin.go": "package x\nfunc Default() int { return setup() }\nfunc setup() int { return 1 }\n",
 "binding/binding.go": "package binding\nfunc Default() int { return 7 }\n",
 "a_test.go": "package x\nimport (\n\t\"testing\"\n\t\"x/binding\"\n)\nfunc TestRouter(t *testing.T){ _ = binding.Default(); Default() }\n",
 "gin_test.go": "package x\nimport \"testing\"\nfunc TestDefault(t *testing.T){ Default() }\n"}
case("go-bare-imported", G, "gin.go", "return 1", "return 2", pkg="{}")
print([(e["src"], e["dst"], e["confidence"], e.get("resolution_kind")) for e in map(json.loads, open("rep/go-bare-imported/.r2g/agent/edges.jsonl")) if e["type"]=="CALLS" and "a_test" in e["src"]])
U = {"go.mod": "module x\ngo 1.22\n", "errors.go": "package x\nimport \"io\"\ntype E struct{ Err error }\nfunc (e E) Error() string { return \"e\" }\nfunc (e E) Unwrap() error { return e.Err }\nvar _ = io.EOF\n",
 "errors_test.go": "package x\nimport (\n\t\"errors\"\n\t\"io\"\n\t\"testing\"\n)\nfunc TestIs(t *testing.T){ if !errors.Is(E{io.EOF}, io.EOF) { t.Fail() } }\n",
 "w_test.go": "package x\nimport \"testing\"\ntype W struct{}\nfunc TestW(t *testing.T){ var w interface{ Unwrap() int }; w.Unwrap() }\n"}
case("go-stdlib-iface", U, "errors.go", "return e.Err", "return nil", pkg="{}")
del U["w_test.go"]
case("go-stdlib-iface-nocaller", U, "errors.go", "return e.Err", "return nil", pkg="{}")
