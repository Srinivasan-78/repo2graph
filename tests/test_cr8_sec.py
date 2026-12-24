"""Review round 8: secret flags, XML attributes, Windows setters, escapes, linear time."""

from __future__ import annotations

import base64
import os
import time

import pytest

from repo2graph.security import redact_content

FAKE = "Zq" + "7Kd9fLm2" + "Xc8Vb4Nt6"  # built at runtime: no token literal in the file
GH = "gh" + "p_" + "a1B2" * 9
B64 = base64.b64encode(os.urandom(64)).decode()

LEAKS = [
    # R8S-1, R8S-2: any flag with a secret word in its name
    'gpg --batch --yes --passphrase "@" -d secrets.tar.gpg',
    "snow sql --private-key-passphrase @",
    "tailscale up --authkey @",
    "tailscale up --auth-key='@'",
    "tool --key-passphrase @",
    "tool --smtp-pass @",
    'tool --signing-key "@"',
    "tool --license-key=@",
    "tool -passphrase @",
    "tool --accountKey @",
    "tool --client-credential @",
    "az storage blob upload-batch --account-name prod --account-key B64 -s dist -d web",
    'az storage blob list --account-key "B64"',
    'args: ["--passphrase", "@"]',
    "args:\n  - --account-key\n  - @\n",
    "tool --passphrase $(echo @)",
    # R8S-3: XML name/value attributes, either order
    '<env name="APP_KEY" value="base64:B64"/>',
    '<server value="@" name="APP_KEY"/>',
    "<const name='API_SECRET' value='@'/>",
    '<add key="Stripe_Key" value="@" />',
    '<add value="@"\n     key="SigningKey" />',
    '<property name="hibernate.connection.password" value="@"/>',
    # R8S-4: Windows setters and pipes into secret stores
    'setx APP_KEY "@"',
    "setx /M API_TOKEN @",
    'set "APP_KEY=@"',
    "set DB_PASS=@",
    '$env:APP_KEY = "@"',
    'echo "@" | docker secret create db_password -',
    'printf "%s" "@" | docker secret create db_password -',
    "printf @ | kubectl create secret generic x --from-file=k=/dev/stdin",
    'echo "@" > /run/secrets/db_password',
    'echo "@" | passwd --stdin app',
    # R8S-5: escapes before a vendor token
    'k = "a=1\\u0026\\u003dGH"',
    'k = "x\\u000aGH"',
    'k = "x\\x3dGH"',
    'u = "r?t=%253DGH"',
]


@pytest.mark.parametrize("case", LEAKS)
def test_secret_is_redacted(case: str) -> None:
    secret = GH if "GH" in case else B64 if "B64" in case else FAKE
    text = case.replace("GH", GH).replace("B64", B64).replace("@", secret)
    out, count = redact_content(text)
    assert secret not in out and count, out
    assert out.count("\n") == text.count("\n")


CLEAN = [
    "gpg --passphrase $GPG_PASS -d x",
    'gpg --passphrase "${GPG_PASS}" -d x',
    "gpg --passphrase $(cat pass1.txt) -d x",
    "gpg --passphrase-fd 0 -d x",
    "ssh --key-file ~/.ssh/id_ed25519 host",
    "curl --key certs/client1.key https://example.invalid",
    "tool --token-env CI_TOKEN_V2",
    "tool --auth-type basic",
    "tool --auth-mode oauth2-v2",
    "tool --password-file /run/secrets/db1",
    "docker login --password-stdin",
    "openssl rsa -passin pass:$PASS1",
    "tool --no-password mydb_v2",
    "tool --token-url https://auth.example.invalid/oauth2",
    "tool --max-tokens 4096000",
    "tool --bypass-check build_v2x",
    "tool --keyboard layout_us1",
    '<add key="SortKey" value="CreatedAt" />',
    '<env name="APP_KEY" value="${APP_KEY}"/>',
    '<property name="password.file" value="/etc/app/pass1"/>',
    '<input name="token" value="{{ csrf_token }}">',
    'setx TOKEN_PATH "C:\\tokens\\v2"',
    "set PASSWORD_FILE=C:\\secrets\\db1",
    "$env:TOKEN_URL = 'https://auth.example.invalid/v2'",
    'echo "$TOKEN" | docker login --password-stdin',
    'echo "build_v2" | grep build',
]


@pytest.mark.parametrize("case", CLEAN)
def test_ordinary_code_is_kept(case: str) -> None:
    assert redact_content(case) == (case, 0)


def _fill(unit: str, size: int = 1_000_000) -> str:
    return (unit * (size // len(unit) + 1))[:size]


# R8S-6, R8S-7, R8S-8: every pass over one file stays roughly linear; the quadratic
# versions took minutes.
SLOW_SHAPES = {
    "minified_js": _fill("function a(b){var token=b.t;if(token){return {c:1,d:[2]}}return {}};"),
    "json_line": "{" + _fill('"reset_password":"Reset your password now","token":"Has expired",'),
    "yaml_names": _fill("  name: PASSWORD\n"),
    "unclosed_default": "${PASSWORD:-" * 10000,
    "password_brace": _fill("password: { "),
}


def _cpu(text: str) -> float:
    start = time.process_time()
    redact_content(text)
    return time.process_time() - start


@pytest.mark.parametrize("shape", SLOW_SHAPES)
def test_pathological_input_is_linear(shape: str) -> None:
    # Scaling, not seconds: a loaded CI runner is several times slower than a desktop.
    text = SLOW_SHAPES[shape]
    small, large = _cpu(text[: len(text) // 16]), _cpu(text[: len(text) // 4])
    assert large < 1 or large < 10 * small  # 4x the input: linear is 4x, quadratic 16x
