"""Review round 10: XML and dotted qualified keys, secret stores, PyJWT key=, kubernetes_secret
maps, #define names, camelCase flags, comments inside a JWT call."""

from __future__ import annotations

import time

import pytest

from repo2graph.security import redact_content

# Built at runtime: no token literal in the file.
S = "Zq7" + "mKp2Lw9x" + "Vt4R"
L = S + "n8Hd3" + "Fj6Qs1Bc5Wy"

LEAKS = [
    # R10S-1
    "<serverKey>@</serverKey>",
    "<jwtKey>@</jwtKey>",
    '<string name="server_key">@</string>',
    '<property name="jwtKey">@</property>',
    '<property name="jwtKey" value="@"/>',
    '<property name="jwtKey">\n  <value>@</value>\n</property>',
    "<key>serverKey</key>\n<string>@</string>",
    "<param-name>jwt.key</param-name>\n<param-value>@</param-value>",
    "server.key=@",
    "jwt.key=@",
    "jwt.key: @",
    # R10S-2
    "aws ssm put-parameter --name /app/db --type SecureString --value @",
    "aws ssm put-parameter --name /app/db --value=@ \\\n  --type SecureString",
    "flyctl secrets set KEY1=@",
    "doppler secrets set DB=@",
    "vault write secret/app conn=@",
    # R10S-3
    'jwt.encode(payload, key="@", algorithm="HS256")',
    'jwt.encode(payload=p, key="@")',
    'jwt.encode(key="@", payload=p)',
    # R10S-4
    'resource "kubernetes_secret_v1" "a" {\n  data = {\n    conn = "@"\n  }\n}',
    'resource "kubernetes_secret" "a" {\n  binary_data = {\n    "c" = base64encode("@")\n  }\n}',
    'resource "kubernetes_secret" "a" {\n  string_data = { x = "${var.y}", conn = "@" }\n}',
    # R10S-5
    '#define WIFI_PSK "@"',
    '#define HASH_SALT "@"',
    '#define PEPPER "@"',
    '#define BLYNK_AUTH "@"',
    '#define MQTT_AUTH "@"',
    # R10S-6
    "seed_tool --serverKey @",
    "seed_tool --masterKey @",
    "seed_tool --encryptionKey=@",
    # R10S-7
    "jwt.sign(\n  { id }, // user's id\n  '@'\n)",
    "jwt.sign(\n  { id }, // don't log (this\n  '@'\n)",
    "jwt.sign(\n  { id }, /* it's ( */\n  // the key's here\n  '@' // don't\n)",
    "jwt.encode(\n    p,  # user's (\n    '@',\n)",
    'jwt.encode({"half": n // 2}, "@")',
    "jwt.sign(this.#claims, '@')",
]


@pytest.mark.parametrize("secret", [S, L], ids=["short", "long"])
@pytest.mark.parametrize("template", LEAKS)
def test_redacted(template: str, secret: str) -> None:
    out, _ = redact_content(template.replace("@", secret))
    assert secret not in out, out


KEPT = [
    "<sortKey>user_id_2024x</sortKey>",
    "sort.key=createdAt2024x",
    "cache.key: users:list:v2",
    "<serverKeyName>primary_2024x</serverKeyName>",
    "#define SALT_LEN 16",
    "#define PSK_MAX_LENGTH 64",
    '#define SALT_PREFIX "v2_prefix"',
    '#define SALTWATER_DENSITY "1025kg"',
    '#define AUTH_HEADER "X-Auth-V2"',
    "#define WIFI_AUTH WIFI_AUTH_WPA2",
    "seed_tool --sortKey createdAt2024x",
    "seed_tool --serverKeyFile ./certs/server2.pem",
    "aws ssm put-parameter --name /app/region --type String --value eu-West-1x",
    'jwt.encode(payload, key=settings.SECRET, algorithm="HS256")',
    "jwt.sign(\n  { id }, // uses 'Abc123xyz' style\n  secret\n)",
    'resource "kubernetes_secret" "a" {\n  metadata {\n    name = "app-Creds1"\n  }\n'
    '  type = "Opaque"\n  data = {\n    conn = var.conn\n  }\n}',
    'resource "kubernetes_config_map" "a" {\n  data = {\n    mode = "Fast2x"\n  }\n}',
]


@pytest.mark.parametrize("text", KEPT)
def test_kept(text: str) -> None:
    assert redact_content(text)[0] == text


ADVERSARIAL = {
    "dotted_key": "server." * 150_000,
    "xml_qualified": "<a jwt.key " * 90_000,
    "xml_element": "<jwtKey>" * 130_000,
    "jwt_line_comment": "jwt.sign(//" * 90_000,
    "jwt_block_comment": "jwt.sign(/*" * 90_000,
    "jwt_hash_quotes": "jwt.sign( #''\n" * 70_000,
    "jwt_args": "jwt.sign(" + "a," * 500_000,
    "hcl_quotes": 'resource "kubernetes_secret" "a" {\n  data = {\n' + '\\"' * 500_000,
    "hcl_maps": 'resource "kubernetes_secret" "a" {\n' + "  data = {\n" * 90_000,
    "define": "#define " + "_auth" * 200_000,
    "flag": "--serverKe " * 90_000,
    "ssm": "put-parameter SecureString " * 40_000,
    "pairs": "vault write " + "a." * 500_000,
}


@pytest.mark.parametrize("name", ADVERSARIAL)
def test_adversarial_input_is_linear(name: str) -> None:
    started = time.perf_counter()
    redact_content(ADVERSARIAL[name])
    assert time.perf_counter() - started < 30
