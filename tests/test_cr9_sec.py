"""Review round 9: qualified key names, #define, HCL blocks, JWT calls, secret CLIs."""

from __future__ import annotations

import time

import pytest

from repo2graph.security import redact_content

# Built at runtime: no token literal in the file.
FAKE = "Zq" + "7mWk9pLr" + "4Tn8v"
PW = "Summer" + "2026!"
AT = "Summer" + "@2026!"
SK = "sk_" + "test_" + "4eC39HqLyjWZ" + "q7arjtT1zdp7dc"
RK = "rk_" + "test_" + "4eC39HqLyjWZ" + "q7arjtT1zdp7dc"

LEAKS = [
    # R9S-1
    "return jwt.sign({ id: user.id, email: user.email }, 'PW');",
    "return jwt.encode({'sub': user.id, 'exp': exp}, 'PW', algorithm='HS256')",
    "jwt.sign(\n  { id: user.id, a: { b: 1 } },\n  'PW',\n  { expiresIn: '1h' },\n);",
    "jwt.sign(user.toJSON(), 'PW')",
    "jwt.verify(req.cookies.jwt, 'PW')",
    "jwt.decode(auth_header, 'PW', algorithms=['HS256'])",
    "JWT.encode(payload, 'PW', 'HS256')",
    "jsonwebtoken.sign(claims(a, b), `PW`)",
    # R9S-2, R9S-10
    'resource "aws_ssm_parameter" "db" {\n  name  = "/prod/db/x"\n  type  = "SecureString"\n'
    '  value = "@"\n}',
    'resource "github_actions_secret" "a" {\n  secret_name     = "API_KEY"\n'
    '  plaintext_value = "@"\n}',
    'resource "aws_secretsmanager_secret_version" "v" {\n  secret_id = aws_x.id\n'
    '  secret_string = "PW"\n}',
    'resource "x_thing" "db_password" {\n  tags = {\n    a = "b"\n  }\n  value = "@"\n}',
    # R9S-3
    '#define WIFI_PASSWORD "PW"',
    '# define MQTT_PASSWORD "PW" // broker',
    '#define API_KEY "@"',
    '#define WIFI_PASS "@"',
    "#define SERVER_KEY @",
    # R9S-4
    '{ "serverKey": "PW" }',
    "server_key: PW",
    'midtrans.serverKey = "@";',
    "SERVER_KEY = '@'",
    "jwt_key: 'PW'",
    'jwtKey: "@"',
    "const JWT_KEY = '@';",
    "appKey=@",
    'webhookKey := "@"',
    "const serviceKey = '@'",
    # R9S-5 and the other secret managers
    'az keyvault secret set --vault-name v -n DbPassword --value "@"',
    "az keyvault secret set -n x \\\n  --value=@",
    "aws secretsmanager create-secret --name p --secret-string 'PW'",
    "kubectl create secret generic db --from-literal=pw=PW",
    'kubectl create secret generic db --from-literal="pw=PW"',
    "vault kv put secret/app user=bob pass=PW",
    "kubectl create secret generic db --from-literal=conn=PW",
    'kubectl create secret generic db --from-literal="conn=PW"',
    "vault kv put kv/app user=bob conn=PW",
    "doppler secrets set DB --value PW",
    # R9S-6
    "const stripe = require('stripe')('SK');",
    "new Stripe('RK', { a: 1 })",
    # R9S-7
    "echo -n @ | vercel env add API_SECRET production",
    'echo "@" | gh Secret set DATABASE_PASSWORD',
    "echo @ | fly secrets set API_TOKEN=-",
    "echo @ | vercel env add SERVER_KEY",
    # R9S-8
    "npm config set //npm.pkg.github.com/:_authToken PW",
    "yarn config set npmAuthToken @",
    "pnpm config set --global //r.example.invalid/:_password @",
    # R9S-9
    "net user deploy PW /add",
    'net user deploy "@" /add',
    # R9S-11
    'dsn := "app:ATPW@tcp(db:3306)/app"',
    "DSN=app:ATPW@unix(/tmp/s)/app",
    'dsn = "app:ATPW@db.internal:3306/app"',
]


def _fill_in(case: str) -> tuple[str, str]:
    for mark, secret in (("SK", SK), ("RK", RK), ("ATPW", AT), ("PW", PW), ("@", FAKE)):
        if mark in case:
            return case.replace(mark, secret), secret
    raise AssertionError(case)


@pytest.mark.parametrize("case", LEAKS)
def test_secret_is_redacted(case: str) -> None:
    text, secret = _fill_in(case)
    out, count = redact_content(text)
    assert secret not in out and count, out
    assert out.count("\n") == text.count("\n")


CLEAN = [
    'primaryKey = "user_id_v2"',
    'const cacheKey = "user:list:v2";',
    'sortKey: "createdAt_2"',
    'keyName = "Ctrl+Shift+K1"',
    'foreignKey: "author_id_v2"',
    "const primaryKey = 'Zq7mWk9pLr4Tn8v';",
    "cacheKey: Zq7mWk9pLr4Tn8v",
    'key = "Zq7mWk9p"',
    "#define BUFFER_SIZE 1024",
    "#define TOKEN_MASK 0x00FFFFFF",
    "#define TOKEN_TYPE int32_t",
    '#define PASSWORD_PROMPT "Password:"',
    '#define APP_NAME "Sensor-v2"',
    "jwt.sign(payload, process.env.JWT_SECRET, { expiresIn: '7d' })",
    "jwt.decode(token, { complete: true })",
    "jwt.encode(payload, key, 'HS256')",
    'resource "aws_instance" "web" {\n  value = "t3.micro-v2"\n}',
    'resource "aws_ssm_parameter" "a" {\n  value = var.db_value_2\n}',
    'az keyvault secret set -n x --value "$DB_PASSWORD"',
    "az keyvault secret set -n x --file ./secret2.pem",
    "kubectl create secret generic x --from-literal=password=$PASSWORD",
    "vault kv put secret/app key=@file2.json",
    "npm config set //registry.npmjs.org/:_authToken ${NPM_TOKEN}",
    "npm config set auth-type legacy_v2",
    "echo build_v2 | grep build",
    "echo cl100k_base | tokenizer",
    "net user deploy /delete",
    "the net user count grew quickly",
]


@pytest.mark.parametrize("case", CLEAN)
def test_ordinary_code_is_kept(case: str) -> None:
    assert redact_content(case) == (case, 0)


@pytest.mark.parametrize(
    "unit",
    [
        "jwt.sign(",
        'jwt.sign("',
        "#define A ",
        'resource "a_secret" "b" {\n',
        "secret \\\n",
        "--from-literal=",
        "vault kv put a=",
        "app:@@@@@@@@",
    ],
)
def test_new_passes_are_linear(unit: str) -> None:
    text = (unit * (200_000 // len(unit)))[:200_000]
    start = time.perf_counter()
    redact_content(text)
    assert time.perf_counter() - start < 10
