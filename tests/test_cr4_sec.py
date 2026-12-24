"""Review round 4 secret leaks (R4S-1..R4S-9). All secrets are fakes built at runtime."""

from __future__ import annotations

import json

import pytest

from repo2graph.parse import PARSE_CACHE_FORMAT, parse_source
from repo2graph.security import _is_secret_path, redact_content

X = "Zq7" + "otMdRzDTn7qLWaYyDIfIZwX7x"
GHP = "ghp_" + "Ab1" * 12
SKL = "sk_live_" + "Ab1" * 8

LEAKS = [
    # R4S-1
    "INSERT INTO users (email, password) VALUES ('a@x.com', '@@');",
    "INSERT INTO api_keys (id, api_key) VALUES (1,'@@');",
    "insert into t (id, secret, n) values (1, 'ok', 2), (2, '@@', 3);",
    "INSERT INTO `users` (`name`, `password`) VALUES ('a', crypt('@@', gen_salt('bf')));",
    "SELECT crypt('@@', gen_salt('bf'));",
    "SET PASSWORD FOR 'a'@'%' = PASSWORD('@@');",
    "EXEC sp_addlogin 'bob', '@@';",
    # R4S-2
    '<Map token={"@@"} />',
    "<Map apiKey={'@@'} />",
    "<Map clientSecret={`@@`} />",
    '<input type="password" defaultValue="@@" />',
    '<input defaultValue="@@" type="password" />',
    '<input type="password" onChange={e => set(e)} value={"@@"} />',
    '<meta name="api-key" content="@@">',
    # R4S-4
    "vault_db_password: !unsafe '@@'",
    'password: !vault "@@"',
    "db_password: !Ref @@",
    "db_password: !Sub @@",
    "password: !vault |\n  @@\n",
    # R4S-5
    'RUN echo "root:@@" | chpasswd',
    "echo 'deploy:@@' | sudo chpasswd",
    'printf "machine h\\nlogin x\\npassword @@\\n" > ~/.netrc',
    '          echo "machine api.x.com login bob password @@" > ~/.netrc',
    'echo "@@" | sudo -S apt update',
    "printf '%s' \"@@\" | gh auth login --with-token",
    # R4S-6
    '"args": [\n    "--password",\n    "@@"\n  ]',
    '"args": [\n    "-p",\n    "@@"\n  ]',
    "args:\n  - --password\n  - @@\n",
    "args:\n  - -p\n  - '@@'\n",
    # R4S-8
    'CREDENTIALS = ("admin", "@@")',
    'password = os.environ["X"] if x else "@@"',
    'PASSWORD = ("@@")',
    "pscp -pw @@ a.txt u@h:/tmp",
    "ldapsearch -x -D cn=admin -w @@ -b dc=x",
    "zip -P @@ out.zip f",
    "lftp -u bob,@@ sftp://h",
    "net use Z: \\\\srv\\share /user:bob @@",
    "net use Z: \\\\srv\\share @@ /user:bob",
    # R4S-7
    "def hook_" + GHP + "():",
]


@pytest.mark.parametrize("template", LEAKS)
def test_leak_is_redacted(template: str) -> None:
    secret = GHP if GHP in template else X
    out = redact_content(template.replace("@@", X))[0]
    assert secret not in out
    assert out.count("\n") == template.count("\n")


@pytest.mark.parametrize(
    "text",
    [
        '{"Authorization": "Bearer Ab1cd2ef3"}',
        'h = "Bearer Ab1cd2ef3"',
    ],
)
def test_short_bearer_is_redacted(text: str) -> None:
    assert "Ab1cd2ef3" not in redact_content(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        '      -v "$PWD:/repo:ro" \\',
        'docker run -v "$PWD:/work" img',
        "    note = budget_tokens={budget}; more",
        "budget_tokens={budget};",
        "validate_token: +sym:app/auth.py::validate_token",
        "# per source token: scip-python",
        "  secrets: redact-match",
        "INSERT INTO users (email, token_type) VALUES ('a@x.com', 'Bearer-v2');",
        "INSERT INTO users (email, password) VALUES (?, ?);",
        "args:\n  - --password\n  - --verbose\n",
        'add_argument(\n    "--token",\n    default=None,\n)',
    ],
)
def test_not_redacted(text: str) -> None:
    assert redact_content(text) == (text, 0)


def _strings(value: object) -> str:
    return json.dumps(value, default=lambda o: o.__dict__)


@pytest.mark.parametrize(
    ("lang", "source"),
    [
        ("python", 'def f():\n    password = "@@".encode()\n'),
        ("python", 'def f():\n    x = client("@@").list()\n'),
        ("java", 'class A { void f() { char[] password = "@@".toCharArray(); } }'),
        ("python", 'class A(make("@@")):\n    pass\n'),
    ],
)
def test_parse_facts_hold_no_literal(lang: str, source: str) -> None:
    """R4S-3: everything that reaches parse.cache.json is redacted."""
    pf = parse_source(source.replace("@@", X).encode(), lang, redact=True)
    assert pf.symbols
    facts = [(s.call_details, s.bases, s.base_details) for s in pf.symbols]
    assert X not in _strings(facts)


def test_parse_cache_format_bumped() -> None:
    assert PARSE_CACHE_FORMAT >= 30


def test_token_in_symbol_name_and_callee_match() -> None:
    src = f"def hook_{GHP}():\n    pass\n\ndef g():\n    hook_{GHP}()\n"
    pf = parse_source(src.encode(), "python", redact=True)
    assert GHP not in _strings(pf.symbols)
    assert pf.symbols[1].calls == [pf.symbols[0].name]


@pytest.mark.parametrize("path", [f"keys/{GHP}/x.py", f"src/{SKL}.py", f"a/x_{GHP}.py"])
def test_token_path_is_secret(path: str) -> None:
    assert _is_secret_path(path)


@pytest.mark.parametrize(
    "path",
    ["src/task-runner-configuration-service2.py", "src/ghp_client.py", "src/AKIA_prefix.py"],
)
def test_ordinary_path_is_not_secret(path: str) -> None:
    assert not _is_secret_path(path)
