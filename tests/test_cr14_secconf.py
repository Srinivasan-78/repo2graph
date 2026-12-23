"""Review round 14: secrets in config and data files (R1-R9)."""

from __future__ import annotations

import pytest

from repo2graph.security import _is_secret_path, redact_content

# Built at runtime: no secret-shaped literal in the file.
HEAD, TAIL = "Qz" + "7a3k", "mK" + "9vXw"
PW = HEAD + TAIL
DIGITS = "8317" + "2946"


def _p(value: str) -> str:
    return value.replace("«", HEAD).replace("»", TAIL)


# (file, text with « and » for the two halves of the secret)
LEAKS = [
    # R2: code heuristics do not apply to data files
    ("a.env.example", "password=!«»\n"),
    ("a.env.example", "password=:«»\n"),
    ("a.env.example", "password==«»\n"),
    ("a.env.example", "password=$«»\n"),
    ("a.env.example", "password=«`»\n"),
    ("a.yml", "password: :«»\n"),
    ("a.yml", "password: =«»\n"),
    ("a.yml", "password: «<»\n"),
    ("a.yml", "password: «;x=»\n"),
    ("a.yml", "password: qzkvwpnxrtlm«»\n"),
    ("a.xml", "<password>$«»</password>\n"),
    ("a.config", '<add key="password" value="$«»"/>\n'),
    # R3: a key that does not start its line
    ("a.yml", "db: {user: bob, password: «&»}\n"),
    ("a.yml", "db: {user: bob, password: «'»}\n"),
    ("a.yml", "db: {user: bob, password: «$»}\n"),
    ("a.http", "@password = «;»\n"),
    ("a.conf", "primary_conninfo = 'host=a password=«;» port=1'\n"),
    ("Jenkinsfile", "withEnv(['PASSWORD=«;»']) {}\n"),
    ("a.md", "Run `PASSWORD=«(»` first.\n"),
    ("a.md", "run: PASSWORD=«&» ./x\n"),
    ("docker-compose.yml", "command: server --x PASSWORD=«;»\n"),
    ("Dockerfile", "FROM x\nRUN echo hi && PASSWORD=«(» make\n"),
    # R4: Makefile assignment operators
    ("Makefile", "DB_PASS := «»\n"),
    ("Makefile", "smtp_pass ?= «»\n"),
    ("Makefile", "JWT_KEY += «»\n"),
    ("Makefile", "private_key ::= «»\n"),
    ("Makefile", "salt := «»\n"),
    # R5: tables, rows, columns and named entries share the name test
    ("u.csv", "id,dbPassword\n1,«»\n"),
    ("u.csv", "id;db.password\n1;«»\n"),
    ("t.md", "| u | pwd |\n|---|---|\n| b | «» |\n"),
    ("t.md", "| name | value |\n|---|---|\n| smtp_pass | «» |\n"),
    ("a.sql", "INSERT INTO s (key, value) VALUES ('clientSecret', '«»');\n"),
    ("a.sql", "INSERT INTO s (key, value) VALUES ('Admin Password', '«»');\n"),
    ("a.sql", "COPY t (id, credentials) FROM stdin;\n1\t«»\n\\.\n"),
    ("a.sql", "CREATE TABLE t (\n sessionSecret varchar(64) DEFAULT '«»'\n);\n"),
    ("a.xml", '<property name="pwd">«»</property>\n'),
    ("a.plist", "<key>passwd</key>\n<string>«»</string>\n"),
    ("a.tf", 'variable "DB_PASS" {\n  default = "«»"\n}\n'),
    ("a.json", '{"requirepass": "«»"}\n'),
    ("a.md", "**db_password**: «»\n"),
    ("a.adoc", "|===\n|user |password\n\n|bob |«»\n|===\n"),
    # R7: quote escapes and punctuation inside a quoted value
    ("a.yml", "password: '«''»'\n"),
    ("a.sql", "ALTER USER a PASSWORD '«''»';\n"),
    ("p.json", '[{"name": "password", "value": "«\\"»"}]\n'),
    ("p.json", '{"password": "«\\"»"}\n'),
    ("p.json", '[{"ParameterKey": "password", "ParameterValue": "«,»"}]\n'),
    ("p.json", '{"key": "password", "value": "«${x}»"}\n'),
    ("a.toml", 'password = "«://»"\n'),
    # other shapes of the reviewer's matrix
    ("a.yml", "server:\n  password:\n    «»\n"),
    ("a.yml", "password:\n  value: «»\n"),
    ("a.yml", 'x: {{ .Values.y }}\n  password: {{ .Values.y | default "«»" }}\n'),
    ("a.yml", "args:\n  - --password=«'»\n"),
    ("a.http", "Authorization: Bearer «$»\n"),
    ("a.xml", "<password><![CDATA[«<»]]></password>\n"),
    ("n.ipynb", '{"source":["password = \\"«»\\"\\n"]}\n'),
    ("u.csv", 'id,user,password\n1,bob,"«,»"\n'),
]


@pytest.mark.parametrize(("path", "text"), LEAKS)
def test_secret_is_redacted(path: str, text: str) -> None:
    out = redact_content(_p(text), path=path)[0]
    assert HEAD not in out and TAIL not in out, out
    assert out.count("\n") == _p(text).count("\n")


@pytest.mark.parametrize("path", ["a.yml", "a.ini", "a.properties", "a.http", "a.txt"])
def test_unquoted_letters_only_password(path: str) -> None:
    value = "mkqzt" + "vwrxbnpld"
    assert value not in redact_content(f"password: {value}\n", path=path)[0]


# R8: digits only, under a password
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.yml", "password: |\n  @\n"),
        ("redis.conf", "requirepass @\n"),
        ("u.csv", "id,password\n1,@\n"),
        ("a.sql", "INSERT INTO u (id, password) VALUES (1,'@');\n"),
        ("t.md", "| u | password |\n|---|---|\n| b | @ |\n"),
        ("Makefile", "PASSWORD := @\n"),
        ("a.tf", 'password = "@"\n'),
        ("a.tfvars.example", "password = @\n"),
        ("a.hcl", 'password = "@"\n'),
        ("a.jsonc", '{"password": "@"}\n'),
        ("a.json5", "{password: @}\n"),
        ("a.ipynb", '{"password": "@"}\n'),
        ("a.plist", "<key>password</key>\n<string>@</string>\n"),
        ("a.http", "Authorization: Bearer @\n"),
    ],
)
def test_digits_only_password(path: str, text: str) -> None:
    assert DIGITS not in redact_content(text.replace("@", DIGITS), path=path)[0]


# R9: references, pointers and settings stay; so does the owner's rule for quoted words
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.yml", "password: /run/secrets/db_password\n"),
        ("a.yml", "password: secret/data/app/db\n"),
        ("a.yml", "password: arn:aws:secretsmanager:us-east-1:123456789012:secret:p-Ab1\n"),
        ("a.ini", "password = /prod/db/password\n"),
        ("a.env.example", "DB_PASSWORD=env:DB_PASSWORD\n"),
        ("a.env.example", "DB_PASSWORD=$env:DB_PASSWORD\n"),
        ("a.yml", "password: !env_var DB_PASSWORD\n"),
        ("a.yml", "passwordFile: /etc/x/db-password2\n"),
        ("a.yml", "existingSecret: postgresql-auth-v2\n"),
        ("a.yml", "passwordKey: my-db-secret\n"),
        ("a.yml", "credentials:\n  role_arn: arn:aws:iam::123456789012:role/x2\n"),
        ("a.yml", "credentials:\n  tokenEndpoint: a.example.com/v2\n  kind: basic_v2\n"),
        ("a.conf", "access-tokens = github.com=${{ secrets.GITHUB_TOKEN }}\n"),
        ("a.config", '<x publicKeyToken="89845dcd8080cc91" />\n'),
        ("a.yml", "password_hash_algorithm: argon2id\nmax_tokens: 4096\n"),
        ("a.yml", 'password: "Passphrase"\n'),
        ("a.yml", "password: changeme\ntoken: required\n"),
        ("a.tf", "password = var.db_password\n"),
        ("u.csv", "endpoint,auth_token,rate\n/api,OAuth2,100\n"),
    ],
)
def test_reference_is_kept(path: str, text: str) -> None:
    assert redact_content(text, path=path)[0] == text


@pytest.mark.parametrize(
    "name",
    ["api-key.txt", "API-KEY.TXT", ".vault_pass.txt", "vault-pass", ".vault-pass", ".dev.vars"],
)
def test_secret_file_names(name: str) -> None:
    assert _is_secret_path(f"x/{name}")


@pytest.mark.parametrize("name", [".flaskenv", ".dev.vars"])
def test_env_spellings_read_as_env(name: str) -> None:
    assert PW not in redact_content(f"DB_PASSWORD={PW}\n", path=name)[0]


def test_hcl_value_never_names_a_symbol() -> None:
    from repo2graph.parse import parse_source

    text = f'env {{\n  "DB_PASSWORD" = "{PW}"\n}}\n'
    parsed = parse_source(text.encode(), "hcl")
    assert [s for s in parsed.symbols if PW in f"{s.name} {s.signature}"] == []
