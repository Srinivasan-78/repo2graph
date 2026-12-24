"""Centralized secret detection, content scanning, and redaction utilities.

Provides:
- Path-based secret classification (_is_secret_path).
- Content-aware secret scanning for AWS keys, tokens, private keys, JWTs, and DB URLs.
- Line-preserving redaction for chunks and code representations.
- Depth-bounded and cycle-safe sanitization for audit logs and structured events.
"""

from __future__ import annotations

import hashlib
import os
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable
from functools import lru_cache
from itertools import accumulate
from re import _constants as _sre_constants  # type: ignore[attr-defined]
from re import _parser as _sre_parse  # type: ignore[attr-defined]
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
        # A vault password, API keys and token stores kept as whole files.
        "vault_pass.txt",
        "api_key.txt",
        "apikey.txt",
        "api-key.txt",
        "api-keys.txt",
        "api_keys.txt",
        "api-keys.json",
        "api_keys.json",
        "vault-pass",
        "vault-pass.txt",
        ".vault-pass",
        ".vault_pass.txt",
        "vault-password.txt",
        "vault_password.txt",
        ".dev.vars",
        "tokens.json",
        "apikeys.json",
        "shadow",
        # Maven master password.
        "settings-security.xml",
        # Yarn v1 registry auth.
        ".yarnrc",
        # Postfix relay logins: `[host]:port user:password`.
        "sasl_passwd",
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

#: A service or account before a glued `pass`: `smtpPass`, `dbpass`, `ldapBindPass`.
_SERVICE_NAMES = (
    r"(?:require|smtp|db|admin|user|e?mail|s?ftp|root|sql|redis|ldap|proxy|wifi|api|ssh|login|auth|bind"
    r"|app|account|server|master|mongo|mysql|pg|postgres|imap|vnc|rdp|rabbit|broker|my|store|key"
    r"|vpn|sudo|service|router|mailer|host|client|device|system|super|guest|registry|docker|git|bot)"
)
#: `key` behind a word that makes it a credential (`serverKey`, `JWT_KEY`, `appkey`; not `key`,
#: `keyName`, `primaryKey`, `sortKey`, `cacheKey`). The lookarounds split camelCase, snake and
#: kebab tokens. Every rule that judges a name holds it, so the vocabulary grows in one place.
_QUALIFIED_KEY = (
    r"(?-i:(?<![a-z])|(?=[A-Z]))(?:server|jwt|api|secret|private|signing|master|encryption"
    r"|access|client|app|auth|account|license|webhook|hmac|session|admin|root|service)"
    r"[-_.]?keys?(?-i:(?![a-z]))"
)

# Field names whose *value* is a credential whatever it looks like.
# `dockerconfigjson`'s base64 blob passes no shape test, so the name is the signal.
SECRET_KEY_RE = re.compile(
    r"(pass(word|wd)?|secret|token|api[-_]?key|auth|credential|private[-_]?key"
    rf"|session|cookie|bearer|signature|access[-_]?key|dockerconfigjson|{_QUALIFIED_KEY})",
    re.I,
)

# Exact field names that match SECRET_KEY_RE but hold a shape, not a credential
# (`auth_modes`, `budget_tokens`). An allowlist rather than a narrower
# SECRET_KEY_RE, so names nobody has written yet still redact; their values
# still go through the shape, URL and path checks.
NON_SECRET_KEYS = frozenset(
    {"auth_modes", "budget_tokens", "reserve_tokens", "result_tokens", "max_tokens"}
)

# Sensitive query parameters to redact in logged URLs.
SENSITIVE_QUERY_PARAMS_RE = re.compile(
    r"(?i)([?&#](?:token|key|api[-_]?key|secret|password|passwd|pwd|auth|access[-_]?token|client[-_]?secret|refresh[-_]?token|id[-_]?token)=)([^&#]+)"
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
    ("notion_token", re.compile(r"\b(?:ntn_[A-Za-z0-9]{40,60}|secret_[A-Za-z0-9]{43})\b")),
    ("google_oauth_client_secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}\b")),
    ("stripe_webhook_secret", re.compile(r"\bwhsec_[A-Za-z0-9]{20,}\b")),
    ("npm_token", re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b")),
    ("pypi_token", re.compile(r"\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{20,}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    (
        "vendor_token",
        re.compile(
            r"\b(?:dckr_pat_[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{40,}|gl(?:sa|c)_[A-Za-z0-9_+/=-]{30,}"
            r"|lin_api_[A-Za-z0-9]{32,}|sbp_[a-f0-9]{40}|PMAK-[a-f0-9]{24}-[a-f0-9]{34}"
            r"|NRAK-[A-Z0-9]{27}|pul-[a-f0-9]{40}|dapi[a-f0-9]{32}|ATATT3[A-Za-z0-9_=-]{30,}"
            r"|sq0(?:atp|csp)-[A-Za-z0-9_-]{22,}|EAAA[A-Za-z0-9_-]{60,}"
            r"|xapp-\d-[A-Z0-9]+-\d+-[a-f0-9]{32,}|ya29\.[A-Za-z0-9_-]{20,}"
            r"|(?:tvly|pplx|nvapi)-[A-Za-z0-9_-]{20,}|vercel_blob_rw_[A-Za-z0-9_]{20,}"
            r"|sntrys_[A-Za-z0-9_=+/-]{20,}|ops_[A-Za-z0-9_-]{40,})"
        ),
    ),
    ("digitalocean_token", re.compile(r"\bdop_v1_[a-f0-9]{20,}\b")),
    ("shopify_token", re.compile(r"\bshp(?:at|ss)_[a-fA-F0-9]{20,}\b")),
    ("sendgrid_key", re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b")),
    ("telegram_bot_token", re.compile(r"(?:\b|(?<=/bot))\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    # A user id (base64, `M`/`N`/`O`), a timestamp and an HMAC: `client.run("MTA4...")`.
    (
        "discord_bot_token",
        re.compile(r"\b[MNO][A-Za-z\d_-]{23,27}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,38}\b"),
    ),
    ("hashicorp_vault_token", re.compile(r"\bhv[sb]\.[A-Za-z0-9_-]{20,}\b")),
    ("ansible_vault_blob", _ANSIBLE_VAULT_RE),
    # An Azure Storage SAS query string (`sv=...&...&sig=...`) is a bearer credential.
    (
        "azure_storage_sas_token",
        re.compile(r"\bsv=\d{4}-\d{2}-\d{2}&(?:[^&\s\"'<>]+&){1,10}sig=[A-Za-z0-9%+/]{20,}"),
    ),
    # A bare `sig=` (Azure SAS without `sv=` first) or a presigned S3/GCS signature.
    (
        "url_signature",
        re.compile(
            r"(?:(?<=[?&])sig|\bX-(?:Amz|Goog)-Signature)="
            r"(?!(?i:your|example|placeholder|change[-_]?me|x{8}))[A-Za-z0-9%+/=_-]{16,}"
        ),
    ),
    # A session value in an HTTP header dump.
    (
        "session_cookie",
        # Stops at a quote (the string it sits in) and skips `{x}`, `${x}`, `<x>` values;
        # a `name="value"` pair further on is taken whole.
        re.compile(
            r"""(?i)\b(?:Set-)?Cookie:[ \t]*[\w.-]+="""
            r"""(?!"?(?:[{$<%]|your|example|placeholder|change[-_]?me))"""
            r"""(?:"[^\s;"]{6,}"|[^\s;"'`]{6,})"""
            r"""(?:="[^"\r\n]*"|[^\r\n"'`])*"""
        ),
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
            rf"\b[a-z][a-z0-9+.-]{{0,63}}://[^/\s:@?#]*:(?!\d+[?#])(?!(?:\$?\{{[^{{}}/\s@]*\}}|\$[A-Z_][A-Z0-9_]*|%\([^()/\s@]*\)s|%s|<[^<>/\s@]*>|\#\{{[^{{}}/\s@]*\}}|%[A-Za-z_]\w*%)@)[^/\s@]+{_URL_USERINFO_TAIL}@"
        ),
    ),
)


# R4S-7: a vendor token glued into a path or identifier (`hook_ghp_...`), where `\b` sees
# nothing. Content and symbol names get the token redacted; a file whose path holds one is
# dropped like a secret-named file, so no id, edge or manifest entry ever carries it.
_VENDOR_SHAPE = (
    r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}"
    # `sk-`: key material is 20+ unbroken letters and digits mixed, not hyphenated words
    # an Anthropic or OpenAI project key, whose body holds `_` and `-`
    r"|sk-(?:ant-[a-z]{2,8}\d{2}|proj|svcacct)-(?=[A-Za-z_-]{0,60}\d)[A-Za-z0-9_-]{20,}"
    r"|sk-(?:[A-Za-z0-9_]{0,40}-){0,8}?(?=[A-Za-z]{0,60}\d)(?=\d{0,60}[A-Za-z])[A-Za-z0-9]{20,}[A-Za-z0-9_-]*"
    r"|xox[abprs]-\d[-0-9A-Za-z]{10,}|(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Za-z]))"
)
_PATH_TOKEN_RE = re.compile(rf"(?<![A-Za-z0-9]){_VENDOR_SHAPE}")
# In content only after `_`: elsewhere the vendor rules above already match.
CONTENT_SECRET_PATTERNS += (("embedded_token", re.compile(rf"(?<=_){_VENDOR_SHAPE}")),)


# --- Review round 13 (S1): vendor formats told apart by their own prefix, so no secret name
# is needed. Each keeps its vendor's alphabet and length; where the prefix could also start a
# name (`glft-`, `sm_pat_`) the body must hold a digit or a capital.
_NAMEISH = r"(?=[a-z_-]{0,60}[A-Z0-9])"
_PREFIXED_TOKENS: tuple[tuple[str, str], ...] = (  # (needle, shape)
    ("p8e-", r"p8e-[A-Za-z0-9]{32}"),
    ("pat", r"pat[A-Za-z0-9]{14}\.[a-f0-9]{64}"),
    ("LTAI", r"LTAI(?=[A-Za-z]{0,19}\d)[A-Za-z0-9]{20}"),
    ("AKCp", r"AKCp[A-Za-z0-9]{69}"),
    ("cmVmd", r"cmVmd[A-Za-z0-9]{59}"),
    ("ABSK", r"ABSK[A-Za-z0-9+/]{109,269}={0,2}"),
    ("bedrock-api-key-", r"bedrock-api-key-YmVkcm9jay5hbWF6b25hd3MuY29t[A-Za-z0-9+/]{16,}={0,2}"),
    ("CLOJARS_", r"CLOJARS_[a-z0-9]{60}"),
    ("v1.0-", r"v1\.0-[a-f0-9]{24}-[a-f0-9]{146}"),
    ("doo_v1_", r"doo_v1_[a-f0-9]{64}"),
    ("dor_v1_", r"dor_v1_[a-f0-9]{64}"),
    ("duffel_", r"duffel_(?:live|test)_[A-Za-z0-9_=-]{43}"),
    ("dt0c01.", r"dt0c01\.[A-Za-z0-9]{24}\.[A-Za-z0-9]{64}"),
    ("EZAK", r"EZAK[A-Za-z0-9]{54}"),
    ("EZTK", r"EZTK[A-Za-z0-9]{54}"),
    ("EAA", r"EAA[MC][A-Za-z0-9]{100,}"),
    ("FLWSECK", r"FLWSECK(?:_TEST)?-[A-Za-z0-9]{12,32}(?:-X)?"),
    ("fo1_", r"fo1_[A-Za-z0-9_-]{43}"),
    ("fio-u-", r"fio-u-[A-Za-z0-9_=-]{64}"),
    (
        "gl",
        r"gl(?:cbt-[A-Za-z0-9]{1,5}_|dt-|ffct-|ft-|imt-|agent-|oas-|ptt-|rt-|soat-)"
        + _NAMEISH
        + r"[A-Za-z0-9_-]{20,}",
    ),
    ("GR1348941", r"GR1348941[A-Za-z0-9_-]{20}"),
    ("_gitlab_session=", r"_gitlab_session=[a-z0-9]{32}"),
    ("eyJrIjoi", r"eyJrIjoi[A-Za-z0-9]{60,400}={0,2}"),
    ("pat.", r"pat\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9]{24}\.[A-Za-z0-9]{20}"),
    ("HRKU-AA", r"HRKU-AA[A-Za-z0-9_-]{58}"),
    ("api_org_", r"api_org_[A-Za-z]{34}"),
    ("ico-", r"ico-(?=[A-Za-z]{0,31}\d)[A-Za-z0-9]{32}"),
    ("oy2", r"oy2[a-z0-9]{43}"),
    ("sha256~", r"sha256~[A-Za-z0-9_-]{43}"),
    ("pscale_", r"pscale_(?:pw|tkn|oauth)_[A-Za-z0-9_.=-]{32,64}"),
    ("pnu_", r"pnu_[A-Za-z0-9]{36}"),
    ("rdme_", r"rdme_[a-z0-9]{70}"),
    ("rubygems_", r"rubygems_[a-f0-9]{48}"),
    ("tk-us-", r"tk-us-" + _NAMEISH + r"[A-Za-z0-9_-]{48}"),
    ("xkeysib-", r"xkeysib-[a-f0-9]{64}-[A-Za-z0-9]{16}"),
    ("sntryu_", r"sntryu_[a-f0-9]{64}"),
    ("sm_", r"sm_(?:aat|pat)_(?=[a-z]{0,15}[A-Z0-9])[A-Za-z0-9]{16}"),
    ("shippo_", r"shippo_(?:live|test)_[a-f0-9]{40}"),
    ("shp", r"shp(?:ca|pa)_[a-fA-F0-9]{32}"),
    ("xoxe", r"xoxe(?:\.xox[bp])?-\d-[A-Za-z0-9]{100,}"),
    ("xoxo-", r"xoxo-\d{6,}-[0-9A-Za-z-]{6,}"),
    ("SK", r"SK(?=[a-f]{0,31}\d)[0-9a-f]{32}"),
    ("sgp_", r"sgp_(?:(?:[a-f0-9]{16}|local)_)?[a-f0-9]{40}"),
    ("_mmk", r"[A-Za-z0-9]{6}_[A-Za-z0-9]{29}_mmk"),
    ("AQVN", r"AQVN[A-Za-z0-9_-]{35,38}"),
    ("sq", r"sq[apu]_[a-f0-9]{40}"),
    ("tskey-", r"tskey-[a-z]{3,10}-[A-Za-z0-9]{6,32}-[A-Za-z0-9]{20,64}"),
    ("key-", r"(?<!-)key-(?=[a-f]{0,31}\d)[a-f0-9]{32}"),
    ("-us", r"[a-f0-9]{32}-us\d{1,2}"),
    ("A3-", r"A3-[A-Z0-9]{6}-(?:[A-Z0-9]{11}|[A-Z0-9]{6}-[A-Z0-9]{5})(?:-[A-Z0-9]{5}){3}"),
    (
        "sc_",
        r"sc_[a-z0-9]{5,30}\.[a-z0-9]{4,6}\.acc[_-][a-z0-9-]{10,32}\.[a-z0-9+/_=-]{30,120}",
    ),
    ("4b1d", r"4b1d(?=[0-9a-fA-F]{0,37}[g-zG-Z])[A-Za-z0-9]{38}"),
    ("API-", r"API-(?=[A-Z]{0,25}\d)[A-Z0-9]{26}"),
    ("pat-", r"pat-(?:na|eu)\d-[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"),
    ("figd_", r"figd_[A-Za-z0-9_-]{40,100}"),
)
CONTENT_SECRET_PATTERNS += (
    (
        "prefixed_token",
        re.compile(rf"\b(?:{'|'.join(shape for _, shape in _PREFIXED_TOKENS)})(?![A-Za-z0-9_])"),
    ),
    # An Azure AD client secret is marked by the `8Q~` after its third character.
    (
        "azure_client_secret",
        re.compile(
            r"(?<![A-Za-z0-9_~.-])[A-Za-z0-9_~.]{3}\dQ~[A-Za-z0-9_~.-]{31,34}(?![A-Za-z0-9_~-])"
        ),
    ),
)


# R7S-6, R8S-5: an escape (`\n`, `\u003d`, `\x3d`, `%3D`, `%253D`) right before a token
# hides its `\b`.
_ESCAPED_BOUNDARY_RE = re.compile(
    r"\\[nrt]|\\u[0-9A-Fa-f]{4}|\\x[0-9A-Fa-f]{2}|%(?:25)?[0-9A-Fa-f]{2}"
)


#: Their value holds `%XX` itself, so they read the text as it is.
_PERCENT_TYPES = frozenset({"basic_auth_url", "azure_storage_sas_token"})


def _bounded(text: str) -> str:
    """`text` with those blanked, offsets kept, for the rules that start at `\b`."""
    if "\\" not in text and "%" not in text:
        return text
    return _ESCAPED_BOUNDARY_RE.sub(lambda m: " " * len(m[0]), text)


# A literal each pattern cannot match without, checked with `in` before its
# regex runs (#456). Each needle must be implied by its pattern, or the fast path
# misses what the slow path finds. A type missing here always runs its regex.
_PATTERN_NEEDLES: dict[str, tuple[str, ...]] = {
    "aws_access_key": ("AKIA", "ASIA"),
    "github_fine_grained_pat": ("github_pat_",),
    "github_token": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
    "embedded_token": ("gh", "_live_", "_test_", "sk-", "xox", "AKIA", "ASIA"),
    "gitlab_token": ("glpat-",),
    "slack_token": ("xox",),
    "anthropic_key": ("sk-ant-",),
    "openai_key": ("sk-",),
    "google_key": ("AIza",),
    "notion_token": ("ntn_", "secret_"),
    "google_oauth_client_secret": ("GOCSPX-",),
    "stripe_key": ("_live_", "_test_"),
    "stripe_webhook_secret": ("whsec_",),
    "npm_token": ("npm_",),
    "pypi_token": ("pypi-AgEIcHlwaS5vcmc",),
    "huggingface_token": ("hf_",),
    "vendor_token": (
        "dckr_pat_",
        "gsk_",
        "glsa_",
        "glc_",
        "lin_api_",
        "sbp_",
        "PMAK-",
        "NRAK-",
        "pul-",
        "dapi",
        "ATATT3",
        "sq0",
        "EAAA",
        "xapp-",
        "ya29.",
        "tvly-",
        "pplx-",
        "nvapi-",
        "vercel_blob_rw_",
        "sntrys_",
        "ops_",
    ),
    "digitalocean_token": ("dop_v1_",),
    "shopify_token": ("shpat_", "shpss_"),
    "sendgrid_key": ("SG.",),
    "hashicorp_vault_token": ("hvs.", "hvb."),
    "azure_storage_sas_token": ("sig=",),
    "url_signature": ("sig=", "-Signature="),
    "session_cookie": ("Cookie:", "cookie:", "COOKIE:"),
    "slack_webhook_url": ("https://hooks.slack.com/services/",),
    "teams_webhook_url": (".webhook.office.com/webhookb2/",),
    "discord_webhook_url": ("/api/webhooks/",),
    "putty_private_key": ("PuTTY-User-Key-File-",),
    "jwt": ("eyJ",),
    "basic_auth_url": ("://",),
    "prefixed_token": tuple(needle for needle, _ in _PREFIXED_TOKENS),
    "azure_client_secret": ("Q~",),
}
_ALL_PATTERN_NEEDLES = frozenset(n for needles in _PATTERN_NEEDLES.values() for n in needles)

# Docker registry logins: `"auth": "<base64 user:password>"`. Too common a key
# for the secret-word rules, so only this exact JSON shape matches.
DOCKER_AUTH_RE = re.compile(r"\"auth\"\s*:\s*\"(?P<value>[A-Za-z0-9+/]{12,1024}={0,2})\"")

# A quoted `Cookie` key or header argument, `document.cookie =`, or curl's cookie flag,
# followed by the cookie string. The bare `Cookie: a=b` header is `session_cookie` above.
_COOKIE_STRING_RE = re.compile(
    r"""(?i)(?:(?:["'](?:Set-)?Cookie["'][ \t]*\]?[ \t]*[,:=]|\bdocument\.cookie[ \t]*\+?=)[ \t]*"""
    r"""[rbf]{0,2}(?=["'`])"""
    r"""|(?:(?<![\w-])--cookie|\bcurl\b(?:[^\n]|\\\r?\n){0,200}?[ \t"']-b)"""
    r"""(?:["'][ \t]*,[ \t]*|[ \t]*=[ \t]*|[ \t]*))"""
    r"""(?:"(?P<dq>[^"\r\n]{1,4096})|'(?P<sq>[^'\r\n]{1,4096})|`(?P<bq>[^`\r\n]{1,4096})"""
    r"""|(?P<bare>[^\s"'`]{1,4096}))"""
)
_COOKIE_PAIR_RE = re.compile(r"(?P<name>[\w.-]+)=(?P<value>[^\s;,]{6,})")
_COOKIE_NAME_RE = re.compile(r"(?i)sess|sid|token|auth|jwt|secret|key")
_COOKIE_PLACEHOLDER_RE = re.compile(r"(?i)[{$<%]|your|example|placeholder|change[-_]?me")

# `IDENTIFIED [WITH plugin] BY|AS 'x'`, and `CREATE|ALTER USER|ROLE ... PASSWORD 'x'`.
_SQL_PASSWORD_RE = re.compile(
    r"""(?i)(?:\b(?P<id>IDENTIFIED)\s+(?:WITH\s+["'`]?\w+["'`]?\s+)?(?:BY|AS)\s+(?:PASSWORD\s+)?"""
    r"""|\b(?:CREATE|ALTER)\s+(?:USER|ROLE|LOGIN)\b[^;]{0,300}?\bPASSWORD\s*=?\s*)"""
    r"""(?P<q>["'])(?P<value>(?:(?P=q){2}|(?!(?P=q))[^\n]){4,512})(?P=q)"""
)


def _cookie_and_sql_spans(text: str, folded: str) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    for m in _COOKIE_STRING_RE.finditer(text) if "cookie" in folded or "curl" in folded else ():
        group = m.lastgroup or "bare"
        for pair in _COOKIE_PAIR_RE.finditer(m.group(group)):
            value = pair.group("value")
            if not _COOKIE_PLACEHOLDER_RE.match(value) and (
                _COOKIE_NAME_RE.search(pair.group("name")) or _has_digit_and_letter(value)
            ):  # to the end of the string: the pairs after it go too
                out.append(("session_cookie", m.start(group) + pair.start("value"), m.end(group)))
                break
    if "identified" in folded or "password" in folded:
        for m in _SQL_PASSWORD_RE.finditer(text):
            value = m.group("value")
            # Prose: "rows are identified by 'email'". SQL keywords there are upper case.
            prose = m.group("id") not in (None, "IDENTIFIED") and _LOWER_IDENT_RE.fullmatch(value)
            if not prose and not _JSON_PLACEHOLDER_RE.match(value):
                out.append(("sql_password", *m.span("value")))
    return out


_SQL_INSERT_RE = re.compile(
    r"""(?i)\bINSERT[ \t]+(?:IGNORE[ \t]+)?INTO\s+[\w."`\[\]]{1,200}\s*"""
    r"""\((?P<cols>[^()]{1,2000})\)\s*VALUES\b"""
)
# an unterminated string is one token to the end of its line: retrying each quote was quadratic
_SQL_TOKEN_RE = re.compile(
    r"""'(?:''|\\.|[^'\\\n])*+'?|"(?:\\.|[^"\\\n])*+"?|[(),;]|[^\s'"(),;]++"""
)
_SQL_SECRET_COLUMN_RE = re.compile(
    r"(?i)(?:pass(?:word|wd|phrase)?|pwd|secret|token|api_?key|private_?key|access_?key)(?:_?hash)?$"
)


def _sql_row_spans(text: str, pos: int, end: int, secret: set[int]) -> list[tuple[int, int]]:
    """The strings in the `secret` columns of the `(...), (...)` rows at `pos`."""
    spans: list[tuple[int, int]] = []
    depth, column, closed = 0, 0, False
    for m in _SQL_TOKEN_RE.finditer(text, pos, end):
        tok = m.group()
        if depth == 0 and tok != "(" and not (closed and tok == ","):
            break
        if tok == "(":
            column = 0 if depth == 0 else column
            depth += 1
        elif tok == ")":
            depth -= 1
            closed = depth == 0
        elif tok == ",":
            column += depth == 1
        # 8+ with quotes: a shorter one is a salt kind (`'bf'`) or a flag
        elif (
            tok[0] in "\"'"
            and column in secret
            and (
                (len(tok) >= 8 and (tok[1] == "$" or _cli_value_ok(tok[1:-1])))
                or (len(tok) >= 6 and tok[1:-1].isdigit())
            )
        ):
            spans.append((m.start() + 1, m.end() - 1))
    return spans


def _sql_insert_spans(text: str) -> list[tuple[str, int, int]]:
    """R4S-1: the value at a secret column's position in `INSERT ... VALUES`."""
    heads = list(_SQL_INSERT_RE.finditer(text))
    out: list[tuple[str, int, int]] = []
    for i, m in enumerate(heads):
        names = [c.strip(" \t\r\n\"'`[]") for c in m["cols"].split(",")]
        secret = {
            k
            for k, name in enumerate(names)
            if _SQL_SECRET_COLUMN_RE.search(name) or _data_name(name)
        }
        if secret:  # bounded by the next INSERT, so the scan stays linear
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            out += [("sql_password", a, b) for a, b in _sql_row_spans(text, m.end(), end, secret)]
    return out


# In a Kubernetes `Secret` every `data:` value is a credential under an arbitrary
# key name, so the manifest kind is the signal rather than the key.
# YAML (also a `kind: List` item, or with a trailing comment) or JSON.
_K8S_SECRET_KIND_RE = re.compile(
    r"(?m)^[ \t]*(?:-[ \t]+)?kind:[ \t]*[\"']?Secret[\"']?[ \t]*(?:#[^\n]*)?\r?$"
    r"|\"kind\"\s*:\s*\"Secret\""
)
_K8S_DATA_RE = re.compile(r"(?m)^(?P<indent>[ \t]*(?:-[ \t]+)?)(?:data|stringData):[ \t]*\r?$")
#: `data: {k: v}` (YAML flow style) and a JSON manifest's `"data": {...}`.
_K8S_FLOW_RE = re.compile(r"""\b(?:data|stringData)["']?[ \t]*:\s*(?=\{)""")
_FLOW_TOKEN_RE = re.compile(r""""(?:\\.|[^"\\\n])*"|'[^'\n]*'|[{}\[\],:]|[^\s{}\[\],:"']+""")
_K8S_KEY_RE = re.compile(r"[ \t]+[\"']?[-\w.]{1,253}[\"']?:")


def _flow_value_spans(text: str, start: int, opened: set[int]) -> list[tuple[int, int]]:
    """Every value (not key) of the `{...}` mapping opening at `start`, quotes kept, and
    into `opened` where each mapping inside it starts."""
    spans: list[tuple[int, int]] = []
    depth, in_value = 0, False
    for m in _FLOW_TOKEN_RE.finditer(text, start):
        tok = m.group()
        if tok in "{}[],":
            if tok == "{":
                opened.add(m.start())
            depth += (tok in "{[") - (tok in "}]")
            in_value = False
            if depth <= 0:
                break
        elif tok == ":":
            in_value = True
        elif in_value:
            quoted = tok[0] in "\"'"
            if len(tok) > 2 * quoted:
                spans.append((m.start() + quoted, m.end() - quoted))
    return spans


def _k8s_secret_spans(text: str) -> list[tuple[int, int]]:
    """Value spans of every `data:`/`stringData:` entry in a k8s Secret manifest.

    A multi-document file holding any Secret is treated whole, so a ConfigMap
    beside it is redacted too; over-redaction is the safe side of that line.
    """
    if "Secret" not in text or not _K8S_SECRET_KIND_RE.search(text):
        return []
    spans: list[tuple[int, int]] = []
    opened: set[int] = set()
    for flow in _K8S_FLOW_RE.finditer(text):
        if flow.end() not in opened:  # else the mapping around it gave its values already
            spans.extend(_flow_value_spans(text, flow.end(), opened))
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


#: Key body beside a marker: a long base64 run, or a shorter quoted base64 fragment
#: (`"MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" +`, a 32-character line per literal).
_PEM_BODY_RUN_RE = re.compile(r"[A-Za-z0-9+/]{40,}|[\"'`][A-Za-z0-9+/]{16,}={0,2}(?:\\[rn])*[\"'`]")


def _quoted_alone(text: str, m: re.Match[str]) -> bool:
    """A PEM marker that is a whole string literal (`s.startswith("-----BEGIN ... KEY-----")`):
    a constant naming the format, with no key body to hide."""
    before, after = text[m.start() - 1 : m.start()], text[m.end() : m.end() + 1]
    if not (before and before in "\"'`" and after == before):
        return False
    # A body beside it is a key built from literals: `"-----BEGIN..." + "MIIE..."`, an array.
    near = (
        text[m.end() : m.end() + 300]
        if "BEGIN" in m.group()
        else text[max(0, m.start() - 300) : m.start()]
    )
    return _PEM_BODY_RUN_RE.search(near) is None


def _pem_spans(text: str) -> list[tuple[int, int]]:
    """Span of every PEM private-key block, in one linear pass.

    Each BEGIN takes the first END after it. A key cut by a chunk boundary
    leaves halves: an unterminated BEGIN runs on over the key body after it,
    and an END no BEGIN took runs back over the body before it. Each stretch of
    text is scanned at most once (a cursor, and a floor for the backward runs),
    so this is O(n).
    """
    end_matches = [m for m in PEM_END_RE.finditer(text) if not _quoted_alone(text, m)]
    ends = [m.end() for m in end_matches]
    taken: set[int] = set()
    spans: list[tuple[int, int]] = []
    next_end = 0
    consumed_to = 0  # mirror finditer: never start a match inside an earlier one
    run_from = -1  # the line after the last unterminated BEGIN's line; its run is known
    run_end = 0
    for begin in PEM_BEGIN_RE.finditer(text):
        if begin.start() < consumed_to or _quoted_alone(text, begin):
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


# A literal token in an Authorization header (`"Bearer eyJ..."`, `Basic dXNlcjpw...`), in any
# language: an interpolated `{token}` or `" + token` never matches the value class.
# `Token` (Django REST framework, GitHub) only right after `Authorization`: alone it is a word.
AUTH_HEADER_RE = re.compile(
    r"(?i)(?:\b(?:bearer|basic)|authorization[\"']?[ \t]*[:,][ \t]*[\"'`]?token"
    r"|\bx-(?:api-key|auth-token):)"
    # a quote or bracket glued between token characters is part of the token
    r"""[ \t]+(?P<value>(?=[^\s]{16})[A-Za-z0-9._~+/-]++"""
    r"""(?:[(){}\[\]"'](?=[A-Za-z0-9])[A-Za-z0-9._~+/-]++){0,8}+=*)"""
)
# A literal fallback for a secret-named environment variable:
# `os.environ.get("SECRET_KEY", "django-insecure-...")`, `process.env.TOKEN || "..."`.
ENV_DEFAULT_RE = re.compile(
    # django-environ `env("X", default=...)`/`env.str(...)` and decouple `config(...)` too.
    r"(?:environ\.get|environ\.setdefault|getenv|\benv(?:\.\w{1,12}|::var)?|\bconfig)"
    r"\(\s*[\"'](?P<name>[\w.-]{1,80})[\"']\s*"
    r"(?:,\s*(?:default\s*=\s*)?|\)\s*(?:or|\|\||\?\?)\s*"
    # Rust `env::var("P").unwrap_or(String::from("X"))`
    r"|\)\s*\.unwrap_or(?:_else)?\(\s*(?:\|_\|\s*)?(?:String::from\(\s*)?)(?P<vq>[\"'`])"
    r"(?P<value>(?:(?!(?P=vq))[^\\\r\n]){6,512})(?P=vq)"
    r"|process\.env\.(?P<name2>\w{1,80})\s*(?:\|\||\?\?)\s*(?P<vq2>[\"'`])"
    r"(?P<value2>(?:(?!(?P=vq2))[^\\\r\n]){6,512})(?P=vq2)"
)

# `STRIPE_KEY = "SK0123..."`: a vendor-named constant key. Only a key-shaped value counts
# (`_key_shaped`): `CACHE_KEY = "users:list:v2"` and `STORAGE_KEY = "app-settings-v2"` are names.
VENDOR_KEY_RE = re.compile(
    r"""(?<![\w.])[A-Z][A-Z0-9]{1,30}(?:_[A-Z0-9]+){0,3}_KEY[ \t]*[:=][ \t]*(?P<vq>["']?)"""
    r"""(?P<value>[A-Za-z0-9+/=_.:-]{16,1024})(?P=vq)(?![\w.])"""
)
_KEY_SEPARATORS_RE = re.compile(r"[._:/+=-]")


def _key_shaped(value: str) -> bool:
    """One run of 16+ letters and digits holding both: random key material, not a word list."""
    return any(
        len(part) >= 16 and _has_digit_and_letter(part) for part in _KEY_SEPARATORS_RE.split(value)
    )


# An env entry split into a name and a value: k8s `- name: DB_PASSWORD` / `value: "..."`,
# ECS `{"name": "DB_PASSWORD", "value": "..."}`.
NAME_VALUE_RE = re.compile(
    # Also Postman `{"key": "api_key", "value": "X"}`, CloudFormation `ParameterKey`/
    # `ParameterValue`, SSM `"Name": "/prod/db/password"`, Terraform `key = "x"` / `value = "X"`.
    r"""(?i)["']?(?:name|key|ParameterKey)["']?[ \t]*[:=][ \t]*["']?(?P<name>[\w./-]{1,120})["']?"""
    r"""[ \t]*(?:,|\r?\n)\s*["']?(?:value|ParameterValue)["']?[ \t]*[:=][ \t]*"""
    r"""(?P<vq>["']?)(?P<value>[^"'\s,}]{6,1024})(?P=vq)"""
)
#: Azure ARM parameters: `"adminPassword": {"value": "X"}`; `aws ssm put-parameter --name
#: /prod/db/password --value X`.
WRAPPED_VALUE_RE = re.compile(
    r"""(?i)"(?P<name>[\w.-]{0,60}?(?:password|passwd|secret|token|api[-_]?key)[\w.-]{0,40})"\s*:\s*"""
    r"""\{\s*"value"\s*:\s*"(?P<value>[^"\s]{6,1024})(?=")"""
    r"""|--name[ \t=]+["']?(?P<name2>[\w./-]{0,120}?(?:password|passwd|secret|token|api[-_]?key)[\w.-]{0,40})"""
    # The flags between, within one command: a bounded gap, not a loop over flags, which
    # backtracked exponentially (CodeQL py/redos).
    r"""["']?[^\n|;&]{0,300}?[ \t]--value[ \t=]+["']?(?P<value2>[^"'\s]{6,1024})"""
)
# Dockerfile `ENV DB_PASSWORD value` (the space form; `ENV X=...` is an assignment).
DOCKER_ENV_RE = re.compile(
    r"(?m)^[ \t]*(?:ENV|ARG)[ \t]+(?P<name>[A-Za-z_]\w{0,80})[ \t]+"
    r"(?P<vq>[\"']?)(?P<value>[^\s\"']{6,1024})(?P=vq)[ \t]*$"
)
# Between a flag and its value in any list or array form: `", "`, `"\n  - "`, `" "`.
_LIST_SEP = (
    r"""(?:["']?[ \t]{0,8},[ \t\r\n]{0,80}|["']?[ \t]{0,8}(?:\r?\n[ \t]{0,80}(?:#[^\n]{0,200}\n[ \t]{0,80}){0,4}"""
    r"""-[ \t]{1,8})|["']?[ \t]{1,8})"""
)
# A secret on a command line: `--password X`, `--api-key=X`, `mysql -pX`.
_V = r"""(?P<vq>["'])?(?P<value>(?(vq)(?:(?!(?P=vq))[^\s`]){6,1024}|[^\s"'`|]{6,1024}))(?(vq)(?P=vq))"""  # the credential, maybe quoted
_FLAG_SEP = r"""(?:["'][ \t]*,[ \t]*|[ \t]*)"""  # after a flag: a space, or `", "` in an exec array
#: A call's earlier arguments: a `)` inside a quoted one does not end the call.
_ARGS = r"""(?:[^)"']|'[^'\n]{0,200}'|"[^"\n]{0,200}"){0,200}?"""
#: The rest of one SSM parameter: no `Type`, call or unmatched brace; a flat nested object
#: (`Tags=[{...}]`) is skipped whole.
_SAME_PARAM = r"""(?:\{[^{}]{0,200}\}|(?!\bType\b|(?i:put_?parameter))[^{}]){0,300}?"""
_SECURE_TYPE = (
    r"""\bType\b["']?\s{0,40}[:=]\s{0,40}(?:aws\.String\()?"""
    r"""(?:["'`]SecureString|[\w.]{0,80}ParameterType\.?SecureString)"""
)
#: The same for a Java or Kotlin builder chain: it ends at `;`, another `.type(` or request.
_SAME_BUILDER = r"""(?:"[^"\n]{0,200}"|(?!\.type\(|(?i:put_?parameter))[^;"]){0,300}?"""
_BUILDER_TYPE = r"""\.type\(\s{0,40}(?:"SecureString"|[\w.]{0,80}ParameterType\.SECURE_STRING\b)"""
_BUILDER_VALUE = r"""\.value\(\s{0,40}(?P<vq>")(?P<value>[^"\n]{6,4096})(?P=vq)"""
#: A literal credential in a command, a config tag or a connection call. Each captures `value`.
CLI_SECRET_RES = tuple(
    re.compile(p)
    for p in (
        # Any flag whose name holds a secret word, then its value: `--flag=v`, `--flag v`,
        # quoted, or the next list item. `_secret_flag` judges the name. `-(?<![\w-]-)` is
        # "a `-` not glued to a word", written so the scan can jump between hyphens.
        r"""(?i)-(?<![\w-]-)-?(?P<flag>(?=[\w-]{0,60}?(?:pass|pw|secret|token|key|auth|credential))"""
        r"""[a-z][\w-]{1,60}+)(?:[ \t]{0,8}=[ \t]{0,8}|""" + _LIST_SEP + r""")"""
        r"""(?!["']?id=|[A-Za-z_]\w{0,40}=[^=\s"'])"""  # BuildKit `id=npmrc`, `KEY=value`
        r"""(?:["']?\$\([ \t]*(?:echo|printf)[ \t]+)?(?P<vq>["'])?"""
        r"""(?P<value>(?(vq)(?:(?!(?P=vq))[^\s`]){6,1024}"""  # up to the quote that opened it
        r"""|(?![-\[\](){}<>])[^\s"'`|]{6,1024}(?<![,;)\]}])))(?(vq)(?P=vq))""",
        # `setx NAME "v"`, `set NAME=v` (cmd), `$env:NAME = "v"` (PowerShell).
        r"""(?im)(?:\bsetx[ \t]+(?:/m[ \t]+)?(?P<var>[A-Za-z_][\w.]{0,80}+)[ \t]+"""
        r"""|^[ \t]*@?set[ \t]+"?(?P<var2>[A-Za-z_][\w.]{0,80}+)="""
        r"""|\$env:(?P<var3>[A-Za-z_]\w{0,80}+)[ \t]*=[ \t]*(?=["']))"""
        r"""["']?(?P<value>[^\s"'&|^]{6,1024})""",
        r"""(?im)^[ \t]*@?set[ \t]+"(?P<var2>[A-Za-z_][\w.]{0,80}+)=(?P<value>[^"\n]{6,1024})(?=")""",
        r"""\b(?:useradd|adduser)\b[^\n]{0,200}?[ \t\"'](?:-p|--password)""" + _FLAG_SEP + _V,
        # nginx: the secret is the word beside the variables of the hashed string
        r"""\bsecure_link_md5[ \t]+["'](?:[^"'\n]{0,200}?[ \t}])?(?P<value>[^\s"'$;{}]{6,256})(?=[$"'])""",
        # A literal echoed into a command or file that stores or reads a secret.
        r"""\b(?:echo|printf)[ \t]+(?:-\w+[ \t]+)*(?:["']?%s(?:\\n)?["']?[ \t]+)?(?P<vq>["']?)"""
        r"""(?P<value>[^\s"'|$\\<>;&]{6,512})(?:\\n)?(?P=vq)[ \t]*(?:>{1,2}[ \t]*["']?/run/secrets/"""
        r"""|\|[^\n|]{0,200}?(?i:secret|passwd|password|token(?!i[sz])|api[-_]?key|--with-token|"""
        + _QUALIFIED_KEY
        + r"""))""",
        r"\bmysql(?:dump|admin|sh)?\b[^\n]{0,200}?[ \t\"']-p(?P<pq>[\"']?)(?P<value>[^\s\"'`]{6,1024})",
        # `curl -u user:pass`, `smbclient -U user%pass`: the password after the user name.
        r"""\b(?:curl|wget)\b[^\n]{0,200}?[ \t](?:-u|--user)[ \t=]*(?P<vq>["'])[^:"'\n]{1,80}:"""
        r"""(?P<value>(?:(?!(?P=vq))[^\n]){6,256})(?P=vq)""",  # `-u 'user:pa"ss'`
        # the user quoted on its own, or not at all: `-u "$U":'pw'`, `-ubob:pw`
        r"""\b(?:curl|wget)\b[^\n]{0,200}?[ \t](?:-u|--user)[ \t=]*"""
        r"""(?:"[^":\n]{0,80}"|'[^':\n]{0,80}'|[^\s:"']{1,80}):(?P<vq>["'])?"""
        r"""(?P<value>(?(vq)(?:(?!(?P=vq))[^\n]){6,256}|[^\s"']{6,256}))""",
        r"\bsmbclient\b[^\n]{0,200}?[ \t]-U[ \t]+[\"']?[^\s%\"']{1,80}%(?P<value>[^\s\"']{6,256})",
        # `sshpass -p X`, `redis-cli -a X`, `docker login -u u -p X`, `az login ... -p X`.
        r"\b(?:sshpass[^\n]{0,40}?[ \t\"']-p|redis-cli\b[^\n]{0,200}?[ \t\"'](?:-a|--pass)"
        r"|\b(?:docker|podman|buildah|skopeo|oc|az|helm[ \t]+registry)[ \t]+login\b[^\n]{0,200}?"
        r"[ \t\"']-p)" + _FLAG_SEP + _V,
        # `sqlcmd -U sa -P X`, `bcp ... -P X`, `mosquitto_pub -P X`, `mongosh -p X`, `twine -p X`,
        # also inside a compose healthcheck array: `"-P", "X"`.
        r"\b(?:(?:sqlcmd|bcp|mosquitto_(?:pub|sub))\b[^\n]{0,300}?[ \t\"']-P"
        r"|(?:mongosh|mongo|twine[ \t]+upload)\b[^\n]{0,300}?[ \t\"'](?:-p|--password))"
        + _FLAG_SEP
        + _V,
        # `echo "X" | docker login --password-stdin`, `| sudo -S`, `| gh auth login --with-token`
        r"""\b(?:echo|printf)[ \t]+(?:-\w+[ \t]+)*(?:["']%s(?:\\n)?["'][ \t]+)?["']?"""
        r"""(?P<value>(?:[^\s"'|$\\]|\\(?!n["']?[ \t]*\|)[^\s"'|]){6,256})"""
        r"""(?:\\n)?["']?[ \t]*\|[^\n|]{0,200}?"""
        r"""(?:\bsudo[ \t]+(?:-\w+[ \t]+)*-\w{0,8}S\b|--with-token|--password-stdin)""",
        # in single quotes `$` is a character of the password
        r"""\b(?:echo|printf)[ \t]+(?:-\w+[ \t]+)*'(?P<value>[^'\s|]{6,256})'[ \t]*\|[^\n|]{0,200}?"""
        r"""(?:--with-token|--password-stdin)""",
        # `echo "root:X" | chpasswd`
        r"""\b(?:echo|printf)[ \t]+(?:-\w+[ \t]+)*["']?[^"'\s:|$]{1,80}:(?P<value>[^"'\s|$\\]{4,256})"""
        r"""(?:\\n)?["']?[ \t]*\|[ \t]*(?:sudo[ \t]+(?:-\S+[ \t]+){0,4})?chpasswd\b""",
        # A netrc entry written from a shell line, `\n` escapes between its words.
        r"""(?:\blogin|(?<=\\n)login)(?:[ \t]+|\\n)[^\s"'\\]{1,80}(?:[ \t]|\\[nt]){1,8}password[ \t]+"""
        r"""(?P<value>[^\s"'\\]{6,1024})""",
        # R4S-6: the flag and its value on separate JSON/YAML list lines.
        r"""(?m)(?:["']-p["'][ \t]*,"""
        r"""|^[ \t]*-[ \t]+["']?-p["']?)"""
        r"""[ \t]*\r?\n[ \t]*(?:-[ \t]+)?(?P<vq>["']|(?<=- ))(?P<value>(?!-)[^\s"'`|,\]]{6,1024})(?P=vq)""",
        # R4S-8: more command-line, SQL and header forms.
        r"""\b(?:pscp|plink|psftp|putty)\b[^\n]{0,200}?[ \t]-pw[ \t]+""" + _V,
        r"""\bldap(?:search|modify|add|delete|passwd|whoami)\b[^\n]{0,300}?[ \t]-w[ \t]*""" + _V,
        r"""\b(?:un)?zip\b[^\n]{0,100}?[ \t]-P[ \t]+""" + _V,
        r"""\blftp\b[^\n]{0,100}?[ \t]-u[ \t]+[^\s,]{1,80},""" + _V,
        r"""(?i)\bnet[ \t]+use\b[^\n]{0,200}?/user:[^\s]{1,120}[ \t]+(?P<value>(?!/)[^\s"'*]{6,256})""",
        r"""(?i)\bnet[ \t]+use\b[^\n]{0,200}?[ \t](?P<value>(?![/\\])[^\s"'*]{6,256})[ \t]+/user:""",
        r"""(?i)\bnet[ \t]+user[ \t]+[^\s/]{1,120}[ \t]+(?![/*])""" + _V,
        r"""(?im)(?:password|passwd|secret|token|api_?key)\w{0,40}[ \t]*=[ \t]*\([ \t]*[rb]?["']"""
        r"""(?P<value>[^"'\s]{6,256})["'][ \t]*\)[ \t]*(?:#[^\n]*)?\r?$""",
        r"""(?i)(?:\bauthorization["'`]?\]?[ \t]*[:=,][ \t]*[f]?["'`]?bearer|["'`]bearer)[ \t]+"""
        r"""(?P<value>[A-Za-z0-9._~+/=-]{8,1024})(?![\w{])""",
        r"""(?i)\bcrypt\(\s{0,30}(?P<vq>["'])(?P<value>[^"'\n]{6,256})(?P=vq)\s{0,30},""",
        r"""(?<![\w.>])PASSWORD\([ \t]*(?P<vq>["'])(?P<value>[^"'\n]{6,256})(?P=vq)[ \t]*\)""",
        r"""(?i)\bsp_addlogin[ \t]+(?:@loginame[ \t]*=[ \t]*)?N?'[^'\n]{0,128}'[ \t]*,[ \t]*"""
        r"""(?:@passwd[ \t]*=[ \t]*)?N?'(?P<value>[^'\n]{6,256})'""",
        # `htpasswd -b file user X`, `openssl enc -k X`, `-pass pass:X`, `vault login s.X`.
        r"\bhtpasswd[ \t]+-\w*b\w*(?:[ \t]+-\S+)*[ \t]+\S+[ \t]+\S+[ \t]+" + _V,
        r"\bopenssl\b[^\n]{0,200}?[ \t](?:-k|-pass(?:in|out)?[ \t]+pass:)[ \t]*" + _V,
        r"\bvault[ \t]+login\b[^\n]{0,100}?[ \t](?:token=)?(?P<value>(?:hv[sb]|[sb])\.[A-Za-z0-9_-]{16,256})",
        # Maven `settings.xml` and friends: `<password>X</password>`; FileZilla
        # `<Pass encoding="base64">X</Pass>`, WS-Security `<wsse:Password Type=...>`,
        # Windows unattend `<AdministratorPassword><Value>X</Value>`, pretty-printed or CDATA.
        r"(?i)<(?P<tag>[\w:.-]{0,40}(?:password|passphrase|passwd|(?<![a-z])pass|pwd|secret|token"
        r"|api[-_]?key|(?:access|secret|private)[-_]?key|(?:store|key)[-_]?pass|"
        + _QUALIFIED_KEY
        + r"))(?:[ \t][^<>]{0,300})?>"
        r"\s*(?:<value>\s*)?(?:<!\[CDATA\[)?(?P<value>[^<\s]{6,1024}?)(?:\]\]>)?\s*(?:</value>|</(?P=tag)>)",
        # `persistence.xml`: `<property name="...password" value="X"/>` or `>X</property>`;
        # .NET `<add key="DbPassword" value="X" />`, `<entry key="db.password">X</entry>`.
        # Also phpunit `<env name=...>`, Tomcat `<Environment>`/`<Parameter>`, `<param>`, `<server>`.
        r"""(?i)<(?:property|add|entry|item|env|environment|parameter|param|server)\b[^>]{0,200}?"""
        r"""\b(?:name|key)=["'][\w.:-]{0,80}?(?:password|passwd|secret|token|api[-_. ]?key|(?:secret|encryption|signing|private|master|access)[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")["']"""
        r"""(?:[^>]{0,200}?\bvalue=["'](?P<value>[^"'\n]{6,1024})["']|[ \t]*>(?P<body>[^<\s]{6,1024})<)""",
        # `props.setProperty("password", "X")`, `props.put("password", "X")`, a header
        # (`Headers.Add("X-Api-Key", "X")`), `SetEnvironmentVariable("DB_PASSWORD", "X")`.
        # Any call taking a secret's name then its value: `os.Setenv("DB_PASSWORD", "X")`,
        # `getEnv("JWT_SECRET", "X")`, `map.set("apiKey", "X")`.
        r"""(?<=[\w.>])\(\s{0,30}["'][\w.:-]{0,60}?"""
        r"""(?i:password|passwd|secret|token|api[-_. ]?key|subscription[-_]key|auth[-_]?key)["']"""
        r"""\s{0,30},\s{0,30}["'](?P<value>(?!\w+://)[^"'\n]{6,256})["']""",
        # `process.env.DB_PASSWORD ??= "X"`, `ENV["API_TOKEN"] ||= "X"`.
        r"""(?:process\.env|\bENV|os\.environ)(?:\.|\[["'])(?P<name>[\w.-]{0,60}?"""
        r"""(?i:password|passwd|secret|token|api[-_. ]?key)[\w.-]{0,40})(?:["']\])?[ \t]*(?:\?\?|\|\|)=[ \t]*"""
        r"""["'](?P<value>[^"'\s]{6,1024})["']""",
        # Rust `let api_key = String::from("X")`, `password: SecretString::new("X".into())`.
        r"""(?i)(?<![\w.])(?P<name>[\w.]{0,40}?(?:password|passwd|secret|token|api_?key)[\w]{0,40})[ \t]*[:=][ \t]*"""
        r"""(?:String::from|[A-Z]\w{0,40}::new)\([ \t]*"(?P<value>[^"\s]{6,1024})\"""",
        # Secret-setting CLIs: `pulumi config set --secret dbPassword X`,
        # `dotnet user-secrets set "Stripe:SecretKey" "X"`, `vercel env add SECRET X`,
        # `aws configure set aws_secret_access_key X`.
        r"""\b(?:pulumi[ \t]+config[ \t]+set(?:[ \t]+--secret)?|dotnet[ \t]+user-secrets[ \t]+set"""
        r"""|vercel[ \t]+env[ \t]+add|aws[ \t]+configure[ \t]+set)[ \t]+["']?(?P<name>[\w.:-]{0,60}?"""
        r"""(?i:password|passwd|secret|token|key)[\w.:-]{0,40})["']?[ \t]+(?P<vq>["']?)"""
        r"""(?P<value>[^\s"'`|]{6,1024})(?P=vq)""",
        r"""\bgh[ \t]+secret[ \t]+set[ \t]+\S+[^\n]{0,80}?[ \t](?:--body|-b)(?:[ \t]+|=)"""
        r"""(?P<vq>["']?)(?P<value>[^\s"'`|]{6,1024})(?P=vq)""",
        # Redis `requirepass X` / `masterauth X` (redis.conf), `redis-server --requirepass X`.
        r"""(?m)(?:^[ \t]*|[ \t]--)(?:requirepass|masterauth)[ \t]+(?P<vq>["']?)"""
        r"""(?P<value>[^\s"'`|]{6,1024})(?P=vq)""",
        # `ssh-keygen -N X` (new passphrase), `-P X` (old one), in a command line or an array.
        r"""\bssh-keygen\b[^\n]{0,200}?[ \t"']-[NP]""" + _LIST_SEP + _V,
        # `PASSWORD=$(echo X)`, `` TOKEN=`printf %s "X"` ``.
        r"""(?i)(?<![\w.])(?P<name>[\w.]{0,40}?(?:password|passwd|pwd|secret|token|api_?key)\w{0,40})["']?[ \t]*[:=][ \t]*"""
        r"""["']?(?:\$\(|`)[ \t]*(?:echo|printf)[ \t]+(?:-\w+[ \t]+)*(?:["']?%s(?:\\n)?["']?[ \t]+)?["']?"""
        r"""(?P<value>[^\s"'`$()|\\]{6,256})""",
        # Here-string feeding a secret: `read -r PASSWORD <<< "X"`, `--password-stdin <<< X`.
        r"""(?i)(?:password|passwd|passphrase|secret|token|api_?key|password-stdin|with-token)[^\n]{0,120}?"""
        r"""<<<[ \t]*["']?(?P<value>[^\s"'`$|]{6,256})""",
        # Vendor clients taking the token positionally: Twilio `Client("AC...", "X")` and
        # `require('twilio')(sid, 'X')`, `SendGridAPIClient("X")`, `new Octokit({ auth: "X" })`.
        r"""\bClient\(\s{0,30}["']AC[0-9a-fA-F]{32}["']\s{0,30},\s{0,30}["'](?P<value>[^"'\s]{6,256})["']""",
        r"""\brequire\([ \t]*["']twilio["'][ \t]*\)\(\s{0,30}[^,()\n]{1,80},\s{0,30}["'](?P<value>[^"'\s]{6,256})["']""",
        r"""\bSendGridAPIClient\(\s{0,30}(?:api_key[ \t]*=[ \t]*)?["'](?P<value>[^"'\s]{6,256})["']""",
        r"""\bnew[ \t]+Octokit\([ \t]*\{[^}]{0,200}?\bauth[ \t]*:[ \t]*["'`](?P<value>[^"'`\s]{6,256})["'`]""",
        # Basic auth built inline: `btoa("u:X")`, `Buffer.from("u:X")`, `b64encode(b"u:X")`,
        # Java `encodeToString("u:X".getBytes())`, PHP `base64_encode("u:X")`.
        # Through a wrapper too (`[]byte(`, `Encoding.ASCII.GetBytes(`, `bytes(`), with an
        # f-string or template user. Not a URL, a `data:` string, a time, or a weak value.
        r"""(?i:btoa|Buffer\.from|b64encode|encodebytes|encodeToString|base64_encode|encode64"""
        r"""|ToBase64String|encodeBase64(?:String)?|base64::encode|base64Encode|printBase64Binary"""
        r"""|(?:STANDARD|URL_SAFE)(?:_NO_PAD)?\.encode|(?i:base64)(?:\(\))?\.encode|codecs\.encode)"""
        r"""\([^"'`\n]{0,60}?"""
        r"""[bBfFrR$@]{0,2}["'`](?!(?i:https?|wss?|ftp|data|urn|mailto|file|s3|tel|sip):)(?!\d+:)"""
        r"""(?![A-Z][A-Za-z]*:)"""  # a Relay id (`btoa("User:1A2b3C")`), not a user name
        r"""[^"'`:\s]{1,80}:(?!//)(?!\$?\{[^{}]*\}["'`])(?=[^"'`\s]*\d)(?=[^"'`\s]*[A-Z!@#$%^&*+?])"""
        r"""(?P<value>[^"'`\s]{6,256})["'`]""",
        # Shell: `echo -n "deploy:X" | base64`, `printf 'admin:X' | base64`.
        r"""\b(?:echo|printf)[ \t]+(?:-\w+[ \t]+)*(?:["']%s(?:\\n)?["'][ \t]+)?["']?[^"'\s:|$]{1,80}:"""
        r"""(?P<value>[^"'\s|$]{6,256})["']?[ \t]*\|[ \t]*(?:openssl[ \t]+)?base64\b""",
        r"""\bbase64[ \t]+(?:-\w+[ \t]+)*<<<[ \t]*["']?[^"'\s:$]{1,80}:(?P<value>[^"'\s$]{6,256})["']?""",
        # A literal default in a URL's password place, whatever the variable is called:
        # `postgres://app:${PGPW:-X}@db:5432/app`.
        r"""://[^/\s:@]*:\$\{\w+:?-(?P<value>[^{}\s$/][^{}\s]{5,255})\}@""",
        # Key bytes: Go `jwtKey = []byte("X")`, Node `secret = Buffer.from("X")`, .NET
        # `key = Encoding.UTF8.GetBytes("X")`, and Python `SECRET_KEY = b"X"`.
        r"""(?i)(?<![\w.])(?P<name>[\w.]{0,40}?(?:password|passwd|secret|token|key)[\w]{0,40})[ \t]*"""
        r"""(?::=|=|:)[ \t]*(?:\[\]byte\(|Buffer\.from\(|Encoding\.\w+\.GetBytes\()[ \t]*"""
        r"""["'`](?P<value>[^"'`\s]{6,1024})["'`]""",
        r"""(?i)(?<![\w.])(?P<name>[\w.]{0,40}?(?:password|passwd|secret|token|api_?key)[\w]{0,40})[ \t]*"""
        r"""=[ \t]*b(?P<vq>["'])(?!(?:\\(?:x[0-9a-fA-F]{2}|[0-7]{1,3}|.))+(?P=vq))(?P<value>(?:\\.|(?!(?P=vq))[^\s]){6,512})(?P=vq)""",
        r"""\bSymmetricSecurityKey\(\s{0,30}Encoding\.\w+\.GetBytes\(\s{0,30}"(?P<value>[^"\s]{6,1024})\"""",
        # ASP.NET `"Jwt": { "Key": "X" }` and `"JwtKey": "X"`.
        r"""(?i)"jwt(?:[_-]?(?:key|secret)"|"[ \t]*:[ \t]*\{[^{}]{0,200}?"(?:key|secret)")[ \t]*:[ \t]*"""
        r""""(?P<value>[^"\s]{6,1024})\"""",
        # A default wrapped in a settings type: pydantic `api_key: SecretStr = SecretStr("X")`,
        # `password: str = Field(default="X")`, dataclass `field(default="X")`, `attr.ib(...)`.
        r"""(?i)(?<![\w.])(?P<name>[\w.]{0,40}?(?:password|passwd|secret|token|api_?key)[\w]{0,40})"""
        r"""(?:[ \t]*:[ \t]*[\w.\[\], |]{1,60}?)?[ \t]*=[ \t]*(?:(?:SecretStr|SecretBytes|Field|field"""
        r"""|attr\.ib|attrib|attr\.field)\([ \t]*(?:default[ \t]*=[ \t]*)?){1,2}"""
        r"""["'](?P<value>[^"'\s]{6,1024})["']""",
        # An env lookup's literal fallback: Kotlin `System.getenv("JWT_SECRET") ?: "X"`,
        # PHP `getenv('API_KEY') ?: 'X'`, Swift `environment["API_KEY"] ?? "X"`.
        r"""(?i)["'](?P<name>[\w.-]{0,60}?(?:password|passwd|secret|token|api[-_. ]?key)[\w.-]{0,40})["']"""
        r"""[ \t]*[)\]][ \t]*(?:\?:|\?\?|\|\|)[ \t]*["'](?P<value>[^"'\s]{6,1024})["']""",
        # Make `API_KEY := X`, `?=`, `::=`, `override TOKEN := X`.
        r"""(?im)^[ \t]*(?:(?:override|export)[ \t]+)?(?P<name>[\w.-]{0,60}?"""
        r"""(?:password|passwd|secret|token|api[-_]?key)[\w.-]{0,40})[ \t]*(?:::?=|\?=|\+=)[ \t]*"""
        # Value alone on the line, no parens, has a digit: keeps Go `token := getToken(ctx)` out.
        r"""(?P<vq>["']?)(?P<value>(?![A-Za-z_]\w*\.[A-Za-z_])(?=[^\s"'`$#()]*\d)[^\s"'`$#()]{6,1024})(?P=vq)(?=[ \t]*(?:\#.*)?$)""",
        # Web-server headers and env: nginx `proxy_set_header X-Api-Key X;`, Apache
        # `RequestHeader set X-API-Key "X"` and `SetEnv DB_PASSWORD X`, `fastcgi_param ...`.
        r"""(?i)\b(?:proxy_set_header|add_header|more_set_headers|(?:Request)?Header[ \t]+(?:set|add|append)"""
        r"""|SetEnv|fastcgi_param)[ \t]+["']?(?P<name>[\w-]{0,60}?(?:password|passwd|secret|token"""
        r"""|api[-_]?key|apikey)[\w-]{0,40})["']?[ \t]+(?P<vq>["']?)(?P<value>[^\s"';]{6,1024})(?P=vq)""",
        r"""(?i)\$http_\w{0,60}?(?:api_?key|token|secret)\w{0,40}[ \t]*!?=[ \t]*["'](?P<value>[^"'\s]{6,1024})["']""",
        # Scala `"X-Api-Key" -> "X"`.
        r"""(?i)["'](?P<name>[\w-]{0,60}?(?:password|passwd|secret|token|api[-_]?key)[\w-]{0,40})["']"""
        r"""[ \t]*->[ \t]*["'](?P<value>[^"'\s]{6,1024})["']""",
        # ObjC `[req setValue:@"X" forHTTPHeaderField:@"Authorization"]`: the name comes last.
        r"""(?i)\b(?:set|add)Value:\s{0,30}@"(?P<value>[^"\n]{6,1024})"\s{0,30}forHTTPHeaderField:\s{0,30}"""
        r"""@"[\w-]{0,40}?(?:authorization|api-?key|token|secret)""",
        # AWS CDK `SecretValue.unsafePlainText('X')`.
        r"""\bSecretValue\.(?:unsafePlainText|plainText)\([ \t]*["'`](?P<value>[^"'`\s]{6,1024})["'`]""",
        # Auth helpers: reqwest `.bearer_auth("X")`, `.basic_auth("u", Some("X"))`, Play
        # `.withAuth("u", "X", ...)`, sbt `Credentials("realm", "host", "u", "X")`.
        r"""\.bearer_auth\([ \t]*"(?P<value>[^"\s]{6,1024})\"""",
        r"""\.basic_auth\([ \t]*"[^"\n]{0,120}"[ \t]*,[ \t]*Some\([ \t]*"(?P<value>[^"\s]{6,1024})\"""",
        r"""\.withAuth\([ \t]*"[^"\n]{0,120}"[ \t]*,[ \t]*"(?P<value>[^"\s]{6,1024})\"""",
        r"""\bCredentials\((?:[ \t]*"[^"\n]{0,120}"[ \t]*,){3}[ \t]*"(?P<value>[^"\s]{6,1024})\"""",
        # Notebook clients: `wandb.login(key="X")`, `cohere.Client("X")`.
        r"""\bwandb\.login\([^()]{0,120}?\bkey[ \t]*=[ \t]*["'](?P<value>[^"'\s]{6,1024})["']""",
        r"""\bcohere\.Client(?:V2)?\(\s{0,30}["'](?P<value>[^"'\s]{6,1024})["']""",
        # Supabase secret keys carry their own prefix.
        r"""\b(?P<value>sb_secret_[A-Za-z0-9_-]{20,256})""",
        # Vendor tokens told by their prefix alone: xAI, Replicate, Notion, Doppler, a Mapbox
        # secret, Terraform Cloud.
        r"""(?<![\w.-])(?P<value>xai-[A-Za-z0-9]{60,100}|r8_[A-Za-z0-9]{36,40}|(?:secret_|ntn_)[A-Za-z0-9]{40,50}"""
        r"""|dp\.(?:st|sa|ct|pt|scim|audit)\.(?:[a-z0-9_-]{1,40}\.)?[A-Za-z0-9]{40,44}"""
        r"""|sk\.eyJ[A-Za-z0-9_-]{20,1024}\.[A-Za-z0-9_-]{20,256}"""
        r"""|[A-Za-z0-9]{14}\.atlasv1\.[A-Za-z0-9_=-]{60,100})(?![\w.-])""",
        # A vendor key named for its service: tweepy `consumer_key`, Azure `subscription_key` and
        # `Ocp-Apim-Subscription-Key`, OpenWeatherMap `appid`, `x-functions-key`, `weatherKey`.
        r"""(?i)(?<![\w.$-])(?P<name>[\w$]{0,30}?(?:consumer|subscription|speech|translator|weather"""
        r"""|maps?|app|license)[-_]?key|ocp-apim-subscription-key|x-functions-key|appid)["']?\]?"""
        r"""[ \t]*(?::|=>?)[ \t]*(?P<vq>["']?)(?P<value>[A-Za-z0-9+/_.=-]{16,256})(?P=vq)(?=[\s"'&,;)}\]]|$)""",
        # CloudFormation: a password parameter's `Default:` (`DBPassword:` / `  Default: X`).
        r"""(?m)^(?P<ind>[ \t]*)[\w-]*(?i:password|passwd|secret|token|api_?key)[ \t]*:[ \t]*\r?\n"""
        r"""(?:(?P=ind)[ \t]+[\w-]+[ \t]*:[^\n]*\r?\n){0,6}?(?P=ind)[ \t]+Default[ \t]*:[ \t]*"""
        r"""(?P<vq>["']?)(?P<value>[^\s"']{6,1024})(?P=vq)[ \t]*\r?$""",
        # .NET `.resx` / settings: `<data name="ApiKey" ...>` then `<value>X</value>`.
        r"""(?i)<(?:data|setting)\b[^>]{0,200}?\bname=["'][\w.-]{0,80}?(?:password|secret|token"""
        r"""|api[-_. ]?key)[\w.-]{0,40}["'][^>]{0,200}>\s*<value>(?P<value>[^<\s]{6,1024})</value>""",
        # A token as a URL's whole userinfo: `https://<token>@github.com/org/repo.git`.
        r"""\bhttps?://(?P<value>[A-Za-z0-9_-]{20,256})@[\w-]+(?:\.[\w-]+)+""",
        # A Markdown table row: `| `DB_PASSWORD` | `X` |`.
        r"""(?i)\|[ \t]*`?(?P<name>[\w.-]{0,60}?(?:password|passwd|secret|token|api[-_. ]?key)[\w.-]{0,40})`?"""
        r"""[ \t]*\|[ \t]*`(?P<value>[^`\s|]{6,1024})`[ \t]*\|""",
        # Setters and builders: `cfg.setPassword("X")`, `DataSourceBuilder...password("X")`.
        r"""\.(?:set(?:Password|Passwd|Secret|ClientSecret|ApiKey|Token|AccessKey|SecretKey)"""
        r"""|password|secret|apiKey|clientSecret)\([ \t]*"(?P<value>[^"\n]{6,256})"[ \t]*\)""",
        # `new BasicAWSCredentials("AKIA...", "X")`, `Jwts.builder().signWith(HS256, "X")`.
        r"""\bnew[ \t]+Basic(?:AWS|Session)Credentials\([ \t]*"[^"\n]*"[ \t]*,[ \t]*"(?P<value>[^"\n]{6,256})\"""",
        r"""\bsignWith\(\s{0,30}[^,()\n]{1,80},\s{0,30}"(?P<value>[^"\n]{6,256})"\s{0,30}\)""",
        # Any call given an access key id then its secret: `boto3.Session("AKIA...", "X")`.
        r"""["'](?:AKIA|ASIA)[0-9A-Z]{16}["'][ \t]*,[ \t]*["'](?P<value>[A-Za-z0-9/+=]{40})["']""",
        # The IAM console's `credentials.csv` (`AKIA...,<secret>`), `create-access-key
        # --output text` (tab-separated, a date between), a Markdown table row.
        r"""\b(?:AKIA|ASIA)[0-9A-Z]{16}\b(?:[^\n]|\n(?=[ \t]*["']?[A-Za-z0-9/+=]{40})){0,80}?(?<![A-Za-z0-9/+=])"""
        r"""(?=[A-Za-z0-9/+=]{0,39}[a-z])(?=[A-Za-z0-9/+=]{0,39}[A-Z])"""
        r"""(?P<value>[A-Za-z0-9/+=]{40})(?![A-Za-z0-9/+=])""",
        # C# `new AuthenticationHeaderValue("Bearer", "X")`; java-jwt `Algorithm.HMAC256("X")`,
        # `new SecretKeySpec("X".getBytes(), ...)`, jjwt `Keys.hmacShaKeyFor("X"...)`, Go
        # `token.SignedString([]byte("X"))`.
        r"""\bAuthenticationHeaderValue\(\s{0,30}"(?:Bearer|Basic|Token)"\s{0,30},\s{0,30}"(?P<value>[^"\s]{6,4096})\"""",
        r"""\b(?:Algorithm\.HMAC(?:256|384|512)|SecretKeySpec|hmacShaKeyFor|SignedString)\(\s{0,30}"""
        r"""(?:\[\]byte\(\s{0,30})?"(?P<value>[^"\s]{6,1024})\"""",
        # PHP `curl_setopt($ch, CURLOPT_USERPWD, "user:X")`.
        # keytool / jarsigner `-storepass X -keypass X`.
        # PowerShell `-Password 'X'` too; not openssl `-password pass:$P` / `env:P` / `file:f`.
        r"""(?<![\w-])-(?i:(?:src|dest)?(?:store|key)pass|password)[ \t]+(?!(?:env|file|fd):|pass:\$|stdin\b|\()(?P<vq>["']?)"""
        r"""(?P<value>[^\s"'`|]{6,256})(?P=vq)""",
        r"""\b(?:CURLOPT_|pycurl\.)USERPWD[ \t]*(?:,|=>)[ \t]*["'][^"':\n]{1,80}:(?P<value>[^"'\s]{6,256})["']""",
        # requests/httpx: `auth=("user", "X")`, `s.auth = ("user", "X")`, `BasicAuth("user", "X")`.
        r"""(?:\b(?:basic_|http_)?auth\s{0,30}=\s{0,30}(?:basic_auth)?\(|\b(?:HTTP)?(?:Basic|Digest|Proxy)Auth\()\s{0,30}"""
        r"""(?:["'][^"'\n]{0,80}["']|[\w.]{1,80}(?:\([^()\n]{0,80}\)|\[[^\[\]\n]{0,80}\])?)\s{0,30},"""
        r"""\s{0,30}["'](?P<value>[^"'\n]{6,256})["']""",
        # PHP `define('DB_PASSWORD', 'X')`.
        r"""(?i)\bdefine\(\s{0,30}["'][\w.]{0,60}?(?:password|passwd|pass|secret|token|key|salt)[\w.]{0,40}["']"""
        r"""\s{0,30},\s{0,30}["'](?P<value>[^"'\n]{6,256})["']""",
        # strongSwan `ipsec.secrets`: `: PSK "X"`, `left right : PSK 'X'`.
        r"""(?m)^[^\n#:]{0,200}:[ \t]*PSK[ \t]+(?P<vq>["'])(?P<value>[^"'\n]{6,256})(?P=vq)""",
        # The password argument of a connect call: `new PDO(dsn, "root", "X")`,
        # `pymysql.connect("host", "root", "X")`, `new Sequelize('db', 'root', 'X')`.
        r"""\b(?:new[ \t]+(?:PDO|mysqli|Sequelize)|mysqli_connect|(?:pymysql|MySQLdb|mysql\.connector"""
        r"""|psycopg2?|pg8000)\.connect)\(\s{0,30}(?:["'][^"'\n]*["']|\$?[\w.]{1,80})\s{0,30},\s{0,30}(?:["'][^"'\n]*["']|\$?[\w.]{1,80})\s{0,30},"""
        r"""\s{0,30}["'](?P<value>[^"'\n]{6,256})["']""",
        # `r.SetBasicAuth("u", "X")`, `new UsernamePasswordAuthenticationToken("u", "X")`.
        r"""\b(?:[Ss]etBasicAuth|basicAuthentication|UsernamePasswordAuthenticationToken"""
        r"""|UsernamePasswordCredentials|PasswordAuthentication|PlainCredentials"""
        r"""|PlainTextAuthProvider|HttpBasicAuthenticator)\(\s{0,30}"""
        r"""(?:["'][^"'\n]{0,80}["']|[\w.]{1,80}(?:\([^()\n]{0,80}\)|\[[^\[\]\n]{0,80}\])?)\s{0,30},\s{0,30}["'](?P<value>[^"'\n]{6,256})["']""",
        # Terraform `variable "db_password" { default = "X" }`, past nested `validation {}`
        # blocks, and a heredoc default's first line.
        r"""(?i)\bvariable[ \t]+"(?P<name>[\w-]{0,60}?(?:password|passwd|secret|token|api[-_]?key|private[-_]?key)"""
        r"""[\w-]{0,40})"[ \t]*\{(?:[^{}]|\{[^{}]{0,500}\}){0,1000}?\bdefault[ \t]*=[ \t]*"""
        r"""(?:"(?P<value>[^"\n]{6,1024})"|<<-?["']?\w+["']?[ \t]*\r?\n[ \t]*(?P<body>[^\s"']{6,1024}))""",
        # HCL/shell heredoc assigned to a secret name: `db_password = <<-EOT` / `X`.
        r"""(?im)^[ \t]*[\w.-]{0,40}?(?:password|passwd|secret|token|api[-_]?key)[\w.-]{0,40}[ \t]*=[ \t]*"""
        r"""<<-?["']?\w+["']?[ \t]*\r?\n[ \t]*(?P<value>[^\s"']{6,1024})""",
        # PHP arrays, Ruby hash rockets, Perl: `'password' => 'X'`, `:password => "X"`,
        # Perl `(password => 'X')`. No space or `|` in the value: Laravel's
        # `'password' => 'required|min:8'` and translation strings are not credentials.
        r"""(?i)(?:(?P<kq>["'])|(?<![\w:]):|(?<=["']:)[ \t]+|(?<=[({,])[ \t]*|(?<=[({,])\s{1,40}|(?<![^\n])[ \t]*)(?P<name>[\w.-]{0,40}?"""
        r"""(?:pass(?:word|wd|phrase)|pwd|(?:(?<![A-Za-z])pass|(?:smtp|db|admin|user|e?mail|s?ftp|root|sql|redis|ldap|proxy|wifi|api|ssh|login|auth|bind|app|account|server|master|mongo|mysql|pg|postgres|imap|vnc|rdp|rabbit|broker|my|store|key|vpn|sudo|service|router|mailer|host|client|device|system|super|guest|registry|docker|git|bot)pass|(?-i:(?<=[a-z0-9])Pass))(?![A-Za-z])|secret|token|api[-_. ]?key"""
        r"""|(?:private|access|secret|master|encryption|fernet)[-_]?key)"""
        r"""[\w.-]{0,40}?)(?(kq)(?P=kq))\s{0,40}=>[ \t]*(?P<vq>["'])(?P<value>[^\s"'|\\(]{6,1024})(?P=vq)""",
        # PowerShell `ConvertTo-SecureString [-AsPlainText -Force] [-String] "X"`, with
        # backtick continuations.
        r"""(?i)\bConvertTo-SecureString\b(?:[ \t]++-(?:AsPlainText|Force|String)\b|[ \t]*+`\r?\n|[ \t]++){1,12}?"""
        r"""(?P<vq>["'])(?P<value>(?:(?!(?P=vq))[^\n]){6,1024})(?P=vq)""",
        # Spring `${DB_PASSWORD:X}`, shell `${DB_PASS:-X}` / `${DB_PASSWORD-X}`: the fallback is a literal.
        r"""(?i)\$\{(?P<name>[A-Za-z_][\w.-]{0,80}?(?:password|passwd|(?<![A-Za-z])pass(?![A-Za-z])"""
        r"""|(?<![A-Za-z])pwd(?![A-Za-z])|secret|token|api[-_. ]?key)[\w.-]{0,40})"""
        r"""(?::-?|-)(?P<value>[^}\s"'?+$/~.][^}\s"']{5,1023})\}""",
        # SQL in a user or role statement: `CREATE ROLE r LOGIN PASSWORD 'X'`, `WITH PASSWORD = N'X'`,
        # `IDENTIFIED [WITH plugin] BY "X"`, `SET PASSWORD FOR u = 'X'`, `OPTIONS (password 'X')`.
        r"""(?im)(?:^|["'`(;])[ \t]*(?:(?:CREATE|ALTER)[ \t]+(?:USER|ROLE|LOGIN)\b|GRANT\b|CREATE[ \t]+USER[ \t]+MAPPING\b)"""
        r"""[^;]{0,300}?(?:\bPASSWORD(?:[ \t]*=)?|\bIDENTIFIED[ \t]+(?:WITH[ \t]+\w+[ \t]+)?BY)[ \t]*N?"""
        r"""(?P<vq>['"])(?P<value>[^'"\n]{6,1024})(?P=vq)""",
        r"""(?im)(?:^|["'`(;])[ \t]*SET[ \t]+PASSWORD\b[^;\n]{0,200}?=[ \t]*N?(?P<vq>['"])(?P<value>[^'"\n]{6,1024})(?P=vq)""",
        # Ruby/Rails: `ENV.fetch("DB_PASSWORD") { "X" }`, `ENV.fetch("X_TOKEN", "X")`,
        # `ENV['DB_PASSWORD'] || 'X'`, `ENV["DB_PASSWORD"] ||= "X"`.
        r"""\bENV(?:\.fetch\(|\[)[ \t]*["'][\w.-]{0,60}?(?i:password|passwd|pass|pwd|secret|token|key)[\w.-]{0,40}["']"""
        r"""[ \t]*(?:\][ \t]*\|\|=?|\)[ \t]*\{|,)[ \t]*(?P<vq>["'])(?P<value>[^"'\n]{6,1024})(?P=vq)""",
        # Laravel `'key' => 'base64:...'`, `APP_KEY=base64:...`.
        r"""(?i)key["']?[ \t]*(?:=>|[:=])[ \t]*["']?base64:(?P<value>[A-Za-z0-9+/]{32,1024}={0,2})""",
        # `.netrc`: `machine h login u password X [account a]`, `default ... password X`,
        # or `password X` alone on its line.
        r"""(?m)(?:\b(?:machine|default)\b[^\n]{0,200}?[ \t]password[ \t]+(?P<vq>["']?)"""
        r"""(?P<value>[^\s"']{6,1024})(?P=vq)(?=[ \t]|$)|^[ \t]*password[ \t]+(?P<body>[^\s"']{6,1024})[ \t]*$)""",
        # Gradle/Maven DSL `password "X"` on its own line; Jinja `{{ vault_pw | default('X') }}`.
        r"""(?m)(?:^|[{;])[ \t]*(?:store|key)?(?i:password|passwd)[ \t]+(?P<vq>["'])(?P<value>[^"'\s]{6,1024})(?P=vq)"""
        r"""[ \t]*(?=$|[;}])""",
        r"""(?i)(?<![\w.])(?P<name>[\w.]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|(?<![a-z])pw(?![a-z])|secret|token|api_?key)"""
        r"""[\w.]{0,40})(?:["']\))?[ \t]*\|[ \t]*default\(\s{0,30}["'](?P<value>[^"'\s]{6,1024})["']""",
        # Jenkins `password(name: 'X', defaultValue: 'v')`; `string`/`text` for a secret name.
        r"""\bpassword\("""
        + _ARGS
        + r"""\bdefaultValue:\s{0,40}(?P<vq>["'])(?P<value>[^"'\n]{6,256})(?P=vq)""",
        r"""(?i)\b(?:string|text)\((?=""" + _ARGS + r"""\bname:\s{0,40}["']"""
        r"""(?P<name>[\w.-]{0,80}?(?:password|passwd|secret|token|api[-_.]?key|(?<![a-z])(?:pwd|psk)|"""
        + _QUALIFIED_KEY
        + r""")[\w.-]{0,40})["'])"""
        + _ARGS
        + r"""\bdefaultValue:\s{0,40}(?P<vq>["'])(?P<value>[^"'\n]{6,256})(?P=vq)""",
        # SDK `put_parameter(Value="v", Type="SecureString")`, `Value` before or after `Type`.
        r"""\bValue\b["']?\s{0,40}[:=]\s{0,40}(?:aws\.String\()?(?P<vq>["'`])(?P<value>[^"'`\n]{6,4096})(?P=vq)"""
        r"""(?=""" + _SAME_PARAM + _SECURE_TYPE + r""")""",
        _SECURE_TYPE
        + _SAME_PARAM
        + r"""\bValue\b["']?\s{0,40}[:=]\s{0,40}(?:aws\.String\()?(?P<vq>["'`])(?P<value>[^"'`\n]{6,4096})(?P=vq)""",
        # `PutParameterRequest.builder().value("v").type(ParameterType.SECURE_STRING)`.
        _BUILDER_VALUE + r"""(?=""" + _SAME_BUILDER + _BUILDER_TYPE + r""")""",
        _BUILDER_TYPE + _SAME_BUILDER + _BUILDER_VALUE,
        # Perl `DBI->connect($dsn, 'user', 'X')`.
        r"""\bDBI->connect\(\s{0,30}[^,()\n]{1,200},\s{0,30}["'][^"'\n]*["']\s{0,30},\s{0,30}["'](?P<value>[^"'\n]{6,256})["']""",
        # Positional key or password arguments: `jwt.encode(p, "X")`, `hmac.new(b"X", ...)`,
        # `smtp.login("u", "X")`, `new NetworkCredential("u", "X")`, `.auth().basic("u", "X")`.
        r"""\bcreateHmac\(\s{0,30}["'][^"'\n]{1,40}["']\s{0,30},\s{0,30}["'](?P<value>[^"'\s]{6,1024})["']""",
        r"""\b(?:hmac\.new|Fernet|AES\.new|DES3?\.new)\(\s{0,30}b?["'](?P<value>[^"'\s]{6,1024})["']""",
        r"""(?:\.login|\bNetworkCredential|\.basic|\.preemptive\(\)\.basic)\(\s{0,30}"""
        r"""(?:["'][^"'\n]{0,120}["']|[\w.]{1,80}(?:\[[^\]\n]{0,60}\])?)\s{0,30},"""
        r"""\s{0,30}["'](?P<value>[^"'\n]{6,256})["']""",
        r"""\.(?:load|getKey)\([^()\n]{0,120}"(?P<value>[^"\s]{6,256})"\.toCharArray\(\)""",
        # Devise `config.pepper = 'X'`.
        r"""\.pepper[ \t]*=[ \t]*["'](?P<value>[^"'\s]{6,1024})["']""",
        # Go MySQL DSN `user:X@tcp(host)/db` or `user:X@/db`, which has no `scheme://`.
        r"""(?:["'`]|=)[^"'`\s:/@=]{1,80}:(?!//)(?P<value>[^"'`\s]{6,256})"""
        r"""@(?:(?:tcp|unix|udp)\(|/|[\w.-]{1,253}:\d{2,5}(?=[/?"'`]))""",
        # YAML block scalar holding one token: `password: |` then the value indented below.
        r"""(?im)^(?P<ind>[ \t]*)(?P<name>[\w.-]{0,40}?(?:password|passwd|secret|token|api[-_. ]?key|tls\.key|private[-_. ]?key)"""
        r"""[\w.-]{0,40}):[ \t]*[|>][-+]?[ \t]*\r?\n(?P=ind)[ \t]+(?P<value>\S{6,4096})[ \t]*\r?$""",
        # .NET `<add value="X" key="ApiKey"/>` (value first), and `<setting name="ApiToken"><value>X</value>`.
        r"""(?i)<(?:add|entry|item)\b[^>]{0,200}?\bvalue=["'](?P<value>[^"'\n]{6,1024})["'][^>]{0,200}?\bkey=["']"""
        r"""[\w.:-]{0,80}?(?:password|passwd|secret|token|api[-_. ]?key|(?:secret|encryption|signing|private|master|access)[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")["']""",
        r"""(?i)<setting\b[^>]{0,200}?\bname=["'][\w.:-]{0,80}?"""
        r"""(?:password|passwd|secret|token|api[-_. ]?key|(?:secret|encryption|signing|private|master|access)[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")["']"""
        r"""[^>]{0,200}>\s*<value>(?P<value>[^<\s]{6,1024})</value>""",
        # A quoted key assigned a quoted value: PowerShell `@{ 'X-Api-Key' = 'X' }`, Lua `["token"] = "X"`.
        r"""(?i)(?P<kq>["'])(?P<name>[\w.-]{0,40}?(?:password|passwd|secret|token|api[-_. ]?key|subscription[-_]key"""
        r"""|auth[-_]?key))(?P=kq)\]?[ \t]*=[ \t]*(?P<vq>["'])(?P<value>[^"'\s]{6,1024})(?P=vq)""",
        # Go `http.Header{"X-Api-Key": []string{"X"}}`.
        r"""(?i)"[\w-]{0,40}?(?:api[-_]?key|token|secret|subscription-key)"[ \t]*:[ \t]*\[\]string\{[ \t]*"""
        r""""(?P<value>[^"\s]{6,1024})\"""",
        # Android `res/values/strings.xml`: `<string name="weather_api_key">X</string>`.
        r"""(?i)<string\b[^>]{0,200}?\bname=["'](?P<name>[\w.-]{0,80}?(?:password|secret|token|api[-_. ]?key"""
        r"""|client[-_]?key|maps?[-_]?key|"""
        + _QUALIFIED_KEY
        + r""")[\w.-]{0,40})["'][^>]{0,100}>(?P<value>[^<\s]{6,1024})</string>""",
        # AndroidManifest `<meta-data android:name="com.x.API_KEY" android:value="X"/>`.
        r"""(?i)android:name=["'](?P<name>[\w.-]{0,120}?(?:password|secret|token|api[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")[\w.-]{0,40})["']"""
        r"""[^>]{0,200}?android:value=["'](?P<value>[^"'\s]{6,1024})["']""",
        # iOS `Info.plist`: `<key>WEATHER_API_KEY</key>` / `<string>X</string>`.
        r"""(?i)<key>(?P<name>[\w.-]{0,80}?(?:password|secret|token|api[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")[\w.-]{0,40})</key>\s*"""
        r"""<(?P<el>string|data)>\s*(?P<value>[^<\s]{6,1024})\s*</(?P=el)>""",
        # Gradle `buildConfigField("String", "API_KEY", "\"X\"")`, call or command form.
        r"""\bbuildConfigField[ \t]*\(?[ \t]*["']String["'][ \t]*,[ \t]*["'](?P<name>[\w.]{0,80}?"""
        r"""(?i:key|secret|token|password)[\w.]{0,40})["'][ \t]*,[ \t]*["'](?:\\?["'])?(?P<value>[^"'\\\s]{6,1024})""",
        # Java EE `web.xml`: `<param-name>db.password</param-name><param-value>X</param-value>`,
        # `<env-entry-name>` / `<env-entry-value>`.
        r"""(?i)<(?P<tag>[\w-]{0,30})-?name>[ \t]*(?P<name>[\w.:-]{0,80}?(?:password|passwd|secret|token|api[-_. ]?key|(?:secret|encryption|signing|private|master|access)[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")[\w.:-]{0,40})[ \t]*"""
        r"""</(?P=tag)-?name>\s*<(?P=tag)-?value>[ \t]*(?P<value>[^<\s]{6,1024})[ \t]*<""",
        # Any element: `<environmentVariable name="API_KEY" value="X"/>`, `<Setting Name=...
        # Value=...>`, `<input name="api_key" type="hidden" value="X">`.
        r"""(?i)<[\w:.-]{1,60}\b[^>]{0,200}?\bname=["'](?P<name>[\w.:-]{0,80}?(?:password|passwd|secret|token|api[-_. ]?key|(?:secret|encryption|signing|private|master|access)[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")[\w.:-]{0,40})["']"""
        r"""[^>]{0,200}?\b(?:default)?value=\{?["'`](?P<value>[^"'`\n]{6,1024})["'`]""",
        # `<input type="password" defaultValue={"X"}>`, the type before or after the value.
        r"""(?i)<input\b(?:[^<>]|=>){0,200}?\btype=\{?["']password["'](?:[^<>]|=>){0,200}?"""
        r"""\b(?:default)?value=\{?["'`](?P<value>[^"'`\n]{6,1024})["'`]""",
        r"""(?i)<input\b(?:[^<>]|=>){0,200}?\b(?:default)?value=\{?["'`](?P<value>[^"'`\n]{6,1024})["'`]"""
        r"""\}?(?=(?:[^<>]|=>){0,200}?\btype=\{?["']password["'])""",
        # `<meta name="api-key" content="X">`; no space in X, so a description is not one.
        r"""(?i)<meta\b[^>]{0,200}?\b(?:name|property)=["'][\w.:-]{0,80}?(?:password|secret|token|api[-_. ]?key|"""
        + _QUALIFIED_KEY
        + r""")"""
        r"""[\w.:-]{0,40}["'][^>]{0,200}?\bcontent=["'](?P<value>[^"'\s]{6,1024})["']""",
        # A Gmail app password, whose spaces the assignment rules stop at:
        # `EMAIL_HOST_PASSWORD = 'xkqz plmw rtyb vncd'`.
        r"""(?i:password|passwd|pass|pwd)\w{0,20}["']?[ \t]*[:=][ \t]*["'](?P<value>[a-z]{4}(?: [a-z]{4}){3})["']""",
        # Go `smtp.PlainAuth("", user, "X", host)`, `gomail.NewDialer(host, 587, user, "X")`.
        r"""\bPlainAuth\(\s{0,30}"[^"\n]*"\s{0,30},\s{0,30}(?:"[^"\n]*"|[\w.]{1,80})\s{0,30},\s{0,30}"(?P<value>[^"\n]{6,256})\"""",
        r"""\bNewDialer\(\s{0,30}+[^,\n]{1,120},\s{0,30}+[^,\n]{1,40},\s{0,30}+[^,\n]{1,120},\s{0,30}"(?P<value>[^"\n]{6,256})\"""",
        # JDBC `DriverManager.getConnection(url, "user", "X")`.
        r"""\bgetConnection\(\s{0,30}[^,()\n]{1,300},\s{0,30}"[^"\n]{0,80}",\s{0,30}"(?P<value>[^"\n]{6,256})\"""",
        # A literal fallback or branch: `api_key = args.api_key or "X"`, `opts.apiKey ?? "X"`,
        # `isProd ? "X" : "dev"`, Rust `env::var("P").unwrap_or("X".to_string())`.
        r"""(?i)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})["'\]]?[ \t]*(?::[ \t]*[\w.:<>\[\]&'|]{1,40}[ \t]*)?(?::=|=)(?!=)(?:[ \t]*\r?\n(?=[ \t]))?[ \t]*(?!["'`])"""
        r"""(?:[^\n"'`;=]|"[^"\n]{0,60}"|'[^'\n]{0,60}'|\n[ \t]{0,40}(?=\.|//)){0,200}?(?:[ \t]or|\|\||[ \t]else|\?\?|\?:?|\blambda[^:\n]{0,40}:"""
        r"""|\.unwrap_or(?:_else)?\((?:\s{0,30}\|\w{0,20}\|(?:\s{0,30}\{"""
        # a block may log first: its value follows the last `;` or comment line
        r"""(?:(?:(?![ \t]*\})[^\n]{0,200}\n){0,6}?(?![ \t]*\})[^\n]{0,200}(?:;|//[^\n]{0,200}+))?"""
        r""")?)?\s{0,30})[ \t]*(?:String::from\([ \t]*)?"""
        r"""(?P<vq>["'`])(?P<value>[^"'`\s]{6,256})(?P=vq)""",
        # The value on the next line: `password = (\n    "X"\n)`, `password = \\\n    "X"`.
        r"""(?im)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]*=[ \t]*(?:\(|\\)[ \t]*\r?\n[ \t]*"""
        r"""[rRbBuU]?(?P<vq>["'])(?P<value>[^"'\s]{6,256})(?P=vq)[ \t]*\)?[ \t]*\r?$""",
        # Rust wrappers: `password: Some("X".into())`, `Some(String::from("X"))`.
        r"""(?i)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]*[:=][ \t]*Some\([ \t]*(?:String::from\([ \t]*)?"""
        r""""(?P<value>[^"\s]{6,256})\"""",
        # A secret-named field's default or initialiser: `password = models.CharField(
        # default="X")`, C++ `std::string token{"X"};`.
        r"""(?i)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]*=[ \t]*[\w.]{1,60}\([^()\n]{0,200}?\bdefault[ \t]*=[ \t]*"""
        r"""["'](?P<value>[^"'\s]{6,256})["']""",
        r"""(?i)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]*\{[ \t]*"(?P<value>[^"\s]{6,256})"[ \t]*\}""",
        # Helm `{{ .Values.db.password | default "X" }}`.
        r"""(?i)\.(?P<name>[\w.]{0,60}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]*\|[ \t]*default[ \t]+\\?["']"""
        r"""(?P<value>[^"'\\\s]{6,256})\\?["']""",
        # An Authorization header value with any scheme or none: `headers["Authorization"] =
        # "Token X"`, `-H "Authorization: X"`, `{"Authorization": f"ApiKey X"}`.
        r"""(?i)\bauthorization["'`]?\]?[ \t]*[:=][ \t]*[fFrR$@]?["'`]?(?:[A-Za-z][\w-]{1,20}[ \t]+)?"""
        r"""(?P<value>[A-Za-z0-9._~+/=-]{16,1024})(?![\w{])""",
        # A function or getter returning a literal: `def get_api_key():\n    return "X"`.
        r"""(?i)\bdef[ \t]+(?P<name>\w{0,40}?(?:password|passwd|secret|token|api_?key)\w{0,20})[ \t]*"""
        r"""\([^)\n]{0,80}\)[^:\n]{0,40}:[ \t]*\r?\n?[ \t]*return[ \t]+["'](?P<value>[^"'\s]{8,256})["']""",
        r"""(?im)(?:\b(?:get|func|fun|var|val|let|const)[ \t]+|^[ \t]*)"""
        r"""(?P<name>[\w$]{0,40}?(?:password|passwd|secret|token|api_?key)[\w$]{0,20})\b[^\n"'`;]{0,80}?"""
        r"""(?:\{|=>)[ \t]*(?:return[ \t]+)?["'`](?P<value>[^"'`\s]{8,256})["'`][ \t]*;?[ \t]*\}?[ \t]*,?\r?$""",
        # A typed declaration, its value maybe wrapped: Kotlin/Swift `var apiKey: String? = "X"`,
        # Rust `let token: Option<String> = Some("X".into())`, `String::from("X")`.
        r"""(?i)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[?!]?[ \t]*:[ \t]*[\w.<>&?!\[\], ]{1,60}?[ \t]*=[ \t]*"""
        r"""(?:(?:Some|String::from|new[ \t]+String)\([ \t]*)*@?"(?P<value>[^"\s]{6,256})\"""",
        # C# auto-property: `public string ApiKey { get; set; } = "X";`.
        r"""(?i)(?<![\w.$])(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]*\{[ \t]*(?:(?:get|set|init)[ \t]*;[ \t]*)+\}[ \t]*=[ \t]*"""
        r"""@?"(?P<value>[^"\s]{6,256})\"""",
        # Go struct-tag defaults: `APIKey string `envconfig:"API_KEY" default:"X"``.
        r"""(?i)\b(?P<name>[\w.$]{0,40}?(?:password|passwd|(?<![a-z])pass(?![a-z])|pwd|secret|token|api_?key)\w{0,40})[ \t]+[\w.*\[\]]+[ \t]+`[^`\n]{0,120}?\b(?:env)?default:"(?P<value>[^"\s]{6,256})\"""",
        r"""(?i)`[^`\n]{0,80}?\benv(?:config)?:"(?P<name>[\w.-]{0,40}?(?:password|passwd|pass|pwd|secret|token|api_?key)[\w.-]{0,40})\""""
        r"""[^`\n]{0,80}?\b(?:env)?default:"(?P<value>[^"\s]{6,256})\"""",
        # A CLI flag's default: argparse/click `("--password", default="X")`.
        r"""(?i)\b(?:add_argument|option)\(\s{0,30}["']-{1,2}(?P<name>[\w-]{0,40}?(?:password|passwd|secret|token|api-?key)[\w-]{0,40})["']"""
        r"""[^)]{0,200}?\bdefault[ \t]*=[ \t]*["'](?P<value>[^"'\s]{6,256})["']""",
        # clap `#[arg(long, default_value = "X")]` over `password: String`.
        r"""(?i)\bdefault_value(?:_t)?[ \t]*=[ \t]*(?:String::from\([ \t]*)?"(?P<value>[^"\s]{6,256})"[^\n]{0,80}\)\][ \t]*\r?\n"""
        r"""[ \t]*(?:pub[ \t]+)?(?P<name>\w{0,40}?(?:password|passwd|secret|token|api_?key)\w{0,40})[ \t]*:""",
    )
)

DB_URL_RE = re.compile(
    r"\b((?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|couchdb):\/\/[^\/\s:@]*:)"
    # The lookahead requires a host; the tail then moves past any `@` in the password.
    # A `{password}` / `${DB_PASSWORD}` template field is a placeholder, not a password.
    rf"(?!(?:\$?\{{[^{{}}/\s@]*\}}|\$[A-Z_][A-Z0-9_]*|%\([^()/\s@]*\)s|%s|<[^<>/\s@]*>|\#\{{[^{{}}/\s@]*\}}|%[A-Za-z_]\w*%)@)([^\/\s@]+(?=@[^\/\s]+\b){_URL_USERINFO_TAIL})(@)",
    re.I,
)

# Credential assignments: api_key = "...", DB_PASSWORD = "hunter2...", and with a type
# annotation or walrus between: `password: str = "..."`, `let password: &str = "..."`,
# `password := "..."`, and Go's `var password string = "..."` and backquoted raw strings.
ASSIGNMENT_RE = re.compile(
    r"""(?i)(?:^|(?<=[^A-Za-z0-9_]))([A-Za-z0-9_.-]{0,40}?(?:pass(?:word|wd|phrase)|(?:(?<![A-Za-z])pass|(?:smtp|db|admin|user|e?mail|s?ftp|root|sql|redis|ldap|proxy|wifi|api|ssh|login|auth|bind|app|account|server|master|mongo|mysql|pg|postgres|imap|vnc|rdp|rabbit|broker|my|store|key|vpn|sudo|service|router|mailer|host|client|device|system|super|guest|registry|docker|git|bot)pass|(?-i:(?<=[a-z0-9])Pass))(?![A-Za-z])|pwd|(?<![A-Za-z])pw(?![A-Za-z0-9_])|secret|token|api[-_. ]?key|auth[-_]?key|(?<![A-Za-z])(?:salt|pepper|psk)(?![a-z])|access[-_]?token|(?:private|signing|encryption|master|client|fernet|secret)[-_ ]?key|access[-_. ]?key|"""
    + _QUALIFIED_KEY
    + r""")(?P<suffix>[A-Za-z0-9_.-]{0,40}?)(?:["'`]\])?(?:[ \t]?\[\w{0,40}\](?:byte|rune|string)?)?(?:\s*:[ \t]*&?(?:'[A-Za-z_]+[ \t]+)?[A-Za-z_][\w.\[\]<>| \t,]{0,40}?|[ \t]+\*?[A-Za-z_][\w.\[\]]{0,40}?)?\s*:?[:=]\s*(?:(?:(?<==)|(?<== ))(?P<br>\{)[ \t]*)?(?:[rRuUfFbB@$]{1,2}(?=["']))?(?P<vq>["'`]))(?P<value>[A-Za-z0-9_\-\.\+\/=]{6,}|(?:(?!(?P=vq))[^\\\s]|\\[^\r\n]){6,1024})(?P=vq)(?(br)(?=[ \t]*\}))"""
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
    r"(?:pass(?:word|wd|phrase)|(?:(?<![A-Za-z])pass|(?:smtp|db|admin|user|e?mail|s?ftp|root|sql|redis|ldap|proxy|wifi|api|ssh|login|auth|bind|app|account|server|master|mongo|mysql|pg|postgres|imap|vnc|rdp|rabbit|broker|my|store|key|vpn|sudo|service|router|mailer|host|client|device|system|super|guest|registry|docker|git|bot)pass|(?-i:(?<=[a-z0-9])Pass))(?![A-Za-z])|pwd|(?<![A-Za-z])pw(?![A-Za-z0-9_])|secret"
    r"|token|api[-_. ]?key|(?:private|signing|encryption|master|client|fernet|secret)[-_ ]?key|access[-_. ]?key"
    rf"|dockerconfigjson|(?<![A-Za-z])(?:salt|pepper|psk)(?![a-z])|{_QUALIFIED_KEY})"
    r"(?P<suffix>[A-Za-z0-9_.-]{0,40})(?(kq)(?P=kq))\s*:\s*(?:![\w!./:-]{0,60}[ \t]+)?(?:(?(kq)[rRuUfF]{1,2}|(?!))(?=[\"']))?(?P<vq>[\"'`])"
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
    # The key starts at a non-space: from inside a run of spaces no attempt is made.
    r"(?P<key>(?:[A-Za-z0-9_.\-][A-Za-z0-9_.\- ]{0,39}?)?"
    r"(?:pass(?:word|wd|phrase)|pass|pwd|(?<![A-Za-z])pw(?![A-Za-z0-9_])|secret|token"
    r"|api[-_. ]?key|auth[-_]?key|(?<![A-Za-z])(?:salt|pepper|psk)(?![a-z])"
    r"|access[-_]?token|(?:private|signing|encryption|master|client|fernet|secret)[-_ ]?key|access[-_. ]?key"
    rf"|accountkey|client[-_]key[-_]data|\.?dockerconfigjson|{_QUALIFIED_KEY})"
    r"(?P<suffix>[A-Za-z0-9_.-]{0,40}?))"
    r"[ \t]*[:=][ \t]*(?:![A-Za-z!][\w!./:-]{0,60}[ \t]+(?=\S))?"
    rf"(?P<value>{_UNQUOTED_VALUE_CHAR}{{6,1024}})"
)

#: `$GITHUB_TOKEN`, `${DB_PASSWORD}` (a reference) or `0x00000020` (a flag constant).
#: A variable read, not a literal: PHP `$config['password']`, Perl `$ENV{X}`, `$cfg->{token}`,
#: and a Python `lambda:`.
_VAR_READ_RE = re.compile(r"\$[A-Za-z_]\w*(?:\[|\{|->)|lambda\b")
_REFERENCE_OR_HEX_RE = re.compile(r"^(?:\$\{?[A-Za-z_]\w*\}?|0[xX][0-9a-fA-F]{1,16})[,;)}\]]*$")
#: Unquoted "values" that are not credentials: a `{budget}` template field (no digit, no
#: capital: ODBC `PWD={X9};` stays a secret), a node id (`+sym:...`), a redaction policy.
_UNQUOTED_NOT_SECRET_RE = re.compile(
    r"\{[a-z_][a-z_.]*\}[,;)}\].:]*|\+?(?:sym|chunk):.*|redact-match|warn-only"
)

#: A literal default inside a shell/compose reference: `${DB_PASSWORD:-X}`. Not another
#: reference or a path (`:-${GH_TOKEN}`, `:-/run/secrets/x`).
_SHELL_DEFAULT_RE = re.compile(r"\$\{(?:[A-Za-z_]\w*|\d+):?-(?P<v>[^}\s$/~.][^}\s]{5,})\}")
#: A shell variable in a URL's password place: `$GITHUB_TOKEN@github.com/org/repo.git`.
_VAR_AT_HOST_RE = re.compile(r"\$\{?[A-Z_][A-Z0-9_]*\}?@")
#: A bytes value made of escapes only (`b"\\x00\\x01\\x02"`): protocol bytes, not a credential.
_ESCAPES_ONLY_RE = re.compile(r"(?:\\(?:x[0-9a-fA-F]{2}|[0-7]{1,3}|.))+")

#: An env var that names a secret's header, file or kind rather than holding it.
_NAMES_NOT_A_SECRET_RE = re.compile(r"(?i)[_.-](?:url|uri|endpoint|name|header|type|id|file|path)$")

#: A secret word followed by one of these names a property of the credential
#: (`tokenUrl`, `secretName`, `token_type`, `password_policy`), not the credential.
_NON_SECRET_SUFFIX_RE = re.compile(
    r"(?i)^[_.-]?(?:url|uri|endpoint|name|field|header|izer|type|id|length|policy|issuer|ttl|encoder|arn"
    r"|param|cookie[_.-]?name|ref(?![a-z])|colou?rs?(?![a-z]))"
)

#: Suffixes that make the key a pointer to a secret, whatever the value looks like.
_POINTER_SUFFIX_RE = re.compile(
    r"(?i)^(?:[_.-]?secret)?[_.-]?(?:name|file|path|dir|arn|address|contract|mint|header|param"
    r"|cookie[_.-]?name|ref|type|policy)(?![a-z])"
)
#: A public on-chain address: `USDC_TOKEN_ADDRESS = "0xA0b8..."`, Solidity `token = 0x...`.
_EVM_ADDRESS_RE = re.compile(r"0x[0-9a-fA-F]{40}")
_FSTRING_FIELD_RE = re.compile(r"\{[^{}\s]{1,80}\}")
_FSTRING_OPEN_RE = re.compile(r"""(?<![\w])(?:[fF][rR]?|[rR][fF]|\$@?|@\$)["']""")
_SLICE_RE = re.compile(r"[A-Za-z_][\w.]*\[[^\]\n]*:[^\]\n]*\][\w.()]*")
#: A list of credentials under a plural secret name: `API_KEYS = ["X", "Y"]`,
#: `"apiKeys": ["X"]`, `{"api_key": ["X"]}`.
_SECRET_LIST_RE = re.compile(
    r"""(?i)(?<![\w])[\w.-]{0,40}?(?:api[-_]?keys?|secrets|passwords|credentials|access[-_]?keys"""
    r"""|(?:secret|signing|encryption|fernet)[-_]?keys|secret[-_]?key[-_]?fallbacks"""
    r"""|(?:api|access|auth|bearer|valid|allowed)[-_]?tokens)["']?[ \t]*[:=][ \t]*(?:\r?\n[ \t]*)?"""
    r"""[\[{(](?P<body>[^\[\](){}]{0,4000})[\]})]"""
)
#: The YAML form: `api_keys:` then `- X` items.
_SECRET_YAML_LIST_RE = re.compile(
    r"""(?im)^[ \t]*[\w.-]{0,40}?(?:api[-_]?keys|secrets|passwords|credentials|access[-_]?keys"""
    r"""|(?:secret|signing|encryption|fernet)[-_]?keys|secret[-_]?key[-_]?fallbacks"""
    r"""|(?:api|access|auth|bearer|valid|allowed)[-_]?tokens)[ \t]*:[ \t]*\r?\n"""
    r"""(?P<body>(?:[ \t]*-[ \t]+[^\n]*\n?){1,200})"""
)
#: A secret's name, not its value: `DB_PASSWORD_2`, `prod/db_password_v2`,
#: `id=npmrc,src=.npmrc`. One letter case, separated words, none of them long.
_NAME_ITEM_RE = re.compile(r"(?=.*[_./=-])(?!.*[A-Za-z0-9]{21})(?:[A-Z0-9_./=,-]+|[a-z0-9_./=,-]+)")
_LIST_HINT_RE = re.compile(r"(?i)keys|secrets|passwords|credentials|tokens|fallbacks")
#: Where a list rule can start: a plural name, then `=`/`:` and the list's opener.
_LIST_GATE_RE = re.compile(
    r"""(?i)(?:keys?|secrets|passwords|credentials|tokens|fallbacks)["']?[ \t]*[:=][ \t]*(?:\r?\n[ \t]*)?[\[{(-]"""
    r"""|(?:keys|secrets|passwords|credentials|tokens|fallbacks)[ \t]*:[ \t]*\r?\n"""
)
_LIST_ITEM_RE = re.compile(
    r"""(["'])(?P<q>[^"'\s]{8,1024})\1|^[ \t]*-[ \t]+(?P<y>[^"'\s#]{8,1024})[ \t]*$""", re.M
)
#: A letters-only credential: a Gmail app password (`xkqz plmw rtyb vncd`), or 12+ letters
#: with a run of five consonants no word has (`xkqzplmwrtyb`), unlike a label (`Passwort`).
_LETTERS_SECRET_RE = re.compile(
    r"[a-z]{4}(?: [a-z]{4}){3}|(?=[A-Za-z]{12,}$)[A-Za-z]*?(?i:[bcdfghjklmnpqrstvwxz]{5})[A-Za-z]*"
)
#: A key naming what kind of secret, not holding one: `token_encoding`, `PASSWORD_HASHER`.
_LABEL_SUFFIX_RE = re.compile(
    r"(?i)[_.-](?:alg|algorithm|scheme|encoding|hasher|store|confirm|confirmation|prompt)$"
)
#: A version tag: `v0.24.0`, `1.4.2-alpine`.
_VERSION_RE = re.compile(r"v?\d+(?:\.\d+){1,3}(?:[-+][\w.]+)?")
#: A label that spells its own secret word as one part: `"myapp.auth.token.v1"`,
#: `"refresh_token_2fa"`, `"emails/password_reset_v2.html"`.
_SELF_NAMED_VALUE_RE = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)+")

#: More of the same, for the wide quoted rule: what the key names (`tokenColor`,
#: `PASSWORD_REGEX`), or a value that is a URL, a colour or a shell/Ruby reference.
_NON_SECRET_QUOTED_RE = re.compile(
    r"""(?i:(?:regexp?|pattern|_re|validator|colou?r|bg|background|selector|file|path)\s*[:=]\s*[rRbBuU@$]{0,2}["'])"""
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
#: An integer subscript (`self.keys[-1]`, `auth_info[2]`) is code too: digits
#: count only as a whole bracketed index, never inside a name.
_CODE_SHAPED_VALUE_RE = re.compile(r"[A-Za-z_](?:[A-Za-z_.\[\]]|\[-?\d+\])*[?!]?")
#: The same up to a comma or `|`: a keyword argument (`budget_tokens=budget,`) or
#: a type (`Callable[[str],`, `str|None`). Only for those, never `password: Abc,`.
_CODE_ARG_VALUE_RE = re.compile(r"[A-Za-z_][A-Za-z_.\[\],|]*[?!]?,?")
_SNAKE_IDENT_RE = re.compile(r"[a-z_][a-z0-9_.]*|[A-Z][A-Z_]*")
_SUBSCRIPT_TYPE_RE = re.compile(r"[A-Za-z_][\w.]*\[")
_DOTTED_PATH_RE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
#: `password_validators = [MinimumLengthValidator, ...]`: a list of names.
#: Keys a secret word sits inside without naming a credential.
# Not `tokenization_secret` or `tokenizer_api_key`: a secret word after it still counts.
_NEVER_SECRET_KEY_RE = re.compile(
    r"(?i)tokeni[sz](?:e[rd]?|ing|ation)(?![\w.-]{0,40}?(?:secret|passw|key))|logging_token"
    r"|public[-_]?key[-_]?token"
)
_FILE_KEY_RE = re.compile(r"(?i)[_.-](?:file|path|dir)$")
_INTEGER_RE = re.compile(r"\d[\d_]*")
#: A secret word's key that names a limit, count or duration, not the credential.
_NUMERIC_SETTING_RE = re.compile(
    r"(?i)tokens|max|min|limit|count|num|size|len|timeout|ttl|expir|age|seconds|minutes|hours"
    r"|days|ms\b|validity|lifetime|per[_-]|window|interval|retries"
)
_NAME_LIST_HEAD_RE = re.compile(r"\[[A-Za-z_][A-Za-z_.]*,")
#: Helm/k8s keys naming a Secret object or a key inside one, and that name's shape.
_SECRET_REF_KEY_RE = re.compile(r"(?:Secret|SecretRef|SecretName|PasswordKey|TokenKey|KeyRef)$")
_K8S_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+")
_CMDLET_RE = re.compile(
    r"(?:Add|Get|Read|New|Set|Import|ConvertTo|ConvertFrom|Invoke)-[A-Z][A-Za-z]+"
)
_UNION_TYPES = frozenset(
    {"None", "str", "int", "float", "bytes", "bool", "list", "dict", "tuple", "set", "Any"}
)


#: Type names a secret-named field or parameter is commonly declared as.
_SECRET_TYPE_NAMES = frozenset(
    {
        "String",
        "Str",
        "Buffer",
        "Bytes",
        "SecretStr",
        "SecretString",
        "SecretBytes",
        "Secret",
        "Uint8Array",
        "ArrayBuffer",
        "Any",
        "Object",
        "Optional",
        "Token",
        "Password",
        "Credentials",
    }
)
_LOWER_IDENT_NO_DIGIT_RE = re.compile(r"[a-z_][A-Za-z_]*")
_GENERIC_TYPE_RE = re.compile(r"[A-Za-z_][\w.:]*<[\w<>, .:]*>?\??")


def _typed_or_named(ident: str) -> bool:
    """After `key:`, a type or a variable (`token: String,`, `secret: sessionSecret,`,
    `password: Option<String>,`), not a credential.

    shortcut: an all-lowercase passphrase with no digit (`password: correcthorse,`) reads as
    a variable too; real generated secrets carry a digit or mixed case.
    """
    return bool(
        _LOWER_IDENT_NO_DIGIT_RE.fullmatch(ident)
        or ident in _SECRET_TYPE_NAMES
        or _GENERIC_TYPE_RE.fullmatch(ident)
    )


#: A class name by its ending: `CancellationToken`, `TokenVerifier`, `RefreshTokenT`.
_CLASS_NAME_RE = re.compile(
    r"(?:[A-Z][A-Za-z0-9]*)?(?:Token|Key|Secret|Password|Credentials?|Verifier|Provider|Callable"
    r"|Manager|Store|Settings|Config|Validator|Handler|Factory|Encoder)T?"
)


def _is_annotation_or_reference(text: str, m: re.Match[str], value: str) -> bool:
    """R7S-7: `token: CancellationToken,`, `k: TokenKey | None`, `x.pass_context`."""
    ident = value.rstrip(",")
    sep = text[max(0, m.start("value") - 64) : m.start("value")].rstrip(" \t")[-1:]
    if sep == ":" and _CLASS_NAME_RE.fullmatch(ident):
        after = text[m.end("value") : m.end("value") + 8].lstrip(" \t")[:1]
        return value.endswith(",") or after in (")", "|", "=")
    return bool(
        _DOTTED_PATH_RE.fullmatch(ident)
        and ident.rpartition(".")[2].lower() == m.group("key").strip().lower()
    )


def _is_code_argument(text: str, m: re.Match[str], value: str) -> bool:
    """`f(budget_tokens=budget,` or `secret: Callable[[str], bool]`, not a credential.

    The context must say so, not punctuation in the value: `PASSWORD=Horse,` and
    `password: Correct|Horse` stay secrets.
    """
    sep = text[max(0, m.start("value") - 64) : m.start("value")].rstrip(" \t")[-1:]
    if sep == ":" and _typed_or_named(value.rstrip(",)").rstrip("?!")):
        return True
    if not _CODE_ARG_VALUE_RE.fullmatch(value):
        return False
    if _DOTTED_PATH_RE.fullmatch(value.rstrip(",)")):  # `password: process.env.DB_PASSWORD,`
        return True
    ident = value.rstrip(",)")
    if sep == "=":
        # A keyword argument: `(` or `,` before the key and an identifier value,
        # or a CONSTANT_NAME on a continuation line (`    max_tokens=MAX_TOKENS,`).
        before = text[max(0, m.start("key") - 64) : m.start("key")].rstrip(" \t")[-1:]
        if not _SNAKE_IDENT_RE.fullmatch(ident):
            return False
        # A black-formatted call puts `password=password,` on its own line; a
        # digit-free identifier there is a variable (`hunter2,` stays a secret).
        wrapped = before == "\n" and value.endswith(",") and not any(c.isdigit() for c in ident)
        return before in ("(", ",") or wrapped or (ident.isupper() and value.endswith(","))
    if sep == ":":
        if _SUBSCRIPT_TYPE_RE.match(value):  # `Callable[...]`, `Dict[str,int]`
            return True
        parts = ident.split("|")
        return len(parts) > 1 and all(p in _UNION_TYPES for p in parts)
    return False


def _names_something_else(m: re.Match[str], value: str) -> bool:
    """A list of class names, or a Helm key naming a Secret object (`existingSecret: db-creds`)."""
    if _FILE_KEY_RE.search(m.group("key").strip()):
        return True  # `POSTGRES_PASSWORD_FILE: /run/secrets/x`, `bearer_token_file: /var/...`
    if value.startswith("op://"):
        return True  # a 1Password reference, `DB_PASSWORD: op://vault/item/password`
    if _NAME_LIST_HEAD_RE.fullmatch(value):
        return True
    if _INTEGER_RE.fullmatch(value.rstrip(",;")) and _NUMERIC_SETTING_RE.search(m.group("key")):
        return True  # `MAX_TOKENS = 128000`, `PASSWORD_RESET_TIMEOUT = 259200`
    return bool(_SECRET_REF_KEY_RE.search(m.group("key").strip()) and _K8S_NAME_RE.fullmatch(value))


#: Where a secret lives, not the secret (`op://vault/item`, a Secrets Manager or SSM ARN,
#: CloudFormation `{{resolve:...}}`), or an HTTP header's name (`X-Amz-Security-Token`).
_SECRET_REF_OR_HEADER_RE = re.compile(
    r"op://|arn:aws[\w-]*:(?:secretsmanager|ssm|kms):|\{\{resolve:"
    # A header name (`X-Auth-Token`, `X-API-Key`, `X-Hub-Signature-256`), not its value.
    r"|(?:[A-Za-z]+-){1,4}(?:[A-Za-z]+|\d{1,3})$"
)


#: A passphrase ending in a number of two digits or more.
_NUMBERED_PASSPHRASE_RE = re.compile(r"(?:[a-z]+[-_]){3,}\d{2,}")
_ANY_DIGIT_RE = re.compile(r"\d")
_ASCII_LOWER_RE = re.compile(r"[a-z]")
_ASCII_UPPER_RE = re.compile(r"[A-Z]")


def _json_secret_value_ok(value: str) -> bool:
    """True if a value under a secret-ish key looks like a real credential.

    A letter and a digit, or three of lower/upper/digit/symbol: keeps i18n labels
    such as `"Passwort"` indexable while every generated key is caught.
    """
    if _EVM_ADDRESS_RE.fullmatch(value):
        return False
    if _NUMBERED_PASSPHRASE_RE.fullmatch(value) and _is_passphrase(value, False):
        return True  # `horse-battery-staple-42`, though shaped like a header name
    if _JSON_PLACEHOLDER_RE.match(value) or _SECRET_REF_OR_HEADER_RE.match(value):
        return False
    # whole-string tests: a long unspaced line is judged once per key on it
    lower = _ASCII_LOWER_RE.search(value) is not None or value != value.upper()
    upper = _ASCII_UPPER_RE.search(value) is not None or value != value.lower()
    digit = _ANY_DIGIT_RE.search(value) is not None
    symbol = not value.isalnum()
    if digit and (lower or upper):
        return True
    if _LETTERS_SECRET_RE.fullmatch(value):
        return True
    return lower + upper + digit + symbol >= 3


# Every keyword alternative of ASSIGNMENT_RE, JSON_SECRET_RE and
# UNQUOTED_SECRET_RE contains one of these on its match's first line, so those
# rules run only from such lines and still find the same matches (#456).
_KEYWORD_HINT_RE = re.compile(
    r"(?i)pass|pw|secret|token|key|dockerconfigjson|salt|pepper|psk|credential|masterauth"
)
_NONBLANK_LINE_RE = re.compile(r"\s*\S[^\n]*")
_PEM_ARMOR_LINE_RE = re.compile(r"[ \t]*-----(?:BEGIN|END) [A-Z0-9 ]{1,60}-----[ \t\r]*")


def _keyword_windows(
    text: str, hint: re.Pattern[str] = _KEYWORD_HINT_RE
) -> list[tuple[int, int, int]]:
    """(line start, line end, scan end) for each line holding a keyword hint.

    The scan end reaches two non-blank lines further: between a key and its
    quoted value the rules allow whitespace, newlines included, before the
    separator and again before the opening quote.
    """
    windows: list[tuple[int, int, int]] = []
    for start, end in _hint_lines(text, hint):
        if _PEM_ARMOR_LINE_RE.fullmatch(text, start, end):
            continue  # `-----BEGIN PRIVATE KEY-----` alone assigns nothing
        scan_end = end
        for _ in range(2):
            nxt = _NONBLANK_LINE_RE.match(text, scan_end)
            if nxt is None:
                break
            scan_end = nxt.end()
        windows.append((start, end, scan_end))
    return windows


_HINT_WORDS: dict[re.Pattern[str], tuple[str, ...]] = {}


def _plain_words(hint: re.Pattern[str]) -> tuple[str, ...]:
    """The lowered words of a case-blind `a|b|c` hint of plain ASCII words; () for any
    other pattern, which `_hint_lines` then searches for."""
    items = _sre_parse.parse(hint.pattern, hint.flags)
    if not hint.flags & re.IGNORECASE or len(items) != 1 or items[0][0] is not _sre_parse.BRANCH:
        return ()
    words = []
    for arm in items[0][1][1]:
        if not arm or any(op is not _sre_parse.LITERAL or av > 127 for op, av in arm):
            return ()
        words.append("".join(chr(av) for _, av in arm).lower())
    return tuple(words)


def _hint_lines(text: str, hint: re.Pattern[str]) -> Iterable[tuple[int, int]]:
    """(start, end) of each line of `text` that `hint` matches in, in text order."""
    words = _HINT_WORDS.get(hint)
    if words is None:
        words = _HINT_WORDS[hint] = _plain_words(hint)
    if not words:
        pos = 0
        while (m := hint.search(text, pos)) is not None:
            start = text.rfind("\n", 0, m.start()) + 1
            end = text.find("\n", m.end())
            end = len(text) if end < 0 else end
            yield start, end
            pos = end + 1
        return
    lowered = _fold(text)  # offsets kept; holds an ASCII word where `(?i)` matches it
    starts: set[int] = set()
    for word in words:
        at = lowered.find(word)
        while at >= 0:
            starts.add(lowered.rfind("\n", 0, at) + 1)
            nl = lowered.find("\n", at)
            if nl < 0:
                break
            at = lowered.find(word, nl + 1)
    for start in sorted(starts):
        end = text.find("\n", start)
        yield start, len(text) if end < 0 else end


#: Per rule, groups of characters: every match holds one of each group (a `[:=]`, a quote).
_REGION_NEEDS: dict[re.Pattern[str], tuple[tuple[str, ...], ...]] = {
    ASSIGNMENT_RE: ((":", "="), ('"', "'", "`")),
    JSON_SECRET_RE: ((":",), ('"', "'", "`")),
    UNQUOTED_SECRET_RE: ((":", "="),),
}


def _keyword_matches(
    pattern: re.Pattern[str], text: str, windows: list[tuple[int, int, int]]
) -> list[re.Match[str]]:
    """`pattern`'s matches that start on a keyword line, in text order."""
    out: list[re.Match[str]] = []
    seen: set[tuple[int, int]] = set()
    # A run of keyword lines (a .env, a PuTTY key) is one scan, not one per line.
    runs: list[tuple[int, int, int]] = []
    for w in windows:
        if runs and w[0] == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], w[1], w[2])
        else:
            runs.append(w)
    if _is_local(pattern):  # no match leaves its line: the lines after a run hold none to find
        for start, end, _ in runs:
            out.extend(_scan_run(pattern, text, start, end))
        return out
    needs = _REGION_NEEDS.get(pattern, ())
    for start, end, scan_end in runs:
        if not all(any(text.find(c, start, scan_end) >= 0 for c in group) for group in needs):
            continue
        for m in pattern.finditer(text, start, scan_end):
            if m.start() >= end:
                break
            if m.span() not in seen:
                seen.add(m.span())
                out.append(m)
    return out


_NEWLINE_CATEGORIES = frozenset(
    getattr(_sre_constants, name)
    for name in (
        "CATEGORY_SPACE",
        "CATEGORY_UNI_SPACE",
        "CATEGORY_NOT_WORD",
        "CATEGORY_UNI_NOT_WORD",
        "CATEGORY_LOC_NOT_WORD",
        "CATEGORY_NOT_DIGIT",
        "CATEGORY_UNI_NOT_DIGIT",
        "CATEGORY_LINEBREAK",
        "CATEGORY_UNI_LINEBREAK",
    )
)


def _set_takes_newline(items: Any) -> bool:
    """True when the character set `items` (a parsed `[...]`) can match a line feed."""
    negated = hit = False
    for op, av in items:
        if op is _sre_parse.NEGATE:
            negated = True
        elif op is _sre_parse.LITERAL:
            hit = hit or av == 10
        elif op is _sre_parse.RANGE:
            hit = hit or av[0] <= 10 <= av[1]
        elif op is _sre_parse.CATEGORY:
            hit = hit or av in _NEWLINE_CATEGORIES
        else:
            return True  # unknown: assume it can
    return hit != negated


def _takes_newline(op: Any, av: Any) -> bool:
    """True when the one-character element (`op`, `av`) can match a line feed."""
    if op is _sre_parse.LITERAL:
        return bool(av == 10)
    if op is _sre_parse.NOT_LITERAL:
        return bool(av != 10)
    if op is _sre_parse.IN:
        return _set_takes_newline(av)
    return bool(av in _NEWLINE_CATEGORIES)  # CATEGORY


_UNBOUNDED = 10**6


def _newline_reach(items: Any, groups: dict[int, int]) -> int:
    """The most line feeds a match of `items` (with the lookaheads it runs) can take in;
    `_UNBOUNDED` when it has no bound. `groups`: that count for each group seen so far."""
    total = 0
    for op, av in items:
        if op in (_sre_parse.LITERAL, _sre_parse.NOT_LITERAL, _sre_parse.IN, _sre_parse.CATEGORY):
            total += int(_takes_newline(op, av))
        elif op in (_sre_parse.AT, _sre_parse.ANY):
            continue
        elif op in _REPEATS:
            inner = _newline_reach(av[2], groups)
            total += (_UNBOUNDED if av[1] == _sre_constants.MAXREPEAT else av[1]) * inner
        elif op is _sre_parse.SUBPATTERN:
            if av[1] & re.DOTALL:
                return _UNBOUNDED
            groups[av[0]] = inner = _newline_reach(av[-1], groups)
            total += inner
        elif op is _sre_parse.ATOMIC_GROUP:
            total += _newline_reach(av, groups)
        elif op is _sre_parse.BRANCH:
            total += max(_newline_reach(b, groups) for b in av[1])
        elif op is _sre_parse.GROUPREF_EXISTS:
            total += max(_newline_reach(av[1], groups), _newline_reach(av[2] or [], groups))
        elif op is _sre_parse.GROUPREF:
            total += groups.get(av, _UNBOUNDED)
        elif op in (_sre_parse.ASSERT, _sre_parse.ASSERT_NOT):
            if av[0] > 0 and av[1].getwidth()[1] > 2:  # a lookahead that reads on
                inner = _newline_reach(av[1], groups)
                if op is _sre_parse.ASSERT_NOT and inner >= _UNBOUNDED:
                    groups[-1] = 1  # cut short, it can only let more matches through
                else:
                    total += inner
        else:
            return _UNBOUNDED
        if total >= _UNBOUNDED:
            return _UNBOUNDED
    return total


_LOCAL: dict[re.Pattern[str], bool] = {}


def _is_local(rx: re.Pattern[str]) -> bool:
    """True when no match of `rx` holds a line feed, so scanning only the lines a match can
    start on finds every match the whole text holds, in the same order."""
    local = _LOCAL.get(rx)
    if local is None:
        groups: dict[int, int] = {}
        reach = _newline_reach(_sre_parse.parse(rx.pattern, rx.flags), groups)
        local = _LOCAL[rx] = not rx.flags & re.DOTALL and reach == 0 and -1 not in groups
    return local


def _scan_run(rx: re.Pattern[str], text: str, start: int, end: int) -> Iterable[re.Match[str]]:
    """`rx`'s matches in the lines `text[start:end]` (a local rule). Two characters past
    the end, so `$` and a lookahead see what a scan of the whole text sees."""
    return (m for m in rx.finditer(text, start, min(len(text), end + 2)) if m.start() <= end)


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
        and not _LABEL_SUFFIX_RE.search(m.group("suffix"))
        and not _NEVER_SECRET_KEY_RE.search(text, m.start(), m.start("vq"))
        and _json_secret_value_ok(m.group("value"))
        and not _fstring_of_fields(text, m.start("value"), m.group("value"))
    ]


# Bidi overrides/isolates and zero-width characters (CVE-2021-42574, "Trojan
# Source"). U+FEFF past offset 0 is a zero-width no-break space, not a BOM.
# Also the Unicode Tag block ("ASCII smuggling"), soft hyphen, fillers and variation
# selectors (one astral range: U+E0080-E00FF between them is unassigned). U+FE0E/U+FE0F stay out: they follow ordinary emoji, and chunks.py counts
# every match as a hidden character.
HIDDEN_UNICODE_RE = re.compile(
    "[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2069"
    "\u3164\ufe00-\ufe0d\ufeff\U000e0000-\U000e01ef]"
)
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
    cp = ord(m.group(0))
    if cp > 0xFFFF:  # JSON has no 5-digit escape: a Tag character becomes a surrogate pair
        cp -= 0x10000
        return f"\\u{0xD800 + (cp >> 10):04x}\\u{0xDC00 + (cp & 0x3FF):04x}"
    return f"\\u{cp:04x}"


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


# Per-process salt: stable within a run (correlation), but an unsalted 32-bit prefix
# lets a dictionary recover a weak password from a log.
_FINGERPRINT_SALT = os.urandom(16)


def _fingerprint(value: str) -> str:
    """A short, run-stable, non-reversible tag for a redacted value."""
    digest = hashlib.blake2b(
        value.encode("utf8", "backslashreplace"), digest_size=16, key=_FINGERPRINT_SALT
    ).hexdigest()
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
    if _PATH_TOKEN_RE.search(str(path)):
        return True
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


#: A secret-named key, then on the same line any common separator, then a value: covers the
#: syntaxes the per-format rules keep missing (`#define`, R `<-`, ObjC `@"..."`, VB `As String =`,
#: Clojure/EDN, Erlang tuples, `bindpw`, `setx`, YAML tags and anchors,
#: decode wrappers). The value test in `_loose_value_ok` carries the precision.
_LOOSE_SECRET_RE = re.compile(
    # The lookahead: a word run longer than any name below is skipped in one pass.
    r"""(?i)(?<![\w$])[:'"]?(?=[\w.-]{0,120}+(?![\w.-]))"""
    r"""(?P<name>[\w.-]{0,40}?(?:password|passwd|passphrase|secret|token"""
    r"""|api[-_. ]?key|apikey|authtok|bindpw|rootpw|storepass|keypass|private[-_]?key"""
    r"""|access[-_]?key|(?:encryption|signing|master|hmac|aes|preshared)[-_]?key|credentials?|_pat(?![a-z])"""
    r"""|_auth(?![a-z])|sessionid|(?<![A-Za-z])(?:salt|pepper|psk)(?![a-z])|"""
    + _QUALIFIED_KEY
    + r""")[\w.-]{0,30}?)"""
    # The name takes its whole word: ending it mid-word rescans the value class from there,
    # super-linear on an unbroken `app.key.app.key.` run.
    r"""(?!(?!->|\.to(?:Be|Equal)\()[\w.-])['"]?[\])]?(?:\[\d*\])?"""
    r"""(?:[ \t]*(?P<sep><-|:=|\|\|=|\?\?=|[!=]==?|=>|->|[:=,>(]|\.to(?:Be|Equal)\("""
    r"""|\bAs[ \t]+\w+[ \t]*=|\bto\b))?[ \t]*"""
    r"""(?:(?:!!\w+|&\w+)[ \t]+)?(?:[\w.]{1,40}\([ \t]*)?(?:@|<<|<!\[CDATA\[)?(?:[rRuUfFbB]{1,2}(?=["']))?"""
    r"""(?P<vq>"{3}|'{3}|["']?)(?P<value>[A-Za-z0-9+/_.~=-]{16,1024}+)(?P=vq)(?=[\s;,)}\]>:]|$)"""
)
#: A word every `_LOOSE_SECRET_RE` name holds.
_LOOSE_HINT_RE = re.compile(
    r"(?i)pass|pw|secret|token|key|authtok|cred|_pat|_auth|sessionid|salt|pepper|psk"
)
_WS_SEPARATED_KEY_RE = re.compile(r"(?i)(?:storepass|keypass)$")
_LOOSE_REVERSE_RE = re.compile(
    r"""(?i)["'](?P<value>[A-Za-z0-9+/_.~=-]{16,1024})["'][ \t]*->[ \t]*[\w.]{0,40}?"""
    r"""(?:password|passwd|secret|token|api[-_. ]?key)"""
)
_LOOSE_TRANSITION_RE = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


def _loose_value_ok(value: str) -> bool:
    """Shaped like a generated key: mixed case and digits switching often (`Xq7vR2pLm9...`,
    hex/base64), not an identifier (`someVariableName2`, `sha256Hash`) or a dotted path."""
    if re.search(r"[A-Za-z_]\w*\.[A-Za-z_]", value) or _JSON_PLACEHOLDER_RE.match(value):
        return False
    if len(_LOOSE_TRANSITION_RE.findall(value)) < 4:
        return False
    if _EVM_ADDRESS_RE.fullmatch(value):
        return False
    hexy = re.fullmatch(r"(?:0x)?[0-9a-fA-F]{32,}", value) is not None
    return hexy or (
        re.search(r"[a-z]", value) is not None and re.search(r"[A-Z]", value) is not None
    )


#: JWK private and symmetric members (`"k"`, `"d"`, `"p"`...) in a text that holds `"kty"`.
_JWK_SECRET_RE = re.compile(
    r'"(?:k|d|p|q|dp|dq|qi)"[ \t]*:[ \t]*"(?P<value>[A-Za-z0-9_-]{16,4096})"'
)
#: A raw Ethereum key handed to a wallet constructor, and age's fixed-prefix secret key.
_WALLET_KEY_RE = re.compile(
    r"""(?:Wallet|from_key|fromPrivateKey|privateKeyToAccount|signTransaction)\([ \t]*["']"""
    r"""(?P<value>(?:0x)?[0-9a-fA-F]{64})["']"""
    r"""|\b(?P<age>AGE-SECRET-KEY-1[0-9A-Z]{40,100})\b"""
    # Oracle's documented `CREATE USER u IDENTIFIED BY pw` takes the password unquoted.
    r"""|(?i:\b(?:USER|ROLE|TO)[ \t]+[\w"$#]+[ \t]+IDENTIFIED[ \t]+BY[ \t]+)(?!(?i:VALUES|EXTERNALLY|GLOBALLY)\b)"""
    r"""(?P<ora>[^\s;"'$:]{8,128})"""
    # HAProxy `stats auth admin:X`, PowerShell `Set-Variable -Name ApiKey -Value "X"`.
    r"""|\bstats[ \t]+auth[ \t]+[^:\s]+:(?P<hap>[^\s#]{8,256})"""
    r"""|(?i:\bSet-Variable[ \t]+-Name[ \t]+\w*(?:key|secret|token|password)\w*[ \t]+-Value[ \t]+)"""
    r"""["']?(?P<psv>[^"'\s]{8,1024})"""
)


def _loose_spans(text: str, windows: list[tuple[int, int, int]]) -> list[tuple[str, int, int]]:
    """`windows`: the `_LOOSE_HINT_RE` keyword lines of `text`."""
    out: list[tuple[str, int, int]] = []
    # Only from lines naming a secret: its lazy name prefix is slow over a run of `-----`.
    for m in _keyword_matches(_LOOSE_SECRET_RE, text, windows):
        if _CLI_NAME_NOT_SECRET_RE.search(m.group("name")) or _NEVER_SECRET_KEY_RE.search(
            m.group("name")
        ):
            continue
        if not (m.group("sep") or text[m.end("name") : m.start("value")].strip("'\"")):
            continue  # `TOKEN_ADDRESS=`: no separator at all is one word, not a key and value
        if not (m.group("sep") or m.group("vq") or _WS_SEPARATED_KEY_RE.search(m.group("name"))):
            # Whitespace alone needs a quoted value ("the token 9944b0... in prose"), a flag
            # (`--passphrase X`), a `setx`, or a key or value that starts or ends its line
            # (`bindpw X`, `db.password X`, HAProxy `user admin insecure-password X`).
            head = text[_line_start(text, m.start()) : m.start()].strip()
            nl = text.find("\n", m.end())
            tail = text[m.end() : nl if nl >= 0 else len(text)].strip()
            # `--passphrase X`: the key is a flag
            flag = (
                m.group("name").startswith("-")
                or text[m.start("name") - 1 : m.start("name")] == "-"
            )
            if not (flag or head.lower().startswith("setx") or not head or not tail):
                continue
        if _loose_value_ok(m.group("value")):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    folded = _fold(text)
    for m in _LOOSE_REVERSE_RE.finditer(text) if _may_match(_LOOSE_REVERSE_RE, folded) else ():
        if _loose_value_ok(m.group("value")):  # R `"X" -> api_token`
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    if '"kty"' in text:
        out += [("private_key", *m.span("value")) for m in _JWK_SECRET_RE.finditer(text)]
    for m in _WALLET_KEY_RE.finditer(text) if _may_match(_WALLET_KEY_RE, folded) else ():
        group = next(g for g in ("value", "age", "ora", "hap", "psv") if m.group(g) is not None)
        kind = {"value": "private_key", "age": "private_key", "ora": "DATABASE_PASSWORD"}
        out.append((kind.get(group, "CREDENTIAL_ASSIGNMENT"), *m.span(group)))
    return out


#: The non-ASCII letters `(?i)` matches as ASCII ones: U+0130/U+0131 as `i`, U+017F as `s`.
_FOLD_TABLE = str.maketrans({"\u0130": "i", "\u0131": "i", "\u017f": "s"})
_FOLD_TABLE_CHARS = "\u0130\u0131\u017f"


_FOLDED: tuple[str, str] = ("", "")


def _fold(text: str) -> str:
    """`text` lowered so a rule's literal, lowered alike, is in it whenever the rule matches."""
    global _FOLDED
    last = _FOLDED  # one scan folds the same text for each rule set: once
    if last[0] is text:
        return last[1]
    if not text.isascii() and any(c in text for c in _FOLD_TABLE_CHARS):
        text_ = text.translate(_FOLD_TABLE)
    else:
        text_ = text
    folded = text_.lower()
    _FOLDED = (text, folded)
    return folded


def _seq_literals(items: Any) -> set[str] | None:
    """Strings one of which every match of the parsed sequence `items` contains."""
    best: set[str] | None = None
    run: list[str] = []
    for op, av in items:
        if op is _sre_parse.LITERAL:
            run.append(_fold(chr(av)))
            continue
        if op in (_sre_parse.AT, _sre_parse.ASSERT, _sre_parse.ASSERT_NOT):
            continue  # zero-width: the literals either side stay adjacent
        if run:
            best = _better_literals(best, {"".join(run)})
            run = []
        if op is _sre_parse.SUBPATTERN:
            best = _better_literals(best, _seq_literals(av[-1]))
        elif op is _sre_parse.ATOMIC_GROUP:
            best = _better_literals(best, _seq_literals(av))
        elif op is _sre_parse.BRANCH:
            arms = [_seq_literals(b) for b in av[1]]
            if all(arms):
                best = _better_literals(best, set().union(*arms))  # type: ignore[arg-type]
        elif op in _REPEATS and av[0] >= 1:
            best = _better_literals(best, _seq_literals(av[2]))
        elif op is _sre_parse.IN and av and all(o is _sre_parse.LITERAL for o, _ in av):
            best = _better_literals(best, {_fold(chr(c)) for _, c in av})
    if run:
        best = _better_literals(best, {"".join(run)})
    return best


_REPEATS = (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT, _sre_parse.POSSESSIVE_REPEAT)


def _better_literals(a: set[str] | None, b: set[str] | None) -> set[str] | None:
    """The set with the longer shortest string: the rarer one in ordinary text."""
    if not a or not b:
        return a or b
    return b if (min(map(len, b)), -len(b)) > (min(map(len, a)), -len(a)) else a


def _required_literals(rx: re.Pattern[str]) -> tuple[str, ...] | None:
    """Lowered literals, one of which every match of `rx` holds; None when none is useful."""
    found = _seq_literals(_sre_parse.parse(rx.pattern, rx.flags))
    return tuple(sorted(found)) if found and min(map(len, found)) >= 3 else None


def _may_match(rx: re.Pattern[str], folded: str) -> bool:
    """False when `rx` cannot match the text `folded` came from: it lacks every needle."""
    needles = _NEEDLES.get(rx)
    return needles is None or any(n in folded for n in needles)


def _live_rules(folded: str) -> set[re.Pattern[str]]:
    """The rules in `_NEEDLES` that can match the text `folded` came from: those with no
    needle, or one needle in it. One test per distinct needle, not per rule."""
    return set(_NO_NEEDLE_RULES).union(
        *[
            rules
            for piece, group in _NEEDLE_GROUPS
            if piece in folded
            for needle, rules in group
            if needle in folded
        ]
    )


def _needle_runs(folded: str, needles: tuple[str, ...], only: set[int] | None) -> list[list[int]]:
    """[start, end] of each run of consecutive lines holding a needle, in text order.
    `only`: the line starts a run may be made of (None: any)."""
    starts: set[int] = set()
    for n in needles:
        pos = folded.find(n)
        while pos >= 0:
            starts.add(folded.rfind("\n", 0, pos) + 1)
            nl = folded.find("\n", pos)
            if nl < 0:
                break
            pos = folded.find(n, nl + 1)
    runs: list[list[int]] = []
    for ls in sorted(starts):
        if only is not None and ls not in only:
            continue
        le = folded.find("\n", ls)
        le = len(folded) if le < 0 else le
        if runs and runs[-1][1] + 1 == ls:
            runs[-1][1] = le
        else:
            runs.append([ls, le])
    return runs


_LINES: tuple[str, list[int]] = ("", [])


def _line_starts(text: str) -> list[int]:
    """The offset of each line of `text`; one scan asks it of the same text for each rule."""
    global _LINES
    last = _LINES
    if last[0] is text:
        return last[1]
    starts = [0]
    starts.extend(n + i for i, n in enumerate(accumulate(map(len, text.split("\n"))), 1))
    _LINES = (text, starts)
    return starts


def _padded_runs(text: str, runs: list[list[int]], pad: int) -> list[list[int]]:
    """`runs` (line runs) grown by `pad` lines each side, overlaps joined."""
    starts = _line_starts(text)
    out: list[list[int]] = []
    for ls, le in runs:
        first = bisect_right(starts, ls) - 1
        last = bisect_right(starts, le) - 1  # `le` is a line feed or the end: the line it ends
        lo = starts[max(0, first - pad)]
        top = min(len(starts) - 1, last + pad)
        hi = starts[top + 1] - 1 if top + 1 < len(starts) else len(text)
        if out and lo <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


#: What a `name => "x"` match holds just before its arrow. TypeScript has arrows on most
#: lines and the rule tries every indent: it was half of what a whole file's scan cost.
_HASH_ARROW_RE = re.compile(r"""=>[ \t]*["']""")
_HASH_NAME_TAIL_RE = re.compile(r"""(?i)(?:pass|pwd|secret|token|key)[\w.-]{0,40}["']?\s{0,40}$""")


def _secret_arrow(text: str) -> bool:
    """False when no `=>` before a quote follows a secret word, so the rule cannot match."""
    return any(
        _HASH_NAME_TAIL_RE.search(text, max(0, m.start() - 200), m.start())
        for m in _HASH_ARROW_RE.finditer(text)
    )


def _rule_matches(
    rx: re.Pattern[str],
    text: str,
    folded: str,
    windows: list[tuple[int, int, int]],
    kw_starts: set[int],
) -> Iterable[re.Match[str]]:
    """`rx`'s matches in `text` (keyword rules: those on keyword lines), skipping every
    line a line-local rule cannot match on: it lacks all of the rule's needles."""
    needles = _NEEDLES.get(rx)
    if needles == ("=>",) and r"\s{0,40}=>" in rx.pattern and not _secret_arrow(text):
        return ()
    keyword = rx in _CLI_KEYWORD_RULES
    if rx in _NEEDLE_LOCAL_RULES and len(folded) == len(text):  # `lower()` kept every offset
        # A match of such a rule never leaves its line, so a scan of the lines holding a
        # needle (and a keyword, for the keyword rules) finds the same matches in order.
        out: list[re.Match[str]] = []
        for start, end in _needle_runs(folded, needles or (), kw_starts if keyword else None):
            out.extend(_scan_run(rx, text, start, end))
        return out
    plan = _REGION_RULES.get(rx)
    if plan is not None and len(folded) == len(text):
        pad, cut_short = plan
        # A match takes in at most `pad` line feeds and holds a needle: it lies within
        # `pad` lines of a line holding one, and a scan of those lines finds it.
        out = []
        for start, end in _padded_runs(text, _needle_runs(folded, needles or (), None), pad):
            out.extend(_scan_run(rx, text, start, end))
        return rx.finditer(text) if out and cut_short else out
    return _keyword_matches(rx, text, windows) if keyword else rx.finditer(text)


#: A name/value entry's name that names a secret: not a bare `key1`, nor a pagination cursor.
_ENTRY_NAME_RE = re.compile(
    r"(?i)pass|pw|secret|(?<!page[-_])(?<!page)(?<!next[-_])(?<!next)token|salt|pepper|psk"
    r"|dockerconfigjson|[a-z0-9][-_.]?key(?![a-z0-9])"
)


def _header_and_env_spans(
    text: str, windows: list[tuple[int, int, int]]
) -> list[tuple[str, int, int]]:
    """Literal Authorization header tokens, and literal values of secret-named env vars.
    `windows`: the `_LOOSE_HINT_RE` keyword lines of `text`."""
    out: list[tuple[str, int, int]] = []
    folded = _fold(text)
    kw_starts = {w[0] for w in windows}
    live = _live_rules(folded)
    for m in (
        _rule_matches(AUTH_HEADER_RE, text, folded, windows, kw_starts)
        if AUTH_HEADER_RE in live
        else ()
    ):
        if _has_digit_and_letter(m.group("value")):  # "Bearer authentication" is prose
            out.append(("AUTHORIZATION_HEADER", *m.span("value")))
    for m in (
        _rule_matches(ENV_DEFAULT_RE, text, folded, windows, kw_starts)
        if ENV_DEFAULT_RE in live
        else ()
    ):
        group = "value" if m.group("value") is not None else "value2"
        name = m.group("name") or m.group("name2") or ""
        if _KEYWORD_HINT_RE.search(name) and _json_secret_value_ok(m.group(group)):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span(group)))
    for m in (
        _rule_matches(NAME_VALUE_RE, text, folded, windows, kw_starts)
        if NAME_VALUE_RE in live and _gate_open(NAME_VALUE_RE, folded)
        else ()
    ):
        name = m.group("name").rpartition("/")[2]  # SSM `/prod/db/password`: the last segment
        if _ENTRY_NAME_RE.search(name) and _json_secret_value_ok(m.group("value")):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    for m in (
        _rule_matches(WRAPPED_VALUE_RE, text, folded, windows, kw_starts)
        if WRAPPED_VALUE_RE in live
        else ()
    ):
        group = "value" if m.group("value") is not None else "value2"
        if _json_secret_value_ok(m.group(group)):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span(group)))
    for m in (
        _rule_matches(DOCKER_ENV_RE, text, folded, windows, kw_starts)
        if DOCKER_ENV_RE in live
        else ()
    ):
        name = m.group("name")
        if _NAMES_NOT_A_SECRET_RE.search(name):
            continue
        if _KEYWORD_HINT_RE.search(name) and _cli_value_ok(m.group("value")):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    for m in (
        _rule_matches(VENDOR_KEY_RE, text, folded, windows, kw_starts)
        if VENDOR_KEY_RE in live
        else ()
    ):
        value = m.group("value")
        if _key_shaped(value) and not (_camel_label(value) or _is_code_expression(value)):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    live_ids = set(map(id, live))  # hashing a pattern reads all its compiled code
    for rx in CLI_SECRET_RES:
        if id(rx) not in live_ids:
            continue
        for m in _rule_matches(rx, text, folded, windows, kw_starts):
            groups = m.groupdict()
            if not _cli_name_ok(groups):
                continue
            group = "value" if m.group("value") is not None else "body"
            if not groups.get("vq", True) and _is_code_expression(m.group(group)):
                continue  # `token := tokens[i+1]`
            if _cli_literal_ok(groups, m.group(group)):
                out.append(("CREDENTIAL_ASSIGNMENT", *m.span(group)))
    return out


def _cli_literal_ok(groups: dict[str, str | None], value: str) -> bool:
    """A command-line value that is the credential itself."""
    if groups.get("vq") == "'" and not _REFERENCE_RE.fullmatch(value):
        return _json_secret_value_ok(value)  # single quotes never expand: `'$x'` is literal
    return _cli_value_ok(value) and not (
        groups.get("flag") is not None and _FLAG_REFERENCE_RE.fullmatch(value) is not None
    )


def _line_local(pattern: str) -> bool:
    """True when no match of `pattern` can hold a line break, so a keyword-line scan sees
    all of it: `variable "db_password" { ... default = "X" }` spans the lines between."""
    rest = re.sub(r"\[\^(?:\\.|[^\]\\])*\\[ns](?:\\.|[^\]\\])*\]", "", pattern)  # `[^"\n]`
    return re.search(r"\[\^|\\[snrWD]|\(\?[a-z]*s", rest) is None


#: The rules whose match starts at a credential-named key behind a lazy prefix
#: (`[\w.]{0,40}?(?:password|...`): a full scan pays that prefix at every word character.
#: Their keyword is on the match's first line, so a keyword-line scan finds the same matches.
_CLI_KEYWORD_RULES = frozenset(
    rx
    for rx in CLI_SECRET_RES
    if re.search(r"\]\{0,\d+\}\?\(\?(?:i)?:\(?(?:\?:)?(?:pass|key|secret|token)", rx.pattern)
    and _line_local(rx.pattern)
)

#: A literal every match of the rule holds, so a text without it skips the scan.
#: The keys are markers that pick each rule out of CLI_SECRET_RES by its pattern.
_CLI_NEEDLES = {
    rx: (needle,) if isinstance(needle, str) else needle
    for rx in CLI_SECRET_RES
    for marker, needle in (
        (r"\|[ \t]*default\(", "default("),
        (r"ParameterType\.?SecureString", "securestring"),
        (r"SECURE_STRING", ("securestring", "secure_string")),
        (r"\s{0,40}=>", "=>"),
        (r"(?i:btoa|Buffer", ("btoa", "buffer.from", "base64", "encode")),
        (r"\bbase64[ \t]+(?:-", ("<<<",)),
        (r"(?:openssl[ \t]+)?base64", ("base64",)),
        (r"://[^/\s:@]*:\$\{", ("${",)),
        (r"=[ \t]*<<-?", "<<"),
        (r"ConvertTo-SecureString", "securestring"),
        (r"\$\{(?P<name>", "${"),
        (r"(?:String::from|", "::"),
        (r"(?:\[\]byte\(|Buffer", ("[]byte(", "buffer.from(", "getbytes(")),
        (r"=[ \t]*b(?P<vq>", ('b"', "b'")),
        (r"(?:(?:SecretStr|", ("secretstr(", "secretbytes(", "field(", "attr.ib(", "attrib(")),
        (r"(?:::?=|\?=|\+=)", (":=", "?=", "+=")),
        (r"\b(?:proxy_set_header|", ("_header", "header ", "setenv", "fastcgi_param")),
        (r"[ \t]*->[ \t]*", ("->",)),
        (r"\$http_", ("$http_",)),
        (r"(?:[ \t]or|\|\|", (" or", "\tor", " else", "||", "?", "unwrap_or", "lambda")),
        (r"(?:\(|\\)[ \t]*\r?\n", ("(\n", "(\r\n", "\\\n", "\\\r\n", "( ", "\\ ")),
        (r"\b(?:add_argument|option)\(", ("add_argument(", "option(")),
        (r"\bdefault_value(?:_t)?", ("default_value",)),
        (r"Some\([ \t]*(?:String", ("some(",)),
        (r"(?:(?:Some|String::from|new[ \t]+String)", ("=",)),
        (r"(?:(?:get|set|init)[ \t]*;", ("get;", "set;", "init;", "get ;", "set ;")),
        (r"[ \t]+`[^`\n]{0,120}?", ('default:"',)),
        (r"\benv(?:config)?:", ('default:"',)),
        (r"\([^()\n]{0,200}?\bdefault", ("default",)),
        (r'\{[ \t]*"(?P<value>', ("{",)),
        (r"\|[ \t]*default[ \t]+", ("default",)),
        (r"\]?[ \t]*[:=][ \t]*[fFrR$@]?", ("authorization",)),
        (r"\bdef[ \t]+(?P<name>", ("return",)),
        (r"(?:\{|=>)[ \t]*(?:return", ("passw", "secret", "token", "apikey", "api_key")),
        (r"""(?:["']-p["']""", "-p"),
        (r"(?i:password|passwd|pass|pwd)\w{0,20}", ("pass", "pwd")),
        (r"(?:(?:tcp|unix|udp)", "@"),
        (r"(?:pymysql|MySQL", (".connect", "mysqli", "pdo", "sequelize")),
    )
    if marker in rx.pattern
}

#: Per rule, the literals one of which every match holds (None: no such literal).
_NEEDLES: dict[re.Pattern[str], tuple[str, ...] | None] = {
    rx: _CLI_NEEDLES.get(rx) or _required_literals(rx)
    for rx in (
        *CLI_SECRET_RES,
        AUTH_HEADER_RE,
        ENV_DEFAULT_RE,
        NAME_VALUE_RE,
        WRAPPED_VALUE_RE,
        DOCKER_ENV_RE,
        VENDOR_KEY_RE,
        DOCKER_AUTH_RE,
        DB_URL_RE,
        _WALLET_KEY_RE,
        _LOOSE_REVERSE_RE,
        _LIST_HINT_RE,
        _LIST_GATE_RE,
    )
}


#: The other rules with a needle, by the line feeds a match of theirs can take in (few), and
#: whether a negative lookahead reads on without bound: a scan cut short may then find extra
#: matches, so a rule that finds any is run over the whole text.
_REGION_RULES: dict[re.Pattern[str], tuple[int, bool]] = {}
for _rx, _needles in _NEEDLES.items():
    _seen: dict[int, int] = {}
    _reach = _newline_reach(_sre_parse.parse(_rx.pattern, _rx.flags), _seen)
    if _needles and not _is_local(_rx) and not _rx.flags & re.DOTALL and _reach <= 100:
        if _reach > 0 or -1 in _seen:
            _REGION_RULES[_rx] = (_reach, -1 in _seen)
_NO_NEEDLE_RULES = frozenset(rx for rx, needles in _NEEDLES.items() if not needles)
_RULES_BY_NEEDLE: dict[str, list[re.Pattern[str]]] = {}
for _rx, _needles in _NEEDLES.items():
    for _n in _needles or ():
        _RULES_BY_NEEDLE.setdefault(_n, []).append(_rx)
#: Each needle under the first piece it holds: a text without the piece holds none of them.
#: Sets, not lists: a union of sets does not hash each pattern again.
_NEEDLE_PIECES = ("(", "pass", "secret", "key", "token", "auth", "set", "_", ".", "-", "")
_GROUPED: dict[str, list[tuple[str, frozenset[re.Pattern[str]]]]] = {}
for _n, _rules in _RULES_BY_NEEDLE.items():
    _piece = next(p for p in _NEEDLE_PIECES if p in _n)
    _GROUPED.setdefault(_piece, []).append((_n, frozenset(_rules)))
_NEEDLE_GROUPS = tuple(_GROUPED.items())

#: The rules whose matches never leave their line, with a needle that holds no line break.
_NEEDLE_LOCAL_RULES = frozenset(
    rx
    for rx, needles in _NEEDLES.items()
    if needles and not any("\n" in n for n in needles) and _is_local(rx)
)

#: A secret word's name ending in one of these names a property of the credential.
_CLI_NAME_NOT_SECRET_RE = re.compile(
    r"(?i)[_.-](?:url|uri|endpoint|name|header|type|id|file|path|arn|issuer|ttl|encoder|length"
    r"|policy|reset|hint|label|expiry|expires|lifetime|prefix|field|placeholder"
    r"|address|contract|mint|prompt)$"
)


_CAMEL_LABEL_RE = re.compile(r"[a-z]{2,}(?:[A-Z][a-z]+)+V?\d{1,2}")
#: The commonest letter pairs of English words and identifiers, to tell words from noise.
_WORD_BIGRAMS = frozenset(
    "th he in er an re on at en nd ti es or te of ed is it al ar st to nt ng se ha as ou io le "
    "ve co me de hi ri ro ic ne ea ra ce li ch ll be ma si om ur ca el ta la ns di fo ho pe ec "
    "pr no ct us ac ot il tr ly nc et ut ss so rs un lo wa ge ie wh ee wi em ad ol rt po we na "
    "ul ni ts mo ow pa im mi ai sh ir su id os iv ia am fi ci vi pl ig ck ey tp pt ue ui ld ty "
    "ry mp ex ab ap od sp do bu ov ep oc ef ff ag ub db ms tx tu ua ob ju ct du gu mu um up ba fa ga sa af ft fe ak ke ik ok ks va lu ux oo".split()
)
#: Humps of technical names that hold no common pair (`bytesToUtf8`, `linuxArm64`).
_TECH_WORDS = frozenset({"utf", "md", "sha", "arm", "ipv", "uint", "tvos", "hmac", "crc"})


def _camel_label(value: str) -> bool:
    """`accessTokenV2`: words run together, ending in a number. A random value of the
    same shape (`xlTrKqrXzWdIz5`) is mostly letter pairs that no word holds."""
    if not _CAMEL_LABEL_RE.fullmatch(value):
        return False
    words = re.findall(r"[A-Z]?[a-z]+", re.sub(r"V?\d+$", "", value))
    pairs = [
        w[k : k + 2].lower()
        for w in words
        if w.lower() not in _TECH_WORDS
        for k in range(len(w) - 1)
    ]
    return sum(pair in _WORD_BIGRAMS for pair in pairs) >= 0.6 * len(pairs)


#: One `-`/`_` part of a flag name that says the flag takes a secret.
_SECRET_FLAG_PART_RE = re.compile(
    r"(?i)[a-z0-9]*(?:password|passwd|passphrase|secret|token|credential|apikey|authkey"
    r"|secretkey|accesskey|accountkey|privatekey|storepass|keypass|requirepass|masterauth)s?"
    r"|pass|pw|pwd|key|auth"
)
#: A flag ending in one of these takes a property of the secret; `no-` takes nothing.
_NOT_SECRET_FLAG_RE = re.compile(
    r"(?i)^no[-_]|[-_](?:file|path|dir|env|type|name|id|length|size|format|mode)$"
)
#: A flag value that points at the secret: `pass:$P`, `env:NAME`, `./key`, `certs/a.pem`.
_FLAG_REFERENCE_RE = re.compile(
    r"(?:pass:\$|env:|file:|fd:|\.{1,2}/|~|[A-Za-z]:[\\/]).*|/[\w./-]*"
    r"|[\w./\\-]*\.(?:pem|key|crt|cer|pub|pfx|p12|jks|gpg|asc|kdbx|json|ya?ml|toml|txt|env|conf|ini)"
)


def _secret_var(name: str) -> bool:
    """A variable, flag or attribute name whose value is a secret (`APP_KEY`, `DB_PASS`)."""
    return bool(_ENTRY_NAME_RE.search(name)) and not (
        _CLI_NAME_NOT_SECRET_RE.search(name) or _NOT_SECRET_FLAG_RE.search(name)
    )


def _cli_name_ok(groups: dict[str, str | None]) -> bool:
    """False when the name a `CLI_SECRET_RES` match captured holds no secret."""
    if flag := groups.get("flag"):
        if _NOT_SECRET_FLAG_RE.search(flag) or _CLI_NAME_NOT_SECRET_RE.search(flag):
            return False
        return bool(re.search(_QUALIFIED_KEY, flag, re.I)) or any(
            _SECRET_FLAG_PART_RE.fullmatch(part) for part in re.split(r"[-_]", flag)
        )
    if var := groups.get("var") or groups.get("var2") or groups.get("var3"):
        return _secret_var(var)
    # `variable "secret_name"`, `${OAUTH_TOKEN_URI:...}`, `'password_reset' =>`
    return not ((name := groups.get("name")) and _CLI_NAME_NOT_SECRET_RE.search(name))


def _self_named(key: str, value: str) -> bool:
    """A lowercase label made of parts, one of them the key's own secret word; or camelCase
    words with a version (`ACCESS_TOKEN_KEY = "accessTokenV2"`): a storage or cookie name."""
    if _camel_label(value):
        words = {w.lower() for w in re.findall(r"[A-Z]?[a-z]+", value)}
        return any(w.lower() in words for w in re.findall(r"(?i)token|password|secret", key))
    if not _SELF_NAMED_VALUE_RE.fullmatch(value):
        return False
    parts = set(re.split(r"[._/-]", value))
    return any(w.lower() in parts for w in re.findall(r"(?i)token|password|passwd|secret", key))


def _fstring_of_fields(text: str, start: int, value: str) -> bool:
    """An f-string made of code fields: `f"{user.id}:{secrets.token_hex(16)}"`."""
    template = text[start - 1 : start] == "`" and "${" in value  # JS `tok_${id}`
    if "{" not in value or not (
        template or _FSTRING_OPEN_RE.search(text, max(0, start - 3), start)
    ):
        return False
    return re.search(r"[A-Za-z0-9]{8}", re.sub(r"\{[^{}]*\}", "", value)) is None


def _list_matches(text: str, line: int, gate_end: int) -> list[re.Match[str]]:
    """The list-rule matches starting on the line at `line`."""
    line_end = text.find("\n", line)
    line_end = len(text) if line_end < 0 else line_end
    end = min(len(text), max(gate_end, line_end) + 16000)
    out: list[re.Match[str]] = []
    for rx in (_SECRET_LIST_RE, _SECRET_YAML_LIST_RE):
        # what `rx.finditer(text, line, end)` yields from this line, without the scan on past it
        pos = line
        while pos <= line_end:
            m = rx.match(text, pos, end)
            if m is None:
                pos += 1
            else:
                out.append(m)
                pos = m.end() if m.end() > pos else pos + 1
    return out


def _secret_list_spans(text: str) -> list[tuple[str, int, int]]:
    """Each credential in a list under a plural secret name (`ALLOWED_API_KEYS = [...]`)."""
    out: list[tuple[str, int, int]] = []
    seen: set[int] = set()
    for hit in _rule_matches(_LIST_GATE_RE, text, _fold(text), [], set()):
        # Both rules start on the gate's line; their bodies stay within 16000 characters.
        line = text.rfind("\n", 0, hit.start()) + 1
        if line in seen:
            continue
        seen.add(line)
        for m in _list_matches(text, line, hit.end()):
            base = m.start("body")
            for item in _LIST_ITEM_RE.finditer(m.group("body")):
                g = "q" if item.group("q") is not None else "y"
                if _cli_value_ok(item.group(g)) and not _NAME_ITEM_RE.fullmatch(item.group(g)):
                    out.append(("CREDENTIAL_ASSIGNMENT", base + item.start(g), base + item.end(g)))
    return out


def _cli_value_ok(value: str) -> bool:
    """A literal credential, not `$DB_PASS`, `%TOKEN%` or `${{ secrets.X }}`."""
    return value[0] not in "$%" and _json_secret_value_ok(value)


_DICT_KEY_HEAD_RE = re.compile(r"\{[A-Za-z_]\w*:")


def _points_elsewhere(text: str, m: re.Match[str], value: str) -> bool:
    """An ARN or `{{resolve:...}}` around the key, a heredoc start, or a YAML tag (`!GetAtt X`)."""
    before = text[max(0, m.start("key") - 40) : m.start("key")]
    # `arn:aws:secretsmanager:...`, CloudFormation `{{resolve:secretsmanager:N:SecretString:password}}`
    if "arn:" in before or "{{resolve:" in before:
        return True
    # `db_password = <<-EOT`: the heredoc rule takes the body
    if value.startswith(("<<", "!")):  # `!GetAtt X`: a YAML tag
        return True
    # `f"invalid token: {token}"`, `= {token: f(token) for ...}`; ODBC `PWD={X};` stays a secret.
    sep = text[max(0, m.start("value") - 8) : m.start("value")].rstrip(" \t")[-1:]
    return value.startswith("{") and (sep == ":" or _DICT_KEY_HEAD_RE.match(value) is not None)


def _line_start(text: str, pos: int, cap: int = 4096) -> int:
    """Where `pos`'s line starts, looking back at most `cap` characters: called per match,
    an unbounded walk back is quadratic on a one-line file (`token: ` repeated)."""
    floor = max(0, pos - cap)
    return max(text.rfind("\n", floor, pos) + 1, floor)


def _fstring_field_or_slice(text: str, m: re.Match[str], value: str) -> bool:
    """An f-string field (`?access_token={access_token}`) or a slice (`token = token[1:]`)."""
    if _SLICE_RE.fullmatch(value.rstrip(",;)")):
        return True
    # ODBC `PWD={X};` is not an f-string: the field skip needs the `f"` opener.
    line_start = _line_start(text, m.start())
    return bool(_FSTRING_FIELD_RE.match(value)) and (
        _FSTRING_OPEN_RE.search(text, line_start, m.start("value")) is not None
    )


def _shell_default_span(start: int, value: str) -> list[tuple[str, int, int]]:
    """The literal default of a placeholder value: `PASSWORD: ${PASSWORD:-X}` holds `X`."""
    d = _SHELL_DEFAULT_RE.match(value)
    if d is None or not _mixed_classes(d["v"]):
        return []  # `MAX_TOKENS: ${MAX_TOKENS:-409600}`, `:-enabled`, `:-pkcs8-pem`
    return [("CREDENTIAL_UNQUOTED", start + d.start("v"), start + d.end("v"))]


def _mixed_classes(value: str) -> bool:
    """Three of lower, upper, digit and symbol: a chosen or generated password, not a
    setting (`86400s`, `localStorage`, `api.example.com`)."""
    kinds = (r"[a-z]", r"[A-Z]", r"\d", r"[^\w.:/-]")
    return sum(re.search(k, value) is not None for k in kinds) >= 3


#: A dotted read whose digits only end a word (`settings.API_KEY_V2`, `form.password1.data`).
_REFERENCE_SEGMENT = r"(?:[A-Za-z_]|\d{1,2}(?![A-Za-z0-9])){1,40}+"
_SHORT_REFERENCE_RE = re.compile(rf"{_REFERENCE_SEGMENT}(?:\.{_REFERENCE_SEGMENT}){{1,8}}+")


def _secret_reference(value: str) -> bool:
    """Code reading a secret-named field, not a value that happens to hold dots."""
    value = value.rstrip(",;)}]")
    return (
        _SHORT_REFERENCE_RE.fullmatch(value) is not None
        and _CONTEXT_NAME_RE.search(value) is not None
    )


def _unquoted_not_secret(text: str, m: re.Match[str], value: str) -> bool:
    """R4S-9: a template field, a `$PWD:/repo` volume mount, or hyphenated prose."""
    if _UNQUOTED_NOT_SECRET_RE.fullmatch(value) or _GO_CODE_VALUE_RE.match(value):
        return True
    if _secret_reference(value):
        return True
    key = m.group("key")
    if key == "PWD" and text[m.start("key") - 1 : m.start("key")] == "$":
        return True
    # `per source token: scip-python`: a sentence, then hyphenated lowercase words
    return key.count(" ") >= 2 and re.fullmatch(r"[a-z]+(?:-[a-z]+)+[.,]?", value) is not None


#: Code, not a value: a `[]string{` type, an empty `T{}` literal, or a dotted read of another
#: credential field (`e2eTopology.Password`).
_GO_CODE_VALUE_RE = re.compile(
    r"\[\]\*?[A-Za-z_][\w.]*\{|(?![\w.]*?\d{4})[A-Za-z_][\w.]*\{\}[,;)}\]]*$"
    r"|(?:[A-Za-z_]\w*\.)+(?i:password|passwd|secret|token|apikey)[,;)}\]]*$"
)


#: What may follow a closer that ends a flow value: more closers, or the next item.
_FLOW_TAIL_RE = re.compile(r"(?:$|[,}\]>.<`/:#])")


def _flow_value(text: str, start: int, value: str) -> str:
    """`value` cut where the `{`/`[` its line opened closes: `{token: x}}` keeps its braces."""
    if "}" not in value and "]" not in value:
        return value
    before = text[_line_start(text, start, 2000) : start]
    depth = {"}": before.count("{") - before.count("}"), "]": before.count("[") - before.count("]")}
    own = {"{": "}", "[": "]"}
    open_in_value: list[str] = []
    for i, char in enumerate(value):
        if char in own:
            open_in_value.append(own[char])
        elif open_in_value and char == open_in_value[-1]:
            open_in_value.pop()
        elif depth.get(char, 0) > 0 and _FLOW_TAIL_RE.match(value, i + 1):
            return value[:i]
    return value


#: A whole type or reference: `[String]`, `Token::Ident`, `jinja2.contextfunction`,
#: `gin.H{`, `tokens[pos_1]`, `{$this->token}`, `string|null`, a Swift selector.
_CODE_EXPRESSION_RE = re.compile(
    r"\[[\w.: ]*\]\??|\[\.\.\.\][\w.]+\{.*|\{?\$\w+(?:->\w+)+\}?.*"
    r"|&?(?:[A-Za-z_]\w*::)+[A-Za-z_]\w*(?:\(.*)?"
    r"|(?:[A-Za-z_]+\d{0,2}\.)+[A-Za-z_]+\d{0,2}(?:\{.*|\[.*)?"
    r"|[a-z_]+\[[\w+\- ]*\]?|[A-Za-z]+\|(?:null|undefined|None)|(?:[a-z]+:)+(?=$)"
)
#: `TokenStream,`, `MalformedKey)`: a type's name as an item of a list, told by its ending.
#: `CorrectHorseBatteryStaple,` is a password.
_LISTED_TYPE_RE = re.compile(
    r"(?:[A-Z][a-z]*\d?)*(?:Token|Key|Secret|Password|Credentials?|Stream|Tree|Array|Buffer"
    r"|Bytes|Kind|Type|Field|Info|Data|List)[,)\]}>{]+"
)


def _is_code_expression(value: str, key: str = "") -> bool:
    bare = value.rstrip(",;)}>")
    return (
        _CODE_EXPRESSION_RE.fullmatch(bare) is not None
        or _LISTED_TYPE_RE.fullmatch(value) is not None
        # `tokens: Tokens,`: the type named like its field
        or (
            value.endswith(",")
            and bare[:1].isupper()
            and bare.lower().rstrip("s") == key.lower().rstrip("s")
        )
    )


def _unquoted_spans(text: str, matches: Iterable[re.Match[str]]) -> list[tuple[str, int, int]]:
    """Unquoted `key=value` credentials (`UNQUOTED_SECRET_RE` or `_DATA_LINE_RE` matches),
    code and markup left out."""
    out: list[tuple[str, int, int]] = []
    for m in matches:
        if _NON_SECRET_SUFFIX_RE.match(m.group("suffix") or "") or _LABEL_SUFFIX_RE.search(
            m.group("suffix") or ""
        ):
            continue
        value = _flow_value(text, m.start("value"), m.group("value"))
        if (
            _unquoted_not_secret(text, m, value)
            or value.startswith("=")
            or _VAR_READ_RE.match(value)
            or _EVM_ADDRESS_RE.fullmatch(value)
            or _VERSION_RE.fullmatch(value)
        ):
            continue  # a pin (`secretstorage==3.3.3`, `sealed-secrets:v0.24.0`) or an on-chain address
        # `<token with read access>`: the value class stops at the first space,
        # so look for the whole placeholder in the text; `<x9secret` stays a secret.
        if _JSON_PLACEHOLDER_RE.match(value) or _ANGLE_PLACEHOLDER_RE.match(text, m.start("value")):
            out.extend(_shell_default_span(m.start("value"), value))
            continue
        if value.endswith("`") and value.count("`") == 1:
            value = value[:-1]  # Markdown inline code: `export API_TOKEN=...` ends at the tick
        if "`" in value:  # reST/Sphinx markup (`pass :data:\`app\``), not a credential
            continue
        if "${" in text[max(0, m.start("key") - 2) : m.start("value")]:
            if value[:1] in "?+":  # shell `${TOKEN:?message}`, `${TOKEN:+alt}`
                continue
            if value.lstrip("-=")[:1] in "$/~.":  # `${TOKEN:-${GH_TOKEN}}`, `:-/run/secrets/x`
                continue
            value = value.split("}", 1)[0]  # `${PASSWORD:-X}@db:5432` keeps its brace and host
        # Code, not a credential (`token = self._refresh_token`). This test must
        # stand alone: and-ed with `_json_secret_value_ok` it never fired for a
        # mixed-case dotted path, whose dots count as a symbol class.
        # `TokenKind::Whitespace`, `PasswordController::class`, an f-string field, a slice
        if value.startswith(":") or _fstring_field_or_slice(text, m, value):
            continue
        if _points_elsewhere(text, m, value):
            continue
        # `--token=$GITHUB_TOKEN`, `= 0x00000020`, `x-access-token:$GITHUB_TOKEN@github.com`
        if _REFERENCE_OR_HEX_RE.match(value) or _VAR_AT_HOST_RE.match(value):
            continue
        # TS `process.env.X!,` is code; `CorrectHorseBatteryStaple,` keeps its comma.
        bare = value[:-1] if value.endswith("!,") else value
        if _CODE_SHAPED_VALUE_RE.fullmatch(
            bare.rstrip(")}];!")
        ) and not _LETTERS_SECRET_RE.fullmatch(bare):
            continue
        if _CMDLET_RE.fullmatch(value):  # PowerShell `$password = Read-Host -AsSecureString`
            continue
        # `password=auth[2], b=1`: a subscript is code, whatever follows its comma.
        head = value.split(",", 1)[0].rstrip(")")
        if "[" in head and _CODE_SHAPED_VALUE_RE.fullmatch(head):
            continue
        if (
            _is_code_argument(text, m, value)
            or _is_annotation_or_reference(text, m, value)
            or _is_code_expression(value, m.group("key"))
        ):
            continue
        if _names_something_else(m, value):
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
            out.append(("CREDENTIAL_UNQUOTED", m.start("value"), end))
    return out


def _putty_end(text: str, header: re.Match[str]) -> int:
    """A PuTTY key pasted into another file runs from its header to its `Private-MAC` line."""
    stop = text.find("PuTTY-User-Key-File-", header.end(), header.end() + 8192)
    mac = text.find("Private-MAC:", header.end(), stop if stop >= 0 else header.end() + 8192)
    if mac < 0:
        return header.end()
    nl = text.find("\n", mac)
    return len(text) if nl < 0 else nl


_DOC_KEY_ALT = (
    r"(?:pass(?:word|wd|phrase)|secret|token|api[-_. ]?key"
    rf"|(?:private|access|secret|signing|encryption)[-_. ]?key|psk|{_QUALIFIED_KEY})"
)
#: A table header cell naming a secret column: `password`, `"api_key"`, `| DB Password |`.
_TABLE_KEY_CELL_RE = re.compile(
    rf"(?i)[\"'`* ]*(?:[A-Za-z0-9]{{1,30}}[-_ ])?{_DOC_KEY_ALT}[\"'`* ]*"
)
#: A labelled value in prose or Markdown/HTML: `**Password:** X`, `<b>Token:</b> X`,
#: `Password - X` alone on its line, ``the password is `X` ``.
_DOC_LABEL_RE = re.compile(
    rf"(?i)(?:\*\*|__|<(?:b|strong)>)[ \t]*(?:[A-Za-z0-9]{{1,30}}[ \t])?{_DOC_KEY_ALT}[ \t]*:?[ \t]*"
    r"(?:\*\*|__|</(?:b|strong)>)[ \t]*:?[ \t]*`?(?P<value>[^\s`<*]{6,256})"
    rf"|(?m:^)[ \t>*-]*(?:[A-Za-z0-9]{{1,30}}[ \t])?{_DOC_KEY_ALT}[ \t]+-[ \t]+`?(?P<v2>[^\s`]{{6,256}})`?[ \t]*\r?(?m:$)"
    rf"|\b{_DOC_KEY_ALT}[ \t]+is[ \t]+`(?P<v3>[^`\s]{{6,256}})`"
)


def _cells(line: str, sep: str) -> list[tuple[int, int]]:
    """(start, end) of each cell of a CSV/TSV row or Markdown table row, in `line`.

    A CSV cell opened by `"` may hold the separator."""
    spans, start = [], 0
    quoted = False
    for i, c in enumerate(line):
        if c == '"' and sep != "|" and (quoted or not line[start:i].strip()):
            quoted = not quoted
        elif c == sep and not quoted:
            spans.append((start, i))
            start = i + 1
    spans.append((start, len(line)))
    if sep == "|":  # `| a | b |`: the cells between the outer pipes
        spans = spans[1:-1] if line.strip().startswith("|") else spans
    return spans


def _quoted_row_end(lines: list[str], i: int, last_cell: str) -> int:
    """The last line of the CSV row at `lines[i]`, whose quoted cell may hold newlines
    (a password manager's notes): the first line that closes the quote."""
    if last_cell.lstrip().startswith('"') and last_cell.count('"') % 2:
        for j in range(i + 1, min(i + 200, len(lines))):
            if lines[j].count('"') % 2:
                return j
    return i


def _key_cell(cell: str) -> bool:
    """A table header or row key that names a credential."""
    return _TABLE_KEY_CELL_RE.fullmatch(cell) is not None or _data_name(cell.strip(" \t\"'`*_"))


def _scrambled(value: str) -> bool:
    """Letters and digits run together: `Qz7a3kmK9v`, not `IDENTIFIER` or `utf8mb4`."""
    turns = len(_LOOSE_TRANSITION_RE.findall(value))  # `Int32Array` turns twice
    return value.isalnum() and (turns >= 4 or (turns == 3 and _random_value(value)))


def _table_value_ok(key: str, value: str) -> bool:
    # A token or key is long; a short one is a design token, a price, a label.
    word = key.strip(" \t\"'`*_").lower()
    short = 16 if word in ("token", "tokens", "key", "keys") else 6
    if value.isdigit():
        return len(value) >= 4 and _PASSWORD_NAME_RE.search(word) is not None
    if short == 16 and _scrambled(value):
        short = 8  # not a design token, a price or a lexer's token name
    return (
        len(value) >= short
        and not re.search(r"\s", value)
        and not set(value) <= set("-: ")
        and (_json_secret_value_ok(value) or _PASSWORD_NAME_RE.search(word) is not None)
        and not _ordinary_value(value)
    )


def _doc_secret_spans(
    text: str, windows: list[tuple[int, int, int]], wide: bool
) -> list[tuple[str, int, int]]:
    """Secrets in documents: a CSV/TSV/Markdown table column headed `password` or `api_key`
    (a password-manager export, a runbook table), and labelled values (`**Password:** X`).
    Outside documents and CSV (`wide` False) a header cell is judged narrowly: it is code."""
    key_cell = _key_cell if wide else _TABLE_KEY_CELL_RE.fullmatch
    out: list[tuple[str, int, int]] = []
    for m in _keyword_matches(_DOC_LABEL_RE, text, windows):  # the label's line names it
        g = next(g for g in ("value", "v2", "v3") if m.group(g) is not None)
        if _json_secret_value_ok(m.group(g).strip("`")):
            out.append(("credential_label", m.start(g), m.end(g)))
    lines = text.split("\n")
    pos, offsets = 0, []
    for ln in lines:
        offsets.append(pos)
        pos += len(ln) + 1
    for w_start, w_end, _ in windows:  # a key/value row: `| password | X |`
        row = text[w_start:w_end]
        if not row.lstrip().startswith("|") or len(cells := _cells(row.rstrip(), "|")) < 2:
            continue
        (a, b), (c, d) = cells[:2]
        key = row[a:b]
        value = row[c:d].strip().strip("\"'`")
        if key_cell(key) and _table_value_ok(key, value):
            vs = w_start + c + row[c:d].index(value)
            out.append(("credential_column", vs, vs + len(value)))
    i = 0
    for w_start in (w[0] for w in windows):  # the lines `_KEYWORD_HINT_RE` matches in
        if (n := bisect_left(offsets, w_start)) < i:
            continue  # a row of the table above
        head = lines[n].rstrip("\r")
        i = n + 1
        sep = next(
            (c for c in ("|", "\t", ",", ";") if head.count(c) >= (2 if c == "|" else 1)), ""
        )
        cells = _cells(head, sep) if sep else []
        if (
            sep
            and sep in ",\t;"
            and not all(
                (cell := head[a:b].strip()) and not set(cell) & set("=(){};") for a, b in cells
            )
        ):
            cells = []  # code (`password,` on its own line, `f(token=t,`), not a header row
        cols = [k for k, (a, b) in enumerate(cells) if key_cell(head[a:b])]
        if not cols:
            continue
        while i < len(lines) and (row := lines[i].rstrip("\r")).strip():
            spans, at = _cells(row, sep), offsets[i]
            if sep != "|" and (end := _quoted_row_end(lines, i, row[spans[-1][0] :])) > i:
                row = text[at : offsets[end] + len(lines[end])].rstrip("\r")
                spans, i = _cells(row, sep), end
            if len(spans) != len(cells):
                break
            for k in cols:
                a, b = spans[k]
                value = row[a:b].strip().strip("\"'`")
                if _table_value_ok(head[slice(*cells[k])], value):
                    vs = a + row[a:b].index(value)
                    out.append(("credential_column", at + vs, at + vs + len(value)))
            i += 1
    return out


# A secret-named key whose value starts on a later line: YAML `password:` + next line or
# a `|`/`>` block, and a TOML/Python triple-quoted string. The one-line rules forbid
# newlines in a value, so these never reach them.
_MULTILINE_KEY_RE = re.compile(
    r"(?i)[ \t]*(?:-[ \t]+)?[\"']?[A-Za-z0-9_.-]{0,40}?"
    rf"(?:pass(?:word|wd|phrase)|pwd|secret|token|api[-_]?key|private[-_]?key|access[-_]?key|{_QUALIFIED_KEY})"
    r"(?P<suffix>[A-Za-z0-9_.-]{0,40})[\"']?[ \t]*(?P<sep>[:=])[ \t]*(?P<rest>[^\n]*)"
)
_YAML_BLOCK_HEAD_RE = re.compile(
    r"(?:![\w!./-]{0,60}[ \t]*)?(?:[|>][-+0-9]*)?[ \t]*(?:#[^\n]*)?\r?"
)
_TRIPLE_HEAD_RE = re.compile(r"[rRuUbBfF]{0,2}(\"\"\"|''')\r?")
_MAX_MULTILINE_CHARS = 8192
#: A call or subscript: `getToken()`, `os.environ["X"]`.
_CALL_VALUE_RE = re.compile(r"[A-Za-z_][\w.]*[(\[].*[)\]]")


def _multiline_value_ok(value: str) -> bool:
    """One token that looks like a credential, not prose, SQL or a code reference."""
    value = value.rstrip(",;")
    if value[:1] in ("'", '"'):
        value = value.strip("\"'")  # a literal: only its content is judged
    elif _CALL_VALUE_RE.fullmatch(value) or (
        _CODE_SHAPED_VALUE_RE.fullmatch(value) and not _LETTERS_SECRET_RE.fullmatch(value)
    ):
        return False  # `process.env.API_KEY,`, `hashedPassword,`
    return not re.search(r"\s", value) and _json_secret_value_ok(value)


def _multiline_secret_spans(
    text: str, windows: list[tuple[int, int, int]]
) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    skip_to = 0
    for start, end, _ in windows:
        if start < skip_to or (m := _MULTILINE_KEY_RE.fullmatch(text, start, end)) is None:
            continue
        if _NON_SECRET_SUFFIX_RE.match(m["suffix"]) or _LABEL_SUFFIX_RE.search(m["suffix"]):
            continue
        rest = m["rest"]
        if t := _TRIPLE_HEAD_RE.fullmatch(rest):
            body = end - (1 if rest.endswith("\r") else 0)
            close = text.find(t[1], body, body + _MAX_MULTILINE_CHARS)
            lines = [s for ln in text[body:close].split("\n") if (s := ln.strip())]
            if (
                close > body
                and not any(re.search(r"\s", s) for s in lines)
                and any(_multiline_value_ok(s) for s in lines)
            ):
                out.append(("CREDENTIAL_ASSIGNMENT", body, close))
                skip_to = close
            continue
        if m["sep"] != ":" or not _YAML_BLOCK_HEAD_RE.fullmatch(rest):
            continue
        indent = len(text[start:end]) - len(text[start:end].lstrip(" \t"))
        block = rest[:1] in ("|", ">")
        pos, first, last = end + 1, -1, -1
        while pos <= len(text) and pos - end < _MAX_MULTILINE_CHARS:
            nl = text.find("\n", pos)
            line = text[pos : len(text) if nl < 0 else nl].rstrip("\r")
            if line.strip():
                lead = len(line) - len(line.lstrip(" \t"))
                if lead <= indent:
                    break
                if first < 0:
                    first = pos + lead
                last = pos + len(line.rstrip())
                if not block:
                    break
            if nl < 0:
                break
            pos = nl + 1
        if first < 0:
            continue
        value = text[first:last]
        if block:
            lines = [s for ln in value.split("\n") if (s := ln.strip())]
            ok = not any(re.search(r"\s", s) for s in lines) and any(
                map(_multiline_value_ok, lines)
            )
        else:
            ok = not re.search(r"^[-#{\[&*!]|:$", value) and _multiline_value_ok(value)
            if ok and value[0] in "\"'":  # redact inside the quotes, keep them
                first += 1
                last = first + len(value.rstrip(",;")[1:].rstrip("\"'"))
        if ok:
            out.append(("CREDENTIAL_ASSIGNMENT", first, last))
            skip_to = last
    return out


# "Secret-context literal": one general rule for the forms no per-syntax rule names (setters,
# comparisons, constructors, collections, headers). A statement naming a secret makes its
# string literals candidates; `_context_value_ok` carries the precision.
_CONTEXT_HINT_RE = re.compile(r"(?i)pass|pwd|secret|token|key|auth|credential")
_CONTEXT_NAME_RE = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token(?!i[sz])|api[-_]?key"
    r"|(?:access|private|session|signing|encryption)[-_]?key"
    rf"|{_SERVICE_NAMES}[-_]?pass(?![a-z])"
    rf"|credential|auth(?![a-z])|authorization|{_QUALIFIED_KEY})s?"
)
_CONTEXT_COUNT_RE = re.compile(
    r"(?i)^(?:num|max|min|total|n)_|^(?:num|max|min|total)(?-i:[A-Z])|(?:total|size|limit|len|length)$"
    r"|count|budget|used"
)
#: An opening quote is never escaped: without that test, every `\"` of a long line starts
#: a scan to its end.
_CONTEXT_STRING_RE = re.compile(
    r""""(?<!\\.)(?P<d>(?:\\.|[^"\\\n])*)"|(?:(?<![A-Za-z0-9_\\])|(?<=\b[rbfu])|(?<=\b[rbf][rbf]))"""
    r"""'(?P<s>(?:\\.|[^'\\\n])*)'|`(?<!\\.)(?P<b>(?:\\.|[^`\\\n])*)`"""
)
_CONTEXT_BRACKET_RE = re.compile(rf"{_CONTEXT_STRING_RE.pattern}|[\[\](){{}}]")
#: A `{` that opens a collection (`= {`, `([{`, `[]string{`), not a code block.
_COLLECTION_BRACE_RE = re.compile(r"(?:[=:(\[{,]|\breturn|\]\s{0,8}\*?[\w.]{0,60})\s{0,8}$")
#: What a literal beside a secret name is when it is not the secret: a reference, a
#: placeholder, a type or code. Labels and names are told apart by their words (`_is_label`).
_CONTEXT_REFERENCE_RE = re.compile(
    r"^(?:\$\{?[A-Za-z_]\w*(?:->\w+)*\}?$|%[A-Za-z_]\w*%$|\{.*\}$|<.*>$|\[.*\]$|\d{4}-\d\d-\d\d)"
    r"|://|\$\{|\{\$|#\{|\{[^{}]*\}|%[-\d.]*[sdvqwxf]\b|<\w+>|\[[^\]]*[-=][^\]]*\]"  # format, selector
    r"|\\[nrtdwsbDSWB.()\[\]{}^$*+?|/\\-]"  # escapes of a regex, a message or an interpolation
    r"|^[A-Za-z_][\w.:]*\(.*\)$|^[A-Za-z_]+\[[A-Za-z_]*$"  # code
    r"|^[a-z0-9-]+(?:\.[a-z0-9-]+)*:\d{1,5}$"  # host:port
    r"|^(?:application|text|image|audio|video|multipart|font)/[\w.+-]+$"  # a MIME type
    r"|(?i:example|change[-_]?me|placeholder|dummy|^your[-_]|x{6}|\*{3}|\[REDACTED)"
    # algorithm and encoding names: `PBKDF2WithHmacSHA256`, `aes-256-gcm`, `base64`
    r"|^(?i:pbkdf2|hmac|sha|aes|rsa|md5|ecdsa|hs|rs|es|utf|base|oauth)[-_]?\d*(?:(?i:with)\w+|[-_][\w-]+)?$"
)
_STRING_PREFIX_RE = re.compile(r"(?:(?<!\w)[brfuBRFU]{1,2}|@)$")
_DOLLAR_NAME_RE = re.compile(r"\$[A-Za-z_]\w*")
#: Separators of a name's parts: `db-credentials`, `auth.token.v2`, `/api/v1/token`.
_LABEL_SPLIT_RE = re.compile(r"[-_./:|,= ]+|\\")
#: One part: a word, words run together, a constant, or either with a short number.
_LABEL_PART_RE = re.compile(r"(?:[A-Z]?[a-z]+(?:[A-Z][a-z]+)*|[A-Z]+)\d{0,3}")
#: Three or more lowercase words and numbers joined: a passphrase when a password names it.
_PASSPHRASE_RE = re.compile(r"(?:[a-z]{2,}|\d+)(?:[-_](?:[a-z]{2,}|\d+)){2,}")


def _is_label(value: str) -> bool:
    """A name or a label made of words: `db-credentials-v2`, `X-Api-Key`, `password=`,
    `/api/v1/oauth2/token`. A random value's parts are not words."""
    parts = [p for p in _LABEL_SPLIT_RE.split(value.strip("#.:=-_/|@")) if p]
    if len(parts) == 1:
        return (parts[0].isalpha() and _word_like(parts[0])) or _camel_label(parts[0])
    for part in parts:
        if part.isdigit() and len(part) <= 4:
            continue
        letters = part.rstrip("0123456789")
        if len(part) <= 6 and part.isalnum() and part.islower():
            continue  # `cl100k`, `int8`
        if not (_LABEL_PART_RE.fullmatch(part) and (len(letters) <= 4 or _word_like(letters))):
            return False
    return bool(parts)


def _is_passphrase(value: str, password: bool) -> bool:
    """`correct-horse-battery-staple-42`: three words and a number beside any secret name,
    or four words where a password is named."""
    if not _PASSPHRASE_RE.fullmatch(value) or re.search(r"pass|pwd|secret|token|key", value):
        return False
    parts = re.split(r"[-_]", value)
    words = sum(p.isalpha() for p in parts)
    return (words >= 3 and words < len(parts)) or (password and words >= 4)


#: `curl -H "Authorization: X"`: the header and its value are one literal.
_CONTEXT_HEADER_RE = re.compile(
    r"(?i)\bauthorization:[ \t]+(?:(?:bearer|basic|token|apikey)[ \t]+)?(?P<value>[^\s\"'`]{6,512})"
)
#: Spring XML: `<property name="password">` then `<value>X</value>`.
_CONTEXT_XML_RE = re.compile(
    r"""(?i)<property\b[^<>]{0,200}?\bname=["'][\w.:-]{0,80}?(?:password|passwd|secret|token|api[-_.]?key"""
    rf"""|(?<![a-z])pass(?![a-z])|{_SERVICE_NAMES}[-_]?pass(?![a-z])|{_QUALIFIED_KEY})"""
    r"""[\w.:-]{0,40}["'][^<>]{0,200}>\s{0,80}<value>(?P<value>[^<\s]{6,512})</value>"""
)
#: The literal is a log or error message, not a value.
_CONTEXT_MESSAGE_RE = re.compile(
    r"(?:\b(?:print|printf|println|fmt\.\w+|log(?:ger|ging)?\.\w+|console\.\w+)|\w*(?:Error|Exception))\($"
)
#: A literal that can name a secret: a key (`"Authorization"`, `"auth.token"`), not prose.
_CONTEXT_KEY_LITERAL_RE = re.compile(r"[\w.:-]*")
#: Where a value sits: after an operator, an opener, or a `(` attached to its callee. A
#: backticked one only after those attached forms, since prose quotes names in backticks.
_VALUE_BEFORE_RE = re.compile(r"(?:[=:,\[{(+?]|<-|\|\||\breturn|\beq|\bor|\belse)$")
_BACKTICK_BEFORE_RE = re.compile(r"(?:[=:\[{]|\w\()$")
_VALUE_AFTER_RE = re.compile(r"[=!]==?|\.(?:equals|to_string|into|toCharArray)\b")
#: `Addr: "..."`, `encoding="..."`: the literal belongs to the field or keyword before it.
_FIELD_BEFORE_RE = re.compile(
    r"""(?<![\w"'])(?:["']([A-Za-z_]\w*)["']\s*:\s*|([A-Za-z_]\w*)(?::\s*|=))$"""
)
#: `f($token = "a", $channel = "b")`: a later item of a list is assigned to its own name.
_NEXT_ASSIGNED_RE = re.compile(r"[(,;]\s*(?:[\w\\?|]+\s+)?\$?([A-Za-z_]\w*)\s*=\s*$")
# `#[test]`, `#define`, Swift's `#expect` and `*ptr ==` are code
_COMMENT_LINE_RE = re.compile(
    r"[ \t]*(?:#(?!\[|(?:define|expect|require)\b)|//|/\*|\*(?=[ \t/]|\r?$))"
)
#: A name that makes a passphrase of a hyphenated value.
_PASSWORD_WORD_RE = re.compile(r"(?i)passw|passphrase|pwd")
_CONTEXT_REACH = 200
#: A statement that goes on: a line ending on an operator, or the next one starting with one.
_OPEN_END_RE = re.compile(
    r"(?:\|\||\?\?|\?:|[ \t]\?|=|\+|\bor|\\|unwrap_or(?:_else)?\((?:\|_\|)?)[ \t]*\r?$"
)
_CARRIED_ON_RE = re.compile(r"[ \t]*(?:\|\||\?|:(?!:)|\+|or\b|\.unwrap_or)")
_CONTEXT_SPAN_CHARS = 4000


#: A pagination cursor, not a credential: `page_token`, `nextToken`.
_PAGE_TOKEN_RE = re.compile(r"(?i)(?:page|next|continuation|sync)[-_]?token")


#: C#: `public string Password => "x";`
_EXPRESSION_PROPERTY_RE = re.compile(r"\b(?:string|String)\??[ \t]+\w+(?:\(\))?[ \t]*=>$")
#: `{ get; set; }`: its `;` ends no statement.
_BRACED_RE = re.compile(r"\{[^{}]*\}")
_SHORT_HASH_RE = re.compile(r"[0-9a-f]{7,12}")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _context_value_ok(value: str, password: bool = False) -> bool:
    """A literal in a secret's context is the secret unless it is recognised as something
    else: a reference, a placeholder, a label or a type. `password`: one is named."""
    if not 8 <= len(value) <= 512 or any(c.isspace() for c in value):
        return False
    if _is_passphrase(value, password):
        return True
    if not _json_secret_value_ok(value):
        return False
    if _UUID_RE.fullmatch(value) or _random_token(value):
        return True
    return not (
        _CONTEXT_REFERENCE_RE.search(value)
        or _DOTTED_PATH_RE.fullmatch(value)
        or _ENUM_VALUE_RE.fullmatch(value)
        or _is_label(value)
    )


def _random_token(value: str) -> bool:
    """`$Ab3dEf9hJk2m`, `Xk9mP2.qLz7wa`: shaped like a variable or a dotted path, but the
    letters are no words, so it is the secret itself."""
    if not (_DOTTED_PATH_RE.fullmatch(value) or _DOLLAR_NAME_RE.fullmatch(value)):
        return False
    joined = value.lstrip("$").replace(".", "")
    letters = re.sub(r"[\d_]+", "", joined)
    return len(joined) >= 10 and _mixed_classes(joined) and not _word_like(letters)


def _context_names(line: str) -> list[int]:
    """Where `line` names a secret, in code or in a key-like literal (never in prose)."""
    if not _CONTEXT_NAME_RE.search(line):
        return []
    prose = [
        m.span()
        for m in _CONTEXT_STRING_RE.finditer(line)
        if not _CONTEXT_KEY_LITERAL_RE.fullmatch(m[m.lastgroup or 0])
    ]
    starts = [a for a, _ in prose]  # sorted and disjoint: one candidate per name
    out: list[int] = []
    seen = 0  # the end of the last name judged: a run of secret words is one name
    for m in _CONTEXT_NAME_RE.finditer(line):
        at = bisect_left(starts, m.start())
        if m.end() <= seen or (at and m.start() < prose[at - 1][1]):
            continue
        a, b = m.start(), m.end()
        # names are short: a bound keeps a long hyphenated run linear
        low, high = max(0, a - 100), min(len(line), b + 100)
        while a > low and (line[a - 1].isalnum() or line[a - 1] in "_-"):
            a -= 1
        while b < high and (line[b].isalnum() or line[b] in "_-"):
            b += 1
        name, suffix, seen = line[a:b], line[m.end() : b], b
        if not (
            _CONTEXT_COUNT_RE.search(name)
            or _NEVER_SECRET_KEY_RE.search(name)
            or _PAGE_TOKEN_RE.search(name)
            or _POINTER_SUFFIX_RE.match(suffix)
            or _NON_SECRET_SUFFIX_RE.match(suffix)
            or _LABEL_SUFFIX_RE.search(suffix)
        ):
            out.append(m.start())
    return out


def _context_literal(text: str, m: re.Match[str]) -> tuple[int, int] | None:
    """The span of the string literal `m` when it is a value: not a key, not a message."""
    group = m.lastgroup
    if group is None:
        return None
    # the name is on the literal's line, or on the line that opens its collection
    head = text[max(0, m.start() - 200) : m.start()]
    named = _PASSWORD_WORD_RE.search(
        head[head.rfind("\n", 0, -1) + 1 :]
    ) or _PASSWORD_WORD_RE.search(text, m.end(), min(len(text), m.end() + 60))
    if not _context_value_ok(m[group], named is not None):
        return None
    if _SHORT_HASH_RE.fullmatch(m[group]) and text.startswith("](", m.end()):
        return None  # a commit in a Markdown link
    # a backticked value shares its line with what precedes it: a wrapped one is prose
    before = text[max(0, m.start() - 60) : m.start()].rstrip(" \t" if group == "b" else None)
    after = text[m.end() : m.end() + 16].lstrip()
    if before.endswith("\\"):  # `x or \\`, the literal on the next line
        before = before[:-1].rstrip()
    if prefix := _STRING_PREFIX_RE.search(before):  # `b"X"`, `@"X"`
        before = before[: prefix.start()].rstrip(" \t")
    body = before.endswith("=>") and _EXPRESSION_PROPERTY_RE.search(before) is not None
    if before.endswith("=>") and not body:
        return None  # `(token) => "x"` returns it; hash rockets have their own rule
    if after.startswith(":") and before[-1:] in ("", "{", ","):
        return None  # a dict key
    if after.startswith("=>"):
        return None  # `['redact_password_fields' => $x]`: a key
    rx = _BACKTICK_BEFORE_RE if group == "b" else _VALUE_BEFORE_RE
    if not (body or rx.search(before) or _VALUE_AFTER_RE.match(after)):
        return None
    field = _FIELD_BEFORE_RE.search(before) or _NEXT_ASSIGNED_RE.search(before)
    name = field and field[field.lastindex or 0]
    if name and name not in ("value", "default") and not _CONTEXT_NAME_RE.search(name):
        return None
    return None if _CONTEXT_MESSAGE_RE.search(before) else m.span(group)


def _context_opener(line: str, first_name: int) -> int | None:
    """The outermost call or collection a secret name opens and `line` leaves unclosed."""
    stack: list[tuple[int, bool]] = []
    for m in _CONTEXT_BRACKET_RE.finditer(line):
        c = m[0]
        if c in ("(", "[", "{"):
            block = c == "{" and not _COLLECTION_BRACE_RE.search(
                line, max(0, m.start() - 80), m.start()
            )
            stack.append((m.start(), block))
        elif c in (")", "]", "}") and stack:
            stack.pop()
    if any(block for _, block in stack):
        return None  # `describe("auth", () => {`: code, not an argument list
    return next((pos for pos, _ in stack if pos > first_name), None)


def _context_body(text: str, start: int) -> tuple[list[tuple[int, int]], int]:
    """The value literals inside the bracket at `start`, and where the scan stopped."""
    out: list[tuple[int, int]] = []
    depth, pos = 0, start
    for m in _CONTEXT_BRACKET_RE.finditer(text, start, start + _CONTEXT_SPAN_CHARS):
        c, pos = m[0], m.end()
        if c == "{" and not _COLLECTION_BRACE_RE.search(text, max(0, m.start() - 80), m.start()):
            break
        if c in ("(", "[", "{"):
            depth += 1
        elif c in (")", "]", "}"):
            depth -= 1
            if depth <= 0:
                break
        elif span := _context_literal(text, m):
            out.append(span)
    return out, pos


def _context_line_spans(text: str, start: int, end: int, names: list[int]) -> list[tuple[int, int]]:
    """Value literals on the line `text[start:end]` near one of its secret `names`."""
    out = []
    for m in _CONTEXT_STRING_RE.finditer(text, start, end):
        at = bisect_left(names, m.start() - start)
        after = bisect_left(names, m.end() - start)
        near = names[max(0, at - 1) : at] + names[after : after + 1]
        if any(
            max(m.start() - start - n, start + n - m.end()) <= _CONTEXT_REACH
            and (
                start + n > m.start()
                or ";"
                not in _BRACED_RE.sub("", _CONTEXT_STRING_RE.sub("", text[start + n : m.start()]))
            )
            for n in near
        ):
            if span := _context_literal(text, m):
                out.append(span)
    return out


def _statement_end(text: str, start: int, end: int) -> int:
    """`end`, moved past the lines the statement on `text[start:end]` wraps onto."""
    for _ in range(4):
        if end >= len(text):
            break
        nl = text.find("\n", end + 1)
        nl = len(text) if nl < 0 else nl
        if not (
            _OPEN_END_RE.search(text, max(start, end - 24), end)
            or _CARRIED_ON_RE.match(text, end + 1, nl)
        ):
            break
        end = nl
    return end


def _context_spans(text: str) -> list[tuple[str, int, int]]:
    spans: list[tuple[int, int]] = []
    scanned = 0  # bracket bodies already read
    for start, end in _hint_lines(text, _CONTEXT_HINT_RE):
        line = text[start:end]
        if _COMMENT_LINE_RE.match(line):
            continue
        names = _context_names(line)
        if not names:
            continue
        spans += _context_line_spans(text, start, _statement_end(text, start, end), names)
        opener = _context_opener(line, names[0]) if start >= scanned else None
        if opener is not None:
            body, scanned = _context_body(text, start + opener)
            spans += body
    folded = _fold(text)
    for rx, needle in ((_CONTEXT_HEADER_RE, "authorization:"), (_CONTEXT_XML_RE, "<property")):
        if needle in folded:
            spans += [m.span("value") for m in rx.finditer(text) if _context_value_ok(m["value"])]
    return [("CREDENTIAL_ASSIGNMENT", a, b) for a, b in sorted(set(spans))]


#: A name that says its value is a secret, for the structural rules below.
_SECRET_NAME_RE = re.compile(
    r"(?i)(?:pass(?:word|wd|phrase)|pwd|secret|token(?!i[sz])|api[-_.]?key"
    r"|(?:private|access|signing|encryption|master|client|secret)[-_]?key"
    rf"|(?<![a-z])(?:pass|pw)(?![a-z])|{_QUALIFIED_KEY})s?(?P<suffix>[\w.-]*)$"
)


def _secret_name(name: str) -> bool:
    """`name` holds a secret, not a property of one (`token_url`, `secretName`, `max_tokens`)."""
    m = _SECRET_NAME_RE.search(name)
    return m is not None and not (
        _NON_SECRET_SUFFIX_RE.match(m["suffix"])
        or _POINTER_SUFFIX_RE.match(m["suffix"])
        or _LABEL_SUFFIX_RE.search(m["suffix"])
        or _NEVER_SECRET_KEY_RE.search(name)
        or _CONTEXT_COUNT_RE.search(name)
        or _PAGE_TOKEN_RE.search(name)
    )


# `${NAME:-v}`, `${NAME:=v}`, `${NAME:v}`, `${NAME-v}`, the default quoted or not.
_DEFAULT_RE = re.compile(
    r"""\$\{(?P<name>[A-Za-z_][\w.]{0,80}+|\d{1,3})(?::[-=]?|[-=])"""
    r"""(?P<q>\\?["']|)(?P<value>[^}\s"'\\$/~.?+\-=][^}\s"'\\]{5,1023})(?P=q)\}"""
)
#: The key a placeholder is assigned to: `PASSWORD: "${X:-v}"`.
_ASSIGNED_KEY_RE = re.compile(
    r"""([\w.-]{1,80})["']?[ \t]*[:=][ \t]*(?:![\w!]{0,20}[ \t]+)?["']?$"""
)


#: Jinja `key: "{{ lookup(...) | default('v') }}"`: the fallback of a secret key.
_JINJA_DEFAULT_RE = re.compile(
    r"""\|[ \t]{0,8}default\([ \t]{0,8}(?P<q>\\?["'])(?P<value>[^"'\\\n]{6,1023})(?P=q)"""
)
_JINJA_KEY_RE = re.compile(
    r"""[ \t]{0,80}(?:-[ \t]{1,8})?["']?([\w.-]{1,80})["']?[ \t]{0,8}[:=][ \t]{0,8}["']?\{\{"""
)


def _default_spans(text: str) -> list[tuple[str, int, int]]:
    """A literal default of a placeholder that is secret by its own name or its key's."""
    out = []
    for m in _DEFAULT_RE.finditer(text) if "${" in text else ():
        head = text[max(0, m.start() - 100) : m.start()].rpartition("\n")[2]
        key = _ASSIGNED_KEY_RE.search(head)
        if (
            not _CLI_NAME_NOT_SECRET_RE.search(m["name"])
            and (_secret_name(m["name"]) or (key is not None and _secret_name(key[1])))
        ) and (
            _json_secret_value_ok(m["value"])
            and (
                _UUID_RE.fullmatch(m["value"])
                or _is_passphrase(m["value"], False)
                or not _NAME_ITEM_RE.fullmatch(m["value"])
            )
        ):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    for m in _JINJA_DEFAULT_RE.finditer(text) if "default(" in text else ():
        key = _JINJA_KEY_RE.match(text, _line_start(text, m.start()), m.start())
        if key and _secret_name(key[1]) and _json_secret_value_ok(m["value"]):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    return out


#: YAML node properties (anchor, tag) before a value; `[ \t]*` eats the gap after each.
_YAML_PROPS = r"(?:(?:&[^\s\[\]{},]++|!<[^>\n]*+>|![^\s\[\]{},<]*+)(?:[ \t]++|(?=\r?$)))*+"
_YAML_PROPS_RE = re.compile(_YAML_PROPS)
_YAML_KEY_RE = re.compile(
    r"""(?P<lead>[ \t]*+(?:-[ \t]++)?)(?P<q>["']?)(?P<key>[\w./-]{1,120}+)(?P=q)[ \t]*+:(?=[ \t\r]|$)[ \t]*+"""
)
#: CloudFormation intrinsics: what follows names something else.
_YAML_REF_TAG_RE = re.compile(r"!(?:Ref|GetAtt|Sub|ImportValue|FindInMap|Join|Select)\b")
#: Children of a secret-named mapping that describe the secret instead of holding it.
_YAML_META_KEY_RE = re.compile(
    r"(?i)(?:name|key|type|file|path|mountpath|url|uri|endpoint|description|title|label|help"
    r"|version|format|pattern|regex|kind|apiversion|image|ref)$"
)
#: The same by ending: `secretName`, `token_url`, `mountPath`.
_YAML_META_TAIL_RE = re.compile(
    r"(?:[a-z](?:Name|Type|Path|File|Url|Uri|Ref)|[_-](?i:name|type|path|file|url|uri|ref))$"
)
_HEX_COLOUR_RE = re.compile(r"#(?:[0-9a-fA-F]{3}){1,2}(?:[0-9a-fA-F]{2})?")
_YAML_TREE_LINES = 200


def _yaml_meta(key: str) -> bool:
    return bool(_YAML_META_KEY_RE.match(key) or _YAML_META_TAIL_RE.search(key))


def _lines_from(text: str, pos: int) -> Iterable[tuple[int, str]]:
    """(offset, line) from the line start `pos` on, `_YAML_TREE_LINES` at most."""
    for _ in range(_YAML_TREE_LINES):
        if pos >= len(text):
            return
        nl = text.find("\n", pos)
        nl = len(text) if nl < 0 else nl
        yield pos, text[pos:nl].rstrip("\r")
        pos = nl + 1


def _scalar_span(line: str, at: int, *, item: bool = False) -> tuple[int, int] | None:
    """The span in `line` of the one-token scalar at `at`, when it reads as a secret."""
    rest = line[at:].rstrip(" \t\r,")
    if rest[:1] in ('"', "'"):
        end = rest.find(rest[0], 1)
        if end < 0 or rest[end + 1 :].lstrip()[:1] not in ("", "#", "}", "]"):
            return None
        a, value = at + 1, rest[1:end]
    else:
        value = rest.split(" #", 1)[0].rstrip(" \t,")
        a = at
        if value[:1] in ("#", "[", "&", "*", "!", "|", ">", "-") or _CALL_VALUE_RE.fullmatch(value):
            return None
    if (
        value[:1] in ("$", "%", "{", "<", "/", "~", ".")
        or any(c.isspace() for c in value)
        or "://" in value
        or _DOTTED_PATH_RE.fullmatch(value)
        or _camel_label(value)
        or _HEX_COLOUR_RE.fullmatch(value)
        or (item and _NAME_ITEM_RE.fullmatch(value))
        or not value
        or not _json_secret_value_ok(value)
    ):
        return None
    return a, a + len(value)


def _flow_spans(line: str, at: int) -> list[tuple[int, int]]:
    """Secret-shaped values (not keys) of the `{...}` or `[...]` opening at `line[at]`."""
    out: list[tuple[int, int]] = []
    depth, key = 0, ""
    tokens = list(_FLOW_TOKEN_RE.finditer(line, at))
    for i, m in enumerate(tokens):
        tok = m.group()
        if tok in ("{", "[", "}", "]", ",", ":"):
            depth += (tok in "{[") - (tok in "}]")
            if tok != ":":
                key = ""
            if depth <= 0:
                break
        elif i + 1 < len(tokens) and tokens[i + 1].group() == ":":
            key = tok.strip("\"'")
        elif not _yaml_meta(key):
            start = _YAML_PROPS_RE.match(line, m.start(), m.end())
            item = not key  # a list entry
            if start and start.end() == m.start() and (span := _scalar_span(tok, 0, item=item)):
                out.append((m.start() + span[0], m.start() + span[1]))
    return out


def _yaml_subtree_spans(
    text: str, pos: int, column: int, quoted_only: bool
) -> list[tuple[int, int]]:
    """Every secret-shaped scalar indented under the key at `column`, from line `pos` on."""
    out: list[tuple[int, int]] = []
    skipped = None  # the indent of a metadata key: what it holds describes the secret
    for off, line in _lines_from(text, pos):
        body = line.lstrip(" \t")
        if not body or body.startswith("#"):
            continue
        indent = len(line) - len(body)
        if skipped is not None and indent > skipped:
            continue
        skipped = None
        if indent < column or (indent == column and not body.startswith("- ")):
            break
        at = indent
        item = body.startswith("- ")
        if item:
            at += len(body) - len(body[1:].lstrip(" \t"))
        if k := _YAML_KEY_RE.match(line, at):
            if _yaml_meta(k["key"]):
                skipped = k.start("key")
                continue
            at, item = k.end(), False
        if _YAML_REF_TAG_RE.match(line, at):
            continue
        props = _YAML_PROPS_RE.match(line, at)
        at = props.end() if props else at
        if quoted_only and not (
            line[at : at + 1] in ('"', "'") and _has_digit_and_letter(line[at:])
        ):
            continue  # code or JSON: `"class": "_StoreAction"` is no credential
        if line[at : at + 1] in ("{", "["):
            out += [(off + a, off + b) for a, b in _flow_spans(line, at)]
        elif span := _scalar_span(line, at, item=item):
            out.append((off + span[0], off + span[1]))
    return out


def _entry_value_spans(
    text: str, start: int, column: int, dashed: bool, own: str
) -> list[tuple[int, int]]:
    """The `value:` beside a secret `name:` in the same list item, before or after it.
    `own`: that line's key; a second one at `column` starts another entry."""
    out: list[tuple[int, int]] = []

    def take(off: int, line: str) -> None:
        k = _YAML_KEY_RE.match(line)
        if not k or len(k["lead"]) != column or k["key"].lower() not in ("value", "parametervalue"):
            return
        if _YAML_REF_TAG_RE.match(line, k.end()):
            return
        props = _YAML_PROPS_RE.match(line, k.end())
        at = props.end() if props else k.end()
        if line[at:].strip() and not line[at:].startswith("#"):
            if span := _scalar_span(line, at):
                out.append((off + span[0], off + span[1]))
        else:
            out.extend(_yaml_subtree_spans(text, off + len(line) + 1, column, False))

    def inside(line: str) -> bool:
        k = _YAML_KEY_RE.match(line)
        if k and len(k["lead"]) == column and k["key"].lower() == own and "-" not in k["lead"]:
            return False
        body = line.lstrip(" \t")
        return not body or body.startswith("#") or len(line) - len(body) >= column

    nl = text.find("\n", start)
    for off, line in _lines_from(text, nl + 1 if nl >= 0 else len(text)):
        if not inside(line):
            break
        take(off, line)
    pos = start
    for _ in range(0 if dashed else _YAML_TREE_LINES):
        if pos <= 0:
            break
        prev = text.rfind("\n", 0, pos - 1) + 1
        line = text[prev : pos - 1].rstrip("\r")
        pos = prev
        k = _YAML_KEY_RE.match(line)
        opens = k is not None and len(k["lead"]) == column and "-" in k["lead"]
        if not (opens or inside(line)):
            break
        take(prev, line)
        if opens:
            break
    return out


def _yaml_spans(text: str, windows: list[tuple[int, int, int]]) -> list[tuple[str, int, int]]:
    """Structural YAML (and JSON laid out as it): everything under a secret-named key, a
    value behind anchors or tags, and `name:`/`value:` entry pairs."""
    spans: list[tuple[int, int]] = []
    for start, end, _ in windows:
        line = text[start:end].rstrip("\r")
        m = _YAML_KEY_RE.match(line)
        if not m:
            continue
        column, key = len(m["lead"]), m["key"]
        at = m.end()
        if key.lower() in ("name", "key", "parameterkey"):
            props = _YAML_PROPS_RE.match(line, at)
            name = line[props.end() if props else at :].split(" #")[0].strip(" \t,\"'")
            name = name.rpartition("/")[2]
            if (
                re.fullmatch(r"[\w.-]+", name)
                and _ENTRY_NAME_RE.search(name)
                and not _CLI_NAME_NOT_SECRET_RE.search(name)
            ):
                spans += _entry_value_spans(text, start, column, "-" in m["lead"], key.lower())
        if "/" in key or not _secret_name(key) or _YAML_REF_TAG_RE.match(line, at):
            continue
        props = _YAML_PROPS_RE.match(line, at)
        value_at = props.end() if props else at
        rest = line[value_at:]
        after = start + len(line)
        after = text.find("\n", after) + 1 or len(text)
        if not rest or rest.startswith("#"):
            spans += _yaml_subtree_spans(text, after, column, False)
        elif rest[0] in "{[":
            spans += [(start + a, start + b) for a, b in _flow_spans(line, value_at)]
            if rest.rstrip() in ("{", "["):  # spread over lines, maybe code: literals only
                spans += _yaml_subtree_spans(text, after, column, True)
        elif value_at > at and (span := _scalar_span(line, value_at)):
            spans.append((start + span[0], start + span[1]))
    return [("CREDENTIAL_ASSIGNMENT", a, b) for a, b in spans]


_XML_ELEMENT_RE = re.compile(
    r"""<[A-Za-z][\w:.-]{0,60}+[ \t\r\n](?:[^<>"']++|"[^"<\n]{0,1024}"|'[^'<\n]{0,1024}'){0,100}+>"""
)
_XML_ATTR_RE = re.compile(
    r"""(?<![\w.-])(?P<attr>(?:android:)?(?:name|key|value))[ \t\r\n]{0,8}=[ \t\r\n]{0,8}"""
    r"""(?P<q>["'])(?P<value>(?:(?!(?P=q))[^<\n]){0,1024}+)(?P=q)""",
    re.IGNORECASE,
)


def _xml_attr_spans(text: str) -> list[tuple[str, int, int]]:
    """The `value` attribute of an element whose `name`/`key` attribute names a secret
    (phpunit `<env>`, .NET `<add>`, Maven `<property>`), in either order."""
    out = []
    for element in _XML_ELEMENT_RE.finditer(text) if "value" in text.lower() else ():
        secret, values = False, []
        for a in _XML_ATTR_RE.finditer(text, element.start(), element.end()):
            if a["attr"].lower().endswith("value"):
                values.append(a)
            else:
                secret = secret or _secret_var(a["value"])
        for a in values if secret else ():
            v = a["value"]
            if len(v) >= 6 and not any(c.isspace() for c in v) and _cli_value_ok(v):
                out.append(("CREDENTIAL_ASSIGNMENT", *a.span("value")))
    return out


#: `password, user = "X", "bob"`, `(user, password) = (...)`, `const [token, id] = [...]`.
_TUPLE_RE = re.compile(
    r"(?m)^[ \t]*+(?:(?:const|let|var|val)[ \t]++)?[(\[]?[ \t]*(?P<names>\$?[A-Za-z_][\w.]{0,60}+"
    r"(?:[ \t]*,[ \t]*\$?[A-Za-z_][\w.]{0,60}+){1,7})[ \t]*[)\]]?[ \t]*:?=(?!=)[ \t]*[(\[]?[ \t]*"
)
_TUPLE_ITEM_RE = re.compile(
    r"""[rRbBuUfF]{0,2}(?:"(?P<d>(?:\\.|[^"\\\n])*)"|'(?P<s>(?:\\.|[^'\\\n])*)')|[^,\n"'()\[\];#]++"""
)
_COMMA_RE = re.compile(r"[ \t]*,[ \t]*")


def _tuple_spans(text: str) -> list[tuple[str, int, int]]:
    """Literals assigned by position to secret names in a tuple assignment."""
    out = []
    for m in _TUPLE_RE.finditer(text) if _gate_open(_TUPLE_RE, text) else ():
        pos = m.end()
        for name in m["names"].split(","):
            item = _TUPLE_ITEM_RE.match(text, pos)
            if not item:
                break
            group = item.lastgroup
            if group and _secret_name(name.strip(" \t$")) and item[group]:
                if _cli_value_ok(item[group]):
                    out.append(("CREDENTIAL_ASSIGNMENT", *item.span(group)))
            comma = _COMMA_RE.match(text, item.end())
            if not comma:
                break
            pos = comma.end()
    return out


_DEFINE_RE = re.compile(
    r"""(?m)^[ \t]*#[ \t]*define[ \t]+(?P<name>[A-Za-z_]\w{0,80})[ \t]+"""
    r"""(?:(?:u8|[LuU])?"(?P<quoted>(?:\\.|[^"\\\n])*)"|(?P<bare>[^\s"'()]++))(?=[ \t\r]*$|[ \t]*/[/*])"""
)


#: Secret words only a `#define` needs: `_SECRET_NAME_RE` lacks them. `_AUTH` only as the ending.
_DEFINE_NAME_RE = re.compile(r"(?i)(?<![a-z])(?:psk|salt|pepper)(?![a-z])|_auth$")


def _define_spans(text: str) -> list[tuple[str, int, int]]:
    """C/C++/Arduino `#define NAME value` is an assignment."""
    out = []
    for m in _DEFINE_RE.finditer(text) if "define" in text else ():
        group = "quoted" if m["quoted"] is not None else "bare"
        value = m[group]
        name = m["name"]
        named = _secret_name(name) or bool(
            _DEFINE_NAME_RE.search(name) and not _CLI_NAME_NOT_SECRET_RE.search(name)
        )
        if not value or not named or not _cli_value_ok(value):
            continue
        # Unquoted: not a number, another constant or a type (`int32_t`).
        if group == "bare" and (
            _REFERENCE_OR_HEX_RE.match(value)
            or _NAME_ITEM_RE.fullmatch(value)
            or (value.isidentifier() and (value.endswith("_t") or not _mixed_classes(value)))
        ):
            continue
        out.append(("CREDENTIAL_ASSIGNMENT", *m.span(group)))
    return out


_HCL_BLOCK_RE = re.compile(
    r"""(?m)^(?P<indent>[ \t]*)(?:resource|data)[ \t]+"(?P<type>[\w-]+)"[ \t]+"(?P<name>[\w-]+)"[ \t]*\{"""
)
_HCL_SECRET_BLOCK_RE = re.compile(r"(?i)secret|password|ssm_parameter|credential|token")
_HCL_SECRET_ATTR_RE = re.compile(
    r"""(?m)^[ \t]*(?:value|plaintext_value|secret_string|secret_data|password)[ \t]*=[ \t]*"""
    r""""(?P<value>(?:\\.|[^"\\\n])*)\""""
)


#: A `kubernetes_secret` map's opening, a string (a key when `=`/`:` follows), a comment, a brace.
_HCL_MAP_TOKEN_RE = re.compile(
    r"""(?m)(?P<open>^[ \t]*(?:data|string_data|binary_data)[ \t]*=[ \t]*(?:\{|[a-z]{1,40}\())"""
    r"""|(?<!\\)"(?P<value>(?:\\.|[^"\\\n])*)"(?P<key>[ \t]*[=:](?!=))?"""
    r"""|\#[^\n]*|//[^\n]*|(?P<brace>[{}])|(?P<paren>[()])"""
)


def _hcl_map_spans(text: str, start: int, end: int) -> list[tuple[str, int, int]]:
    """Every literal value in a `data`/`string_data`/`binary_data` map: all of them are secrets."""
    out: list[tuple[str, int, int]] = []
    depth = calls = 0  # braces of the map; parentheses of a `merge(`/`tomap(` around it
    for t in _HCL_MAP_TOKEN_RE.finditer(text, start, end):
        if t["open"]:
            if t["open"].endswith("("):
                calls += 1
            else:
                depth += 1
        elif (depth or calls) and t["brace"]:
            depth = max(depth + (1 if t["brace"] == "{" else -1), 0)
        elif calls and t["paren"]:
            calls += 1 if t["paren"] == "(" else -1
        elif depth and not t["key"] and t["value"] and not t["value"].startswith("${"):
            out.append(("CREDENTIAL_ASSIGNMENT", *t.span("value")))
    return out


def _hcl_spans(text: str) -> list[tuple[str, int, int]]:
    """A secret-holding Terraform block's value attributes, whatever lies between."""
    heads = list(_HCL_BLOCK_RE.finditer(text)) if _gate_open(_HCL_BLOCK_RE, text) else []
    out: list[tuple[str, int, int]] = []
    for i, m in enumerate(heads):
        if not _HCL_SECRET_BLOCK_RE.search(f"{m['type']} {m['name']}"):
            continue
        limit = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        end = text.find(f"\n{m['indent']}}}", m.end(), limit)
        end = limit if end < 0 else end
        if m["type"].startswith("kubernetes_secret"):
            out += _hcl_map_spans(text, m.end(), end)
        for a in _HCL_SECRET_ATTR_RE.finditer(text, m.end(), end):
            if a["value"] and _cli_value_ok(a["value"]):
                out.append(("CREDENTIAL_ASSIGNMENT", *a.span("value")))
    return out


_JWT_CALL_RE = re.compile(r"(?i)\b(?:jwt|jsonwebtoken)\.(?:sign|verify|encode|decode)[ \t]*\(")
_JWT_TOKEN_RE = re.compile(rf"{_CONTEXT_STRING_RE.pattern}|[\[\](){{}},]")
_JWT_REACH = 2000


#: A string (kept) or a comment (blanked): an apostrophe in a comment opens no string.
_JWT_COMMENT_RE = re.compile(
    rf"(?P<keep>{_CONTEXT_STRING_RE.pattern.replace('?P<d>', '?:').replace('?P<s>', '?:').replace('?P<b>', '?:')})"
    r"|//[^\n]*+|/\*(?:[^*]++|\*(?!/))*+(?:\*/)?|\#[^\n]*+"
)
_JWT_KEY_KEYWORD_RE = re.compile(r"\s*+key\s*+=(?!=)")


def _call_arguments(text: str, start: int) -> list[tuple[int, int]]:
    """The argument spans of the call whose `(` ends at `start`, as far as they close."""
    depth, first = 0, start
    args: list[tuple[int, int]] = []
    for m in _JWT_TOKEN_RE.finditer(text, start, start + _JWT_REACH):
        c = m[0]
        if c in ("(", "[", "{"):
            depth += 1
            if depth > 16:  # also keeps `jwt.sign(jwt.sign(...` linear
                break
        elif c in (")", "]", "}") and depth:
            depth -= 1
        elif c in (",", ")") and not depth:
            args.append((first, m.start()))
            if c == ")" or len(args) > 8:
                break
            first = m.end()
    return args


def _jwt_spans(text: str) -> list[tuple[str, int, int]]:
    """A literal signing secret (second argument, or `key=`), however the payload is written."""
    folded = _fold(text)
    named = "jwt" in folded or "jsonwebtoken" in folded
    calls = [call.end() for call in _JWT_CALL_RE.finditer(text)] if named else []
    views = [text]
    # Blanked copy, offsets kept. The text itself is read too: `//` is division in Python.
    if calls and ("//" in text or "/*" in text or "#" in text):
        views.append(_JWT_COMMENT_RE.sub(lambda m: m["keep"] or " " * len(m[0]), text))
    out: set[tuple[str, int, int]] = set()
    for view in views:
        for start in calls:
            if view[start - 1] != "(":
                continue  # the call itself sits in a comment: the raw text reads it
            for i, span in enumerate(_call_arguments(view, start)):
                keyword = _JWT_KEY_KEYWORD_RE.match(view, *span)
                if not keyword and i != 1:
                    continue
                at = keyword.end() if keyword else span[0]
                arg = view[at : span[1]]
                at += len(arg) - len(arg.lstrip())
                m = _CONTEXT_STRING_RE.match(view, at + (view[at : at + 1] in ("b", "r")), span[1])
                if not m or view[m.end() : span[1]].strip() or m.lastgroup is None:
                    continue
                value = m[m.lastgroup]
                if (
                    len(value) >= 4
                    and not value.startswith(("$", "%", "<"))
                    and "${" not in value
                    and not _JSON_PLACEHOLDER_RE.match(value)
                    and not re.fullmatch(r"(?i)(?:hs|rs|es|ps)\d{3}|utf-?8|base64", value)
                ):
                    out.add(("CREDENTIAL_ASSIGNMENT", *m.span(m.lastgroup)))
    return sorted(out)


#: A literal argument, maybe named (`key: "X"`) or wrapped (`[]byte("X")`, `b"X".encode()`).
_ARG_HEAD_RE = re.compile(
    r"""\s*+(?:\w{1,40}\s*+(?:=(?![=>])|:(?!:))\s*+)?"""
    r"""(?:(?:\[\]byte|Buffer\.from|String::from|Encoding\.\w{1,12}\.GetBytes)\(\s*+)?"""
    r"""(?:[rRbBuU@]{1,2}(?=["']))?"""
)
_ARG_TAIL_RE = re.compile(
    r"""\s*+(?:\)\s*+)?(?:\.(?:encode|getBytes|toCharArray|as_bytes|to_string|into)"""
    r"""\([^()\n]{0,40}\)\s*+)?"""
)
_PASSWORD_WORD_RE = re.compile(r"(?i)passw(?:or)?d|passphrase|pwd")
#: A selector for the field beside the password one: `#forgot-password-email`.
_OTHER_FIELD_RE = re.compile(r"(?i)e-?mail|user|hint|search")
#: The selector call a `.fill(`/`.type(` hangs off: `locator('#password').clear()`.
_PASSWORD_RECEIVER_RE = re.compile(
    r"""(?i)(["'`])(?:(?!\1)[^\n]){0,120}?(?:passw(?:or)?d|pwd)(?:(?!\1)[^\n]){0,60}\1"""
    r"""[\s\])}]{0,6}\)(?:\s{0,40}\.(?:clear|first|last|focus|click|should)\([^()\n]{0,40}\))"""
    r"""{0,3}\s{0,40}$"""
)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PLACEHOLDER_WORD_RE = re.compile(
    r"(?i)example|change[-_]?me|placeholder|dummy|^your[-_]|x{6}|\*{3}"
)
_ALGORITHM_RE = re.compile(r"(?i)(?:sha|md|hs|rs|es|ps|utf|aes|pbkdf2|argon2)[-_]?\w{0,12}")


def _argument_literal(text: str, span: tuple[int, int]) -> tuple[int, int] | None:
    """The span inside the quotes when the argument is one string literal."""
    head = _ARG_HEAD_RE.match(text, *span)
    m = _CONTEXT_STRING_RE.match(text, head.end() if head else span[0], span[1])
    if not m or m.lastgroup is None or not _ARG_TAIL_RE.fullmatch(text, m.end(), span[1]):
        return None
    return m.span(m.lastgroup)


def _typed_into_password(text: str, start: int, args: list[tuple[int, int]]) -> int | None:
    """Which argument of a `.fill(`/`.type(` is typed into a password field."""
    selector = _argument_literal(text, args[0])
    if selector and len(args) > 1:
        name = text[slice(*selector)]
        if _PASSWORD_WORD_RE.search(name) and not _OTHER_FIELD_RE.search(name):
            return 1
    before = text[max(0, start - 200) : text.rfind(".", 0, start)]
    receiver = _PASSWORD_RECEIVER_RE.search(before)
    return 0 if receiver and not _OTHER_FIELD_RE.search(receiver[0]) else None


def _django_password(text: str, _start: int, args: list[tuple[int, int]]) -> int | None:
    """`create_user(name, email, password)`: only when the second one reads as an email."""
    if len(args) < 3:
        return None
    email = text[slice(*args[1])].strip()
    return 2 if "@" in email or email in ('""', "''", "None") else None


def _secure_parameter(text: str, _start: int, args: list[tuple[int, int]]) -> int | None:
    """The `value:` of a Ruby `put_parameter(..., type: "SecureString")`."""
    parts = [text[a:b].strip() for a, b in args]
    if not any(re.match(r"""type:\s*["':]SecureString""", part) for part in parts):
        return None
    return next((i for i, part in enumerate(parts) if part.startswith("value:")), None)


_Picker = Callable[[str, int, list[tuple[int, int]]], "int | None"]

#: Calls that take a secret by position: a needle, the callee, and which argument it is
#: (an index, -1 for the last, or a function of the arguments).
_POSITIONAL_SECRETS: tuple[tuple[tuple[str, ...], re.Pattern[str], int | _Picker], ...] = tuple(
    (needles, re.compile(callee + r"[ \t]{0,8}\("), which)
    for needles, callee, which in (
        # UI tests typing into a password field.
        (("pass", "pwd"), r"\.(?:fill|type|setValue|send_keys|sendKeys)", _typed_into_password),
        # Password hashing and verifying. A bare `hashlib.sha256(x)` is none of these.
        (("bcrypt",), r"(?i:\bbcrypt)\.(?:hash|hashSync|hashpw|checkpw|compare|compareSync)", 0),
        (("comparehashandpassword",), r"\bCompareHashAndPassword", 1),
        (("password_",), r"\b(?:password_hash|password_verify)", 0),
        (("argon2",), r"\bargon2\.hash", 0),
        (("argon2",), r"\bargon2\.verify", 1),
        (("argon2",), r"\bargon2\.(?:IDKey|Key)", 0),
        (("scrypt",), r"(?:\bhashlib\.scrypt|\bscrypt(?:Sync)?|\bscrypt\.Key)", 0),
        (("pbkdf2",), r"(?:\bpbkdf2(?:Sync)?|\bpbkdf2\.Key)", 0),
        (("pbkdf2",), r"\b(?:pbkdf2_hmac|hash_pbkdf2)", 1),
        (("password",), r"\b(?:make_password|check_password|set_password|verify_password)", 0),
        (("password",), r"\bgenerate_password_hash", 0),
        (("check_password_hash",), r"\bcheck_password_hash", 1),
        (("pwd_context",), r"\bpwd_context\.(?:hash|verify)", 0),
        (("passwordencoder",), r"(?i:\bpasswordEncoder)\.(?:encode|matches)", 0),
        # HMAC keys.
        (("hmac.new",), r"\bhmac\.New", 1),
        (("hmac.digest",), r"\bhmac\.digest", 0),
        (("hash_hmac",), r"\bhash_hmac", 2),
        (("hmac",), r"\bHMAC\.(?:hex|base64)?digest", 1),
        (("hmacsha",), r"\bHMACSHA(?:1|256|384|512)", 0),
        (("new_from_slice",), r"\bnew_from_slice", 0),
        # Account and bind credentials.
        (("login", "log_in"), r"(?<![\w.$])(?:login|log_in)", 1),
        (("create_",), r"\bcreate_(?:super)?user", _django_password),
        (("withemailandpassword",), r"\b(?:signIn|createUser)WithEmailAndPassword", -1),
        (("authenticate",), r"\bauthenticate(?=[ \t]{0,8}\([^(),\n]{0,80}[\"'],)", 1),
        (("simple_bind",), r"\bsimple_bind(?:_s)?", 1),
        (("ldap_bind",), r"\bldap_bind", 2),
        (("put_parameter",), r"\bput_parameter", _secure_parameter),
        # Cookie signing, Twilio's auth token, Ruby's `Net::SMTP.start(host, port, helo, user, x)`.
        (("cookieparser",), r"\bcookieParser", 0),
        (("twilio",), r"(?<![\w.])twilio", 1),
        (("smtp.start",), r"\bSMTP\.start", 4),
    )
)
#: Capybara, which needs no parentheses.
_FILL_IN_RE = re.compile(
    r"""\bfill_in[ \t(]{1,8}(["'])[^"'\n]{0,80}?(?i:passw(?:or)?d|pwd)[^"'\n]{0,40}\1"""
    r"""\s{0,8},\s{0,8}with:\s{0,8}(["'])(?P<value>[^"'\n]{6,256})\2"""
)


def _positional_value_ok(value: str) -> bool:
    """A literal secret, not a variable, template, algorithm name, email or `{enter}` key."""
    return (
        len(value) >= 6
        and value[0] not in "$%<{"
        and not any(n in value for n in ("${", "#{", "{{"))
        and not _EMAIL_RE.fullmatch(value)
        and not _ALGORITHM_RE.fullmatch(value)
        and not _PLACEHOLDER_WORD_RE.search(value)
        and _json_secret_value_ok(value)
    )


def _positional_spans(text: str, folded: str) -> list[tuple[str, int, int]]:
    """Literals passed by position to a call whose name or neighbour says they are secret."""
    found = [m.span("value") for m in _FILL_IN_RE.finditer(text)] if "fill_in" in folded else []
    for needles, callee, which in _POSITIONAL_SECRETS:
        if not any(n in folded for n in needles):
            continue
        for call in callee.finditer(text):
            args = _call_arguments(text, call.end())
            if not args:
                continue
            i = which if isinstance(which, int) else which(text, call.end(), args)
            if i is not None and i < len(args) and (span := _argument_literal(text, args[i])):
                found.append(span)
    return [("CREDENTIAL_ASSIGNMENT", a, b) for a, b in found if _positional_value_ok(text[a:b])]


#: A shell command with its `\` or PowerShell backtick continuation lines.
_COMMAND_RE = re.compile(r"(?m)^(?:[^\n]*[\\`]\r?\n){0,30}[^\n]*")
_SECRET_VERB_RE = re.compile(
    r"(?i)\b(?:secrets?|keyvault|secretsmanager)\b|\bvault[ \t]+(?:kv|write)\b"
)
#: A command whose `name=value` words are the secrets it stores.
_SECRET_PAIRS_RE = re.compile(
    r"\bvault[ \t]+(?:kv[ \t]+(?:put|patch)|write)\b|\bsecrets[ \t]+set\b"
)
_WORD = r"""(?:"(?P<dq>(?:\\.|[^"\\\n])*)"|'(?P<sq>[^'\n]*)'|(?P<bare>[^\s"'`|;&<>]++))"""
_SECRET_VALUE_FLAG_RE = re.compile(
    r"""(?<![\w-])--(?:value|secret-string|from-literal(?:[ \t]*=[ \t]*|[ \t]+)["']?[\w.-]+)"""
    r"""(?:[ \t]*=[ \t]*|[ \t]+|(?<=[\w.-])=)""" + _WORD
)
_VAULT_PAIR_RE = re.compile(r"""(?<![\w.=-])(?!-)["']?[\w.-]+=""" + _WORD)
_CONFIG_SET_RE = re.compile(
    r"""(?i)\bconfig[ \t]+set[ \t]+(?:-{1,2}[\w-]+[ \t]+){0,4}["']?"""
    r"""(?P<name>[^\s"'=]{0,120}?(?:auth|token|password)[^\s"'=]{0,40})["']?[ \t]+""" + _WORD
)


def _word_span(m: re.Match[str]) -> list[tuple[str, int, int]]:
    """The finding for a `_WORD` value that is a literal, not a variable or a file."""
    group = next((g for g in ("dq", "sq", "bare") if m[g] is not None), "bare")
    value = m[group]
    if not value or value[0] in "@<-" or value.startswith("{{") or not _cli_value_ok(value):
        return []
    return [("CREDENTIAL_ASSIGNMENT", *m.span(group))]


def _command_spans(text: str, folded: str) -> list[tuple[str, int, int]]:
    """Values handed to a secret manager's command (`az keyvault secret set --value X`,
    `vault kv put p k=v`) and `npm config set <...authToken> X`."""
    out: list[tuple[str, int, int]] = []
    if not (
        any(n in folded for n in ("secret", "vault", "put-parameter"))
        or _gate_open(_CONFIG_SET_RE, folded)
    ):
        return out
    for command in _COMMAND_RE.finditer(text):
        a, b = command.span()
        for m in _CONFIG_SET_RE.finditer(text, a, b):
            if not (
                _CLI_NAME_NOT_SECRET_RE.search(m["name"]) or _NOT_SECRET_FLAG_RE.search(m["name"])
            ):
                out += _word_span(m)
        secure_parameter = (  # SSM stores it encrypted: the value is a secret
            text.find("put-parameter", a, b) >= 0 and text.find("SecureString", a, b) >= 0
        )
        if not (secure_parameter or _SECRET_VERB_RE.search(text, a, b)):
            continue
        for m in _SECRET_VALUE_FLAG_RE.finditer(text, a, b):
            out += _word_span(m)
        if put := _SECRET_PAIRS_RE.search(text, a, b):
            for m in _VAULT_PAIR_RE.finditer(text, put.end(), b):
                out += _word_span(m)
    return out


# --- Review round 13 (S2, S4-S9): secrets in source syntax that no `name = "x"` rule reads.
_LIT = r"""(?P<q>["'])(?P<value>(?:(?!(?P=q))[^\n]){6,512})(?P=q)"""
#: `"password" to "x"` (Kotlin), `"password" -> "x"` (Scala): only after a quoted key.
_PAIR_RE = re.compile(
    r"""(?P<kq>["'])(?P<name>[\w.-]{1,80})(?P=kq)(?:\s{1,40}to\s{1,40}|[ \t]*[-=]>\s{0,40})"""
    + _LIT
)
#: Ruby's `:signing_key => "x"`.
_SYMBOL_PAIR_RE = re.compile(r""":(?P<name>\w{1,80})[ \t]*=>[ \t]*""" + _LIT)
#: A call without parentheses at the start of its line: `config.password "x"`,
#: `client:set_password "x"`, `Set-ApiKey -Value "x"`, `login "admin", "x"`.
_PARENLESS_RE = re.compile(
    r"""(?m)^[ \t]*+@?(?:[A-Za-z_]\w{0,40}(?:\.|::?)){0,4}+(?P<name>[A-Za-z_][\w-]{0,60}+)"""
    r"""[ \t]++(?:-Value[ \t]+)?(?P<first>(?:"[^"'\n]{0,80}"|'[^"'\n]{0,80}')[ \t]*,?[ \t]*)?"""
    + _LIT
    + r"""[ \t]*(?:;|#|\r?$)"""
)
_LOGIN_VERBS = frozenset({"login", "log_in", "basic_auth"})
#: Ruby's one-line getter: `def password; "x"; end`.
_ONE_LINE_DEF_RE = re.compile(r"""\bdef[ \t]+(?P<name>\w{1,60})[ \t]*;[ \t]*""" + _LIT)
#: Comparisons and assertions: `x shouldBe "v"`, `$password -ne "v"`.
_COMPARE_RE = re.compile(
    r"""(?<![\w.])(?P<name>[A-Za-z_][\w.]{0,80})["'})\]]{0,3}[ \t]+"""
    r"""(?:-c?(?:eq|ne)|shouldBe|shouldEqual|should[ \t]+(?:be|equal))(?![\w=])[ \t]*\(?[ \t]*"""
    + _LIT
)
#: `[ "$PASSWORD" = "v" ]`, `test "$SECRET" != "v"`.
_SHELL_TEST_RE = re.compile(
    r"""(?:\[\[?|\btest)[ \t]+"?\$\{?(?P<name>\w{1,80})\}?"?[ \t]+(?:==?|!=)[ \t]+""" + _LIT
)
#: Ruby `assert_equal "v", cfg.password`.
_ASSERT_EQUAL_RE = re.compile(
    r"""\b(?:assert_equal|assert_not_equal|refute_equal)[ \t]+"""
    + _LIT
    + r"""[ \t]*,[ \t]*(?P<name>@?[\w.]{1,80}(?:\[[^\]\n]{0,40}\])?)"""
)
_CASE_WHEN_RE = re.compile(
    r"""\bcase[ \t]+(?P<name>[\w.@]{1,80})(?:[ \t]*\r?\n[ \t]*|[ \t]+)when[ \t]+""" + _LIT
)
#: `[ "v" = "$PASSWORD" ]`: the literal first.
_REVERSED_TEST_RE = re.compile(
    r"""(?:\[\[?|\btest)[ \t]+""" + _LIT + r"""[ \t]+(?:==?|!=)[ \t]+"?\$\{?(?P<name>\w{1,80})"""
)
#: `password to "x"` opening a line or an argument (Kotlin).
_BARE_PAIR_RE = re.compile(
    r"""(?m)(?:^|[(,{])[ \t]*(?P<name>[A-Za-z_]\w{0,60})[ \t]+to\s{1,40}""" + _LIT
)
#: An annotation or attribute and the declaration it sits on.
_ANNOTATION_RE = re.compile(
    r"""(?m)^[ \t]*+(?:@|#?\[)(?P<ann>[\w.\\]{1,60}+)\((?P<args>[^\n]{0,300}?)\)\]?[ \t]*"""
    r"""(?:\r?\n[ \t]*(?:(?:@|#?\[)[^\n]{0,200}\r?\n[ \t]*){0,3})?(?P<decl>[^\n;={]{0,160})"""
)
_VALUE_ANNOTATION_RE = re.compile(r"(?i)(?:[\w.]*\.)?(?:default)?value")
_FIRST_ARGUMENT_RE = re.compile(r"""[ \t]*""" + _LIT)
_DEFAULT_ARGUMENT_RE = re.compile(r"""\bdefault(?:Value)?["']?[ \t]*(?:=>|[=:])[ \t]*""" + _LIT)
#: `name: str = \` with the literal on the next line.
_CONTINUED_ASSIGN_RE = re.compile(
    r"""(?m)^(?P<name>[^\n]{0,200}?)(?<![=!<>])=[ \t]*\\\r?\n[ \t]*""" + _LIT
)
#: Rust: a type between the name and `=`: `: &[u8; 18] = *b"x"`.
_TYPED_BYTES_RE = re.compile(
    r"""(?<!\w)(?P<name>\w{1,80})[ \t]*:[ \t]*&?(?:'static[ \t]+)?\[[^\]\n]{0,40}\]"""
    r"""[ \t]*=[ \t]*[*&]?b?""" + _LIT
)
#: Commander: `.option("--password <p>", "description", "v")`.
_COMMANDER_RE = re.compile(
    r"""\.(?:requiredOption|option)\([ \t]*["'](?P<name>[^"'\n]{0,80})["'][ \t]*,\s{0,40}"""
    r"""(?:"[^"\n]{0,200}"|'[^'\n]{0,200}')[ \t]*,\s{0,40}""" + _LIT
)
#: A column default: SQL `DEFAULT 'v'`, `default: 'v'`, `->default('v')`, `server_default=`.
#: Read from each `default` found, so a file without one costs a plain search.
_DEFAULTED_LITERAL_RE = re.compile(
    r"""(?i)default(?P<how>[ \t]+N?|:[ \t]*|(?<=->default)\([ \t]*"""
    r"""|(?<=server_default)[ \t]*=[ \t]*(?:(?:sa\.)?text\()?)""" + _LIT
)


def _defaulted_literals(text: str) -> Iterable[re.Match[str]]:
    for word in re.finditer("(?i:default)", text):
        at = word.start()
        # `default` as its own word, or the end of `server_default`
        if at and text[at - 1].isalnum():
            continue
        if m := _DEFAULTED_LITERAL_RE.match(text, at):
            yield m


#: A literal alone on its line (maybe returned): the body of a getter named on the line above.
_BODY_LITERAL_RE = re.compile(
    # also Kotlin `get() = "x"`, C# `get { return "x"; }` and a wrapped `=> "x";`, ObjC
    # `return @"x";`, Rust `Some("x".into())`
    r"""(?m)^[ \t]*+(?:return[ \t]+|=>[ \t]*|get(?:\(\)[ \t]*=[ \t]*|[ \t]*=>[ \t]*|[ \t]*\{[ \t]*return[ \t]+))?(?:(?:Ok|Some)\()?(?:String::from\()?@?"""
    + _LIT
    + r"""\)?(?:\.(?:to_string|to_owned|into|toString)\(\))?\)?;?(?:[ \t]*\})?[ \t]*\r?$"""
)
_GETTER_HEAD_RE = re.compile(
    r"""(?m)(?:(?:\b(?:def|fn|func|fun|function|get)[ \t]+(?:\([^()\n]{0,60}\)[ \t]*)?"""
    r"""(?:\w{1,40}[.:])?|\b(?=\w{1,60}[ \t]*\())(?P<name>\w{1,60})(?:<[^()\n]{0,80}>)?"""
    r"""(?:[ \t]*\([^()\n]{0,80}\))?(?:[ \t]+(?:const|override|final|noexcept|async|throws|rethrows))*"""
    r"""(?:[ \t]+throws[ \t]+[\w.]{1,60}(?:[ \t]*,[ \t]*[\w.]{1,60}){0,5})?"""
    r"""(?:[ \t]*(?:->|:)[^={;\n]{0,60}|[ \t]+\*?[\w.\[\]]{1,40}(?=[ \t]*\{))?"""
    r"""|\b(?:var|val)[ \t]+(?P<prop>\w{1,60})(?:[ \t]*:[^={;\n]{0,60})?"""
    r"""|\b(?:string|String)\??[ \t]+(?P<field>\w{1,60})"""  # a C# property
    # `getPassword = () => {`, `password: function () {`, Lua `M.password = function()`
    r"""|\b(?P<bound>\w{1,60})[ \t]*[:=][ \t]*(?:async[ \t]+)?(?:function\b[^()\n]{0,60}\([^()\n]{0,80}\)"""
    r"""|\([^()\n]{0,80}\)[ \t]*(?::[^={;\n]{0,60})?=>)"""
    r"""|^[ \t]*[-+][ \t]*\([^()\n]{0,60}\)[ \t]*(?P<objc>\w{1,60}))"""  # ObjC `- (T *)password`
    r"""[ \t]*(?:=>|[{:=])?[ \t]*\r?$"""
)
#: A here-string or heredoc opened after a key, its one-line body on the next line.
_HEREDOC_RE = re.compile(
    r"""(?<![\w.-])(?P<name>[\w.-]{1,80})["'\]]{0,3}[ \t]*[:=][ \t]*"""
    r"""(?:@["']|"{3}|'{3}|(?:\$\([ \t]*cat[ \t]*)?<<[<~-]?["']?\w{1,20}["']?)[ \t]*\r?\n[ \t]*(?P<value>\S{6,512}?)"""
    r"""(?:[ \t]*\r?\n[ \t]*(?:["']@|"{3}|'{3}|\w{1,20}\b)|(?:"{3}|'{3}))"""
)
#: Names the wider vocabulary leaves out, being as often settings: the value must look random.
_EXTRA_NAME = r"(?:(?:aes|crypto|storage|subscription)[-_]?key|passcode|mnemonic|seed[-_]?phrase"
_EXTRA_NAME += r"|pin[-_]?code|otp[-_]?seed)"
_EXTRA_ASSIGNED_RE = re.compile(
    rf"""(?i)(?P<name>{_EXTRA_NAME})s?(?![a-z])["'\]]{{0,3}}[ \t]*(?::[ \t]*[\w\[\]]{{1,30}}[ \t]*)?"""
    r"""(?::=|=>|[=:])[ \t]*""" + _LIT
)
_EXTRA_CALL_RE = re.compile(
    rf"""(?i)\bset[-_]?(?P<name>{_EXTRA_NAME}|passphrase|(?:db|smtp|admin)[-_]?pass|psk|salt|pepper"""
    r"""|account[-_]?key)[ \t]*\([ \t]*""" + _LIT
)
#: Every spelling those names can take, so the two rules run only on a file that has one.
_EXTRA_NEEDLES = (
    "passcode",
    "mnemonic",
    *(
        f"{head}{joint}{tail}"
        for head, tail in (
            *((kind, "key") for kind in ("aes", "crypto", "storage", "subscription")),
            ("seed", "phrase"),
            ("pin", "code"),
            ("otp", "seed"),
        )
        for joint in ("", "_", "-")
    ),
)
_EXTRA_RULES = (
    (_EXTRA_NEEDLES, _EXTRA_ASSIGNED_RE),
    (("set",), _EXTRA_CALL_RE),
)
_SEED_WORDS_RE = re.compile(r"(?:[a-z]{3,8} ){11,23}[a-z]{3,8}")
_RANDOM_HEX_RE = re.compile(r"[0-9a-fA-F]{32,}")
#: A Go import path (`secrets "github.com/Acme/kit"`), not a password.
_IMPORT_PATH_RE = re.compile(r"[\w-]+(?:\.[\w-]+)+/")

#: (needles in the folded text, rule): each rule's `name` group must name a secret.
_NAMED_LITERAL_RULES: tuple[tuple[tuple[str, ...], re.Pattern[str]], ...] = (
    (("->", "=>", " to", "\tto", "\nto"), _PAIR_RE),
    (("-eq", "-ne", "-ceq", "-cne", "should"), _COMPARE_RE),
    (("$",), _SHELL_TEST_RE),
    (("$",), _REVERSED_TEST_RE),
    ((" to",), _BARE_PAIR_RE),
    (("_equal",), _ASSERT_EQUAL_RE),
    (("when",), _CASE_WHEN_RE),
    (("option(",), _COMMANDER_RE),
    (("def ",), _ONE_LINE_DEF_RE),
    (("\\\n", "\\\r\n"), _CONTINUED_ASSIGN_RE),
    (("[",), _TYPED_BYTES_RE),
    (("=>",), _SYMBOL_PAIR_RE),
)


#: rule (or content type) -> a cheaper pattern that every match of the rule holds, opening
#: with a literal or a small set so `re` skips to it: no gate match, no rule match. A gate
#: for a `(?i)` rule reads the folded text. A rule change must be checked against its gate
#: (test_a_gated_rule_is_checked_again_when_it_changes).
_GATES: dict[str | re.Pattern[str], re.Pattern[str]] = {
    key: re.compile(gate)
    for key, gate in (
        ("telegram_bot_token", r":[A-Za-z0-9_-]{35}"),
        ("discord_bot_token", r"\.[A-Za-z\d_-]{6}\."),
        (NAME_VALUE_RE, r"""[,\n]\s*+["']?(?:value|parametervalue)["']?[ \t]*+[:=]"""),
        (_TYPED_BYTES_RE, r"\][ \t]*+="),
        (_BARE_PAIR_RE, r"""to\s{1,40}["']"""),
        (_SHELL_TEST_RE, r"""\$\{?\w++\}?"?[ \t]++[=!]"""),
        (_REVERSED_TEST_RE, r"""=[ \t]++"?\$"""),
        (_COMPARE_RE, r"(?:-c?(?:eq|ne)|should(?:Be|Equal|[ \t]+(?:be|equal)))(?![\w=])"),
        (_CASE_WHEN_RE, r"""when[ \t]++["']"""),
        (_EXTRA_CALL_RE, r"""set[\w-]{1,40}+[ \t]*+\([ \t]*+["']"""),
        (_TUPLE_RE, r",[ \t]*+\$?[A-Za-z_][\w.]*+[ \t]*+[)\]]?[ \t]*+:?=(?!=)"),
        (_HCL_BLOCK_RE, r"""(?:resource|data)[ \t]++\""""),
        (_CONFIG_SET_RE, r"config[ \t]++set[ \t]"),
    )
}


def _gate_open(key: str | re.Pattern[str], source: str) -> bool:
    """False when the rule `key` cannot match `source`: its gate is not in it."""
    gate = _GATES.get(key)
    return gate is None or gate.search(source) is not None


#: A name for the text about a secret (`password_label`, `tokenError`), not the secret.
_ABOUT_SECRET_RE = re.compile(
    r"(?i)(?:label|title|message|msg|error|help|hint|placeholder|selector|column|regex|pattern)s?$"
)


def _syntax_value_ok(value: str) -> bool:
    return _context_value_ok(value) and _IMPORT_PATH_RE.match(value) is None


def _annotation_spans(text: str, folded: str) -> list[tuple[int, int]]:
    """S7: the literal an annotation gives the secret declared under it."""
    found: list[tuple[int, int]] = []
    if "(" not in folded or not ("@" in folded or "[" in folded):
        return found
    for m in _ANNOTATION_RE.finditer(text):
        if not _context_names(m["decl"]):
            continue
        args = m.start("args")
        if _VALUE_ANNOTATION_RE.fullmatch(m["ann"]):
            lit = _FIRST_ARGUMENT_RE.match(m["args"])
        else:
            lit = _DEFAULT_ARGUMENT_RE.search(m["args"])
        if lit and _syntax_value_ok(lit["value"]):
            found.append((args + lit.start("value"), args + lit.end("value")))
    return found


def _extra_spans(text: str, folded: str) -> list[tuple[int, int]]:
    """S9: the names judged only with a random-looking value or a seed phrase."""
    found: list[tuple[int, int]] = []
    for needles, rule in _EXTRA_RULES:
        ready = any(n in folded for n in needles) and _gate_open(rule, folded)
        for m in rule.finditer(text) if ready else ():
            value = m["value"]
            if _SEED_WORDS_RE.fullmatch(value) or (
                _syntax_value_ok(value)
                and (_mixed_classes(value) or _RANDOM_HEX_RE.fullmatch(value))
            ):
                found.append(m.span("value"))
    return found


#: A line between a getter's head and its body: a lone brace (Allman) or a comment.
_SKIPPED_LINE_RE = re.compile(r"[ \t]*(?:\{|//[^\n]*|#[^\n]*|/\*[^\n]*)?[ \t]*\r?")
#: A block a `return` can sit in inside a getter.
_BLOCK_LINE_RE = re.compile(
    r"[ \t]*(?:\}[ \t]*)?(?:(?:if|elif|else|try|except|finally|catch|switch|case|default|when|guard"
    r"|unless|begin|rescue|for|while|with|match|do|loop|lock|using|synchronized|foreach|unsafe|async[ \t]+(?:with|for)"
    r"|by[ \t]+lazy)\b"
    r"|get(?:\(\))?[ \t]*[{=]?[ \t]*\r?$"  # an accessor: the property's name is further up
    r"|\}?[ \t]*\r?$)"
)


#: Ruby `ENV.fetch("P") do`: its block returns the fallback.
_FETCH_DO_RE = re.compile(
    r"[^\n]{0,120}?\.fetch\([^()\n]{0,80}\)[ \t]+do(?:[ \t]+\|\w{0,20}\|)?[ \t]*\r?"
)


def _indent(text: str, at: int) -> int:
    """The blanks that open the line starting at `at`, 200 at most."""
    head = text[at : at + 200]
    return len(head) - len(head.lstrip(" \t"))


def _getter_head(text: str, at: int) -> re.Match[str] | None:
    """The getter head above the line starting at `at`: directly, or past the earlier
    statements and the docstring of its body."""
    body, direct = _indent(text, at), True
    for _ in range(12):
        end = at - 1
        if end <= 0:
            return None
        at = start = _line_start(text, end, 200)
        if _SKIPPED_LINE_RE.fullmatch(text, start, end):
            continue
        line = text[start:end].strip()
        if line.endswith(('"""', "'''")):
            if line.count(line[-3:]) % 2:  # the closing line of a longer string
                opening = text.rfind(line[-3:], max(0, start - 2000), start)
                if opening < 0:
                    return None
                at = _line_start(text, opening, 200)
                continue
            if line.lstrip("rRbBuU").startswith(line[-3:]):  # a one-line docstring
                continue
        if line == "where":  # a Rust bound list: its `fn` sits at this indent
            body, direct = _indent(text, start) + 1, True
            continue
        shallower = _indent(text, start) < body
        if shallower and (fetch := _FETCH_DO_RE.fullmatch(text, start, end)):
            if _context_names(line):
                return fetch
            body = _indent(text, start)  # `def password` is further up
        elif shallower and _BLOCK_LINE_RE.match(text, start, end):
            body = _indent(text, start)  # `} catch (e) {`: the head is further up
        elif (direct or shallower) and (head := _GETTER_HEAD_RE.search(text, start, end)):
            return head
        elif shallower:
            return None
        direct = False
    return None


def _syntax_spans(text: str, folded: str) -> list[tuple[str, int, int]]:
    """Literals that the syntax around them hands to a secret name."""
    found: list[tuple[int, int]] = []

    def take(m: re.Match[str], name: str, offset: int = 0, keyed: bool = False) -> None:
        # `keyed`: a bare `name "value"` also takes the data rules' names (`smtp_pass 'x'`)
        if (
            (
                _context_names(name)
                or (keyed and _data_secret(name, m["value"], True) and _data_name(name))
            )
            and not _ABOUT_SECRET_RE.search(name)
            and _syntax_value_ok(m["value"])
        ):
            found.append((offset + m.start("value"), offset + m.end("value")))

    for needles, rule in _NAMED_LITERAL_RULES:
        if any(n in folded for n in needles) and _gate_open(rule, text):
            for m in rule.finditer(text):
                take(m, m["name"])
    if next(iter(_hint_lines(text, _CONTEXT_HINT_RE)), None) or "login" in folded:
        for m in _PARENLESS_RE.finditer(text):
            if m["name"].lower() in _LOGIN_VERBS:
                if m["first"] and _syntax_value_ok(m["value"]):
                    found.append(m.span("value"))
            else:
                take(m, m["name"], keyed=True)
        for m in _BODY_LITERAL_RE.finditer(text):
            if head := _getter_head(text, m.start()):
                take(m, head[head.lastgroup or 0])
        if any(n in folded for n in ('@"', "@'", '"""', "'''", "<<")):
            for m in _HEREDOC_RE.finditer(text):
                take(m, m["name"])
    found += _annotation_spans(text, folded)
    if "default" in folded:
        for m in _defaulted_literals(text):
            before = text[_line_start(text, m.start(), 200) : m.start()]
            if m["how"][-1] in " \tNn":  # SQL: only this column's own definition
                before = re.split(r"[,;(]", re.sub(r"\([\d\s,]{0,20}\)", "", before))[-1]
            take(m, before)
    found += _extra_spans(text, folded)
    return [("CREDENTIAL_ASSIGNMENT", a, b) for a, b in found]


#: S5: literals behind a prefix or odd delimiters: Rust `r#"x"#`, Swift `#"x"#`, C `u8"x"`,
#: SQL `N'x'`, one-line triple quotes, Ruby `%q(x)`.
_DECORATED_LITERAL_RE = re.compile(
    r"""(?<![\w"'#%])(?:r(?P<h>#{1,3})"(?P<raw>[^"\n]{1,512})"(?P=h)|#"(?P<swift>[^"\n]{1,512})"#"""
    r"""|(?:u8|L)"(?P<wide>[^"\n]{1,512})"|N'(?P<national>[^'\n]{1,512})'"""
    r"""|(?P<t>"{3}|'{3})(?P<triple>[^"'\n]{1,512})(?P=t)"""
    r"""|(?:%[qQ]|(?:(?<=[=:(,\[])|(?<=[=:(,\[] ))%)\((?P<percent>[^()"'\n]{1,512})\))"""
)


_DECORATION_NEEDLES = ('r#"', "r##", '#"', 'u8"', 'L"', "N'", '"""', "'''", "%(", "%q(", "%Q(")


def _plain_literal(m: re.Match[str]) -> str:
    """The literal as a plain `"..."` of the same length, its body where it was."""
    body = m.lastgroup or ""
    a, b = m.start(body) - m.start(), m.end(body) - m.start()
    return " " * (a - 1) + f'"{m[body]}"' + " " * (len(m[0]) - b - 1)


def _decorated_spans(text: str, unescaped: bool) -> list[tuple[str, int, int]]:
    """Findings that show once decorated literals read as plain ones; only their lines are
    scanned again, so a file without one costs a single search."""
    lines: list[str] = []
    starts: list[int] = []  # where each kept line begins in `text`, and in the joined copy
    at: list[int] = []
    size = end = 0
    # `unescaped`: a rescan of a rewritten copy must not rewrite it again
    if unescaped or not any(n in text for n in _DECORATION_NEEDLES):
        return []
    for m in _DECORATED_LITERAL_RE.finditer(text):
        if m.start() < end:
            continue
        a = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.start())
        end = len(text) if end < 0 else end
        line = _DECORATED_LITERAL_RE.sub(_plain_literal, text[a:end])
        lines.append(line)
        starts.append(a)
        at.append(size)
        size += len(line) + 1
    if not lines:
        return []
    out = []
    for kind, a, b in scan_content_secrets("\n".join(lines), _unescaped=True):
        i = bisect_right(at, a) - 1
        if b <= at[i] + len(lines[i]):
            out.append((kind, starts[i] + a - at[i], starts[i] + b - at[i]))
    return out


_MARKER_RE = re.compile(r"[\"'`]?(?:\[REDACTED(?::[\w-]+)?\])+[\"'`,;]?")


def _after_quote(text: str, at: int) -> int:
    """Past the closing quote at `at` and the blanks after it."""
    at += 1
    while text[at : at + 1] in (" ", "\t"):
        at += 1
    return at


def _closes_a_literal(text: str, m: re.Match[str]) -> bool:
    """The quote "opening" `m`'s value closes the literal that holds its key
    (`'DB_PASSWORD='.$x`), so what follows is code."""
    at = m.start("value") - 1
    quote = text[at : at + 1]
    if quote not in ("'", '"') or text[at + 1 : at + 2] not in (".", "+", ",", ")"):
        return False
    return text.count(quote, _line_start(text, at, 2000), at) % 2 == 1


def _inside_quotes(text: str, finding: tuple[str, int, int]) -> tuple[str, int, int]:
    """A value taken with the quotes or backticks around it keeps them."""
    kind, start, end = finding
    if end - start > 2 and text[start] in "\"'`" and text[end - 1] == text[start]:
        return kind, start + 1, end - 1
    return finding


def _without_references(
    text: str, findings: list[tuple[str, int, int]]
) -> list[tuple[str, int, int]]:
    """Drop what names a secret instead of holding it, and what is redacted already."""
    kept = [
        _inside_quotes(text, f)
        for f in findings
        if not f[0].lower().startswith("credential") or not _is_secret_reference(text, f[1], f[2])
    ]
    if "[REDACTED" in text:  # a second pass changes nothing
        kept = [f for f in kept if not _MARKER_RE.fullmatch(text, f[1], f[2])]
    return kept


def _service_spans(text: str, folded: str) -> list[tuple[str, int, int]]:
    """Registry logins, k8s Secrets, cookies, SQL and database URLs."""
    findings: list[tuple[str, int, int]] = []
    for m in DOCKER_AUTH_RE.finditer(text) if _may_match(DOCKER_AUTH_RE, folded) else ():
        findings.append(("docker_registry_auth", m.start("value"), m.end("value")))
    findings.extend(("k8s_secret_data", start, end) for start, end in _k8s_secret_spans(text))
    findings.extend(_cookie_and_sql_spans(text, folded))
    if "insert" in folded:
        findings.extend(_sql_insert_spans(text))

    for m in DB_URL_RE.finditer(text) if _may_match(DB_URL_RE, folded) else ():
        findings.append(("DATABASE_PASSWORD", m.start(2), m.end(2)))
    return findings


#: A parse redacts each name, receiver and literal on its own, and they repeat (68,000
#: scans of 13,500 texts on zod): texts up to this long are scanned once.
_MEMO_CHARS = 200


@lru_cache(maxsize=32768)
def _scan_short(text: str, path: str, unescaped: bool) -> tuple[tuple[str, int, int], ...]:
    return tuple(_scan_content_secrets(text, path, _unescaped=unescaped))


#: An escaped quote, per quote: shell `'\\''`, YAML/SQL `''`, and backslash.
_ESCAPED_REST_RE = {
    "'": re.compile(r"""(?='\\''|''[^\s,)\]}]|\\')(?:'\\''|''|\\.|[^'\\\n]){1,1024}+(?=')"""),
    '"': re.compile(r"""(?=\\")(?:\\.|[^"\\\n]){1,1024}+(?=")"""),
}


def _through_escapes(text: str, findings: list[tuple[str, int, int]]) -> list[tuple[str, int, int]]:
    """A quoted value cut at an escaped quote runs on to the quote that closes it."""
    out = []
    for kind, start, end in findings:
        quote = text[start - 1 : start] if start else ""
        escaped = text[max(0, start - 2) : start - 1] == "\\"  # `\\"x\\"` closes there
        if text[end : end + 1] in ("'", "\\") and quote in _ESCAPED_REST_RE and not escaped:
            if m := _ESCAPED_REST_RE[quote].match(text, end):
                end = m.end()
        out.append((kind, start, end))
    return out


def scan_content_secrets(
    text: str, path: str = "", *, _unescaped: bool = False
) -> list[tuple[str, int, int]]:
    """Scan string for known credential patterns.

    The matched text is deliberately not returned, so a findings list can never
    become the leak; a caller that needs it can slice `text`.

    `path` names the file the text came from: config, data and document formats get
    the line-based rules of `_config_spans`. Without it only the content rules run.

    Returns:
        List of (secret_type, start_idx, end_idx) spans into `text`, by start.
    """
    if len(text) <= _MEMO_CHARS:
        return list(_scan_short(text, path, _unescaped))
    return _scan_content_secrets(text, path, _unescaped=_unescaped)


def _scan_content_secrets(text: str, path: str, *, _unescaped: bool) -> list[tuple[str, int, int]]:
    if not text:
        return []

    findings: list[tuple[str, int, int]] = []

    present = {n for n in _ALL_PATTERN_NEEDLES if n in text}  # one test per distinct needle
    bounded = _bounded(text)
    for stype, pattern in CONTENT_SECRET_PATTERNS:
        if stype in PAIRED_TYPES:
            continue  # spans come from the dedicated pass below
        needles = _PATTERN_NEEDLES.get(stype)
        if needles and present.isdisjoint(needles):
            continue
        source = text
        if stype not in _PERCENT_TYPES and pattern.pattern.startswith(r"\b"):
            source = bounded
        if not _gate_open(stype, source):
            continue
        for m in pattern.finditer(source):
            findings.append(
                (stype, m.start(), _putty_end(text, m) if stype == "putty_private_key" else m.end())
            )

    findings.extend(("private_key", start, end) for start, end in _pem_spans(text))
    findings.extend(("ansible_vault_blob", start, end) for start, end in _ansible_vault_spans(text))

    folded = _fold(text)
    findings.extend(_service_spans(text, folded))
    loose_windows = _keyword_windows(text, _LOOSE_HINT_RE)
    findings.extend(_header_and_env_spans(text, loose_windows))
    if _may_match(_LIST_HINT_RE, folded):
        findings.extend(_secret_list_spans(text))
    windows = _keyword_windows(text)
    wide = _file_kind(path) == "doc" or (path or "").lower().endswith((".csv", ".tsv"))
    findings.extend(_doc_secret_spans(text, windows, wide))
    findings.extend(_multiline_secret_spans(text, windows))
    for m in _keyword_matches(ASSIGNMENT_RE, text, windows):
        secret = m.group("value")
        plain = _PLAIN_VALUE_RE.fullmatch(secret) is not None
        if _NEVER_SECRET_KEY_RE.search(m.group()[: m.start("value") - m.start()]):
            continue  # `tokenizer = "cl100k_base"`, SQLAlchemy `logging_token="track1"`
        if _POINTER_SUFFIX_RE.match(m.group("suffix")) or _LABEL_SUFFIX_RE.search(
            m.group("suffix")
        ):
            continue  # `secret_name = "prod/db/x2"`, `private_key_path = "/etc/ssl/k2.key"`
        if (
            _self_named(m.group()[: m.start("value") - m.start()], secret)
            or _fstring_of_fields(text, m.start("value"), secret)
            or _ESCAPES_ONLY_RE.fullmatch(secret)
            or _closes_a_literal(text, m)
        ):
            continue  # `TOKEN_KEY = "myapp.auth.token.v1"`: a storage key, not the token
        if _NON_SECRET_SUFFIX_RE.match(m.group("suffix")) or (
            not plain and _NON_SECRET_QUOTED_RE.search(m.group())
        ):
            continue  # `token_url = "https://..."`
        if secret.isupper() and text.startswith("=>", _after_quote(text, m.end("value"))):
            continue  # `['SQLCMDPASSWORD' => $x]`: a key
        if _json_secret_value_ok(secret):
            findings.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
        elif (
            plain
            and not _LOWER_IDENT_RE.fullmatch(secret)
            and _has_digit_and_letter(secret)
            and not _EVM_ADDRESS_RE.fullmatch(secret)
        ):
            findings.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
        else:  # `PASS="${2:-X}"`: the literal default of a quoted placeholder
            findings.extend(_shell_default_span(m.start("value"), secret))

    findings.extend(
        ("CREDENTIAL_JSON", start, end) for start, end in _json_secret_spans(text, windows)
    )

    findings.extend(_unquoted_spans(text, _keyword_matches(UNQUOTED_SECRET_RE, text, windows)))
    findings.extend(_default_spans(text))
    findings.extend(_yaml_spans(text, windows))
    findings.extend(_tuple_spans(text))
    findings.extend(_xml_attr_spans(text))
    findings.extend(_define_spans(text))
    findings.extend(_hcl_spans(text))
    findings.extend(_jwt_spans(text))
    findings.extend(_positional_spans(text, folded))
    findings.extend(_command_spans(text, folded))
    findings.extend(_syntax_spans(text, folded))
    findings.extend(_decorated_spans(text, _unescaped))
    if '\\"' in text and not _unescaped:  # one level: a backslash run must not recurse
        findings.extend(_escaped_quote_spans(text, findings))

    seen = sorted((a, b) for _, a, b in findings)
    for hit in _context_spans(text):  # what a specific rule already covers keeps its name
        at = bisect_right(seen, (hit[1], len(text))) - 1
        if at < 0 or seen[at][1] < hit[2]:
            findings.append(hit)
    findings.extend(_config_spans(text, path))
    findings = _without_references(text, findings)
    findings = _drop_weak_pass_names(text, findings)
    findings.extend(
        _loose_spans(text, loose_windows)
    )  # after the rest: the stable sort keeps their names first
    findings = _through_escapes(text, findings)
    findings.sort(key=lambda x: x[1])
    return findings


#: A name holding a stronger secret word than a glued `pass`: no value test needed.
_STRONG_SECRET_NAME_RE = re.compile(r"(?i)pass(?:word|wd|phrase)|pwd|secret|token|key|cred|auth")
_PASS_SERVICE_RE = re.compile(rf"(?i){_SERVICE_NAMES}$")
#: The key a finding's value is assigned to, read back from the value's start.
_KEY_BEFORE_VALUE_RE = re.compile(
    r"""([A-Za-z_$][\w.$-]*)["'`\]]*[ \t]*(?:=>|:=|[:=])[ \t]*(?:[rRuUfFbB@$]{0,2}["'`])?$"""
)
#: Words, short numbers and `x`: a label (`GaussianBlur5x5`, `ShadowMap2`), not a password.
_WORDS_VALUE_RE = re.compile(r"(?:[A-Z]?[a-z]{3,}|[A-Z]{2,}|\d{1,4}|x)+")


def _weak_pass_name(key: str) -> bool:
    """A name whose only secret word is `pass` glued to another word, no service before it:
    `renderPass`, `boardingPass`, `testPass`, `bypass`. Its value must look like a password."""
    if _STRONG_SECRET_NAME_RE.search(key):
        return False
    for seg in re.split(r"[_.\-$]+", key):
        m = re.fullmatch(r"([A-Za-z0-9]*?)(?:pass|Pass|PASS)\d*", seg)
        if m and (not m[1] or _PASS_SERVICE_RE.search(m[1])):
            return False  # `DB_PASS`, `smtpPass`, `dbpass`
    return True


def _password_shaped(value: str) -> bool:
    """A symbol (`Winter42!qz`), or lower, upper and digits run together (`Kx9mQ2vLpz`),
    not a label (`ShadowMap_01`, `HP_200Hz`, `BP-2024-0815`, `GaussianBlur5x5`)."""
    if re.search(r"[^\w.:/\- ]", value):
        return True
    kinds = sum(re.search(k, value) is not None for k in (r"[a-z]", r"[A-Z]", r"\d"))
    return kinds == 3 and not re.search(r"[-_.]", value) and not _WORDS_VALUE_RE.fullmatch(value)


def _drop_weak_pass_names(
    text: str, findings: list[tuple[str, int, int]]
) -> list[tuple[str, int, int]]:
    """Findings under a weak `*pass` name whose value is a label, not a password."""
    out = []
    for kind, start, end in findings:
        if not kind.isupper():  # `github_token`, `private_key`: one whatever its name
            out.append((kind, start, end))
            continue
        # A bounded look back: a long one-line JSON file holds thousands of findings.
        line = max(text.rfind("\n", max(0, start - 200), start) + 1, start - 200)
        window = text[line:start]
        m = _KEY_BEFORE_VALUE_RE.search(window) if "pass" in window.lower() else None
        if m and "pass" in m[1].lower() and _weak_pass_name(m[1]):
            if not _password_shaped(text[start:end]):
                continue
        out.append((kind, start, end))
    return out


def _escaped_quote_spans(
    text: str, found: list[tuple[str, int, int]]
) -> list[tuple[str, int, int]]:
    """Findings that only show once `\\"` reads as `"`: a notebook's JSON-encoded source.

    Spans map back to `text`; those overlapping a finding already made are dropped.
    """
    # Only the lines holding an escape: a notebook keeps each source line on one JSON line.
    base: list[int] = []  # where each character of `sub` sits in `text`
    parts: list[str] = []
    pos = 0
    while (hit := text.find('\\"', pos)) >= 0:
        start = text.rfind("\n", 0, hit) + 1
        end = text.find("\n", hit)
        end = len(text) if end < 0 else end
        if parts:
            base.append(-1)  # the joining newline
        parts.append(text[start:end])
        base.extend(range(start, end))
        pos = end + 1
    sub = "\n".join(parts)
    pieces = sub.split('\\"')
    plain = '"'.join(pieces)
    # where each character of `plain` sits in `text`: every escape removed shifts by one
    offsets: list[int] = []
    shift = 0
    for i, piece in enumerate(pieces):
        offsets.extend(range(len(offsets) + shift, len(offsets) + shift + len(piece)))
        if i < len(pieces) - 1:
            shift += 1
            offsets.append(len(offsets) + shift)
    out: list[tuple[str, int, int]] = []
    for kind, start, end in scan_content_secrets(plain, _unescaped=True):
        if end <= start:
            continue
        a, b = base[offsets[start]], base[offsets[end - 1]] + 1
        if a < 0 or b <= 0:
            continue
        if not any(s < b and a < e for _, s, e in found):
            out.append((kind, a, b))
    return out


# --- Line-based config, data and document files (chosen by file name). ---------------

#: A value that says where a secret lives: a secret-store URI or path, `./file`, or a
#: Debian version (`passwd=1:4.13+dfsg1-4`).
_SECRET_REFERENCE_RE = re.compile(
    r"(?:ref\+[a-z0-9]{1,20}|vault|sm|ssm|gcpsm|awssm|secretsmanager|azurekeyvault|keyring)://[^@\s]*"
    r"|vault:[\w.-]+(?:/[\w.-]+)+(?:#[\w./-]*)?"
    r"|projects/[\w.-]+/secrets/[\w.-]+(?:/versions/\w+)?"
    r"|\.{1,2}/[\w./-]+"
    r"|\d{1,3}:\d+(?:\.[A-Za-z0-9]+)+(?:[+~][\w.+~]*)?-\w+"
    r"|%env\([^()\s]*\)%|@Microsoft\.KeyVault\([^()\s]*\)"
)


_KEY_BEFORE_RE = re.compile(r"(?P<key>[\w.-]{1,80})[\"']?[ \t]*(?::=|[:=])[ \t]*[\"']?$")
#: A key that names where a secret is, or which one, and the values such a name takes.
_POINTER_NAME_RE = re.compile(
    r"(?:File|Path|[Ss]ecretName|SecretRef|PasswordKey|passwordKey|[Ee]xisting[Ss]ecret)$|[_.-](?i:file|path|ref)$"
    r"|(?i:publickeytoken)$"
)
_POINTED_VALUE_RE = re.compile(
    r"[a-z0-9_.-]++(?:/[a-z0-9_.-]++)*+|[~.]{0,2}/[\w./-]*+|[0-9a-f]{16}"
)


def _is_secret_reference(text: str, start: int, end: int) -> bool:
    value = text[start:end].strip("\"',")
    if _is_reference(value):
        return True
    key = _KEY_BEFORE_RE.search(text, _line_start(text, start, 120), start)
    if key and _POINTER_NAME_RE.search(key["key"]) and _POINTED_VALUE_RE.fullmatch(value):
        return True  # `passwordFile: /run/x`, `existingSecret: db-auth-v2`
    return text[max(0, start - 16) : start].rstrip(" \t").endswith("!vault")  # `!vault secret/x`


#: Scripts, then the profile files a login or interactive shell reads.
_SHELL_SUFFIXES: tuple[str, ...] = (
    *(".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd", ".ksh", "bashrc", "zshrc"),
    *(".profile", "bash_profile", "zprofile", ".zshenv", "bash_aliases", "bash_login", ".zlogin"),
)
_DOC_SUFFIXES = (".md", ".markdown", ".mdx", ".rst", ".adoc", ".txt")
_JSON_SUFFIXES = (".json", ".jsonc", ".json5", ".toml")
_DATA_SUFFIXES = (
    ".ipynb",
    ".plist",
    ".csv",
    ".tsv",
    ".http",
    ".rest",
    ".har",
    ".xml",
    ".config",
)
#: The last four: registry and login files under any name (`npmrc.example`, `_netrc`).
_CONF_SUFFIXES = (
    ".properties",
    ".ini",
    ".cfg",
    ".conf",
    ".cnf",
    ".service",
    "caddyfile",
    "npmrc",
    "netrc",
    "yarnrc",
    "pypirc",
)
_CONF_NAMES = frozenset({"userlist.txt", "ssh_config", "sshd_config", ".htaccess"})


def _file_kind(path: str) -> str:
    """How a file's lines read: "yaml", "conf", "env", "docker", "make", "shell", "doc",
    "data", "sql" or "" (a programming language, or unknown)."""
    name = path.replace("\\", "/").rpartition("/")[2].lower()
    while name.endswith((".example", ".sample", ".dist", ".template", ".tmpl", ".j2")):
        name = name.rpartition(".")[0]
    if not name or name.endswith(".ps1"):
        return ""  # PowerShell: a bare word after `=` is a command, never a literal
    if name.endswith(_SHELL_SUFFIXES) or name == ".envrc":
        return "shell"
    if name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile"):
        return "docker"
    if name == "makefile" or name.endswith(".mk"):
        return "make"
    if name == "jenkinsfile" or name.endswith(".jenkinsfile"):
        return "ci"
    if name.endswith((".tf", ".tfvars", ".hcl")):
        return "hcl"
    if name == "procfile" or name.startswith("procfile."):
        return "procfile"
    if name.endswith((".yml", ".yaml")):
        return "yaml"
    rc = name.startswith(".") and name.endswith("rc")  # `.yarnrc`, `.fetchmailrc`
    if rc or name.endswith(_CONF_SUFFIXES) or name in _CONF_NAMES:
        return "conf"
    if (
        ".env" in name
        or name in (".flaskenv", ".dev.vars")
        or name.startswith(("env.", "dot-env"))
        or "pgpass" in name
        or name in ("env", "envfile")
    ):
        return "env"
    if name.endswith(_DOC_SUFFIXES):
        return "doc"
    if name.endswith(".sql"):
        return "sql"
    if name.endswith(_JSON_SUFFIXES):
        return "json"
    return "data" if name.endswith(_DATA_SUFFIXES) else ""


#: A `Procfile` flag and its value: `--password x`, whatever punctuation it holds.
_FLAG_VALUE_RE = re.compile(
    r"(?i)(?<![\w-])--?[\w.-]{0,40}?(?:password|passwd|secret|token|api[-_]?key)[ \t]+(?!-)"
    r"(?P<value>[^\s\"'$`]{6,1024})"
)
#: An AMQP `routing_key` is a dotted topic name; PagerDuty's is one unbroken random token.
_OPAQUE_KEY_RE = re.compile(r"(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{12,}")
_QUOTED_ROUTING_KEY_RE = re.compile(
    r"""(?i)routing_key["']?[ \t]*[:=][ \t]*["'](?P<value>[A-Za-z0-9]{12,256})["']"""
)


def _opaque_key(value: str) -> bool:
    return _OPAQUE_KEY_RE.fullmatch(value) is not None


#: `Winter2024(Summer99)`: a capitalised or number-ridden word around one bare token.
_CALL_SHAPED_PASSWORD_RE = re.compile(
    r"(?P<callee>(?=[A-Za-z]*\d)(?:[A-Z][A-Za-z0-9]*|[a-z]+\d{3,}[A-Za-z0-9]*|[a-z]+\d+[a-z][A-Za-z0-9]*))"
    r"\((?P<args>[^()\"'.,_\s\[\]]{1,64})\)"
)
#: Functions and types whose name carries a number (`SHA256(x)`, `Base64Encode(x)`).
_NUMBERED_NAME_RE = re.compile(
    r"(?i)sha|md[245]|base\d\d|utf|hmac|crc|argon2|pbkdf2|x509|ipv[46]|oauth2|u?int\d|s3|ec2|i18n"
)


def _is_call(value: str) -> bool:
    """Code calling a function (`get_password(name)`), not a password with parentheses."""
    if not _CALL_VALUE_RE.fullmatch(value):
        return False
    m = _CALL_SHAPED_PASSWORD_RE.fullmatch(value)
    return (
        m is None
        or _NUMBERED_NAME_RE.search(m["callee"]) is not None
        or _CONTEXT_NAME_RE.search(m["args"]) is not None
        or (m["args"].isalpha() and not re.search(r"\d{4}", m["callee"]))
    )


# --- One reader for the entries of data files: a name test, a value reader, a reference test.
#
# Every structural rule of a config, data or document file locates a name and a value; the
# three below then judge them, so a shape found by one rule is judged as by every other.

#: A word in a name that says its value is a credential.
_ENTRY_WORD_RE = re.compile(
    r"(?i)pass(?:word|wd|phrase|code)?|pwd|(?<![a-z])pw(?![a-z])|secret|token(?!i[sz])"
    r"|api[-_. ]?key|(?:private|access|signing|encryption|master|client|secret|auth|account|fernet)"
    r"[-_ ]?key|(?<![a-z])(?:salt|pepper|psk)(?![a-z])|credentials?|masterauth|dockerconfigjson"
    rf"|client[-_]key[-_]data|routing_key|(?:validation|decryption)[-_]?key|{_QUALIFIED_KEY}"
    r"|(?<![\w-])_auth(?![\w-])|(?:(?:root|bind)[-_]?pw|authtok)(?![a-z])"
)
#: What may follow that word: `password2`, `secret_access_key`, `token_prod`, not `token_url`.
_ENTRY_TAIL_RE = re.compile(
    r"(?i)(?>[-_. ]?(?>\d++|hash|value|data|production|prod|dev|staging|test|old|new|base64|b64"
    r"|access|secret|key|string|plain|raw|sha\d*+|md5|bcrypt|encrypted|s(?![a-z])))*+"
)
#: A secret word that names something else (`bypass`, `nextToken`, `publicKeyToken`,
#: the k8s `passwordKey` and `existingSecret`, which name a key or an object).
_NOT_ENTRY_NAME_RE = re.compile(
    r"(?i)bypass|compass|surpass|(?:over|under|tres)pass|page[-_]?token|next[-_]?token"
    r"|continuation|sync[-_]?token|existing|public[-_]?key[-_]?token|(?:password|passwd|token)[-_]?key$"
    r"|^(?:num|max|min|total)[-_]"
)
#: Names whose digits-only value is a password, not a count or an id.
_PASSWORD_NAME_RE = re.compile(
    r"(?i)(?:pass(?:word|wd|phrase|code)?|pwd|secret|(?<![a-z])pw|(?:root|bind)pw|authtok|masterauth)"
    r"(?:[-_.]?\d{1,3})?$"
)


def _data_name(name: str) -> bool:
    """`name` holds a credential (`dbPassword`, `smtp_pass`, `X-Auth-Token`, `requirepass`)."""
    name = name[-120:].strip()
    if _NOT_ENTRY_NAME_RE.search(name) or _NEVER_SECRET_KEY_RE.search(name):
        return False
    return any(_ENTRY_TAIL_RE.fullmatch(name, m.end()) for m in _ENTRY_WORD_RE.finditer(name))


#: A value that says where the secret is kept, or is filled in later.
_REFERENCE_RE = re.compile(
    rf"{_SECRET_REFERENCE_RE.pattern}"
    r"|\$\{[^{}]*+\}|\$\([^()]*+\)|\$env:\w+|\$(?:[A-Z_][A-Z0-9_]*+|[a-z_]++)"
    r"|%[A-Z_][A-Z0-9_]*+%|\{\{.*\}\}|<[\w .:-]*+>"
    r"|env:[A-Z_][A-Z0-9_]*+|file:/[\w./-]*+|arn:[a-z-]+:[\w-]+:\S*|(?:ssm|op|secretsmanager):\S+"
    r"|/(?:run|etc|var|opt|mnt|secrets)/[\w./-]*+|/[a-z_-]++(?:/[a-z_-]++)++|~/[\w./-]*+"
    r"|(?:secret|kv)/(?:[a-z_-]++/)*+[a-z_-]++|ENC\[.*|sha256:[0-9a-f]{64}"
)
#: Settings written under a secret word: switches, type names, algorithms.
_ENUM_VALUE_RE = re.compile(
    r"(?i)true|false|null|none|nil|undefined|yes|no|on|off|required|optional|string|number"
    r"|integer|boolean|object|array|secret|password|hidden|inherit|include|omit|disabled"
    r"|enabled|default|changeme|argon2(?:id?|d)?|bcrypt|scrypt|pbkdf2(?:[-_]sha\d+)?|sha-?\d+"
    r"|md5|[hre]s\d{3}|aes-?\d{3}(?:-\w+)?|rsa-?\d{4}|ed25519|scram-sha-\d+|mysql_native_password"
    r"|caching_sha2_password|oauth2?|oidc|saml|ldap|apikey|basic|bearer|jwt|hmac|v?\d+(?:\.\d+)+(?:-[a-z]\w*)?|v\d+|\d{4}-\d\d-\d\d(?:[T ][\d:.Z+-]*)?"
    r"|\d+(?:ms|[smhdwy]|[KMG]i?B?)|[$€£]\d[\d.,]*+(?:/\w++)?"
)
#: Names run together: `db_password_v2`, `keyVaultSecretName`.
_NAME_OF_SECRET_RE = re.compile(
    r"(?i)[a-z_.-]{0,80}?(?:password|passwd|secret|token|key|credential)s?"
    r"(?>[-_.]?(?>v?\d{1,2}(?!\d)|[a-z]++))*+"
)
#: Words joined: `my-db-secret`, `client_credentials`, `X-Api-Key`, `DB_PASSWORD`.
_JOINED_WORDS_RE = re.compile(
    r"[a-z]++(?:[-_./][a-z]++)++|[A-Z][a-z]*+(?:-[A-Z][a-z]*+)++|[A-Z]++(?:_[A-Z]++)++"
)


def _word_like(value: str) -> bool:
    """One ordinary word, or a camelCase name of words; not a random run of letters."""
    if not value.isascii():
        return value.isalpha()
    humps = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", value)
    if len(humps) == 1:
        if len(value) > 15:
            return False  # `correcthorsebattery`
    elif len(value) < 3 * len(humps):
        return False  # `aBcDeFgH`
    pairs = [h[k : k + 2].lower() for h in humps for k in range(len(h) - 1)]
    return sum(pair in _WORD_BIGRAMS for pair in pairs) >= 0.5 * len(pairs)


def _random_value(value: str) -> bool:
    """Upper, lower and digit in one unbroken run."""
    return (
        value.isalnum()
        and any(c.isupper() for c in value)
        and any(c.islower() for c in value)
        and any(c.isdigit() for c in value)
        and not _camel_label(value)
    )


def _is_reference(value: str) -> bool:
    """`value` names where a secret is kept, or stands in for one."""
    # `${{ }}`, and the interpolations of Swift, PHP and Ruby
    return _REFERENCE_RE.fullmatch(value) is not None or any(
        opener in value for opener in ("${{", "\\(", "{$", "#{")
    )


def _ordinary_value(value: str) -> bool:
    """A setting, a name or code: not a credential."""
    bare = value.rstrip(",;)")
    if (
        _is_reference(bare)
        or _ENUM_VALUE_RE.fullmatch(bare)
        or _JOINED_WORDS_RE.fullmatch(bare)
        or _NAME_OF_SECRET_RE.fullmatch(bare)
        or _JSON_PLACEHOLDER_RE.match(bare)
        or _SECRET_REF_OR_HEADER_RE.match(bare)
    ):
        return True
    if bare.isalpha():
        return _word_like(bare)
    if re.fullmatch(r"[*x.•]{3,}|[|>][-+0-9]*|\*[A-Za-z_-]+\d?|https?://[^@\s]*", bare):
        return True  # a mask, a YAML block head or alias, a URL with no password
    return _is_call(value.rstrip(",;")) or _secret_reference(bare)


def _data_secret(name: str, value: str, quoted: bool, calls: bool = True) -> bool:
    """The value of an entry `_data_name` accepts is a credential. A quoted value of
    letters only or under eight characters stays: it is usually a label."""
    if value.isdigit():
        return len(value) >= 4 and _PASSWORD_NAME_RE.search(name) is not None
    if "routing_key" in name.lower():
        return _opaque_key(value)
    if quoted:
        if len(value) < 8 or value.isalpha() or any(c.isspace() for c in value):
            return False
        return _json_secret_value_ok(value) and not _ordinary_value(value)
    if not calls and _CALL_VALUE_RE.fullmatch(value) and _PASSWORD_NAME_RE.search(name):
        return True  # `password: word(word)`: a settings file has no calls
    if len(value) < 6 or _ordinary_value(value):
        return False
    # letters only: under a password, or plainly random
    return (
        not value.isalpha()
        or _PASSWORD_NAME_RE.search(name) is not None
        or any(c.isupper() for c in value[1:])
    )


_QUOTED_SCALAR_RE = re.compile(
    r""""(?P<d>(?>[^"\\\n]++|\\.)*+)"|'(?P<s>(?>[^'\\\n]++|''|\\'(?=[^\n]*')|\\)*+)'"""
)
_PREFIXED_STRING_RE = re.compile(r"(?i)[rbfu]{1,2}[\"']")
_ESCAPED_SCALAR_RE = re.compile(r'\\"(?P<v>[^"\\\n]{1,4096})\\"')
_TOKEN_RE = re.compile(r"\S{1,4096}")
#: A quote that opens a string around an entry: `"PASSWORD=x"`, `'host=a password=x'`.
_OPENING_QUOTE_RE = re.compile(r"(?<![\w\\])[\"'`]")
#: A value's end inside a line: `; make`, `&&`, a connection string's next `Key=`.
_VALUE_END_RE = re.compile(
    r"(?P<next>;(?=[A-Za-z][\w .]{0,40}=))|</|\\[nr](?=[\"']|$)"
    r"|[;&|]++(?=(?:echo|make|cd|export|exit|npm|yarn|pip|go|python3?|node|sh|bash|then|do|done|fi|true)\b)"
)
_IN_CONNECTION_RE = re.compile(r"[;\"'`?]")
_QUERY_END_RE = re.compile(r"&(?=[\w.-]{1,40}=)")
_FLOW_ITEM_RE = re.compile(r",(?=$|[\w\"'.-]{0,60}[:=}\]{\[])")


def _unquoted_value(text: str, start: int, prefix: str) -> str:
    """The unquoted value at `start`: it runs to a space, or to the delimiter around it."""
    token = _TOKEN_RE.match(text, start)
    if token is None:
        return ""
    value = token[0]
    # the `in` tests keep a long line of many entries quick: each reads its whole value
    for quote in "\"'`":
        if (
            quote in prefix
            and quote in value
            and prefix.count(quote) % 2
            and _OPENING_QUOTE_RE.search(prefix)
        ):
            value = re.split(rf"(?<!\\){quote}", value, maxsplit=1)[0]
    if "&" in value and ("?" in prefix or "&" in prefix) and (end := _QUERY_END_RE.search(value)):
        value = value[: end.start()]
    # `;key=` ends a value only inside a connection string, not in `password: a;x=b`
    end = _VALUE_END_RE.search(value) if any(c in value for c in ";&|<\\") else None
    after_equals = text[max(0, start - 4) : start].rstrip(" \t").endswith("=")
    if end and (not end["next"] or after_equals or _IN_CONNECTION_RE.search(prefix)):
        value = value[: end.start()]
    if prefix.count("{") > prefix.count("}") or prefix.count("[") > prefix.count("]"):
        value = _flow_value(text, start, value)
        if end := _FLOW_ITEM_RE.search(value):
            value = value[: end.start()]
    value = value.rstrip(";,&")
    while value.endswith(")") and value.count("(") < value.count(")"):
        value = value[:-1]
    return value


def _value_at(text: str, start: int, prefix: str, kind: str) -> tuple[int, int, str, bool] | None:
    """(start, end, value, quoted) of the value written at `start`."""
    char = text[start : start + 1]
    if text.startswith('\\"', start) and (m := _ESCAPED_SCALAR_RE.match(text, start)):
        return m.start("v"), m.end("v"), m["v"], True
    if char in ('"', "'"):
        m = _QUOTED_SCALAR_RE.match(text, start)
        if m is None:
            return None
        group = m.lastgroup or "d"
        return m.start(group), m.end(group), m[group], True
    if char in ("[", "{") and kind in ("yaml", "data", "json"):
        return None  # a collection
    if _PREFIXED_STRING_RE.match(text, start):
        return None  # `b'x'`, `r"x"`: the quoted rules read it, keeping its quotes
    value = _unquoted_value(text, start, prefix)
    if value.startswith(("{{", "${", "[REDACTED")) or (
        kind in ("hcl", "json", "sql")
        and not value.isdigit()
        and "<!--" not in prefix
        and prefix.count('"') % 2 == 0  # an odd quote: `"Server=a;Password=x;"`
    ):
        return None  # an expression or a number there is no bare string
    return start, start + len(value), value, False


#: `key`, a separator of any format, then where its value starts.
_ENTRY_RE = re.compile(
    r"(?<![\w.@-])(?:--)?(?P<kq>[\"']?)(?P<key>@?[A-Za-z_][\w.-]{0,80}+)(?P=kq)(?P<bold>\*\*)?"
    r"(?P<gap>[ \t]*)(?P<op>::=|:=|\?=|\+=|=>|=(?!=)|=(?==)|:(?!:))(?:(?<=:)\*\*)?(?P<pad>[ \t]*)"
)
#: A YAML anchor or tag before the value. `!Ref x` and `!vault x` name one elsewhere.
_YAML_PROPERTY_RE = re.compile(r"(?:[&!][\w!./:-]{0,60}[ \t]+){0,2}")
_REFERENCE_TAG_RE = re.compile(r"!(?:Ref|vault|env_var|env|secret|ImportValue|GetAtt|Sub)\b")
_BLOCK_HEAD_RE = re.compile(r"[|>][-+0-9]*[ \t]*(?:#[^\n]*)?\r?\n[ \t]*")
#: A plain scalar alone on the line below its key: not a list item or a nested key.
_NEXT_LINE_RE = re.compile(
    r"\r?\n(?P<indent>[ \t]++)(?!-[ \t]|[\w.-]++:(?:\s|$)|#)(?=\S+[ \t]*\r?$)", re.M
)
#: Prose is not an entry: a document's `key: value` opens its line and the value ends it.
_DOC_LEAD_RE = re.compile(r"[ \t>*+:.#-]*(?:(?:;|//|<!--)[ \t]*)?(?:\d{1,3}\.[ \t]+)?(?:\*\*|__)?")
_LINE_END_RE = re.compile(r"[ \t]*(?:(?:#|--!?>|//)[^\n]*)?\r?$", re.M)


def _keyed_spans(text: str, kind: str) -> list[tuple[str, int, int]]:
    """Every `key: value` and `key=value` of a data file, wherever it stands on its line."""
    out: list[tuple[str, int, int]] = []
    covered = 0  # entries written inside a value already taken add nothing to it
    for m in _ENTRY_RE.finditer(text):
        key = m["key"].lstrip("@")
        if (m.end() < covered and text[m.end()] not in "\"'") or not _data_name(key):
            continue
        prefix = text[_line_start(text, m.start(), 2000) : m.start()]
        start, op = m.end(), m["op"]
        glued = not m["gap"] and not m["pad"]
        if kind == "shell" and not (glued and op in ("=", "+=")):
            continue  # only `NAME=value` hands a shell a literal
        if op == ":" and not (m["pad"] or m["kq"] or text[start : start + 1] in "\"'\r\n"):
            if kind != "conf" or prefix.strip():
                continue  # `token:abc` is one string, not a key and a value
        if kind in ("yaml", "doc"):
            prop = _YAML_PROPERTY_RE.match(text, start)
            if prop and prop.end() > start:
                if _REFERENCE_TAG_RE.search(prop[0]):
                    continue
                start = prop.end()
            if block := _BLOCK_HEAD_RE.match(text, start):
                start = block.end()
            elif (below := _NEXT_LINE_RE.match(text, start)) and len(below["indent"]) > len(
                prefix
            ) - len(prefix.lstrip(" \t")):
                start = below.end()
        found = _value_at(text, start, prefix + m["kq"] if not m["kq"] else prefix, kind)
        if found is None:
            continue
        a, b, value, quoted = found
        if kind == "shell" and quoted and not value.isdigit():
            continue  # the quoted rules read it
        if kind == "ci" and not (quoted or (op == "=" and glued and prefix.count("'") % 2)):
            continue  # a pipeline script is code: only `'NAME=value'` is data
        inline = prefix.count("`") % 2 == 1 and text[b : b + 1] == "`"  # `key: value`
        if kind == "doc" and not quoted and not (inline or (op == "=" and glued)):
            if not (_DOC_LEAD_RE.fullmatch(prefix) and _LINE_END_RE.match(text, b)):
                continue
        if (
            not quoted
            and kind == "doc"
            and not (value.isalpha() or value.isdigit() or _json_secret_value_ok(value))
        ):
            covered = b if len(value) > 1000 else 0  # a run of entries is judged once
            continue
        if _data_secret(key, value, quoted, calls=kind not in ("yaml", "conf", "env", "shell")):
            out.append(("CREDENTIAL_ASSIGNMENT", a, b))
            covered = 0 if quoted else b
    return out


#: `name`/`value` pairs: k8s and ECS env entries, Postman, HAR, CloudFormation, XML `<add>`.
_NAMED_ENTRY_RE = re.compile(
    r"""(?i)\b(?:name|key|ParameterKey)["']?[ \t]*[:=][ \t]*"""
    r"""(?:"(?P<n1>[^"\n]{1,120})"|'(?P<n2>[^'\n]{1,120})'|(?P<n3>[\w./:-]{1,120}+))"""
    r"""(?:[ \t]*,(?:[ \t]*\r?\n)?|[ \t]*\r?\n|[ \t])[ \t]*["']?"""
    r"""(?:value|ParameterValue)["']?[ \t]*[:=][ \t]*"""
)
#: `<password>x</password>`, `<property name="pwd">x</property>`, a plist's `<key>`/`<string>`.
_XML_ENTRY_RE = re.compile(
    r"<(?:(?:property|entry|add|param|setting|string|item|variable)\b[^<>\n]{0,200}?"
    r"\b(?:name|key)=[\"'](?P<attr>[^\"'<>\n]{1,120})[\"'][^<>\n]{0,200}>"
    r"|key>(?P<plist>[^<>\n]{1,120})</key>\s{0,200}<string>"
    r"|(?P<tag>[A-Za-z_][\w.:-]{0,80}+)(?:[ \t][^<>\n]{0,200})?>)"
    r"\s{0,200}+(?:<!\[CDATA\[)?(?P<value>[^<>\n\]]{1,1024})(?=\s{0,200}(?:\]\]>)?</)"
)
#: `requirepass x`, `SetEnv DB_PASSWORD x`, `header_up X-API-Key "x"`, Dockerfile `ENV K v`.
_SPACED_ENTRY_RE = re.compile(
    r"(?m)^[ \t]*+(?:(?:SetEnv|header_up|proxy_set_header|fastcgi_param|ENV)[ \t]+|set[ \t]+\$)?"
    r"(?P<key>[A-Za-z_][\w.-]{0,80}+)[ \t]++(?=[^\s=:])"
)
#: HCL `variable "db_password" { default = "x" }`.
_VARIABLE_DEFAULT_RE = re.compile(
    r"""\bvariable[ \t]+"(?P<name>[\w.-]{1,120})"[ \t]*\{[^{}]{0,400}?\bdefault[ \t]*=[ \t]*"""
)
#: SQL: a `(name, value)` row of a settings table, and a column's `DEFAULT`.
_SQL_PAIR_RE = re.compile(r"""'(?P<name>[\w. -]{1,120})'[ \t]*,[ \t]*N?(?=')""")
_SQL_DEFAULT_RE = re.compile(
    r"""(?i)\b(?P<name>[A-Za-z_]\w{0,80})["`\]]?[ \t]+(?:n?varchar|n?char|text|string)"""
    r"""(?:[ \t]*\([ \t]*\d{1,6}[ \t]*\))?(?:[ \t]+(?:NOT[ \t]+)?NULL)?[ \t]+DEFAULT[ \t]+N?(?=')"""
)
#: A `name,value` row of a CSV/TSV file.
_ROW_ENTRY_RE = re.compile(
    r"""(?m)^["']?(?P<key>[A-Za-z_][\w. -]{0,80}?)["']?(?P<sep>[,;\t])(?=(?:(?!(?P=sep))[^\n])*+$)"""
)
#: The cells of an AsciiDoc `|===` table.
_ADOC_CELL_RE = re.compile(r"\|[ \t]*(?P<cell>[^|\n]*?)[ \t]*(?=\||$)")


def _adoc_table_spans(text: str) -> list[tuple[str, int, int]]:
    """Secret columns of an AsciiDoc table, one row per line."""
    out: list[tuple[str, int, int]] = []
    inside, width, pos = False, 0, 0
    columns: list[int] = []
    for line in text.split("\n"):
        row = line.rstrip("\r")
        if row.startswith("|==="):
            inside, columns, width = not inside, [], 0
        elif inside and row.startswith("|"):
            cells = list(_ADOC_CELL_RE.finditer(row))
            if not width:
                width = len(cells)
                columns = [k for k, c in enumerate(cells) if _data_name(c["cell"])]
            elif len(cells) == width:
                for k in columns:
                    value = cells[k]["cell"]
                    if _data_secret("password", value, False):
                        a, b = cells[k].span("cell")
                        out.append(("credential_column", pos + a, pos + b))
        pos += len(line) + 1
    return out


_CLOSERS_RE = re.compile(r"[\"']?;*+")
#: A value on the line after its key: `\` continuation, `"""` string, `<<-EOT` heredoc.
_SPLIT_ENTRY_RE = re.compile(
    r"""(?m)^[ \t]*+(?:(?:export|local|readonly|set|ENV|ARG)[ \t]++)?(?P<name>[A-Za-z_][\w.-]{0,80}+)"""
    r"""(?:[ \t]*+[=:]?[ \t]*+\\|[ \t]*+[=:][ \t]*+(?:\"{3}|'{3}|<<[-~]?\w{1,40}+))"""
    r"""\r?\n[ \t]*+(?P<value>(?:[^\s\\]|\\(?=\S)){4,1024}?)(?=(?:\"{3}|'{3})?[ \t]*+\r?$)"""
)
#: nginx `map $http_x_api_key $ok { "x" 1; }`: the matched strings are the keys.
_MAP_RE = re.compile(
    r"(?m)^[ \t]*+map[ \t]+\$(?P<name>\w{1,80}+)[ \t]+\$\w+[ \t]*+\{(?P<body>[^{}]{0,4000}+)\}"
)
_MAP_KEY_RE = re.compile(
    r"""(?m)^[ \t]*+["']?(?P<value>[^\s"';~*$#]{6,256}+)["']?[ \t]+[^\s;]{1,80}+;"""
)
#: `"passwords": ["x", "y"]`: each item is judged under the key.
_LIST_ENTRY_RE = re.compile(
    r"""(?<![\w.-])["']?(?P<name>[A-Za-z_][\w.-]{0,80}+)["']?[ \t]*+[=:][ \t]*+\[(?P<body>[^\[\]{}]{0,4000}+)\]"""
)
_ITEM_RE = re.compile(r""""(?P<d>[^"\\\n]{1,1024}+)"|'(?P<s>[^'\n]{1,1024}+)'""")
#: `password:` with the value under a `value:` key.
_NESTED_VALUE_RE = re.compile(
    r"(?m)^[ \t]*+(?P<name>[A-Za-z_][\w.-]{0,80}+):[ \t]*\r?\n[ \t]+value:[ \t]*+"
)
#: A Helm or Jinja default on the line that names what it fills.
_PIPED_DEFAULT_RE = re.compile(
    r"""(?m)^[ \t]*+(?:-[ \t]+)?(?:--)?(?P<name>[A-Za-z_][\w.-]{0,80}+)[ \t]*[:=]"""
    r"""[^\n|]{0,200}\|[ \t]*default[ \t]+(?=")"""
)
#: An `Authorization` header: whatever follows the scheme is the credential.
_AUTHORIZATION_RE = re.compile(
    r"(?im)^[ \t]*+authorization[ \t]*:[ \t]*(?:bearer|basic|token|apikey)[ \t]+"
)
_CDATA_ENTRY_RE = re.compile(
    r"<(?P<tag>[A-Za-z_][\w.:-]{0,80}+)[^<>\n]{0,200}>\s{0,40}<!\[CDATA\["
    r"(?P<value>(?:(?!\]\]>)[^\n]){1,1024})"
)


def _xml_entry_spans(text: str) -> list[tuple[str, int, int]]:
    """An XML or plist element, attribute-named entry or CDATA section."""
    out: list[tuple[str, int, int]] = []
    for m in _XML_ENTRY_RE.finditer(text):
        key = m["attr"] or m["plist"] or m["tag"].rpartition(":")[2]
        value = m["value"].strip()
        if _data_name(key) and _data_secret(key, value, False):
            at = m.start("value") + m["value"].index(value)
            out.append(("CREDENTIAL_ASSIGNMENT", at, at + len(value)))
    for m in _CDATA_ENTRY_RE.finditer(text) if "<![CDATA[" in text else ():
        if _data_name(m["tag"]) and _data_secret(m["tag"], m["value"], False):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    return out


def _multi_value_spans(text: str, kind: str) -> list[tuple[str, int, int]]:
    """A value on the line after its key, the items of a list and the keys of a `map`."""
    out: list[tuple[str, int, int]] = []
    for m in _MAP_RE.finditer(text) if kind == "conf" else ():
        if _data_name(m["name"]):
            for key in _MAP_KEY_RE.finditer(text, *m.span("body")):
                if _data_secret(m["name"], key["value"], True):
                    out.append(("CREDENTIAL_ASSIGNMENT", *key.span("value")))
    for m in _SPLIT_ENTRY_RE.finditer(text):
        if _data_name(m["name"]) and _data_secret(m["name"], m["value"], False):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    for m in _LIST_ENTRY_RE.finditer(text) if kind in ("json", "yaml", "hcl") else ():
        name_ = m["name"].removesuffix("s")
        if _data_name(name_):
            for item in _ITEM_RE.finditer(text, *m.span("body")):
                group = item.lastgroup or "d"
                if _data_secret(name_, item[group], True):
                    out.append(("CREDENTIAL_ASSIGNMENT", *item.span(group)))
    return out


def _named_spans(text: str, kind: str, name: str) -> list[tuple[str, int, int]]:
    """Entries whose name and value are written apart."""
    out: list[tuple[str, int, int]] = []

    def take(key: str, start: int, how: str) -> None:
        key = key.rstrip("/").rpartition("/")[2]
        bare_key = key.lower() == "key"  # too common a name, unless the value is plainly random
        if not (bare_key or _data_name(key)):
            return
        prefix = text[_line_start(text, start, 2000) : start]
        found = _value_at(text, start, prefix, how)
        if found and bare_key and not (len(found[2]) >= 12 and _random_value(found[2])):
            return
        if found and _data_secret(key, found[2], found[3]):
            out.append(("CREDENTIAL_ASSIGNMENT", found[0], found[1]))

    for rx, how in ((_NESTED_VALUE_RE, kind), (_PIPED_DEFAULT_RE, kind)):
        for m in rx.finditer(text) if kind == "yaml" else ():
            take(m["name"], m.end(), how)
    out += _multi_value_spans(text, kind)
    for m in _AUTHORIZATION_RE.finditer(text):
        take("password", m.end(), "conf")
    for m in _NAMED_ENTRY_RE.finditer(text):
        take(m["n1"] or m["n2"] or m["n3"], m.end(), "conf")
    if "<" in text:
        out += _xml_entry_spans(text)
    if kind in ("conf", "docker"):
        for m in _SPACED_ENTRY_RE.finditer(text):
            prefix = text[_line_start(text, m.start(), 200) : m.end()]
            found = _value_at(text, m.end(), prefix, kind)
            if found and _data_name(m["key"]):
                after = _CLOSERS_RE.match(text, found[1])
                if _LINE_END_RE.match(text, after.end() if after else found[1]) and _data_secret(
                    m["key"], found[2], found[3]
                ):
                    out.append(("CREDENTIAL_ASSIGNMENT", found[0], found[1]))
    by_kind = {"hcl": (_VARIABLE_DEFAULT_RE,), "sql": (_SQL_PAIR_RE, _SQL_DEFAULT_RE)}
    for rx in by_kind.get(kind, ()):
        for m in rx.finditer(text):
            take(m["name"], m.end(), kind)
    if name.endswith((".csv", ".tsv")):
        for m in _ROW_ENTRY_RE.finditer(text):
            take(m["key"], m.end(), "conf")
    if name.endswith((".adoc", ".asciidoc")):
        out += _adoc_table_spans(text)
    return out


_NAMED = r"(?:password|passwd|secret|token|api[-_]?key)"
#: `name value` with no separator, ending its line (Apache, fetchmail, `db.password X`).
_DIRECTIVE_RE = re.compile(
    r"(?im)(?<![^ \t\n])(?![#;])[\"']?[\w./:-]{0,80}?(?:password|passwd|secret|token|api[-_]?key"
    r"|[ \t]pass|masterauth|requirepass)[\"']?[ \t]+(?P<q>[\"']?)(?P<value>[^\s\"']{6,1024}?)(?P=q)"
    r"[ \t]*;?[ \t]*\r?$"
)
_CONTINUED_RE = re.compile(
    rf"(?im)^[ \t]*[\w.-]{{0,60}}?{_NAMED}(?P<suffix>[\w.-]{{0,20}})[ \t]*[=:]?[ \t]*\\\r?\n[ \t]*(?P<value>[^\s\\]{{6,1024}})"
)
_CADDY_RE = re.compile(
    r"(?m)(?:^[ \t]*basic_?auth\b[^\n{]{0,200}\{[ \t]*\r?\n[ \t]*[^\s}]{1,80}[ \t]+"
    r"|^[ \t]*dns[ \t]+cloudflare[ \t]+)(?P<value>[^\s\"'{}]{6,1024})"
)
_USERLIST_RE = re.compile(r'(?m)^[ \t]*"[^"\n]{1,80}"[ \t]+"(?P<value>[^"\n]{6,1024})"')
_PGPASS_RE = re.compile(
    r"(?m)^[\w.*-]{1,255}:(?:\d{1,5}|\*):[\w.*-]{1,80}:[\w.*-]{1,80}:(?P<value>\S{6,1024})"
)
_HTTP_BASIC_RE = re.compile(
    r"(?im)^[ \t]*authorization:[ \t]*basic[ \t]+[^\s:{}]{1,80}[ \t]+(?P<value>[^\s{}]{6,1024})[ \t]*\r?$"
)
#: Four or more digits, too plain for every value test, under a password key: beside it,
#: in the `value` paired with it, or in the XML element it names.
_DIGIT_PASSWORD_RE = re.compile(
    r"(?im)(?:password|passwd|pwd)"
    r"(?:[\"']?[ \t]{0,8}(?:,|:[ \t]{0,8}\{)?[ \t\r\n]{0,40}[\"']?(?:value|ParameterValue))?"
    r"[\"']?[ \t]{0,8}(?:[:=]|>)[ \t]{0,8}(?:[&!][\w!-]{1,40}[ \t]+)?[\"']?(?P<value>\d{4,64})"
    r"(?=[\"']?[ \t]*(?:[,;}\]&#<>/]|\r?$)|[\"'][ \t]+[\w:-]{1,40}=)"
)
_MACHINE_KEY_RE = re.compile(
    r"""(?i)\b(?:validation|decryption)Key[ \t]*=[ \t]*["'](?P<value>[^"'\s]{8,1024})["']"""
)
_HAR_COOKIE_RE = re.compile(
    r'(?i)"name"[ \t]*:[ \t]*"(?:Set-)?Cookie"\s{0,40},\s{0,40}"value"[ \t]*:[ \t]*"(?P<value>[^"\n]{1,4096})"'
)
_COPY_RE = re.compile(
    r"(?im)^COPY[ \t]+[\w.\"]{1,200}[ \t]*\((?P<cols>[^()\n]{1,2000})\)[ \t]+FROM[ \t]+stdin;"
)


def _copy_spans(text: str) -> list[tuple[str, int, int]]:
    """Secret columns of a `pg_dump` `COPY ... FROM stdin` block: tab rows up to `\\.`."""
    out: list[tuple[str, int, int]] = []
    done = 0
    for head in _COPY_RE.finditer(text):
        names = [c.strip(' "') for c in head["cols"].split(",")]
        secret = [
            k for k, n in enumerate(names) if _SQL_SECRET_COLUMN_RE.search(n) or _data_name(n)
        ]
        if head.start() < done or not secret:
            continue
        for off, line in _lines_from(text, head.end() + 1):
            done = off + len(line)
            cells = line.rstrip("\r").split("\t")
            if len(cells) != len(names):
                break
            for k in secret:
                if cells[k] != "\\N" and len(cells[k]) >= (4 if cells[k].isdigit() else 6):
                    at = off + sum(len(c) + 1 for c in cells[:k])
                    out.append(("sql_password", at, at + len(cells[k])))
    return out


_RST_BORDER_RE = re.compile(r"[ \t]*=+(?:[ \t]+=+)+[ \t]*\r?")


def _rst_table_spans(text: str) -> list[tuple[str, int, int]]:
    """Secret columns of a reStructuredText simple table (`=====  =====` borders)."""
    out: list[tuple[str, int, int]] = []
    lines = text.split("\n")
    columns: list[tuple[int, int | None]] = []  # of the secret columns, once in a table body
    pos, i = 0, 0
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    while i < len(lines):
        line = lines[i]
        if _RST_BORDER_RE.fullmatch(line):
            if columns:
                columns = []
            elif i + 2 < len(lines) and _RST_BORDER_RE.fullmatch(lines[i + 2]):
                starts = [m.start() for m in re.finditer(r"=+", line)]
                ends: list[int | None] = [*starts[1:], None]
                columns = [
                    (a, b)
                    for a, b in zip(starts, ends, strict=True)
                    if _key_cell(lines[i + 1][a:b].strip())
                ]
                i += 2
        else:
            for a, b in columns:
                value = line[a:b].strip()
                if _table_value_ok("password", value):
                    pos = offsets[i] + a + line[a:b].index(value)
                    out.append(("credential_column", pos, pos + len(value)))
        i += 1
    return out


#: A parent key whose scalar children are credentials under any name.
_CREDENTIAL_PARENT_RE = re.compile(
    r"(?im)^(?P<lead>[ \t]*(?:-[ \t]+)?)(?:(?:credentials|secrets|basic[-_]?auth(?:_users)?)[ \t]*:"
    r"|auth[ \t]*:[ \t]*\r?\n[ \t]+basic[ \t]*:)[ \t]*(?:#[^\n]*)?\r?$"
)
_CHILD_RE = re.compile(
    r"""[ \t]*(?:-[ \t]+)?["']?(?P<key>[\w.@-]{1,60})["']?[ \t]*:[ \t]+(?P<q>["']?)"""
    r"""(?P<value>[^\s"'#{}\[\]|>&*$<!%][^\s"']{5,1023})(?P=q)[ \t]*(?:#[^\n]*)?\r?"""
)
_NON_SECRET_CHILD_RE = re.compile(
    r"(?i)(?:user|username|login|email|name|file|path|dir|url|uri|host|server|type|id|ref|region"
    r"|provider|source|target|mode|namespace|version|description|registry|method|realm|image"
    r"|endpoint|arn|kind|algorithm|profile|scope|audience|issuer)$"
)


def _credential_child_spans(text: str) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    done = 0  # a nested parent was already walked with its outer one: stay linear
    for parent in _CREDENTIAL_PARENT_RE.finditer(text):
        if parent.start() < done:
            continue
        column = len(parent["lead"])
        for off, line in _lines_from(text, parent.end() + 1):
            body = line.strip()
            if body and len(line) - len(line.lstrip(" \t")) <= column:
                break
            done = off + len(line)
            m = _CHILD_RE.fullmatch(line)
            if (
                m
                and not _NON_SECRET_CHILD_RE.search(m["key"])
                and _json_secret_value_ok(m["value"])
            ):
                out.append(("CREDENTIAL_ASSIGNMENT", off + m.start("value"), off + m.end("value")))
    return out


#: ``The db_password is `x`.``, ``log in with password `x` ``
_PROSE_ENTRY_RE = re.compile(
    r"(?<![\w.-])(?P<name>[A-Za-z_][\w.-]{1,80}+)`?[ \t]+(?P<verb>(?:is|was)[ \t]+)?"
    r"`(?P<value>[^`\s]{6,256}+)`"
)


#: `setx NAME value` (cmd) and `set -gx NAME value` (fish).
_SHELL_SET_RE = re.compile(
    r"(?im)^[ \t]*+(?:setx(?:[ \t]+/m)?|set(?:[ \t]+-[a-z]++){1,3})[ \t]+"
    r"(?P<name>[A-Za-z_]\w{0,80}+)[ \t]+(?=[^\s-])"
)
#: `PASSWORDS[admin]=x`: one element of an array.
_SHELL_ELEMENT_RE = re.compile(
    r"(?m)^[ \t]*+(?P<name>[A-Za-z_]\w{0,80}+)\[[^\]\n]{0,80}+\]\+?=(?=[^\s(])"
)
#: `PASSWORD="$P"literal`: the literal glued after a quoted expansion (`"$D"/path` is not one).
_SHELL_GLUED_RE = re.compile(
    r"""(?<![\w.$-])(?P<name>[A-Za-z_]\w{0,80}+)\+?=(?:"\$(?:\w++|\{\w++\})")++["']?"""
    r"""(?P<value>[A-Za-z0-9][^\s"'$`;&|<>()\\]{5,255}+)"""
)
#: A bash array, `PASSWORDS=(a b)`, and its items: the quoted rules read the quoted ones.
_SHELL_ARRAY_RE = re.compile(
    r"(?<![\w.$-])(?P<name>[A-Za-z_]\w{0,80}+)\+?=\((?P<body>[^()]{0,4000}+)\)"
)
_SHELL_ITEM_RE = re.compile(
    r"""#[^\n]*+|"[^"]*+"|'[^']*+'|(?:\[[^\]\n]{0,80}+\]=)?(?P<value>[^\s"'#]{1,1024}+)"""
)
#: A value the shell fills in (`$TOKEN`, `$(cmd)`, `%1`, `!VAR!`). cmd never expands `$`.
_SHELL_EXPANSION_RE = re.compile(r"[$`(\[{<]|%[^%\s]++%|%~?\d|%%|![^!\s]++!")
_BATCH_EXPANSION_RE = re.compile(r"\$[({]|[`(\[{<]|%[^%\s]++%|%~?\d|%%|![^!\s]++!")


def _array_key(name: str) -> str:
    """The name of one item of `name`: `PASSWORDS` holds passwords, `DB_PASS` is one."""
    return name if name.lower().endswith("pass") else name.removesuffix("s").removesuffix("S")


def _shell_spans(text: str, name: str) -> list[tuple[str, int, int]]:
    """A shell or batch script's literal values, `;`, `&` and parentheses included."""
    out = _keyed_spans(text, "shell") + _multi_value_spans(text, "shell")
    for rx in (_SHELL_SET_RE, _SHELL_ELEMENT_RE):
        for m in rx.finditer(text):
            key = _array_key(m["name"])
            if _data_name(key):
                found = _value_at(text, m.end(), "", "shell")
                if found and _data_secret(key, found[2], found[3], calls=False):
                    out.append(("CREDENTIAL_ASSIGNMENT", found[0], found[1]))
    for m in _SHELL_ARRAY_RE.finditer(text):
        key = _array_key(m["name"])
        if _data_name(key):
            for item in _SHELL_ITEM_RE.finditer(text, *m.span("body")):
                value = item["value"]
                if value and value[0] != "-" and _data_secret(key, value, False, calls=False):
                    out.append(("CREDENTIAL_ASSIGNMENT", *item.span("value")))
    for m in _SHELL_GLUED_RE.finditer(text):
        if _data_name(m["name"]) and _data_secret(m["name"], m["value"], False, calls=False):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    expands = _BATCH_EXPANSION_RE if name.endswith((".bat", ".cmd")) else _SHELL_EXPANSION_RE
    return [f for f in out if not expands.match(text, f[1])]


def _prose_spans(text: str) -> list[tuple[str, int, int]]:
    """``The db_password is `x`.``, and a password right after its word."""
    out: list[tuple[str, int, int]] = []
    for m in _PROSE_ENTRY_RE.finditer(text):
        # no verb: only after a password word, and not a `VARIABLE_2` name
        plain = (
            _PASSWORD_NAME_RE.search(m["name"])
            and _has_digit_and_letter(m["value"])
            and not m["value"].isupper()
        )
        if (
            (m["verb"] or plain)
            and _data_name(m["name"])
            and _data_secret(m["name"], m["value"], True)
        ):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    return out


def _config_spans(text: str, path: str) -> list[tuple[str, int, int]]:
    """The rules that only the file's format makes safe (`_file_kind`)."""
    kind = _file_kind(path) if path else ""
    if not kind:
        return []
    name = path.replace("\\", "/").rpartition("/")[2].lower()
    out: list[tuple[str, int, int]] = []

    def add(rx: re.Pattern[str], test: Callable[[str], bool] | None = None) -> None:
        for m in rx.finditer(text):
            value = m.group("value")
            suffix = m.groupdict().get("suffix") or ""
            if _NON_SECRET_SUFFIX_RE.match(suffix) or _POINTER_SUFFIX_RE.match(suffix):
                continue  # `token_type,refresh_v2`
            if (test is None or test(value)) and not _JSON_PLACEHOLDER_RE.match(value):
                out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))

    if kind == "shell":
        return _shell_spans(text, name)
    if kind == "sql":
        return out + _keyed_spans(text, kind) + _named_spans(text, kind, name) + _copy_spans(text)
    out += _keyed_spans(text, kind)
    if kind == "ci":
        return out
    out += _named_spans(text, kind, name)
    if kind == "procfile":
        add(_FLAG_VALUE_RE, _cli_value_ok)
        return out
    add(_DIGIT_PASSWORD_RE)
    add(_QUOTED_ROUTING_KEY_RE, _opaque_key)
    if kind == "conf":
        add(_DIRECTIVE_RE, _json_secret_value_ok)
        add(_CONTINUED_RE, _json_secret_value_ok)
    for applies, rule, test in (
        (name.startswith("caddyfile"), _CADDY_RE, _cli_value_ok),
        (name.startswith("userlist"), _USERLIST_RE, _cli_value_ok),
        ("pgpass" in name, _PGPASS_RE, _cli_value_ok),
        (name.endswith((".http", ".rest")), _HTTP_BASIC_RE, _cli_value_ok),
        (name.endswith((".xml", ".config")), _MACHINE_KEY_RE, _cli_value_ok),
    ):
        if applies:
            add(rule, test)
    if kind == "doc":
        out += _rst_table_spans(text)
        out += _prose_spans(text)
    if kind == "yaml":
        out += _credential_child_spans(text)
    if name.endswith((".har", ".json")):
        for m in _HAR_COOKIE_RE.finditer(text):
            for pair in _COOKIE_PAIR_RE.finditer(text, *m.span("value")):
                if _COOKIE_NAME_RE.search(pair["name"]) and not _COOKIE_PLACEHOLDER_RE.match(
                    pair["value"]
                ):
                    out.append(("session_cookie", pair.start("value"), m.end("value")))
                    break
    return out


def redact_content(text: str, policy: str = "redact-match", path: str = "") -> tuple[str, int]:
    """Apply line-preserving redaction to text containing secrets.

    Args:
        text: Source code or chunk text.
        policy: 'redact-match', 'warn-only', or 'off'.
        path: The file the text came from, if any (see `scan_content_secrets`).

    Returns:
        (redacted_text, count_of_redacted_secrets).
    """
    if policy in ("off", "warn-only") or not text:
        return text, 0

    findings = scan_content_secrets(text, path)
    if not findings:
        return text, 0
    return _replace_spans(text, findings)


def _replace_spans(text: str, findings: list[tuple[str, int, int]]) -> tuple[str, int]:
    """`text` with a marker for each finding (sorted by start), and how many there are."""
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
    bounded = _bounded(value)
    for stype, pattern in CONTENT_SECRET_PATTERNS:
        if pattern.search(value) or pattern.search(bounded):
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
    r"\b([a-z][a-z0-9+.-]*://[^/\s:@]*:)([^/\s@]+(?:@[^/\s@?#]*)*)(@[^/\s]+)"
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


def _is_secret_key(key: str) -> bool:
    return bool(SECRET_KEY_RE.search(key or "")) and (key or "").lower() not in NON_SECRET_KEYS


#: A key naming a count of secrets (`total_tokens`, `max_keys`), not a secret itself.
_COUNT_KEY_RE = re.compile(
    r"(?i)(?:tokens|keys|count|total|size|limit|len|length)$|^(?:num|max|min|total|n)_"
)


def _redact_number(key: str, value: float) -> Any:
    # A short number is a count or a flag; 4+ digits can be a PIN or a numeric token.
    if (
        _is_secret_key(key)
        and not _COUNT_KEY_RE.search(key or "")
        and sum(c.isdigit() for c in str(value)) >= 4
    ):
        return redact(str(value), f"key:{clean_identifier(key)}")
    return value


def _child_key(parent: str, key: str) -> str:
    """A value nested under a secret-named parent stays under that name."""
    return parent if _is_secret_key(parent) else key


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
                    str(k): sanitize_value(_child_key(key, str(k)), v, depth=depth + 1, seen=seen)
                    for k, v in items[:MAX_CONTAINER_ITEMS]
                }
                truncated_dict["..."] = f"[truncated:+{len(items) - MAX_CONTAINER_ITEMS} items]"
                return truncated_dict
            return {
                str(k): sanitize_value(_child_key(key, str(k)), v, depth=depth + 1, seen=seen)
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

        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, (int, float)):
            return _redact_number(key, value)

        if isinstance(value, str):
            text = value
        else:
            try:
                text = str(value)
            except Exception:  # noqa: BLE001 - resilience boundary: arbitrary object __str__ failure must not crash sanitizer
                return f"[unprintable:{type(value).__name__}]"

        if _is_secret_key(key):
            return redact(text, f"key:{clean_identifier(key)}")

        if "://" in text and ("?" in text or "@" in text):
            text = sanitize_url(text)

        shape = _classify_secret_shape(text)
        if shape:
            return redact(text, shape)

        if ("/" in text or "\\" in text) and _is_secret_path(text):
            return f"[redacted:secret_path fp={_fingerprint(text)}]"

        # Scanned past the cut, as half a secret is not recognised as one, but
        # nothing that stands behind the cut is logged.
        cap = MAX_VALUE_CHARS
        found = scan_content_secrets(text[: cap + 4096])
        shown, _ = _replace_spans(text[:cap], [(t, a, min(b, cap)) for t, a, b in found if a < cap])
        return shown if len(text) <= cap else shown[:cap] + f"…[+{len(text) - cap} chars]"
    finally:
        if isinstance(value, (dict, list, tuple, set)):
            seen.discard(val_id)


def sanitize_params(params: Any) -> dict[str, Any]:
    """Sanitize a mapping of arguments/parameters for audit/event logs."""
    if not isinstance(params, dict):
        return {"_": sanitize_value("", params)} if params else {}
    seen = {id(params)}
    return {str(k): sanitize_value(str(k), v, seen=seen) for k, v in params.items()}
