"""What a file's redaction finds must not rename the code that spells the same word."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph.cli import main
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


@pytest.mark.parametrize("jobs", [1, 2])
def test_a_name_clash_does_not_keep_the_quoted_secret(tmp_path: Path, jobs: int) -> None:
    src = tmp_path / "src"
    src.mkdir()
    code = f'password = "{S}"\n\ndef {S}():\n    pass\n\ndef g(v="{S}"):\n    return v\n'
    (src / "m.py").write_text(code, encoding="utf-8")
    (src / "n.py").write_text(
        f'password = "{S}"\n\ndef h(v="{S}"):\n    return v\n', encoding="utf-8"
    )
    for extra in ([], ["--incremental"]):  # the cached parse must scrub the same
        main(["build", str(src), "-o", str(tmp_path / "out"), "--jobs", str(jobs), *extra])
        for path in (tmp_path / "out").rglob("*"):
            if path.is_file() and path.name != "bm25.jsonl":  # its terms are bare words
                text = path.read_text(encoding="utf-8", errors="replace")
                assert f'v=\\"{S}' not in text and f'v="{S}' not in text, path.name
        assert f'"name": "{S}"' in (tmp_path / "out" / "agent" / "nodes.jsonl").read_text("utf-8")
