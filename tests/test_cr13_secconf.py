"""Review round 13: secrets in config, infra, CI, data and document files (SC-1..SC-10)."""

from __future__ import annotations

import re
import time

import pytest

from repo2graph.security import _is_secret_path, redact_content

# Built at runtime: no secret-shaped literal in the file.
PW = "Winter" + "2024"
RAND = "Zq" + "7Kd9fLm2" + "Xc8Vb4"
TAIL = "Mv" + "0001pXwe"
DIGITS = "8472" + "9105"

# (file, template with @ for the secret, secret)
LEAKS = [
    # SC-1: punctuation does not end an unquoted value in a line-based format
    ("app.yml", "password: @\n", PW + ";Summer99"),
    ("app.yml", "password: @\n", "Ab1;" + PW),
    ("app.yml", "password: @\n", "Pa(ss)" + TAIL),
    ("app.yml", "password: @\n", PW + "(Summer99)"),
    ("app.env.sample", "DB_PASSWORD=@\n", "K9&mQ" + TAIL),
    ("app.properties", "db.password=@\n", "Ab1&" + TAIL),
    ("Dockerfile", "ENV DB_PASSWORD=@\n", "Ab1;" + TAIL),
    ("Dockerfile", "ENV A=1 \\\n    DB_PASSWORD=@\n", "Ab1;" + TAIL),
    ("Makefile", "DB_PASSWORD := @\n", "Ab1)" + TAIL),
    ("Makefile", "DB_PASSWORD ?= @\n", "Kp4(w)" + TAIL),
    ("Makefile", "export API_TOKEN := @\n", "Kp4(w)" + TAIL),
    ("app.service", 'Environment="DB_PASSWORD=@"\n', "Ab1;" + TAIL),
    ("docker-compose.yml", '  - "POSTGRES_PASSWORD=@"\n', "Ab1;" + TAIL),
    ("README.md", "```bash\nexport API_KEY=@\n```\n", "Ab1;" + TAIL),
    # SC-2: quoted key, unquoted value
    ("app.yml", "'password': @\n", PW + "!"),
    ("app.yml", '"db-password": @\n', PW + "!"),
    ("app.yml", '"api_key": @\n', "Ab1;" + TAIL),
    # SC-3: `@` inside a curl password
    ("run.sh", "curl -u admin:@ https://x.io\n", "P@ssw0rd" + "123"),
    ("c.md", "curl --user 'elastic:@' http://localhost:9200\n", "Sup3r@" + "Secret1"),
    # SC-4: name and value apart
    ("app.properties", "db.password @\n", PW + "!"),
    ("app.properties", "db.password=\\\n  @\n", RAND),
    ("httpd.conf", "AuthLDAPBindPassword @\n", PW + ";" + TAIL),
    ("Caddyfile", "  header_up X-API-Key @\n", "Ab1;" + TAIL),
    ("Caddyfile", "basicauth {\n    admin @\n}\n", RAND),
    ("Caddyfile", "tls {\n  dns cloudflare @\n}\n", RAND),
    (".fetchmailrc", 'poll x user "a" password "@"\n', PW + "!"),
    ("userlist.txt", '"dbuser" "@"\n', RAND),
    ("a.http", "Authorization: Basic user @\n", PW + "!"),
    ("pgpass.sample", "db:5432:app:app:@\n", RAND),
    ("app.yml", "requirepass: @\n", "hunter" + "338zq"),
    # SC-5: tables and SQL
    ("env.csv", "name,value\nDB_PASSWORD,@\n", "Ab1;" + TAIL),
    ("users.csv", "user;password\na;@\n", PW + "!"),
    ("dump.sql", "COPY public.users (id, password) FROM stdin;\n1\t@\n\\.\n", PW + "!"),
    ("schema.sql", "CREATE TABLE t (api_key text DEFAULT '@');\n", RAND),
    ("a.rst", "=====  ========\nUser   Password\n=====  ========\nadmin  @\n=====  ========\n", PW),
    # SC-6: names
    ("prometheus.yml", "  - authorization:\n      credentials: @\n", PW + "!"),
    ("alertmanager.yml", "  - routing_key: @\n", RAND),
    ("machine.xml", '<machineKey validationKey="@" />\n', RAND),
    ("trace.har", '{"name": "Cookie", "value": "sessionid=@"}\n', RAND),
    ("app.yml", "authorization: {credentials: @}\n", "Ab1;" + TAIL),
    ("app.yml", "db: {user: a, password: @}\n", "Ab1;" + TAIL),
    ("app.yml", 'routing_key: "@"\n', RAND),
    ("Makefile", "DB_PASSWORD += @\n", "Ab1)" + TAIL),
    ("Makefile", "DB_PASSWORD=@\n", PW + "(Summer99)"),
    (".pgpass.sample", "db:5432:app:app:@\n", RAND),
    # a Procfile command: the value runs to whitespace
    ("Procfile", "web: DB_PASSWORD=@ node a.js\n", "Ab1&" + TAIL),
    ("Procfile", "web: API_TOKEN=@ node a.js\n", "Ab1;" + TAIL),
    ("Procfile.dev", "web: DB_PASSWORD=@ node a.js\n", "Ab1'" + TAIL),
    ("Procfile", "web: DB_PASSWORD=@ node a.js\n", 'Ab1"' + TAIL),
    ("Procfile", "clock: run --password @\n", "Ab1;" + TAIL),
    # a password shaped like a call, in prose and code samples
    ("a.md", "password: @\n", PW + "(Summer99)"),
    ("a.rst", "::\n\n    password: @\n", PW + "(Summer99)"),
    ("a.adoc", "----\npassword: @\n----\n", PW + "(Summer99)"),
    # SC-7: children of a credentials parent
    ("app.yml", "credentials:\n  admin: @\n", PW + "!"),
    ("app.yml", "auth:\n  basic:\n    admin: @\n", PW + "!"),
    # SC-9: digits under a password key
    ("config.json", '{"password": "@"}\n', DIGITS),
    ("app.yml", 'db_password: "@"\n', DIGITS),
    ("app.yml", "password: &pw @\n", DIGITS),
    ("taskdef.json", '{"name": "DB_PASSWORD", "value": "@"}\n', DIGITS),
    ("app.xml", '<db user="a" password="@"/>\n', DIGITS),
    ("app.ini", "pwd = @\n", "4821"),
]

KEPT = [
    # shells still end a word at `;` and `&`; code is untouched
    ("run.sh", "export PASSWORD=abc;make all\n"),
    ("run.sh", "TOKEN=x&&echo done\n"),
    ("Makefile", "\tPASSWORD=a;echo(done)\n"),
    ("Dockerfile", "RUN set -e; \\\n    PASSWORD=$X;make\n"),
    ("a.py", "password = get_password();\n"),
    ("README.md", "```python\ntoken = response.json()['token']\n```\n"),
    ("README.md", "Password: see the notes (below) for how to set it.\n"),
    ("app.yml", "password: changeme\n"),
    ("app.yml", "credentials: include\n"),
    ("app.yml", "credentials:\n  username: svc_deploy01\n  secretName: app-tls-2\n"),
    ("config.json", '{"password_min_length": "1234"}\n'),
    ("config.json", '{"password": "Passwort"}\n'),
    ("schema.sql", "CREATE TABLE t (token_type text DEFAULT 'refresh_v2');\n"),
    # SC-10: references and ordinary config
    ("app.yml", "password: !vault secret/data/app\n"),
    ("app.yml", "password: vault:secret/data/app#password\n"),
    ("app.yml", "password: ref+vault://secret/app#/pw\n"),
    ("app.yml", "password: sm://proj/db-password/versions/3\n"),
    ("app.yml", "password: projects/p1/secrets/db/versions/latest\n"),
    ("app.yml", "password: %env(DB_PASSWORD)%\n"),
    ("app.yml", "password: @Microsoft.KeyVault(SecretUri=https://v.vault.azure.net/s/db/)\n"),
    ("app.yml", "passwordFile: ./conf/pw.txt\n"),
    ("Makefile", "SECRETS_DIR := ./deploy/secrets-v2\n"),
    ("Dockerfile", "RUN apt-get install -y passwd=1:4.13+dfsg1-4\n"),
    ("settings.json", '{"editor.semanticTokenColors": "monokai-v2"}\n'),
    ("Procfile", "web: PASSWORD=$DB_PASSWORD node a.js\n"),
    ("Procfile", "web: node --secret-path ./conf/x1 a.js\n"),
    ("a.md", "password: get_password(name)\n"),
    ("a.md", "password: getPassword()\n"),
    ("a.md", 'password: os.getenv("X")\n'),
    ("a.md", "password: SHA256(password1)\n"),
    ("a.md", "password: Base64Encode(secret)\n"),
    ("a.yml", "a: {requests: {tokens: 100000}}\n"),
    # an AMQP routing key is a topic name, not PagerDuty's token
    ("app.yml", "routing_key: order-events-v2\n"),
    ("app.yml", 'routing_key: "orders.created.v2"\n'),
]


@pytest.mark.parametrize(("path", "template", "secret"), LEAKS)
def test_secret_is_redacted(path: str, template: str, secret: str) -> None:
    out = redact_content(template.replace("@", secret, 1), path=path)[0]
    assert secret not in out
    assert secret[-6:] not in out
    assert out.count("\n") == template.count("\n")


@pytest.mark.parametrize(("path", "text"), KEPT)
def test_ordinary_text_is_kept(path: str, text: str) -> None:
    assert redact_content(text, path=path) == (text, 0)


@pytest.mark.parametrize(
    ("template", "rest"),
    [
        ("{secret: @}", "{secret: *}"),
        ("a: {b: {password: @}}", "a: {b: {password: *}}"),
        ("[password=@]", "[password=*]"),
        ("[{password: @},{x: 1}]", "[{password: *},{x: 1}]"),
        ("<a k={token=@}>", "<a k={token=*}>"),
    ],
)
def test_flow_brackets_are_not_swallowed(template: str, rest: str) -> None:
    out = redact_content(template.replace("@", RAND), path="a.yml")[0]
    assert re.sub(r"\[REDACTED:\w+\]", "*", out) == rest


@pytest.mark.parametrize("path", ["a.md", "a.html.md", "conf.xml", "notes.txt"])
@pytest.mark.parametrize("end", ["-->", "--!>"])
def test_secret_in_a_comment_keeps_the_comment_end(path: str, end: str) -> None:
    out = redact_content(f"<!-- password: {PW};{TAIL} {end}\n", path=path)[0]
    assert TAIL not in out and PW not in out
    assert out.endswith(f" {end}\n")


def test_connection_string_keeps_the_next_key() -> None:
    out = redact_content("password=abc123;Timeout=30\n", path="app.ini")[0]
    assert "abc123" not in out and ";Timeout=30" in out


@pytest.mark.parametrize(
    "name",
    [
        "vault_pass.txt",
        "api_key.txt",
        "apikey.txt",
        "tokens.json",
        "apikeys.json",
        "shadow",
        "settings-security.xml",
        ".yarnrc",
    ],
)
def test_secret_file_names(name: str) -> None:
    assert _is_secret_path("a/" + name)


def test_other_file_names_stay_indexable() -> None:
    assert not any(_is_secret_path(n) for n in ("keys.json", "shadow.py", "tokens.ts"))


# Hostile shapes, one per new rule: each repeats a unit that nearly matches.
SLOW = [
    ("app.yml", "password: a;" * 1),
    ("app.yml", "a=b "),
    ("app.yml", "password" + " " * 50),
    ("app.yml", "credentials:\n"),
    ("app.yml", " credentials:\n  a: b\n"),
    ("app.conf", "password "),
    ("app.conf", "password=\\\n"),
    ("Dockerfile", "PASSWORD=a;b \\\n"),
    ("Caddyfile", "basicauth {\n"),
    ("a.rst", "=====  =====\n"),
    ("dump.sql", "COPY t (password) FROM stdin;\n"),
    ("dump.sql", "password text "),
    ("env.csv", "password,"),
    ("trace.har", '"name":"Cookie",'),
    ("app.xml", "password value "),
    ("Procfile", "--password "),
    ("Procfile", "a.password."),
    ("a.yml", "{password=abcdef1}]"),
    ("a.md", "password: A1(" + "b" * 60 + "\n"),
]


def _cpu(path: str, text: str) -> float:
    start = time.process_time()
    redact_content(text, path=path)
    return time.process_time() - start


@pytest.mark.parametrize(("path", "unit"), SLOW)
def test_new_rules_are_linear(path: str, unit: str) -> None:
    # Scaling, not seconds: 4x the input, linear is 4x and quadratic 16x.
    small = _cpu(path, unit * (20_000 // len(unit)))
    large = _cpu(path, unit * (80_000 // len(unit)))
    assert large < 1 or large < 10 * small
