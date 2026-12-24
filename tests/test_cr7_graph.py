"""Round 7: receiver typing cost, call results as declarations, wrappers' own methods."""

from collections import Counter

import pytest

from repo2graph.graph import _CallResolver, build


def _calls(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    g = build(tmp_path, jobs=1)
    return {
        (e["src"].split("::")[-1], e["dst"].split("::")[-1]): e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS"
    }


def test_each_scope_is_scanned_once_per_build(tmp_path, monkeypatch):
    scanned: Counter = Counter()
    class_texts: Counter = Counter()
    scan, class_text = _CallResolver._declarations, _CallResolver._class_text

    def counted_scan(self, rel, text, name, keep, span):
        scanned[rel, text, name] += 1
        return scan(self, rel, text, name, keep, span)

    def counted_class_text(self, cid, name):
        class_texts[cid, name] += 1
        return class_text(self, cid, name)

    monkeypatch.setattr(_CallResolver, "_declarations", counted_scan)
    monkeypatch.setattr(_CallResolver, "_class_text", counted_class_text)
    files = {
        "Store.java": "class Store { int purge() { return 1; } }\n",
        "Big.java": "class Big {\n"
        + "".join(f"  int f{i}() {{\n    return db.purge();\n  }}\n" for i in range(5))
        + "}\n",
    }
    _calls(tmp_path, files)
    assert any(text.count("return db.purge") == 5 for _, text, _ in scanned)
    assert max(scanned.values()) == 1, scanned
    assert max(class_texts.values()) == 1, class_texts

    # A second build in the same process reads the changed field type.
    class_texts.clear()
    big = files["Big.java"].replace(
        "class Big {\n", "class Big {\n  Store db;\n  int purge() { return 2; }\n"
    )
    calls = _calls(tmp_path, {**files, "Big.java": big})
    assert calls["Big.f4", "Store.purge"] == 1.0


def test_a_call_result_does_not_declare_the_variable(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "go.mod": "module v\n",
            "v.go": "package v\ntype Viper struct{}\nfunc New() *Viper { return &Viper{} }\n"
            "func (v *Viper) Set(k string) {}\n",
            "v_test.go": 'package v\nimport "testing"\ntype stringValue string\n'
            "func (s *stringValue) Set(val string) {}\nvar v *Viper\n"
            'func TestSet(t *testing.T) {\n\tv = New()\n\tv.Set("a")\n}\n',
        },
    )
    assert calls["TestSet", "Viper.Set"] == 1.0
    assert ("TestSet", "stringValue.Set") not in calls


def test_a_python_constructor_call_still_declares(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "s.py": "class Store:\n    def purge(self):\n        pass\n",
            "a.py": "from s import Store\n\ndef run():\n    db = Store()\n    db.purge()\n",
        },
    )
    assert calls["run", "Store.purge"] == 1.0


@pytest.mark.parametrize(
    ("name", "source", "caller", "own", "pointee"),
    [
        (
            "a.kt",
            "class Query {{ fun {own}() {{}}\n fun {pointee}() {{}} }}\n"
            "class Svc {{ val q: Lazy<Query> = lazy {{ Query() }}\n"
            " fun run() {{ q.{own}() }}\n fun go() {{ q.{pointee}() }} }}\n",
            "Svc",
            "isInitialized",
            "load",
        ),
        *[
            (
                "a.cpp",
                "class Cache {{ public: void {own}() {{}} void {pointee}() {{}} }};\n"
                "class Svc {{ std::weak_ptr<Cache> weak_; std::shared_ptr<Cache> strong_;\n"
                " void run() {{ weak_.{own}(); }}\n void go() {{ strong_->{pointee}(); }} }};\n",
                "Svc",
                own,
                "load",
            )
            for own in ("expired", "lock", "use_count")
        ],
        *[
            (
                "a.rs",
                "pub struct Config;\nimpl Config {{ pub fn {own}(&self) {{}}\n"
                " pub fn {pointee}(&self) {{}} }}\n"
                "pub struct Svc {{ m: Mutex<Config>, a: Arc<Config> }}\n"
                "impl Svc {{ pub fn run(&self) {{ self.m.{own}(); }}\n"
                " pub fn go(&self) {{ self.a.{pointee}(); }} }}\n",
                "Svc",
                own,
                "load",
            )
            for own in ("into_inner", "get_mut", "is_poisoned")
        ],
    ],
)
def test_a_wrappers_own_method_is_not_the_pointees(tmp_path, name, source, caller, own, pointee):
    calls = _calls(tmp_path, {name: source.format(own=own, pointee=pointee)})
    cls = next(dst.split(".")[0] for src, dst in calls if src == f"{caller}.go")
    assert calls[f"{caller}.go", f"{cls}.{pointee}"] == 1.0
    assert calls.get((f"{caller}.run", f"{cls}.{own}"), 0) < 1.0


def test_rust_method_after_unwrapping_reaches_the_pointee(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "a.rs": "pub struct Config;\nimpl Config { pub fn take(&self) {} }\n"
            "pub struct Svc { m: Mutex<Config> }\n"
            "impl Svc { pub fn run(&self) { self.m.lock().unwrap().take(); } }\n"
        },
    )
    assert calls["Svc.run", "Config.take"] == 1.0
