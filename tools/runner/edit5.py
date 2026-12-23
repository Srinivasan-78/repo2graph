def edit(p, pairs):
    s = open(p).read()
    for a, b in pairs:
        assert a in s, a[:70]
        s = s.replace(a, b, 1)
    open(p, "w").write(s)

edit("tests/test_cr14_runner.py", [
    ('from pathlib import Path\n', ''),
    ('''    selected, flagged = _run(checkout, tmp_path / "ctl", _script(COMMAND[runner]), EDITED[lang])
    assert HIDDEN[lang] not in selected and not flagged''', '''    selected, reasons = _run(checkout, tmp_path / "ctl", _script(COMMAND[runner]), EDITED[lang])
    assert HIDDEN[lang] not in selected and "could not be" not in reasons'''),
])
s = open("repo2graph/runner_config.py").read()
i = s.index("    yield from _inherited_configs(files, root)")
s = s.replace("    yield from _inherited_configs(files, root)", "    for path, _ in _inherited_configs(files, root):\n        yield path")
s = s.replace("def _inherited_configs(files: list[str], root: Any) -> Iterator[str]:", "def _inherited_configs(files: list[str], root: Any) -> Iterator[tuple[str, list[str]]]:")
s = s.replace('''    """The repo files jest configs name as a `preset` or a project."""''', '''    """(file, folders its patterns apply to) for each repo file a jest config names as a
    `preset` (which reads them from the config's own `rootDir`) or as a project."""''')
s = s.replace('''                        yield found[0]
                        break''', '''                        own = [posixpath.dirname(found[0])]
                        yield found[0], config.bases if key == "preset" else own
                        break''')
s = s.replace('''def _config_patterns(
    runner: str, rel: str, root: Any, files: list[str]
) -> tuple[set[str], bool]:''', '''def _config_patterns(
    runner: str, rel: str, root: Any, files: list[str], inherited: list[str] | None = None
) -> tuple[set[str], bool]:''')
s = s.replace('''    bases = config.bases if config else [folder]
    for key''', '''    bases = inherited or (config.bases if config else [folder])
    for key''')
s = s.replace('''    for rel in _inherited_configs(files, root):
        matched, unread = _config_patterns("jest", rel, root, files)''', '''    for rel, bases in _inherited_configs(files, root):
        matched, unread = _config_patterns("jest", rel, root, files, bases)''')
open("repo2graph/runner_config.py", "w").write(s)
