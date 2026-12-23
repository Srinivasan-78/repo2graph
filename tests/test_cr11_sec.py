"""Review round 11: C array declarations, Jenkins parameter defaults, Jinja `default()` under a
secret key, SDK SecureString, wrapped kubernetes_secret maps, the `app.key.` slowdown."""

from __future__ import annotations

import time

import pytest

from repo2graph.security import redact_content

# Built at runtime: no token literal in the file.
S = "Zq7" + "mKp2Lw9x" + "Vt4R"

LEAKS = {
    "R11S-1": [
        'char pass[] = "@";',
        'char psk[] = "@";',
        'char psk[32] = "@";',
        'char wifiPass[] = "@";',
        'const char db_pass[] = "@";',
        'char mqtt_pass[20] = "@";',
        'char pass[] = {"@"};',
        'var pass [] byte = "@"',
    ],
    "R11S-2": [
        "password(name: 'API_TOKEN', defaultValue: '@')",
        "string(name: 'DB_PASSWORD', defaultValue: '@')",
        "password(\n  name: 'X',\n  description: 'the key (prod)',\n  defaultValue: '@'\n)",
        "text(defaultValue: '@', name: 'DEPLOY_TOKEN')",
    ],
    "R11S-3": [
        "db_password: \"{{ lookup('env','DB') | default('@') }}\"",
        "  - api_token: \"{{ x.y() | default('@', true) }}\"",
    ],
    "R11S-4": [
        'ssm.put_parameter(\n    Name="/app/db",\n    Value="@",\n    Type="SecureString",\n)',
        'ssm.put_parameter(Name="/app/db", Type="SecureString", Value="@")',
        'new PutParameterCommand({ Name: "/a", Value: "@", Type: "SecureString" })',
        'c.PutParameter(&ssm.PutParameterInput{Value: aws.String("@"), '
        "Type: types.ParameterTypeSecureString})",
    ],
    "R11S-5": [
        'resource "kubernetes_secret" "a" {\n  data = merge(local.x, {\n    conn = "@"\n  })\n}',
        'resource "kubernetes_secret" "a" {\n  data = tomap({ a = "@" })\n}',
        'resource "kubernetes_secret" "a" {\n  data = merge({ a = "x" }, {\n    b = "@"\n  })\n}',
    ],
}

KEPT = [
    'char buf[32] = "hello";',
    'char greeting[] = "@";',
    "string(name: 'BRANCH', defaultValue: 'main')",
    "string(name: 'BRANCH', defaultValue: '@')",
    "string(name: 'BRANCH', defaultValue: 'main')\n"
    "string(name: 'TOKEN_URL', defaultValue: '/oauth/v2')",
    "log_level: \"{{ x | default('info') }}\"",
    "banner: \"{{ x | default('@') }}\"",
    'ssm.put_parameter(Name="/app/region", Value="@", Type="String")',
    'ssm.put_parameter(Name="/a", Value="@", Type="String")\n'
    'ssm.put_parameter(Name="/b", Value=v, Type="SecureString")',
    'resource "kubernetes_secret" "a" {\n  data = jsondecode(file("secrets-map.v2.json"))\n}',
    'resource "aws_s3_bucket" "a" {\n  tags = merge(local.x, {\n    team = "@"\n  })\n}',
]


@pytest.mark.parametrize("finding", LEAKS)
def test_secret_is_redacted(finding: str) -> None:
    leaked = [c for c in LEAKS[finding] if S in redact_content(c.replace("@", S))[0]]
    assert not leaked


@pytest.mark.parametrize("code", KEPT)
def test_ordinary_code_is_kept(code: str) -> None:
    text = code.replace("@", S)
    assert redact_content(text)[0] == text


@pytest.mark.parametrize("unit", ["app.key.", "secret.token.", "api-key-"])
def test_unbroken_key_run_is_linear(unit: str) -> None:
    text = unit * (64 * 1024 // len(unit))
    began = time.perf_counter()
    redact_content(text)
    assert time.perf_counter() - began < 5  # super-linear took tens of seconds
