"""Review round 7: structural redaction rules (defaults, YAML subtrees, flags, boundaries)."""

from __future__ import annotations

import pytest

from repo2graph.security import redact_content

FAKE = "Zq" + "7Kd9fLm2" + "Xc8Vb4Nt6"  # built at runtime: no token literal in the file
GH = "gh" + "p_" + "a1B2" * 9
AWS = "AK" + "IA" + "A1B2" * 4

LEAKS = [
    # R7S-1: shell and compose defaults
    'export DB_PASSWORD=${DB_PASSWORD:-"@"}',
    "export DB_PASSWORD=${DB_PASSWORD:-'@'}",
    'ARG PASSWORD=${P:-"@"}',
    'PASSWORD: ${PASSWORD:-"@"}',
    'db_password: ${DB_PW:="@"}',
    "db_password: ${DB_PW:=@}",
    "db_password: ${DB_PW:@}",
    "db_password: !ENV ${DB_PW:@}",
    'x = "${API_TOKEN-@}"',
    'run: echo ${API_TOKEN:="@"}',
    # R7S-2: flags in list form
    'command: ["redis-server", "--requirepass", "@"]',
    "command: [redis-server, --masterauth, @]",
    "args:\n  - --requirepass\n  - @",
    'args:\n  - "--requirepass"\n  # why\n  - "@"',
    'CMD ["app",\n  "--api-key",\n  "@"]',
    # R7S-3: YAML subtrees and name/value entries
    "password:\n  value: @",
    'password:\n  default: "@"',
    "password: {value: @}",
    "password:\n  - @",
    "password:\n- @",
    "db_password:\n  nested:\n    deeper: @\n",
    "password: [@]",
    '"password": {\n  "value": "@"\n}',
    "- value: @\n  name: PASSWORD",
    "- name: PASSWORD\n  # c\n  value: @",
    "env:\n  - value: @\n    # c\n    name: DB_PASSWORD\n",
    "- name: PASSWORD\n  other: 1\n  value: '@'",
    # R7S-4: anchors and tags
    "password: &a !!str @",
    "password: !<tag:yaml.org,2002:str> @",
    "password:\n  !!str @",
    "password: &a\n  @",
    "- name: PASSWORD\n  value: !!str @",
    "- name: PASSWORD\n  value: &v\n    !custom @",
    # R7S-5: substitution, here-string, ssh-keygen, tuples
    "PASSWORD=$(echo @)",
    "PASSWORD=`echo @`",
    'PASSWORD=$(printf %s "@")',
    'read -r PASSWORD <<< "@"',
    "docker login -u u --password-stdin <<< @",
    "ssh-keygen -N @ -f k",
    'ssh-keygen -t ed25519 -N "@" -f k',
    'run(["ssh-keygen", "-N", "@"])',
    'password, user = "@", "bob"',
    '(user, password) = ("bob", "@")',
    'user, password := "bob", "@"',
    'const [token, id] = ["@", 1]',
    # R7S-6: a token after an escape or percent-encoding
    'k = "a\\nGH"',
    'u = "r?t=%3DGH"',
    "Authorization%3A%20Bearer%20GH",
    'k = "x\\tAWS"',
]


def _fill(case: str) -> tuple[str, str]:
    secret = GH if "GH" in case else AWS if "AWS" in case else FAKE
    return case.replace("GH", GH).replace("AWS", AWS).replace("@", secret), secret


@pytest.mark.parametrize("case", LEAKS)
def test_secret_is_redacted(case: str) -> None:
    text, secret = _fill(case)
    out, count = redact_content(text)
    assert secret not in out and count
    assert out.count("\n") == text.count("\n")


CLEAN = [
    # R7S-7: annotations and references
    "def __init__(self, token_verifier: TokenVerifier, x: int):",
    "    refresh_token: RefreshTokenT,",
    "    token: CancellationToken,",
    "    private_key: Ed25519PrivateKey | Ed448PrivateKey,",
    "def f(self, token: CancellationToken) -> None:",
    "    pass_context = jinja2.pass_context",
    # the structural rules leave these alone
    "secrets:\n  - db_password_v2\n  - api-token\n",
    "password:\n  type: string\n  minLength: 8\n  description: The password\n",
    "secret:\n  secretName: tls-cert-v2\n  items:\n    - key: tls.crt\n      path: cert1.pem\n",
    "- name: DB_PASSWORD\n  valueFrom:\n    secretKeyRef:\n      name: db-creds-v2\n      key: password\n",
    "password:\n  Fn: !Ref DbPassword2\n",
    "token:\n  color: '#ff0000'\n",
    "password: ${DB_PASSWORD:-${OTHER}}",
    "password: ${DB_PASSWORD_FILE:-/run/secrets/x1}",
    "MAX_TOKENS: ${MAX_TOKENS:-409600}",
    "password, user = form.password2, 'bob'",
    'command: ["x", "--password-file", "/run/secrets/db1"]',
    'PASSWORD=$(cat "$FILE")',
    "PRIVATE_KEY_FORMAT: ${PRIVATE_KEY_FORMAT:-pkcs8-pem}",
    '"secrets": ["prod/db_password_v2", "prod/api"]',
    'add_argument(\n    "--token",\n    default=None,\n)',
    "apiKey:\n    getToken(),\n",
    '{\n  "resources/Auth/ConfirmPassword.vue": {\n    "file": "a1.js",\n    "imports": [\n      "_Button.931d2859.js"\n    ]\n  }\n}',
    '"--token": {\n  "class": "_StoreAction",\n}',
]


@pytest.mark.parametrize("case", CLEAN)
def test_ordinary_code_is_kept(case: str) -> None:
    assert redact_content(case) == (case, 0)


def test_percent_encoded_url_password_stays_redacted() -> None:
    # the R7S-6 boundary mask must not blank `%40` inside the password rules' own values
    out, _ = redact_content("url = 'postgres://user:p%40ss@db.invalid:5432/x'")
    assert "p%40ss" not in out
