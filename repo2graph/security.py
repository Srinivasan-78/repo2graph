"""Centralized secret detection, content scanning, and redaction utilities.

Provides:
- Path-based secret classification (_is_secret_path).
- Content-aware secret scanning for AWS keys, tokens, private keys, JWTs, and DB URLs.
- Line-preserving redaction for chunks and code representations.
- Depth-bounded and cycle-safe sanitization for audit logs and structured events.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

# File extensions that typically contain secrets/credentials.
SECRET_EXTS = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".pkcs12",
        ".p8",
        ".asc",
        ".gpg",
        ".der",
        ".cer",
        ".crt",
        ".ovpn",
        ".kubeconfig",
        # Azure publish profiles: deployment credentials in clear.
        ".publishsettings",
        ".kdbx",
        ".keystore",
        ".jks",
        ".secret",
        ".secrets",
        ".keytab",
        ".ppk",
        # Terraform state and inputs hold plaintext passwords and keys;
        # `.tfstate.backup` is reached through BACKUP_SUFFIXES.
        ".tfstate",
        ".tfvars",
        ".tfvars.json",
    }
)

# Config formats that may contain credentials if combined with sensitive keywords.
SECRET_CONFIG_EXTS = frozenset(
    {
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".ini",
        ".env",
        ".properties",
        ".conf",
        ".cfg",
        ".txt",
    }
)

# Keywords indicating sensitive files.
SECRET_KEYWORDS = (
    "secret",
    "credential",
    "token",
    "service-account",
    "service_account",
    "password",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    # Firebase names a downloaded Admin SDK key `<project>-firebase-adminsdk-<id>.json`;
    # the SECRET_CONFIG_EXTS gate below keeps `adminsdk.py`-style code indexable.
    "adminsdk",
)

# Exact filenames that are always treated as sensitive.
SECRET_EXACT_NAMES = frozenset(
    {
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".terraformrc",
        ".dockercfg",
        ".git-credentials",
        ".pgpass",
        ".htpasswd",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "kubeconfig",
        "htpasswd",
        # The names below match no extension and no SECRET_KEYWORDS substring
        # ("settings" is not "secret", bare "pass" is not "password").
        # kubeadm's cluster-admin credentials.
        "admin.conf",
        # Windows spellings of `.pgpass` and `.netrc`.
        "pgpass.conf",
        "_netrc",
        # Ansible vault password file: decrypts every vaulted secret.
        ".vault_pass",
        ".vault-password",
        # Azure Functions local settings: connection strings and AccountKeys.
        "local.settings.json",
        # ASP.NET / IIS: connection strings and machine keys.
        "web.config",
        # NuGet feed credentials (plaintext or reversibly encrypted).
        "nuget.config",
        # MySQL client credentials.
        ".my.cnf",
        # s3cmd and boto: AWS access key and secret key.
        ".s3cfg",
        ".boto",
        # Composer's credential store (but see I18N_AMBIGUOUS_NAMES).
        "auth.json",
        # WordPress: DB_PASSWORD and auth salts.
        "wp-config.php",
        # Rails encrypted credentials, beside the `master.key` that decrypts them.
        "credentials.yml.enc",
        # A downloaded GCP service-account key. Exact name only: `keys.json` and
        # `keymap.json` stay indexable.
        "key.json",
    }
)

#: Suffixes an editor or `cp` appends. A backup holds what the original holds,
#: so `_is_secret_path` strips them and asks again. `.backup` is Terraform's.
BACKUP_SUFFIXES = (".bak", ".backup", ".old", ".orig", ".save", ".swp", ".tmp", "~")

#: Environments in the dotless dotenv spelling (`env.production`). An explicit
#: set, not every `env.*`: `env.py`, `env.ts` and `env.go` are ordinary modules.
DOTENV_ENVIRONMENTS = frozenset(
    {
        "local",
        "dev",
        "development",
        "test",
        "testing",
        "stage",
        "staging",
        "prod",
        "production",
        "secret",
        "secrets",
    }
)

# Directory names that always contain sensitive files.
SECRET_DIR_NAMES = frozenset(
    {
        ".ssh",
        ".aws",
        ".kube",
        ".gnupg",
        "secrets",
        "credentials",
    }
)

# Vendor credential files whose bare name ("config.json") is too generic to
# blocklist. Matched as a whole-segment path suffix, lowercase, "/"-normalized.
SECRET_PATH_SUFFIXES = (
    ".docker/config.json",
    ".m2/settings.xml",
    ".gradle/gradle.properties",
    ".config/gh/hosts.yml",
)

# `appsettings.<env>.json`, but not the base `appsettings.json`; applied to the
# lowercased final segment.
APPSETTINGS_OVERLAY_RE = re.compile(r"^appsettings\..+\.json$")

SECRET_WORD_RE = re.compile(r"[a-z0-9]+")

# Field names whose *value* is a credential whatever it looks like.
# `dockerconfigjson`'s base64 blob passes no shape test, so the name is the signal.
SECRET_KEY_RE = re.compile(
    r"(pass(word|wd)?|secret|token|api[-_]?key|auth|credential|private[-_]?key"
    r"|session|cookie|bearer|signature|access[-_]?key|dockerconfigjson)",
    re.I,
)

# Exact field names that match SECRET_KEY_RE but hold a shape, not a credential
# (`auth_modes`, `budget_tokens`). An allowlist rather than a narrower
# SECRET_KEY_RE, so names nobody has written yet still redact; their values
# still go through the shape, URL and path checks.
NON_SECRET_KEYS = frozenset({"auth_modes", "budget_tokens", "result_tokens", "max_tokens"})

# Sensitive query parameters to redact in logged URLs.
SENSITIVE_QUERY_PARAMS_RE = re.compile(
    r"(?i)([?&](?:token|key|api[-_]?key|secret|password|auth|access[-_]?token)=)([^&#]+)"
)

# PEM BEGIN and END are separate patterns paired by `_pem_spans`: one pattern
# with a lazy body to an optional END is quadratic on attacker-supplied text
# full of unterminated BEGINs.
#
# The label bound is a linear-time guarantee, not tidiness: the class contains
# every character of the `PRIVATE KEY` literal after it, so an unbounded `*`
# (or `*+`, which would also uncap the label) backtracks the whole tail at every
# BEGIN offset (~90 s on 1 MB of incomplete headers). `{0,40}` still admits
# every real label (`ENCRYPTED RSA`, `OPENSSH`, ...).
_PEM_LABEL = r"[-A-Z0-9_ ]{0,40}"
# Three armour families: PEM, PGP (`KEY BLOCK-----`) and SSH2 (four dashes).
_PEM_CORE = rf"-----BEGIN {_PEM_LABEL}PRIVATE KEY-----"
_PGP_BEGIN = r"-----BEGIN PGP PRIVATE KEY BLOCK-----"
_SSH2_BEGIN = rf"---- BEGIN {_PEM_LABEL}PRIVATE KEY ----"
PEM_BEGIN_RE = re.compile(rf"(?:{_PEM_CORE}|{_PGP_BEGIN}|{_SSH2_BEGIN})")
PEM_END_RE = re.compile(
    rf"(?:-----END {_PEM_LABEL}PRIVATE KEY-----"
    rf"|-----END PGP PRIVATE KEY BLOCK-----"
    rf"|---- END {_PEM_LABEL}PRIVATE KEY ----)"
)
# PuTTY keys have no END armour to pair with, so the header is a plain marker.
PUTTY_KEY_RE = re.compile(r"PuTTY-User-Key-File-\d+:")
# The header is diagnostic; `_ansible_vault_spans` extends it over the hex body.
_ANSIBLE_VAULT_RE = re.compile(r"\$ANSIBLE_VAULT;1\.[12];AES256")
_HEX_LINE_RE = re.compile(r"[ \t]*[0-9a-fA-F]{1,512}[ \t]*\r?")
# A line of PEM body: base64, as long as a real key's (64 by convention). Its
# last line can be short (a PGP `=AbCd` checksum too): only beside the END.
_B64_LINE_RE = re.compile(r"[ \t]*[A-Za-z0-9+/]{16,512}={0,2}[ \t]*\r?")
_B64_TAIL_RE = re.compile(r"[ \t]*=?[A-Za-z0-9+/]{1,512}={0,2}[ \t]*\r?")
# Between a BEGIN and the body: `Proc-Type:`/`DEK-Info:`/`Version:`/`Comment:`
# headers and the blank line after them.
_PEM_PREAMBLE_RE = re.compile(r"[ \t]*(?:[A-Za-z][A-Za-z0-9-]{0,40}:[^\n]{0,512})?\r?")


def _b64_run_after(text: str, pos: int) -> int:
    """The end of the key body that starts on the line at `pos` (a line start).

    Header lines and blanks before the body are crossed; the body ends at the
    first line that is not base64 (a short final line included). Returns
    `pos - 1` (the newline before it) when no body line follows.
    """
    end, body = pos - 1, False
    while 0 < pos < len(text):
        eol = text.find("\n", pos)
        eol = len(text) if eol < 0 else eol
        if _B64_LINE_RE.fullmatch(text, pos, eol) or (
            body and _B64_TAIL_RE.fullmatch(text, pos, eol)
        ):
            end, body = eol, True
        elif body or not _PEM_PREAMBLE_RE.fullmatch(text, pos, eol):
            break
        pos = eol + 1
    return end


def _b64_run_before(text: str, start: int, floor: int) -> int:
    """`start` moved back over the base64 lines before its line, never below `floor`.

    The line right above the END may be short (the body's last line).
    """
    bol = text.rfind("\n", floor, start) + 1 or floor
    first = True
    while bol > floor:
        prev = max(text.rfind("\n", floor, bol - 1) + 1, floor)
        line_re = _B64_TAIL_RE if first else _B64_LINE_RE
        if not line_re.fullmatch(text, prev, bol - 1):
            break
        bol, first = prev, False
    # No body above: keep the code before the marker on its own line.
    return start if first else min(start, bol)


# Types whose spans come from a dedicated pass; their entry below is still the
# shape test `_classify_secret_shape` uses.
PAIRED_TYPES = frozenset({"private_key", "ansible_vault_blob"})

# The rest of a URL password that itself contains `@` (`p@ss`): it runs to the
# last `@` of the authority. Stopping at whitespace, `/`, `?`, `#` or a closing
# delimiter keeps a match inside its own URL; possessive, so it stays linear.
_URL_USERINFO_TAIL = r"""(?:@[^/\s@?#"'`<>]*+(?=@))*+"""

# (type_name, regex). Order matters when two patterns match the same span
# (`sk-ant-...` is also an `openai_key`): matches are appended in tuple order and
# sorted stably, so the more specific vendor pattern must come first.
CONTENT_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[-0-9A-Za-z]{10,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[-A-Za-z0-9_]{20,}\b")),
    ("google_key", re.compile(r"\bAIza[-0-9A-Za-z_]{35}\b")),
    ("google_oauth_client_secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b")),
    ("stripe_webhook_secret", re.compile(r"\bwhsec_[A-Za-z0-9]{20,}\b")),
    ("npm_token", re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b")),
    ("pypi_token", re.compile(r"\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{20,}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("digitalocean_token", re.compile(r"\bdop_v1_[a-f0-9]{20,}\b")),
    ("shopify_token", re.compile(r"\bshp(?:at|ss)_[a-fA-F0-9]{20,}\b")),
    ("sendgrid_key", re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("hashicorp_vault_token", re.compile(r"\bhv[sb]\.[A-Za-z0-9_-]{20,}\b")),
    ("ansible_vault_blob", _ANSIBLE_VAULT_RE),
    # An Azure Storage SAS query string (`sv=...&...&sig=...`) is a bearer credential.
    (
        "azure_storage_sas_token",
        re.compile(r"\bsv=\d{4}-\d{2}-\d{2}&(?:[^&\s\"'<>]+&){1,10}sig=[A-Za-z0-9%+/]{20,}"),
    ),
    ("slack_webhook_url", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/+]{20,}")),
    (
        "teams_webhook_url",
        re.compile(r"https://[a-z0-9.-]+\.webhook\.office\.com/webhookb2/[A-Za-z0-9@/_-]{20,}"),
    ),
    (
        "discord_webhook_url",
        re.compile(r"https://discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]{20,}"),
    ),
    ("private_key", PEM_BEGIN_RE),
    # Not in PAIRED_TYPES: PuTTY keys carry no END marker to pair with.
    ("putty_private_key", PUTTY_KEY_RE),
    (
        "jwt",
        # Linear without a ceiling, so a token with a huge claims segment is
        # still redacted: possessive segments are scanned once, and the
        # lookbehind starts a match only at the head of a run of segment chars.
        # The tail ends where the segment characters end, not at `\b`: a
        # signature ending in `-` before a quote has no word boundary there.
        # Two branches: the unbounded one starts only at the head of a run of
        # segment characters (linear); the bounded one keeps the old `\b` start
        # for a token right after a hyphen (`session-eyJ...`), where the ceilings
        # keep the rescan linear.
        re.compile(
            r"(?<![-A-Za-z0-9_])eyJ[-A-Za-z0-9_]{10,}+\.eyJ[-A-Za-z0-9_]{10,}+\."
            r"[-A-Za-z0-9_]++(?![-A-Za-z0-9_])"
            r"|\beyJ[-A-Za-z0-9_]{10,4096}+\.eyJ[-A-Za-z0-9_]{10,65536}+\."
            r"[-A-Za-z0-9_]++(?![-A-Za-z0-9_])"
        ),
    ),
    (
        "basic_auth_url",
        # `host:443?contact=a@b` holds no credential: a numeric port followed by
        # a query or fragment is not a password. A password may itself hold `?`
        # or `#` (`u:pa#ss@host`), so only that port shape is excluded.
        re.compile(
            rf"\b[a-z][a-z0-9+.-]{{0,63}}://[^/\s:@?#]+:(?!\d+[?#])[^/\s@]+{_URL_USERINFO_TAIL}@"
        ),
    ),
)


# A literal each pattern cannot match without, checked with `in` before its
# regex runs (#456). Each needle must be implied by its pattern, or the fast path
# misses what the slow path finds. A type missing here always runs its regex.
_PATTERN_NEEDLES: dict[str, tuple[str, ...]] = {
    "aws_access_key": ("AKIA", "ASIA"),
    "github_fine_grained_pat": ("github_pat_",),
    "github_token": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
    "gitlab_token": ("glpat-",),
    "slack_token": ("xox",),
    "anthropic_key": ("sk-ant-",),
    "openai_key": ("sk-",),
    "google_key": ("AIza",),
    "google_oauth_client_secret": ("GOCSPX-",),
    "stripe_key": ("_live_",),
    "stripe_webhook_secret": ("whsec_",),
    "npm_token": ("npm_",),
    "pypi_token": ("pypi-AgEIcHlwaS5vcmc",),
    "huggingface_token": ("hf_",),
    "digitalocean_token": ("dop_v1_",),
    "shopify_token": ("shpat_", "shpss_"),
    "sendgrid_key": ("SG.",),
    "hashicorp_vault_token": ("hvs.", "hvb."),
    "azure_storage_sas_token": ("sig=",),
    "slack_webhook_url": ("https://hooks.slack.com/services/",),
    "teams_webhook_url": (".webhook.office.com/webhookb2/",),
    "discord_webhook_url": ("/api/webhooks/",),
    "putty_private_key": ("PuTTY-User-Key-File-",),
    "jwt": ("eyJ",),
    "basic_auth_url": ("://",),
}

# Docker registry logins: `"auth": "<base64 user:password>"`. Too common a key
# for the secret-word rules, so only this exact JSON shape matches.
DOCKER_AUTH_RE = re.compile(r"\"auth\"\s*:\s*\"(?P<value>[A-Za-z0-9+/]{12,1024}={0,2})\"")

# In a Kubernetes `Secret` every `data:` value is a credential under an arbitrary
# key name, so the manifest kind is the signal rather than the key.
_K8S_SECRET_KIND_RE = re.compile(r"(?m)^kind:[ \t]*[\"']?Secret[\"']?[ \t]*$")
_K8S_DATA_RE = re.compile(r"(?m)^(?P<indent>[ \t]*)(?:data|stringData):[ \t]*$")
_K8S_KEY_RE = re.compile(r"[ \t]+[\"']?[-\w.]{1,253}[\"']?:")


def _k8s_secret_spans(text: str) -> list[tuple[int, int]]:
    """Value spans of every `data:`/`stringData:` entry in a k8s Secret manifest.

    A multi-document file holding any Secret is treated whole, so a ConfigMap
    beside it is redacted too; over-redaction is the safe side of that line.
    """
    if not _K8S_SECRET_KIND_RE.search(text):
        return []
    spans: list[tuple[int, int]] = []
    for block in _K8S_DATA_RE.finditer(text):
        indent = len(block.group("indent"))
        pos = block.end() + 1
        while pos < len(text):
            eol = text.find("\n", pos)
            eol = len(text) if eol < 0 else eol
            line = text[pos:eol]
            lead = len(line) - len(line.lstrip(" \t"))
            if line.strip() and lead <= indent:
                break
            # The value after `key:`, or a whole continuation line of a block value.
            m = _K8S_KEY_RE.match(line)
            start = m.end() if m else lead
            end = len(line.rstrip(" \t\r"))
            start = end - len(line[start:end].lstrip(" \t"))
            if start < end:
                spans.append((pos + start, pos + end))
            pos = eol + 1
    return spans


def _ansible_vault_spans(text: str) -> list[tuple[int, int]]:
    """The vault header plus the hex payload under it (an offline-guessing target)."""
    spans: list[tuple[int, int]] = []
    for m in _ANSIBLE_VAULT_RE.finditer(text):
        end = m.end()
        pos = text.find("\n", end) + 1
        while 0 < pos < len(text):
            eol = text.find("\n", pos)
            eol = len(text) if eol < 0 else eol
            if not _HEX_LINE_RE.fullmatch(text, pos, eol):
                break
            end = eol
            pos = eol + 1
        spans.append((m.start(), end))
    return spans


def _pem_spans(text: str) -> list[tuple[int, int]]:
    """Span of every PEM private-key block, in one linear pass.

    Each BEGIN takes the first END after it. A key cut by a chunk boundary
    leaves halves: an unterminated BEGIN runs on over the key body after it,
    and an END no BEGIN took runs back over the body before it. Each stretch of
    text is scanned at most once (a cursor, and a floor for the backward runs),
    so this is O(n).
    """
    end_matches = list(PEM_END_RE.finditer(text))
    ends = [m.end() for m in end_matches]
    taken: set[int] = set()
    spans: list[tuple[int, int]] = []
    next_end = 0
    consumed_to = 0  # mirror finditer: never start a match inside an earlier one
    run_from = -1  # the line after the last unterminated BEGIN's line; its run is known
    run_end = 0
    for begin in PEM_BEGIN_RE.finditer(text):
        if begin.start() < consumed_to:
            continue
        while next_end < len(ends) and ends[next_end] <= begin.end():
            next_end += 1
        if next_end < len(ends):
            spans.append((begin.start(), ends[next_end]))
            consumed_to = ends[next_end]
            taken.add(next_end)
            next_end += 1
            continue
        # Another BEGIN on the same line shares that line's body run.
        if begin.end() >= run_from:
            nl = text.find("\n", begin.end())
            run_from = len(text) if nl < 0 else nl + 1
            run_end = _b64_run_after(text, run_from) if nl >= 0 else -1
        consumed_to = max(begin.end(), run_end)
        spans.append((begin.start(), consumed_to))
    paired, j = list(spans), 0  # in order: one forward pointer keeps this linear
    floor = 0
    for i, m in enumerate(end_matches):
        while j < len(paired) and paired[j][1] <= m.start():
            floor = max(floor, paired[j][1])
            j += 1
        inside = j < len(paired) and paired[j][0] <= m.start()
        if i not in taken and not inside:
            spans.append((_b64_run_before(text, m.start(), floor), m.end()))
        floor = max(floor, m.end())
    return sorted(spans)


DB_URL_RE = re.compile(
    r"\b((?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|couchdb):\/\/[^\/\s:@]*:)"
    # The lookahead requires a host; the tail then moves past any `@` in the password.
    rf"([^\/\s@]+(?=@[^\/\s]+\b){_URL_USERINFO_TAIL})(@)",
    re.I,
)

# Credential assignments: api_key = "...", DB_PASSWORD = "hunter2..."
ASSIGNMENT_RE = re.compile(
    r"""(?i)(?:^|(?<=[^A-Za-z0-9_]))([A-Za-z0-9_.-]{0,40}?(?:pass(?:word|wd)|secret|token|api[-_]?key|auth[-_]?key|access[-_]?token)(?P<suffix>[A-Za-z0-9_.-]{0,40}?)\s*[:=]\s*(?P<vq>["']))(?P<value>[A-Za-z0-9_\-\.\+\/=]{6,}|(?:(?!(?P=vq))[^\\\s]|\\[^\r\n]){6,1024})(?P=vq)"""
)
_PLAIN_VALUE_RE = re.compile(r"[A-Za-z0-9_\-.+/=]+")

# Quoted-key credential pairs (`"password": "..."`, `'password': '...'`) and
# YAML `db_password: "..."` at line start, which ASSIGNMENT_RE (quote right
# after `[:=]`) misses. Affixes and value are length-bounded so the scan stays
# linear. The value admits JSON escapes but no raw whitespace: a space means
# prose ("Enter your password"), and no newline keeps redaction line-preserving.
JSON_SECRET_RE = re.compile(
    r"(?im)(?:(?P<kq>[\"'])|^[ \t]*(?:-[ \t]+)?)"
    r"[A-Za-z0-9_.-]{0,40}?"
    r"(?:pass(?:word|wd)|secret|token|api[-_]?key|access[-_]?key|private[-_]?key"
    r"|dockerconfigjson)"
    r"(?P<suffix>[A-Za-z0-9_.-]{0,40})(?(kq)(?P=kq))\s*:\s*(?P<vq>[\"'])"
    r"(?P<value>(?:(?!(?P=vq))[^\\\s]|\\[^\r\n]){8,1024})(?P=vq)"
)

# Unquoted values: YAML, .env/.ini/.properties, ADO/JDBC connection strings
# (`Password=hunter2;`), Azure `AccountKey=`, kubeconfig `client-key-data:`.
# The key set is wider than the quoted rules' (bare `pass`, `pwd`), which is why
# `scan_content_secrets` judges these values strictly. The value carries no
# whitespace, quote, `;`, `&` or paren (`token = get_token()` is a call).
# Length-bounded on both sides of the key so the scan stays linear.
_UNQUOTED_VALUE_CHAR = r"[^\s\"';&()]"
UNQUOTED_SECRET_RE = re.compile(
    r"(?im)(?:^|[^A-Za-z0-9_])"
    r"(?P<key>[A-Za-z0-9_.\- ]{0,40}?"
    r"(?:pass(?:word|wd)?|pwd|secret|token|api[-_]?key|auth[-_]?key|access[-_]?token"
    r"|accountkey|client[-_]key[-_]data|\.?dockerconfigjson)"
    r"(?P<suffix>[A-Za-z0-9_.-]{0,40}?))"
    r"[ \t]*[:=][ \t]*"
    rf"(?P<value>{_UNQUOTED_VALUE_CHAR}{{6,1024}})"
)

#: A secret word followed by one of these names a property of the credential
#: (`tokenUrl`, `secretName`, `token_type`, `password_policy`), not the credential.
_NON_SECRET_SUFFIX_RE = re.compile(
    r"(?i)^[_.-]?(?:url|uri|endpoint|name|field|header|izer|type|id|length|policy)"
)

#: More of the same, for the wide quoted rule: what the key names (`tokenColor`,
#: `PASSWORD_REGEX`), or a value that is a URL, a colour or a shell/Ruby reference.
_NON_SECRET_QUOTED_RE = re.compile(
    r"""(?i:(?:regexp?|pattern|colou?r|bg|background|selector|file|path)\s*[:=]\s*["'])"""
    r"""|["'](?:\#[0-9a-fA-F]{3,8}|\$[A-Z_][A-Z0-9_]*|\$\(.*\)|\$env:\w+|%\w+%|\#\{.*\})["']$"""
    r"""|://"""
)

#: Values that are placeholders rather than credentials: `${DB_PASSWORD}`,
#: `{{ secret }}`, `<your-token>`, `%(pw)s`, `********`, `xxxxxxxx`.
_JSON_PLACEHOLDER_RE = re.compile(r"^(?:\$\{.*|\{\{.*|<.*>|%\(.*|(.)\1*)$")

#: A whole `<...>` placeholder, spaces allowed, on one line.
_ANGLE_PLACEHOLDER_RE = re.compile(r"<[^<>\n]{1,80}>")

#: A value that is only code: an identifier, a dotted path, or `os.environ[`.
#: Digits are deliberately absent: every generated credential carries one, so
#: `hunter2xyz` stays redacted while `process.env.API_KEY` does not.
_CODE_SHAPED_VALUE_RE = re.compile(r"[A-Za-z_][A-Za-z_.\[\]]*")
#: The same up to a comma or `|`: a keyword argument (`budget_tokens=budget,`) or
#: a type (`Callable[[str],`, `str|None`). Only for those, never `password: Abc,`.
_CODE_ARG_VALUE_RE = re.compile(r"[A-Za-z_][A-Za-z_.\[\],|]*")
_SNAKE_IDENT_RE = re.compile(r"[a-z_][a-z0-9_.]*|[A-Z][A-Z_]*")
_SUBSCRIPT_TYPE_RE = re.compile(r"[A-Za-z_][\w.]*\[")
_UNION_TYPES = frozenset(
    {"None", "str", "int", "float", "bytes", "bool", "list", "dict", "tuple", "set", "Any"}
)


def _is_code_argument(text: str, m: re.Match[str], value: str) -> bool:
    """`f(budget_tokens=budget,` or `secret: Callable[[str], bool]`, not a credential.

    The context must say so, not punctuation in the value: `PASSWORD=Horse,` and
    `password: Correct|Horse` stay secrets.
    """
    if not _CODE_ARG_VALUE_RE.fullmatch(value):
        return False
    sep = text[max(0, m.start("value") - 64) : m.start("value")].rstrip(" \t")[-1:]
    ident = value.rstrip(",)")
    if sep == "=":
        # A keyword argument: `(` or `,` before the key and an identifier value,
        # or a CONSTANT_NAME on a continuation line (`    max_tokens=MAX_TOKENS,`).
        before = text[max(0, m.start("key") - 64) : m.start("key")].rstrip(" \t")[-1:]
        if not _SNAKE_IDENT_RE.fullmatch(ident):
            return False
        return before in ("(", ",") or (ident.isupper() and value.endswith(","))
    if sep == ":":
        if _SUBSCRIPT_TYPE_RE.match(value):  # `Callable[...]`, `Dict[str,int]`
            return True
        parts = ident.split("|")
        return len(parts) > 1 and all(p in _UNION_TYPES for p in parts)
    return False


def _json_secret_value_ok(value: str) -> bool:
    """True if a value under a secret-ish key looks like a real credential.

    A letter and a digit, or three of lower/upper/digit/symbol: keeps i18n labels
    such as `"Passwort"` indexable while every generated key is caught.
    """
    if _JSON_PLACEHOLDER_RE.match(value):
        return False
    lower = any(c.islower() for c in value)
    upper = any(c.isupper() for c in value)
    digit = any(c.isdigit() for c in value)
    symbol = any(not c.isalnum() for c in value)
    if digit and (lower or upper):
        return True
    return lower + upper + digit + symbol >= 3


# Every keyword alternative of ASSIGNMENT_RE, JSON_SECRET_RE and
# UNQUOTED_SECRET_RE contains one of these on its match's first line, so those
# rules run only from such lines and still find the same matches (#456).
_KEYWORD_HINT_RE = re.compile(r"(?i)pass|pwd|secret|token|key|dockerconfigjson")
_NONBLANK_LINE_RE = re.compile(r"\s*\S[^\n]*")


def _keyword_windows(text: str) -> list[tuple[int, int, int]]:
    """(line start, line end, scan end) for each line holding a keyword hint.

    The scan end reaches two non-blank lines further: between a key and its
    quoted value the rules allow whitespace, newlines included, before the
    separator and again before the opening quote.
    """
    windows: list[tuple[int, int, int]] = []
    pos = 0
    while (m := _KEYWORD_HINT_RE.search(text, pos)) is not None:
        start = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.end())
        end = len(text) if end < 0 else end
        scan_end = end
        for _ in range(2):
            nxt = _NONBLANK_LINE_RE.match(text, scan_end)
            if nxt is None:
                break
            scan_end = nxt.end()
        windows.append((start, end, scan_end))
        pos = end + 1
    return windows


def _keyword_matches(
    pattern: re.Pattern[str], text: str, windows: list[tuple[int, int, int]]
) -> list[re.Match[str]]:
    """`pattern`'s matches that start on a keyword line, in text order."""
    out: list[re.Match[str]] = []
    seen: set[tuple[int, int]] = set()
    for start, end, scan_end in windows:
        for m in pattern.finditer(text, start, scan_end):
            if m.start() >= end:
                break
            if m.span() not in seen:
                seen.add(m.span())
                out.append(m)
    return out


def _json_secret_spans(
    text: str, windows: list[tuple[int, int, int]] | None = None
) -> list[tuple[int, int]]:
    """Spans of the *values* of JSON credential pairs in `text`.

    A URL value is not exempt: `_NON_SECRET_SUFFIX_RE` judges the key, and a
    `webhookSecret` whose value is a webhook URL is exactly a secret.
    """
    return [
        (m.start("value"), m.end("value"))
        for m in _keyword_matches(
            JSON_SECRET_RE, text, _keyword_windows(text) if windows is None else windows
        )
        if not _NON_SECRET_SUFFIX_RE.match(m.group("suffix"))
        and _json_secret_value_ok(m.group("value"))
    ]


# Bidi overrides/isolates and zero-width characters (CVE-2021-42574, "Trojan
# Source"). U+FEFF past offset 0 is a zero-width no-break space, not a BOM.
HIDDEN_UNICODE_RE = re.compile("[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
# C0 controls (tab included), DEL, C1 controls, and U+2028/U+2029.
_CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")

#: Caps on a symbol's name and qualname, so a hostile repository cannot bloat
#: every artifact that repeats them.
MAX_SYMBOL_NAME_CHARS = 256
MAX_QUALNAME_CHARS = 1024


_LOWER_IDENT_RE = re.compile(r"[a-z_]+")
_LOWER_WORD_RE = re.compile(r"[a-z0-9_]+")
_TOKEN_CHARS_RE = re.compile(r"[A-Za-z0-9+/=_-]+")


def _has_digit_and_letter(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _escape_char(m: re.Match[str]) -> str:
    return f"\\u{ord(m.group(0)):04x}"


def has_unsafe_path_chars(path: str) -> bool:
    """True if `path` holds a control, line-separator or hidden character.

    Such a path can forge structure wherever it is printed (a newline starts a
    new `[cite: ...]` header in a pack), so discovery drops it.
    """
    return bool(_CONTROL_RE.search(path) or HIDDEN_UNICODE_RE.search(path))


def clean_identifier(name: str, cap: int = MAX_SYMBOL_NAME_CHARS) -> str:
    """`name` with control and hidden characters spelled out as `\\uXXXX`, capped."""
    name = _CONTROL_RE.sub(_escape_char, name)
    name = HIDDEN_UNICODE_RE.sub(_escape_char, name)
    return name[:cap]


def count_hidden_unicode(text: str) -> int:
    from ._native import get_rust_core

    rust = get_rust_core()
    if rust is not None:
        return rust.count_hidden_unicode(text)
    return len(HIDDEN_UNICODE_RE.findall(text))


def escape_hidden_unicode(text: str) -> str:
    """For text already inside a JSON string literal: `\\uXXXX` escapes that
    decode back to the same character, so the data is unchanged but the raw
    file no longer carries an invisible override."""
    return HIDDEN_UNICODE_RE.sub(_escape_char, text)


REDACTION_HASH_CHARS = 8
MAX_VALUE_CHARS = 512
ENTROPY_MIN_LEN = 24
MAX_SANITIZE_DEPTH = 12
MAX_CONTAINER_ITEMS = 128


def _fingerprint(value: str) -> str:
    """A short, stable, non-reversible tag for a redacted value."""
    digest = hashlib.blake2b(value.encode("utf8", "surrogateescape"), digest_size=16).hexdigest()
    return digest[:REDACTION_HASH_CHARS]


def redact(value: str, why: str) -> str:
    """Replace a secret with a structured tag useful for correlation."""
    return f"[redacted:{why} len={len(value)} fp={_fingerprint(value)}]"


#: Exact secret names that are also translation-bundle names
#: (`locales/en/auth.json`); not secret under a translation directory.
I18N_AMBIGUOUS_NAMES = frozenset({"auth.json"})
I18N_DIR_NAMES = frozenset(
    {"locale", "locales", "i18n", "l10n", "lang", "langs", "translations", "messages"}
)


def _in_secret_dir(parts: list[str], extra_dirs: Iterable[str] | None) -> bool:
    """True if any directory above the file is a secret directory or under an extra one."""
    extras = [d.replace("\\", "/").strip("/").lower() for d in extra_dirs or () if d and d.strip()]
    dir_names = SECRET_DIR_NAMES.union(d for d in extras if "/" not in d)
    if any(part in dir_names for part in parts[:-1]):
        return True
    dir_path = "/".join(parts[:-1])
    return any(dir_path == d or dir_path.startswith(d + "/") for d in extras)


def _name_is_secret(name: str, parts: list[str]) -> bool:
    """The exact-name, dotenv and extension rules for a lowercased file name."""
    if name in SECRET_EXACT_NAMES and not (
        name in I18N_AMBIGUOUS_NAMES and any(part in I18N_DIR_NAMES for part in parts[:-1])
    ):
        return True
    if name.startswith(".env") or name.endswith(".env") or ".env." in name:
        return True
    if name.startswith("env.") and name[len("env.") :] in DOTENV_ENVIRONMENTS:
        return True
    return any(name.endswith(ext) for ext in SECRET_EXTS)


def _strip_backup_suffixes(name: str) -> str:
    """`name` with every BACKUP_SUFFIXES layer removed (`id_rsa.bak~` -> `id_rsa`).

    Never strips a name down to nothing, so `.bak` alone stays `.bak`.
    """
    stem = name
    while True:
        for suffix in BACKUP_SUFFIXES:
            if stem.endswith(suffix) and len(stem) > len(suffix):
                stem = stem[: -len(suffix)]
                break
        else:
            return stem


def _keyword_is_secret(name: str, extra_keywords: Iterable[str] | None) -> bool:
    if any(kw.lower() in name for kw in extra_keywords or () if kw and kw.strip()):
        return True
    name_words = None
    for kw in SECRET_KEYWORDS:
        if kw == "token":
            # Whole word only: `tokenizer.py` and `tokens.ts` are code.
            if name_words is None:
                name_words = SECRET_WORD_RE.findall(name)
            if "token" not in name_words:
                continue
        elif kw not in name:
            continue
        # Extensionless, or a config format: `secret_utils.py` stays indexable.
        if "." not in name.lstrip(".") or any(name.endswith(ext) for ext in SECRET_CONFIG_EXTS):
            return True
    return False


def _is_secret_path(
    path: str,
    extra_keywords: tuple[str, ...] | list[str] | set[str] | None = None,
    extra_dirs: tuple[str, ...] | list[str] | set[str] | None = None,
) -> bool:
    """Return True if path points to a sensitive file (secrets, keys, credentials)."""
    if not path:
        return False
    stripped = str(path).replace("\\", "/").lower().strip("/")
    parts = stripped.split("/")
    if any(
        stripped == suffix or stripped.endswith("/" + suffix) for suffix in SECRET_PATH_SUFFIXES
    ):
        return True
    # ASP.NET environment overlays carry connection strings; the base
    # `appsettings.json` holds the non-secret defaults and is not matched.
    if APPSETTINGS_OVERLAY_RE.match(parts[-1]):
        return True
    if _in_secret_dir(parts, extra_dirs):
        return True
    name = parts[-1]
    if not name:
        return False
    if _name_is_secret(name, parts):
        return True
    # A backup of a secret is a secret. Re-ask about the whole path, not the bare
    # name, so the multi-segment SECRET_PATH_SUFFIXES rules also see
    # `.docker/config.json.bak`.
    stem = _strip_backup_suffixes(name)
    if stem != name:
        return _is_secret_path("/".join([*parts[:-1], stem]), extra_keywords, extra_dirs)
    return _keyword_is_secret(name, extra_keywords)


def scan_content_secrets(text: str) -> list[tuple[str, int, int]]:
    """Scan string for known credential patterns.

    The matched text is deliberately not returned, so a findings list can never
    become the leak; a caller that needs it can slice `text`.

    Returns:
        List of (secret_type, start_idx, end_idx) spans into `text`, by start.
    """
    if not text:
        return []

    findings: list[tuple[str, int, int]] = []

    for stype, pattern in CONTENT_SECRET_PATTERNS:
        if stype in PAIRED_TYPES:
            continue  # spans come from the dedicated pass below
        needles = _PATTERN_NEEDLES.get(stype)
        if needles and not any(n in text for n in needles):
            continue
        for m in pattern.finditer(text):
            findings.append((stype, m.start(), m.end()))

    findings.extend(("private_key", start, end) for start, end in _pem_spans(text))
    findings.extend(("ansible_vault_blob", start, end) for start, end in _ansible_vault_spans(text))

    for m in DOCKER_AUTH_RE.finditer(text):
        findings.append(("docker_registry_auth", m.start("value"), m.end("value")))
    findings.extend(("k8s_secret_data", start, end) for start, end in _k8s_secret_spans(text))

    for m in DB_URL_RE.finditer(text):
        findings.append(("DATABASE_PASSWORD", m.start(2), m.end(2)))

    windows = _keyword_windows(text)
    for m in _keyword_matches(ASSIGNMENT_RE, text, windows):
        secret = m.group("value")
        plain = _PLAIN_VALUE_RE.fullmatch(secret) is not None
        if not plain and (
            _NON_SECRET_SUFFIX_RE.match(m.group("suffix"))
            or _NON_SECRET_QUOTED_RE.search(m.group())
        ):
            continue  # `token_url = "https://..."`
        if _json_secret_value_ok(secret):
            findings.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
        elif plain and not _LOWER_IDENT_RE.fullmatch(secret) and _has_digit_and_letter(secret):
            findings.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))

    findings.extend(
        ("CREDENTIAL_JSON", start, end) for start, end in _json_secret_spans(text, windows)
    )

    for m in _keyword_matches(UNQUOTED_SECRET_RE, text, windows):
        if _NON_SECRET_SUFFIX_RE.match(m.group("suffix") or ""):
            continue
        value = m.group("value")
        # `<token with read access>`: the value class stops at the first space,
        # so look for the whole placeholder in the text; `<x9secret` stays a secret.
        if _JSON_PLACEHOLDER_RE.match(value) or _ANGLE_PLACEHOLDER_RE.match(text, m.start("value")):
            continue
        # Code, not a credential (`token = self._refresh_token`). This test must
        # stand alone: and-ed with `_json_secret_value_ok` it never fired for a
        # mixed-case dotted path, whose dots count as a symbol class.
        if _CODE_SHAPED_VALUE_RE.fullmatch(value):
            continue
        if _is_code_argument(text, m, value):
            continue
        # A value right before `(` is a callee name (`hashlib.sha256(raw)`).
        # Checked here rather than by widening the value class, which would also
        # admit a dotted high-entropy value such as a bare JWT.
        if text[m.end("value") : m.end("value") + 1] == "(":
            continue
        # The skips above see the separator (`password: CorrectHorse,` is not code);
        # only the redacted span leaves it out.
        end = m.start("value") + len(value.rstrip(","))
        if end > m.start("value"):
            findings.append(("CREDENTIAL_UNQUOTED", m.start("value"), end))

    findings.sort(key=lambda x: x[1])
    return findings


def redact_content(text: str, policy: str = "redact-match") -> tuple[str, int]:
    """Apply line-preserving redaction to text containing secrets.

    Args:
        text: Source code or chunk text.
        policy: 'redact-match', 'warn-only', or 'off'.

    Returns:
        (redacted_text, count_of_redacted_secrets).
    """
    if policy in ("off", "warn-only") or not text:
        return text, 0

    findings = scan_content_secrets(text)
    if not findings:
        return text, 0

    # Overlapping spans are merged (extended, never dropped): dropping the later
    # one left its non-overlapping tail in clear.
    filtered_findings: list[tuple[str, int, int]] = []
    last_end = -1
    for stype, start, end in findings:
        if filtered_findings and start < last_end:
            prev_type, prev_start, prev_end = filtered_findings[-1]
            if end > prev_end:
                filtered_findings[-1] = (prev_type, prev_start, end)
                last_end = end
            continue
        filtered_findings.append((stype, start, end))
        last_end = end

    # Line-preserving: each marker keeps its span's newline count.
    pieces: list[str] = []
    pos = 0
    for stype, start, end in filtered_findings:
        pieces.append(text[pos:start])
        pieces.append(f"[REDACTED:{stype}]" + "\n" * text.count("\n", start, end))
        pos = end
    pieces.append(text[pos:])
    return "".join(pieces), len(filtered_findings)


def _classify_secret_shape(value: str) -> str | None:
    """Name the credential shape `value` matches, or None.

    Returns a non-sensitive label (e.g. "high_entropy"), never any part of
    `value`. The name avoids "secret": CodeQL's clear-text-storage query treats
    the return value of such a name as sensitive.
    """
    for stype, pattern in CONTENT_SECRET_PATTERNS:
        if pattern.search(value):
            return stype.lower()
    if DB_URL_RE.search(value):
        return "database_url"
    if ASSIGNMENT_RE.search(value):
        return "assignment"
    if _json_secret_spans(value):
        return "json_assignment"

    if (
        len(value) >= ENTROPY_MIN_LEN
        and _TOKEN_CHARS_RE.fullmatch(value)
        and not _LOWER_WORD_RE.fullmatch(value)
        and _has_digit_and_letter(value)
    ):
        return "high_entropy"
    return None


# The secret part of a URL's userinfo runs to the *last* `@` of the authority;
# stopping at the first left the rest of a password like `p@ss` in clear. Later
# `@`-segments exclude `?`/`#`, so an `@` in the query is not taken for one.
_URL_PASSWORD_RE = re.compile(
    r"\b([a-z][a-z0-9+.-]*://[^/\s:@]+:)([^/\s@]+(?:@[^/\s@?#]*)*)(@[^/\s]+)"
)
# Colon-less userinfo is itself a credential (`https://ghp_...@github.com`, as CI
# writes remotes into `remote.origin.url`); `git@`/`oauth2@` are plain user names.
_URL_USERINFO_RE = re.compile(
    r"\b([a-z][a-z0-9+.-]*://)(?!(?:git|oauth2)@)([^/\s:@]+(?:@[^/\s:@?#]*)*)(@[^/\s]+)"
)


def sanitize_url(url: str) -> str:
    """Redact embedded credentials and sensitive query params from a URL."""
    if not url:
        return url
    s = DB_URL_RE.sub(r"\g<1>[redacted:db_password]\g<3>", url)
    s = _URL_PASSWORD_RE.sub(r"\g<1>[redacted:password]\g<3>", s)
    s = _URL_USERINFO_RE.sub(r"\g<1>[redacted:userinfo]\g<3>", s)
    return SENSITIVE_QUERY_PARAMS_RE.sub(r"\g<1>[redacted:query_param]", s)


def sanitize_value(
    key: str,
    value: Any,
    *,
    depth: int = 0,
    seen: set[int] | None = None,
) -> Any:
    """Redact sensitive values and cap depth/length for structured logs and events.

    Args:
        key: The key or parameter name.
        value: Any data structure.
        depth: Current recursion depth.
        seen: Object IDs visited, for cycle detection.

    Returns:
        Sanitized representation guaranteed safe to log.
    """
    if seen is None:
        seen = set()

    if depth >= MAX_SANITIZE_DEPTH:
        return "[truncated:depth]"

    val_id = id(value)
    if isinstance(value, (dict, list, tuple, set)):
        if val_id in seen:
            return "[circular:ref]"
        seen.add(val_id)

    try:
        if isinstance(value, dict):
            items = list(value.items())
            if len(items) > MAX_CONTAINER_ITEMS:
                truncated_dict = {
                    str(k): sanitize_value(str(k), v, depth=depth + 1, seen=seen)
                    for k, v in items[:MAX_CONTAINER_ITEMS]
                }
                truncated_dict["..."] = f"[truncated:+{len(items) - MAX_CONTAINER_ITEMS} items]"
                return truncated_dict
            return {
                str(k): sanitize_value(str(k), v, depth=depth + 1, seen=seen)
                for k, v in value.items()
            }

        if isinstance(value, (list, tuple)):
            if len(value) > MAX_CONTAINER_ITEMS:
                truncated_list = [
                    sanitize_value(key, v, depth=depth + 1, seen=seen)
                    for v in value[:MAX_CONTAINER_ITEMS]
                ]
                truncated_list.append(f"[truncated:+{len(value) - MAX_CONTAINER_ITEMS} items]")
                return truncated_list
            return [sanitize_value(key, v, depth=depth + 1, seen=seen) for v in value]

        if isinstance(value, set):
            s_list = sorted(str(x) for x in value)
            return sanitize_value(key, s_list, depth=depth, seen=seen)

        if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
            return value

        if isinstance(value, str):
            text = value
        else:
            try:
                text = str(value)
            except Exception:  # noqa: BLE001 - resilience boundary: arbitrary object __str__ failure must not crash sanitizer
                return f"[unprintable:{type(value).__name__}]"

        if SECRET_KEY_RE.search(key or "") and (key or "").lower() not in NON_SECRET_KEYS:
            return redact(text, f"key:{key}")

        if "://" in text and ("?" in text or "@" in text):
            text = sanitize_url(text)

        shape = _classify_secret_shape(text)
        if shape:
            return redact(text, shape)

        if ("/" in text or "\\" in text) and _is_secret_path(text):
            return f"[redacted:secret_path fp={_fingerprint(text)}]"

        if len(text) > MAX_VALUE_CHARS:
            return text[:MAX_VALUE_CHARS] + f"…[+{len(text) - MAX_VALUE_CHARS} chars]"

        return text
    finally:
        if isinstance(value, (dict, list, tuple, set)):
            seen.discard(val_id)


def sanitize_params(params: Any) -> dict[str, Any]:
    """Sanitize a mapping of arguments/parameters for audit/event logs."""
    if not isinstance(params, dict):
        return {"_": sanitize_value("", params)} if params else {}
    seen = {id(params)}
    return {str(k): sanitize_value(str(k), v, seen=seen) for k, v in params.items()}
