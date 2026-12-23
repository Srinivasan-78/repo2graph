"""What a file's redaction finds must not rename the code that spells the same word."""

from __future__ import annotations

from repo2graph.parse import parse_source

# built at runtime, so no token literal is in this file
S = "getRecord" + "2Value"
M = "pkg/thing-v2" + "-Ab9x"


def _parse(code: str, lang: str):
    return parse_source(code.encode(), lang, redact=True)


def test_secret_spelled_like_a_function_keeps_the_symbol_and_its_calls() -> None:
    p = _parse(f'password = "{S}"\n\ndef {S}():\n    pass\n\ndef run():\n    {S}()\n', "python")
    assert S in [s.name for s in p.symbols]
    assert S in next(s for s in p.symbols if s.name == "run").calls


def test_secret_inside_a_longer_name_does_not_rename_it() -> None:
    p = _parse(f'password = "{S}"\n\ndef reset_{S}_form():\n    pass\n', "python")
    assert [s.name for s in p.symbols if s.kind == "function"] == [f"reset_{S}_form"]


def test_secret_spelled_like_a_module_path_keeps_the_import() -> None:
    p = _parse(f'import a from "{M}";\nconst apiToken = "{M}";\n', "javascript")
    assert [d.module for d in p.import_details] == [M]


def test_the_secret_alone_never_reaches_a_parsed_string() -> None:
    p = _parse(
        f'password = "{S}"\n\ndef run():\n    """Log in with {S} today."""\n    pass\n', "python"
    )
    assert S not in repr(p)
