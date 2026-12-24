"""Review round 14: secrets in source code."""

from __future__ import annotations

import base64
import random
import subprocess
import sys

import pytest

from repo2graph.security import redact_content

# Built at runtime: no secret-shaped literal in the file.
B64 = base64.b64encode(bytes(range(100, 132))).decode()
MIXED = "aB3xK9" + "mQ2vL8pRt5Zn"
PHRASE = "-".join(["correct", "horse", "battery", "staple", "42"])

# (file, template with <V> for the value, value)
LEAKS = [
    # P0-1: one edge character does not make a random value something else
    ("a.java", 'assertEquals("<V>", cfg.getPassword());', B64),
    ("a.sh", '[ "$PASSWORD" = "<V>" ]', B64),
    ("a.kt", 'fun apiKey() = "<V>"', B64),
    ("a.py", 'assert cfg.password == "<V>"', MIXED + "_"),
    ("a.py", 'assert cfg.password == "<V>"', MIXED + "."),
    ("a.py", 'assert cfg.password == "<V>"', "$2b$10$" + MIXED),
    ("a.py", 'assert cfg.password == "<V>"', "X-" + MIXED),
    ("a.py", 'assert cfg.password == "<V>"', "~" + MIXED),
    # P0-2: passphrases
    ("a.py", 'client.set_password("<V>")', PHRASE),
    ("a.java", 'config.setPassword("<V>");', PHRASE),
    ("a.py", 'password = os.getenv("PASSWORD") or "<V>"', PHRASE),
    ("a.py", 'api_key = os.getenv("API_KEY") or "<V>"', PHRASE),
    ("a.go", 'm := map[string]string{"password": "<V>"}', PHRASE),
    ("a.py", 'assert cfg.password == "<V>"', "correct-horse-battery-staple"),
    ("a.sh", ': "${PASSWORD:=<V>}"', PHRASE),
    # P0-3: lines that start `#` or `*` and are code
    ("a.swift", '#expect(cfg.password == "<V>")', MIXED),
    ("a.c", '#define LOGIN() client_set_password("<V>")', MIXED),
    ("a.rs", '#[test] fn t() { assert_eq!(cfg.password, "<V>"); }', MIXED),
    ("a.go", '*password = "<V>"', MIXED),
    # P0-4: declaration syntax
    ("a.py", 'self.password: str = \\\n    "<V>"', MIXED),
    ("a.py", 'password: Optional[str] = \\\n    "<V>"', MIXED),
    ("a.rs", 'const PASSWORD: &[u8] = b"<V>";', MIXED),
    ("a.rs", 'const PASSWORD: &\'static [u8] = b"<V>";', MIXED),
    ("a.rs", 'const PASSWORD: [u8; 18] = *b"<V>";', MIXED),
    ("a.cs", 'string GetPassword()\n{\n    return "<V>";\n}', MIXED),
    ("a.go", 'func GetPassword() string {\n\t// default\n\treturn "<V>"\n}', MIXED),
    ("a.ts", '@Column({ default: "<V>" })\npassword: string;', MIXED),
    ("a.php", "#[ORM\\Column(options: ['default' => '<V>'])]\nprivate string $password;", MIXED),
    ("a.java", 'String password = """\n    <V>""";', MIXED),
    ("a.cs", 'public string Password => "<V>";', MIXED),
    ("a.cs", 'public string Password { get; set; } = "<V>";', MIXED),
    ("a.rb", '{ :signing_key => "<V>" }', MIXED),
    ("a.sh", "PASSWORD=$(cat <<EOF\n<V>\nEOF\n)", MIXED),
]


@pytest.mark.parametrize(("path", "template", "value"), LEAKS)
def test_secret_is_redacted(path: str, template: str, value: str) -> None:
    text = template.replace("<V>", value) + "\n"
    out = redact_content(text, path=path)[0]
    assert value not in out, out
    assert out.count("\n") == text.count("\n")


# P2-1, P2-2, P2-3: types, references and labels stay
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.rs", "struct A { tokens: TokenStream, }"),
        ("a.rs", "fn f(mut token: TokenTree, span: Span) {}"),
        ("a.rs", "struct A { tokens: Tokens, }"),
        ("a.rs", "let token = Token::Whitespace;"),
        ("a.rs", "let token = tokens[pos_1];"),
        ("a.swift", "func f(serverKeys: [SecKey])"),
        ("a.swift", "let tokens: [String]"),
        ("a.swift", "authenticate(username:password:persistence:)"),
        ("a.swift", 'accessToken: "a\\(refreshCount)",'),
        ("a.go", "var secrets = gin.H{"),
        ("a.go", "var apiKey = [...]byte{"),
        ("a.go", 'secretName := "db-credentials-v2"'),
        ("a.go", "token := tokens[i+1]"),
        ("a.java", "LicenseKey = LicenseAccessorTests.WellFormedKey,"),
        ("a.cs", "LicenseKey = MalformedKey,"),
        ("a.cs", 'publicKeyToken="89845dcd8080cc91"'),
        ("a.php", "public const INVALID_TOKEN = PasswordBroker::INVALID_TOKEN;"),
        ("a.php", "'password' => ['SQLCMDPASSWORD' => $connection['password']],"),
        ("a.php", "$x = 'DB_PASSWORD='.$encrypter->encryptString('1').\"\\n\";"),
        ("a.php", 'return "token={$this->token}";'),
        ("a.php", "$this->assertSame('argon2id', password_get_info($v)['algoName']);"),
        ("a.py", "pass_context = jinja2.contextfunction"),
        ("a.py", 'token_url = "/api/v1/oauth2/token"'),
        ("a.py", 'password_field = "password1"'),
        ("a.kt", "fun authenticate(password: CharArray, token: OAuth2Token)"),
        ("a.md", "- [`421cc9a5`](https://x.io/commit/421cc9a5) fix: JSON Pointer tokens"),
    ],
)
def test_code_and_labels_are_kept(path: str, text: str) -> None:
    assert redact_content(text + "\n", path=path)[0] == text + "\n"


# P2-4: redacting twice is redacting once, and delimiters and lines survive
_HEADS = [
    'password = "@"',
    "api_key: '@'",
    "token=@",
    'client.set_password("@")',
    '{"secret": "@"}',
    "url = 'postgres://u:@@h/db'",
    "export PASSWORD=`@`",
    'if token == "@":',
]
_VALUES = [
    "sk_" + "live_" + "4eC39HqLyjWZpTu1Ko9xQ7rZ",
    "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "AKIA" + "Z7Q4M2NWXK3BTLRP",
    B64,
    MIXED,
    PHRASE,
]


@pytest.mark.parametrize("path", ["a.py", "a.yml", "a.env", "a.md", "a.sql", "a.tf"])
def test_redaction_is_idempotent_and_balanced(path: str) -> None:
    rng = random.Random(14)
    for _ in range(150):
        text = "".join(
            rng.choice(_HEADS).replace("@", rng.choice(_VALUES), 1) + "\n"
            for _ in range(rng.randint(1, 3))
        )
        once = redact_content(text, path=path)[0]
        twice, count = redact_content(once, path=path)
        assert (twice, count) == (once, 0), text
        assert once.count("\n") == text.count("\n"), text
        for quote in "\"'`":
            assert once.count(quote) == text.count(quote), (text, once)


# P0-5: no file of an index holds a secret the chunks do not
def _marker_files(value: str) -> dict[str, str]:
    """`value` in every syntactic position of a few languages."""
    return {
        "a.ts": (
            f"export class K {{\n  private apiKey = `{value}`;\n}}\n"
            f"export function connect() {{ const password = `{value}`; return password; }}\n"
            f"export default {{ apiKey: `{value}`, }}\n"
            f"export const token = `{value}`;\n"
        ),
        "b.py": (
            f"from x import (y,  # password={value}\n    z)\n"
            f'class A(B, password="{value}"):\n'
            f'    """password = "{value}" """\n'
            f'    secret = "{value}"\n'
            f'    @route(api_key="{value}")\n'
            f'    def f(self, password="{value}") -> "Token":  # token = {value}\n'
            f'        connect(password="{value}").run()\n'
            f'        self.token = "{value}"\n'
        ),
        "c.rs": f"use a::{{ b, // secret_key = {value}\n c }};\n"
        f'const PASSWORD: &str = "{value}";\nfn f() {{ login("{value}").password(); }}\n',
        "d.go": f'package d\nimport (\n\t"fmt" // password={value}\n)\n'
        f'var apiKey = "{value}"\nfunc F() {{ fmt.Println(client.SetPassword("{value}")) }}\n',
        "e.java": f'import a.b; // password = {value}\n@Value(secret="{value}")\n'
        f'class E {{ String password = "{value}"; }}\n',
        "f.rb": f'require "x" # password = {value}\nclass F < G\n  PASSWORD = "{value}"\nend\n',
        "g.php": f"<?php\nuse A\\B; // password = {value}\n$password = '{value}';\n",
        "h.sh": f"source ./x.sh # PASSWORD={value}\nPASSWORD='{value}'\n",
        "i.tf": f'variable "password" {{\n  default = "{value}"\n}}\n',
        "j.md": f"# password = {value}\n\n```\npassword: {value}\n```\n",
    }


def test_no_index_file_holds_a_secret(tmp_path) -> None:
    value = "Qz7aK3" + "mK9vXw2LpR8t"
    repo, out = tmp_path / "repo", tmp_path / "out"
    repo.mkdir()
    for name, text in _marker_files(value).items():
        (repo / name).write_text(text, encoding="utf-8")
    subprocess.run(
        [sys.executable, "-m", "repo2graph", "build", str(repo), "--out", str(out)],
        check=True,
        capture_output=True,
        timeout=300,
    )
    written = [p for p in out.rglob("*") if p.is_file()]
    assert any(p.name == "parse.cache.json" for p in written)
    assert [p.name for p in written if value.encode() in p.read_bytes()] == []
