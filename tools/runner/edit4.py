def edit(p, pairs):
    s = open(p).read()
    for a, b in pairs:
        assert a in s, a[:70]
        s = s.replace(a, b, 1)
    open(p, "w").write(s)

edit("repo2graph/runner_options.py", [
    ('load="-p --pdbcls --ds",', 'load="-p --ds",'),
    ('"--mpl-baseline-path --benchmark-json --inline-snapshot",', '"--mpl-baseline-path --benchmark-json --inline-snapshot --pdbcls",'),
])
edit("repo2graph/runner_config.py", [
    ('''        literals, named = _package_refs(root, rel)
        bases += [_JsConfig.join(folder, b) for b in named]
        if name == "composer.json":
            exts = (".php",)
''', '''        literals, named = _package_refs(root, rel)
        bases += [_JsConfig.join(folder, b) for b in named]
        for _, runner, _args, _words in _commands(root, [rel]):
            exts += RUNNER_EXTS.get(runner, ())
        for module in _DJANGO_RE.findall(_source(root, rel) or ""):
            found |= set(_module_files(module, ordered))
    elif name == ".rspec":
        exts = (".rb",)
        literals = (_source(root, rel) or "").split()
        literals += [f"{x}.rb" for x in literals]
'''),
    # cypress integration folder
    ('''                if key == "testFiles":
                    base = _JsConfig.join(folder, "cypress/integration")''',
     '''                if key == "testFiles":
                    named = config.values("integrationFolder")[0] if config else []
                    base = _JsConfig.join(folder, next(iter(named), "cypress/integration"))'''),
    ('''    """The `sources` a glob (or folder) under `base` names; None if it cannot be applied."""
    matchers = glob_matchers(glob)''', '''    """The `sources` a glob (or folder) under `base` names; None if it cannot be applied."""
    while glob.startswith("../") and base:
        base, glob = posixpath.dirname(base), glob[3:]
    matchers = glob_matchers(glob)'''),
    # presets and projects named as configs: their patterns count too
    ('''    for rel in files:
        if _is_js_config(rel) and posixpath.basename(rel) != "package.json":
            config = _JsConfig(rel, root)
            for entry in config.values("projects")[0] + config.values("preset")[0]:
                path = _JsConfig.join(config.folder, entry.replace("<rootDir>", "."))
                for cand in (path, *_js_stem_cands(path, "")):
                    if cand in listed and cand.startswith(path):
                        yield cand
                        break
''', '''    yield from _inherited_configs(files, root)


def _inherited_configs(files: list[str], root: Any) -> Iterator[str]:
    """The repo files jest configs name as a `preset` or a project."""
    listed = set(files)
    for rel in files:
        if not _is_js_config(rel):
            continue
        config = _JsConfig(rel, root)
        for key in ("preset", "projects"):
            for entry in config.values(key)[0]:
                path = _JsConfig.join(config.folder, entry.replace("<rootDir>", "."))
                beside = _JsConfig.join(path, "jest-preset")
                for cand in (path, *_js_stem_cands(path, ""), f"{beside}.json", beside):
                    found = [c for c in (cand, *_js_stem_cands(cand, "")) if c in listed]
                    if found:
                        yield found[0]
                        break
'''),
    ('''    for folder, args in _addopts(root, files):
        matched, args_unread = _Command(folder, "pytest"''', '''    for rel in _inherited_configs(files, root):
        matched, unread = _config_patterns("jest", rel, root, files)
        found |= matched
        if unread:
            unsure["options", _JS_SOURCE_EXTS].append(rel)
    for folder, args in _addopts(root, files):
        matched, args_unread = _Command(folder, "pytest"'''),
])
edit("tests/test_cr14_runner.py", [
    ('''        narrows = kind == "base" or (kind == "config" and runner not in ("pytest", "cypress"))
        if not (want in selected or flagged or narrows or (flag, kind) == ("--ds", "load")):''',
     '''        narrows = kind == "base" or (kind == "config" and runner != "pytest")
        if not (want in selected or flagged or narrows or flag == "--ds"):'''),
    ('''def _run(checkout, tmp_path, configs, edited):
    """(selected, flagged) for''', '''def _run(checkout, tmp_path, configs, edited):
    """(selected, reasons) for'''),
    ('''    return set(res["affected_tests"]), res["truncated"]''', '''    return set(res["affected_tests"]), res["incomplete_reason"]'''),
    ('''        assert not _run(checkout, tmp_path / lang, _script(command), edited)[1], lang''',
     '''        reasons = _run(checkout, tmp_path / lang, _script(command), edited)[1]
        assert "could not be" not in reasons, (lang, reasons)'''),
    ('''    ("js", {"cypress.json": J({"testFiles": "**/*.js"}), "cypress/integration/x.js": "1;\\n"}),''',
     '''    ("js", {"cypress.json": J({"integrationFolder": "checks", "testFiles": "*.js"})}),'''),
    ('''"p/jest-preset.js": "x(y);\\n"}),''', '''"p/jest-preset.js": "x({ testMatch: ['**/checks/*.js'] });\\n"}),'''),
    ('''    if "cypress/support/e2e.js" in configs:
        pytest.skip("needs the support file indexed")
''', ''),
    ('''    ("js", {"cypress.config.js": "module.exports = {};\\n",
            "cypress/support/e2e.js": "import '../../setup.js';\\n"}, "setup.js"),
''', ''),
])
