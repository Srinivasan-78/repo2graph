"""Secrets in source code, found by the last round-14 review."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import assert_linear

from repo2graph.cli import main
from repo2graph.security import redact_content

# built at runtime, so no token literal is in this file
X = "Qz7a" + "3kmK9vTr"


def _built(tmp_path: Path, files: dict[str, str]) -> dict[str, str]:
    """Every text artifact of a build of `files`, by name."""
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    for name, text in files.items():
        (src / name).write_text(text, encoding="utf-8")
    assert main(["build", str(src), "-o", str(out)]) == 0
    return {
        p.name: p.read_text(encoding="utf-8", errors="replace")
        for p in out.rglob("*")
        if p.is_file() and p.suffix != ".sqlite"
    }


@pytest.mark.parametrize("name", ["a.ts", "a.js"])
def test_a_string_in_an_exported_body_is_not_a_module_that_keeps_the_secret(
    tmp_path: Path, name: str
) -> None:
    body = f'export function one() {{\n  connect("{X}");\n}}\nconst password = "{X}";\n'
    for file, text in _built(tmp_path, {name: body}).items():
        assert X not in text, file


def test_an_exported_body_drops_the_literal_of_a_secret_that_is_also_a_name(
    tmp_path: Path,
) -> None:
    body = (
        f'const password = "{X}";\nexport function {X}() {{ return 1; }}\n'
        f'export default {{ run() {{ return use("{X}"); }} }};\n'
    )
    built = _built(tmp_path, {"a.js": body})
    assert f'("{X}")' not in built["parse.cache.json"].replace("\\", "")
    assert f'"name": "{X}"' in built["nodes.jsonl"]


def test_a_re_export_still_names_its_module() -> None:
    from repo2graph.parse import parse_import_details

    for raw in (
        'export * from "./m";',
        'export * as ns from "./m";',
        'export { a, b as c } from "./m";',
        'export type { T } from "./m";',
        'export import n = require("./m");',
    ):
        assert {d.module for d in parse_import_details(raw, "typescript")} == {"./m"}, raw


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.m", f'NSDictionary *d = @{{ @"password": @"{X}" }};'),
        ("a.py", f'd = {{"password": b"{X}"}}'),
        ("a.py", f'ok = cfg.password == r"{X}"'),
        ("a.cs", f'if (password == @"{X}") {{}}'),
        ("a.R", f'password <- "{X}"'),
        ("a.ex", f'defmodule C do\n  @password "{X}"\nend\n'),
        ("a.py", f'assert "{X * 30}" == c.password'),
        ("a.java", f'ds.setPassword("${X}");'),
        ("a.py", f'PAIRS = [("password", "{X}.{X}")]'),
    ],
)
def test_source_forms_that_name_a_secret(path: str, source: str) -> None:
    assert X not in redact_content(source, path=path)[0]


@pytest.mark.parametrize(
    "value",
    [
        "$dbPassword",
        "$apiKey2024",
        "settings.API_KEY_V2",
        "form.password1.data",
        "com.acme.OAuth2TokenProvider",
        "spring.datasource.password",
    ],
)
def test_a_variable_or_dotted_name_in_quotes_stays(value: str) -> None:
    source = f'PAIRS = [("password", "{value}")]'
    assert redact_content(source, path="a.py") == (source, 0)


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.py", f'client.login(\n    "admin",\n    "{X}",\n)'),
        ("a.py", f'smtp.login(\n    user,\n    "{X}")'),
        ("a.py", f'hmac.new(\n    b"{X}",\n    msg)'),
        ("a.js", f'crypto.createHmac(\n  "sha256",\n  "{X}"\n)'),
        ("a.java", f'DriverManager.getConnection(\n    url,\n    "sa",\n    "{X}");'),
        ("a.php", f"$pdo = new PDO(\n    'mysql:host=db',\n    'bob',\n    '{X}'\n);"),
        ("a.py", f'password = (\n    os.environ.get("P")\n    or "{X}"\n)'),
        ("a.js", f'const password = process.env.P\n  ? process.env.P\n  : "{X}";'),
        ("a.js", f'app.use(cookieParser("{X}"));'),
        ("a.js", f'const client = twilio(accountSid, "{X}");'),
        ("a.rb", f'Net::SMTP.start("h", 25, "d", "bob", "{X}", :plain)'),
        ("a.py", f'ok = cfg.password == B"{X}"'),
    ],
)
def test_wrapped_and_positional_secrets(path: str, source: str) -> None:
    out, _ = redact_content(source, path=path)
    assert X not in out
    assert out.count("\n") == source.count("\n")


def test_a_wrapped_statement_takes_no_literal_of_the_next_one() -> None:
    source = 'if password == expected:\n    mode = "Strict9Checking"\n'
    assert redact_content(source, path="a.py") == (source, 0)


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.py", f'def get_api_key() -> str:\n    """Return the key."""\n    return "{X}"\n'),
        ("a.py", f'def get_api_key():\n    """The key.\n\n    More.\n    """\n    return "{X}"\n'),
        (
            "a.py",
            f'def get_secret():\n    v = load()\n    if v:\n        return v\n    return "{X}"\n',
        ),
        (
            "a.go",
            f'func getPassword() string {{\n\tif v != "" {{\n\t\treturn v\n\t}}\n\treturn "{X}"\n}}\n',
        ),
        (
            "a.js",
            f'function getToken() {{\n  try {{\n    f();\n  }} catch (e) {{\n    return "{X}";\n  }}\n}}\n',
        ),
    ],
)
def test_a_getter_fallback_below_other_statements(path: str, source: str) -> None:
    assert X not in redact_content(source, path=path)[0]


@pytest.mark.parametrize(
    "source",
    [
        f'def get_secret():\n    return load()\n\ndef version():\n    return "{X}"\n',
        f'def get_secret():\n    pass\n\nprint(\n    "{X}"\n)\n',
    ],
)
def test_a_getter_does_not_reach_past_its_own_body(source: str) -> None:
    assert redact_content(source, path="a.py") == (source, 0)


def test_the_getter_walk_stays_linear() -> None:
    def scan(size: int) -> None:
        redact_content(('    x = 1\n    "Qz7a-token"\n' * size)[: size * 20], path="a.py")

    assert_linear(scan, 16_000)


@pytest.mark.parametrize(
    "token",
    [
        "pat" + "-na1-" + "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        "fig" + "d_" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7aB0cD3fG6hJ9k",
    ],
    ids=["hubspot", "figma"],
)
@pytest.mark.parametrize("line", ['c = Client("{}")\n', "// {}\n"], ids=["arg", "comment"])
def test_hubspot_and_figma_tokens_are_redacted(token, line):
    out = redact_content(line.format(token), path="a.py")[0]
    assert token not in out
