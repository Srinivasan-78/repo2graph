"""Dedicated comprehensive hardening tests for secrets handling.

Covers:
- Issue 1 (#260): Secret exclusion secure-by-default across all artifact flows.
- Issue 2 (#261): Content-aware secret scanning and line-preserving redaction.
- Issue 3 (#262): Structured logging and audit log sanitization (depth/length/cycle guards, URL credentials, tokens).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import action_step_by_name, run_body

from repo2graph import security
from repo2graph.cli import main
from repo2graph.security import (
    MAX_CONTAINER_ITEMS,
    _is_secret_path,
    redact_content,
    sanitize_params,
    sanitize_url,
    sanitize_value,
    scan_content_secrets,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
if sys.platform == "win32":
    git_bash = (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
    )
    if git_bash.is_file():
        BASH = str(git_bash)
    elif BASH and "system32" in BASH.lower():
        BASH = None


# ---------------------------------------------------------------------------
# Issue 1 (#260): Secure-by-default path exclusion
# ---------------------------------------------------------------------------


def test_is_secret_path_detection():
    """Verify built-in secret filenames, extensions, and directory paths."""
    # Dotenv variations
    assert _is_secret_path(".env")
    assert _is_secret_path(".env.local")
    assert _is_secret_path(".env.production")
    assert _is_secret_path("config/.env.test")
    assert _is_secret_path("sub/dir/custom.env")

    # Sensitive key/cert/token files
    assert _is_secret_path("id_rsa")
    assert _is_secret_path("id_ecdsa")
    assert _is_secret_path("id_ed25519")
    assert _is_secret_path("server.key")
    assert _is_secret_path("cert.pem")
    assert _is_secret_path("bundle.pfx")
    assert _is_secret_path("token.secret")
    assert _is_secret_path("secret_key.txt")
    assert _is_secret_path("credentials.json")
    assert _is_secret_path("gcp_credentials.json")

    # Secret directories
    assert _is_secret_path(".ssh/id_rsa.pub")
    assert _is_secret_path(".aws/credentials")
    assert _is_secret_path(".gnupg/pubring.kbx")
    assert _is_secret_path("secrets/app.conf")

    # Extra keywords and dirs
    assert _is_secret_path("config/corp_api_token_vault.yaml", extra_keywords=["api_token_vault"])
    assert _is_secret_path("custom_keys/key.txt", extra_dirs=["custom_keys"])

    # Safe files must NOT match
    assert not _is_secret_path("src/index.ts")
    assert not _is_secret_path("src/tokenizer.py")
    assert not _is_secret_path("react-app-env.d.ts")
    assert not _is_secret_path("tests/test_audit.py")
    assert not _is_secret_path("README.md")
    assert not _is_secret_path("package.json")


def test_build_excludes_secrets_by_default(tmp_path: Path):
    """By default, repo2graph build drops secrets and records skipped_secret count."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("def hello(): return 'world'\n", encoding="utf8")
    (src / "service.py").write_text("class Service: pass\n", encoding="utf8")
    (src / ".env").write_text("DATABASE_URL=postgres://localhost/db\n", encoding="utf8")
    (src / ".env.local").write_text("SECRET=xyz\n", encoding="utf8")
    (src / "id_rsa").write_text("OPENSSH PRIVATE KEY\n", encoding="utf8")
    (src / "credentials.json").write_text('{"client_secret": "abc"}\n', encoding="utf8")
    (src / "server.pem").write_text("CERTIFICATE DATA\n", encoding="utf8")

    out = tmp_path / "out"
    rc = main(["build", str(src), "-o", str(out), "--formats", "jsonl,overview"])
    assert rc == 0

    stats_path = out / "agent" / "stats.json"
    assert stats_path.is_file()
    stats = json.loads(stats_path.read_text(encoding="utf8"))
    assert stats.get("skipped_secret") == 5

    manifest_path = out / "agent" / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    assert manifest.get("secret_filter_policy") == "redact-match"

    # Verify nodes.jsonl has no secret file nodes
    nodes_path = out / "agent" / "nodes.jsonl"
    nodes = [
        json.loads(line)
        for line in nodes_path.read_text(encoding="utf8").split("\n")
        if line.strip()
    ]
    indexed_paths = {n.get("path") for n in nodes if n.get("type") == "file"}
    assert "app.py" in indexed_paths
    assert "service.py" in indexed_paths
    assert ".env" not in indexed_paths
    assert ".env.local" not in indexed_paths
    assert "id_rsa" not in indexed_paths
    assert "credentials.json" not in indexed_paths
    assert "server.pem" not in indexed_paths


def test_build_include_secrets_flag(tmp_path: Path):
    """With --include-secrets, secret files are included and manifest records policy."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("def hello(): return 'world'\n", encoding="utf8")
    (src / ".env").write_text("DB_HOST=127.0.0.1\n", encoding="utf8")

    out = tmp_path / "out"
    rc = main(["build", str(src), "-o", str(out), "--formats", "jsonl", "--include-secrets"])
    assert rc == 0

    stats = json.loads((out / "agent" / "stats.json").read_text(encoding="utf8"))
    assert stats.get("skipped_secret", 0) == 0

    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert manifest.get("secret_filter_policy") == "include-secrets"

    nodes = [
        json.loads(line)
        for line in (out / "agent" / "nodes.jsonl").read_text(encoding="utf8").split("\n")
        if line.strip()
    ]
    indexed_paths = {n.get("path") for n in nodes if n.get("type") == "file"}
    assert ".env" in indexed_paths
    assert "app.py" in indexed_paths


def test_build_custom_secret_flags(tmp_path: Path):
    """Custom --secret-keyword and --secret-dir flags exclude targeted paths."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("def run(): pass\n", encoding="utf8")
    (src / "custom_auth_store.txt").write_text("token_secret = 123\n", encoding="utf8")
    corp_keys = src / "corp_keys"
    corp_keys.mkdir()
    (corp_keys / "prod.conf").write_text("key = abc\n", encoding="utf8")

    out = tmp_path / "out"
    rc = main(
        [
            "build",
            str(src),
            "-o",
            str(out),
            "--formats",
            "jsonl",
            "--secret-keyword",
            "auth_store",
            "--secret-dir",
            "corp_keys",
        ]
    )
    assert rc == 0

    nodes = [
        json.loads(line)
        for line in (out / "agent" / "nodes.jsonl").read_text(encoding="utf8").split("\n")
        if line.strip()
    ]
    indexed_paths = {n.get("path") for n in nodes if n.get("type") == "file"}
    assert "app.py" in indexed_paths
    assert "custom_auth_store.txt" not in indexed_paths
    assert "corp_keys/prod.conf" not in indexed_paths


# ---------------------------------------------------------------------------
# Issue 2 (#261): Content-aware secret scanning and redaction
# ---------------------------------------------------------------------------


def test_scan_content_secrets_matches():
    """Verify pattern matches for cloud keys, tokens, keys, DB URLs."""
    text = (
        "aws_key = 'AKIAIOSFODNN7EXAMPLE'\n"
        "gh_token = 'ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345'\n"
        "slack = 'xoxb-1234567890-abcdef123456'\n"
        "openai = 'sk-abcdefghijklmnopqrstuvwxyz1234567890'\n"
        "google = 'AIza" + "B" * 35 + "'\n"
        "db_url = 'postgres://user:secretPassword123@db.example.com:5432/app'\n"
    )
    matches = scan_content_secrets(text)
    match_types = {m[0] for m in matches}
    assert "aws_access_key" in match_types
    assert "github_token" in match_types
    assert "slack_token" in match_types
    assert "openai_key" in match_types
    assert "google_key" in match_types
    assert "DATABASE_PASSWORD" in match_types


def test_scan_content_secrets_returns_spans_not_plaintext():
    """A finding locates a credential; it must never carry one.

    Callers only count findings or report `f[0]`, so returning the matched
    bytes built a list of live credentials that existed solely to be thrown
    away -- and any later `emit(..., findings=findings)` would have shipped it
    verbatim. Offsets below are hand-counted against `text`: "tok = '" is 7
    characters, and the token is 36.
    """
    secret = "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
    text = f"tok = '{secret}'\n"

    findings = scan_content_secrets(text)

    assert findings == [("github_token", 7, 43)]
    # The span is the contract: a caller holding `text` can still recover it.
    _stype, start, end = findings[0]
    assert text[start:end] == secret
    assert all(secret not in part for f in findings for part in f if isinstance(part, str))


def test_redact_content_preserves_line_count():
    """Line preserving: text.split('\\n') count must match exactly before and after."""
    text = (
        "line 1: normal code\n"
        "line 2: api_key = 'AKIAIOSFODNN7EXAMPLE'\n"
        "line 3: -----BEGIN RSA PRIVATE KEY-----\n"
        "line 4: MIIEowIBAAKCAQEA0m...\n"
        "line 5: -----END RSA PRIVATE KEY-----\n"
        "line 6: normal ending\n"
    )
    redacted, count = redact_content(text)
    assert count >= 2
    assert text.split("\n") != redacted.split("\n")
    assert len(text.split("\n")) == len(redacted.split("\n"))
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "[REDACTED:aws_access_key" in redacted
    assert "line 1: normal code" in redacted
    assert "line 6: normal ending" in redacted


def test_chunking_with_secret_policy_redact(tmp_path: Path):
    """build_chunks with policy 'redact-match' redacts secrets in-place."""
    src = tmp_path / "src"
    src.mkdir()
    code = (
        "def connect():\n    token = 'ghp_0123456789abcdefghijklmnopqrstuvwxyz'\n    return token\n"
    )
    (src / "client.py").write_text(code, encoding="utf8")

    out = tmp_path / "out"
    rc = main(
        ["build", str(src), "-o", str(out), "--formats", "jsonl", "--secret-policy", "redact-match"]
    )
    assert rc == 0

    chunks_file = out / "agent" / "chunks.jsonl"
    assert chunks_file.is_file()
    lines = [
        json.loads(line)
        for line in chunks_file.read_text(encoding="utf8").split("\n")
        if line.strip()
    ]
    assert len(lines) >= 1
    found_redacted = False
    for chunk in lines:
        assert "ghp_0123456789" not in chunk["text"]
        if "[REDACTED:github_token" in chunk["text"]:
            found_redacted = True
    assert found_redacted


def test_chunking_with_secret_policy_exclude_file(tmp_path: Path):
    """build_chunks with policy 'exclude-file' skips chunks from infected file."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "clean.py").write_text("def ok(): return 42\n", encoding="utf8")
    (src / "leaky.py").write_text(
        "def leak(): token = 'ghp_0123456789abcdefghijklmnopqrstuvwxyz'\n", encoding="utf8"
    )

    out = tmp_path / "out"
    rc = main(
        ["build", str(src), "-o", str(out), "--formats", "jsonl", "--secret-policy", "exclude-file"]
    )
    assert rc == 0

    chunks_file = out / "agent" / "chunks.jsonl"
    lines = [
        json.loads(line)
        for line in chunks_file.read_text(encoding="utf8").split("\n")
        if line.strip()
    ]
    paths = {c["path"] for c in lines}
    assert "clean.py" in paths
    assert "leaky.py" not in paths


def test_false_positive_resistance():
    """Ordinary programming patterns must NOT be falsely identified or redacted."""
    safe_snippets = [
        "token = get_token()",
        "api_key: str | None = None",
        "def authenticate(password: str) -> bool: pass",
        "import tokenizer",
        "MAX_TOKEN_LENGTH = 512",
        "from transformers import AutoTokenizer",
    ]
    for s in safe_snippets:
        matches = scan_content_secrets(s)
        assert matches == [], f"False positive in {s!r}: {matches}"
        redacted, count = redact_content(s)
        assert redacted == s
        assert count == 0


# ---------------------------------------------------------------------------
# #338: the assignment guard skipped lowercase alphanumeric/hex secrets
#
# `ASSIGNMENT_RE`'s "is this just a plain identifier" gate used to be
# `re.fullmatch(r"[a-z0-9_]+", secret)`. A lowercase hex/alphanumeric secret
# -- an md5 hash, a lowercase API key -- matches that character class too, so
# the `not re.fullmatch(...)` guard was False and the digits-and-letters
# check below it never ran. Only a secret with an uppercase character (or a
# non-alnum char) ever reached the check. Fixed to `[a-z_]+`: a pure word
# (no digit) is still excluded; a lowercase token with digits now is not.
# ---------------------------------------------------------------------------


def test_lowercase_hex_assignment_is_detected():
    """The exact repro from #338: an all-lowercase hex value must be flagged."""
    text = 'api_key = "abcdef12345678901234567890123456"'
    findings = scan_content_secrets(text)
    assert findings == [("CREDENTIAL_ASSIGNMENT", 11, 43)]
    assert text[11:43] == "abcdef12345678901234567890123456"


def test_mixed_case_assignment_still_detected():
    """The pre-fix behaviour (one uppercase char flips detection on) must hold too."""
    text = 'api_key = "Abcdef12345678901234567890123456"'
    findings = scan_content_secrets(text)
    assert findings == [("CREDENTIAL_ASSIGNMENT", 11, 43)]


def test_lowercase_alphanumeric_api_key_is_redacted():
    text = 'api_key = "4f6a8b1c2d3e4f5a6b7c8d9e0f1a2b3c"'
    redacted, count = redact_content(text)
    assert count == 1
    assert "4f6a8b1c2d3e4f5a6b7c8d9e0f1a2b3c" not in redacted
    assert "[REDACTED:CREDENTIAL_ASSIGNMENT]" in redacted


@pytest.mark.parametrize(
    "text",
    [
        'default_option = "none"',
        'auth_key = "plainwordnodigitshere"',
        'secret = "just_snake_case_words_only"',
    ],
)
def test_pure_word_assignments_stay_ignored(text):
    """Plain identifiers/words -- no digit at all -- must still be ignored.

    This is the regression guard: a fix that widens detection to *any*
    lowercase string (not just ones mixing letters and digits) would flag
    these, which is exactly the false-positive failure mode this module must
    avoid.
    """
    assert scan_content_secrets(text) == []
    redacted, count = redact_content(text)
    assert redacted == text
    assert count == 0


# ---------------------------------------------------------------------------
# #368: modern vendor key prefixes and secret config paths
# ---------------------------------------------------------------------------

# One fixture per added prefix: (secret_type, sample_text). Built with
# structurally-invalid-but-shaped values (repeated filler characters) so
# nothing here resembles a live credential.
_VENDOR_FIXTURES: tuple[tuple[str, str], ...] = (
    ("anthropic_key", "sk-ant-" + "A" * 24),
    ("github_fine_grained_pat", "github_pat_" + "A" * 24),
    ("gitlab_token", "glpat-" + "A" * 24),
    ("google_oauth_client_secret", "GOCSPX-" + "A" * 24),
    ("stripe_key", "sk_live_" + "A" * 24),
    ("stripe_key", "rk_live_" + "A" * 24),
    ("stripe_webhook_secret", "whsec_" + "A" * 24),
    ("npm_token", "npm_" + "A" * 24),
    ("pypi_token", "pypi-AgEIcHlwaS5vcmc" + "A" * 24),
    ("huggingface_token", "hf_" + "A" * 24),
    ("digitalocean_token", "dop_v1_" + "a" * 24),
    ("shopify_token", "shpat_" + "a" * 24),
    ("shopify_token", "shpss_" + "a" * 24),
    ("sendgrid_key", "SG." + "A" * 20 + "." + "B" * 20),
    ("telegram_bot_token", "123456789:" + "A" * 35),
)


@pytest.mark.parametrize("expected_type,secret", _VENDOR_FIXTURES)
def test_vendor_prefix_is_scanned(expected_type, secret):
    text = f'token = "{secret}"'
    findings = scan_content_secrets(text)
    types = {f[0] for f in findings}
    assert expected_type in types, f"{secret!r} not detected as {expected_type}: {findings}"


@pytest.mark.parametrize("expected_type,secret", _VENDOR_FIXTURES)
def test_vendor_prefix_is_redacted_preserving_lines(expected_type, secret):
    """redact-match redacts the fixture and the newline count is unchanged."""
    text = f"line one\ntoken = '{secret}'\nline three\n"
    redacted, count = redact_content(text)
    assert count >= 1
    assert secret not in redacted
    assert f"[REDACTED:{expected_type}]" in redacted
    assert len(text.split("\n")) == len(redacted.split("\n"))
    assert "line one" in redacted
    assert "line three" in redacted


def test_anthropic_key_types_correctly_not_as_generic_openai():
    """`sk-ant-...` must be typed as anthropic_key, not the looser openai_key.

    Both patterns match the same span; this is the ordering/dedup contract
    documented next to CONTENT_SECRET_PATTERNS in security.py.
    """
    secret = "sk-ant-" + "A" * 24
    redacted, count = redact_content(f'x = "{secret}"')
    assert count == 1
    assert "[REDACTED:anthropic_key]" in redacted
    assert "openai_key" not in redacted


# _is_secret_path: one assertion per new path form added for #368.
@pytest.mark.parametrize(
    "path",
    [
        ".pypirc",
        "home/.pypirc",
        ".terraformrc",
        "opt/.terraformrc",
        "server.keytab",
        "keys/server.keytab",
        "putty.ppk",
        "keys/putty.ppk",
        ".docker/config.json",
        "home/user/.docker/config.json",
        ".m2/settings.xml",
        "project/.m2/settings.xml",
        ".gradle/gradle.properties",
        "repo/.gradle/gradle.properties",
        ".config/gh/hosts.yml",
        "home/.config/gh/hosts.yml",
    ],
)
def test_new_secret_paths_are_detected(path):
    assert _is_secret_path(path), f"{path!r} should be classified as a secret path"


@pytest.mark.parametrize(
    "path",
    [
        # The vendor-path match is deliberately narrow: sibling files in the
        # same dot-directory that are not the documented credential file must
        # stay unflagged, or an entire tool-config directory gets dropped
        # from every build for no reason.
        ".docker/daemon.json",
        ".config/gh/config.yml",
        "gradle.properties",  # bare filename outside a .gradle/ dir
        "settings.xml",  # bare filename outside a .m2/ dir
        "src/hosts.yml",
    ],
)
def test_sibling_files_in_vendor_dirs_stay_unflagged(path):
    assert not _is_secret_path(path), f"{path!r} should NOT be classified as a secret path"


# ---------------------------------------------------------------------------
# False-positive corpus for the widened detection (#338 + #368)
#
# A false positive here is worse than a false negative: it silently drops
# real source text out of every RAG pack (CONTRIBUTING.md). Every item below must
# come back clean from both the scanner and the redactor.
# ---------------------------------------------------------------------------

FALSE_POSITIVE_CORPUS: tuple[str, ...] = (
    # git-style SHAs (hex, no vendor prefix)
    "commit_sha = '4f6a8b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a'",
    "parent = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'",
    # UUIDs
    'request_id = "550e8400-e29b-41d4-a716-446655440000"',
    "trace_id: 6ba7b810-9dad-11d1-80b4-00c04fd430c8",
    # base64 asset blobs
    "icon = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1"
    "HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='",
    # lockfile integrity hashes (npm/yarn style)
    "integrity sha512-abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ+/==",
    "resolved 'https://registry.npmjs.org/foo/-/foo-1.0.0.tgz'",
    # CSS colors
    "color: #ffffff; background: #123abc;",
    # npm/huggingface environment-variable *names*, not token values
    "npm_config_registry=https://registry.npmjs.org/",
    "npm_package_version=1.2.3",
    "hf_dataset_cache_dir=/tmp/cache",
    "hf_home = os.environ.get('HF_HOME')",
    # ordinary identifiers and test fixtures
    "api_key: str | None = None",
    "def authenticate(password: str) -> bool: pass",
    "MAX_TOKEN_LENGTH = 512",
    "from transformers import AutoTokenizer",
    "token = get_token()",
    'default_option = "none"',
    'snake_case_identifier_without_digits = "just_a_plain_word"',
    'secret_type = "database_url"',
)


@pytest.mark.parametrize("text", FALSE_POSITIVE_CORPUS)
def test_false_positive_corpus_stays_clean(text):
    findings = scan_content_secrets(text)
    assert findings == [], f"False positive in {text!r}: {findings}"
    redacted, count = redact_content(text)
    assert redacted == text
    assert count == 0


# ---------------------------------------------------------------------------
# Issue 3 (#262): Audit and logging sanitization
# ---------------------------------------------------------------------------


def test_sanitization_depth_and_cycle_limits():
    """sanitize_params handles circular references and depth recursion safely."""
    # Deeply nested structure > 12 levels
    deep = {}
    curr = deep
    for _i in range(16):
        curr["nest"] = {}
        curr = curr["nest"]
    curr["val"] = "deep_secret"

    sanitized = sanitize_params(deep)
    # Check that it terminated and contains depth truncation marker
    assert "[truncated:depth]" in str(sanitized)

    # Circular reference
    circ: dict = {"name": "circ"}
    circ["self"] = circ
    sanitized_circ = sanitize_params(circ)
    assert sanitized_circ["name"] == "circ"
    assert sanitized_circ["self"] == "[circular:ref]"


def test_sanitization_container_item_limit():
    """Containers exceeding MAX_CONTAINER_ITEMS are capped."""
    big_list = list(range(200))
    sanitized = sanitize_value("", big_list)
    assert isinstance(sanitized, list)
    assert len(sanitized) == MAX_CONTAINER_ITEMS + 1
    assert sanitized[-1].startswith("[truncated:+")


def test_sanitization_url_credentials():
    """URLs with credentials have passwords scrubbed."""
    raw_url = "https://admin:SuperSecretPass123!@git.company.internal/org/repo.git"
    sanitized = sanitize_url(raw_url)
    assert "SuperSecretPass123" not in sanitized
    assert "[redacted:password]" in sanitized
    assert "git.company.internal/org/repo.git" in sanitized


def test_low_entropy_password_in_code_redaction():
    """Low-entropy passwords assigned to sensitive variable names in code are redacted."""
    src = 'DB_PASSWORD = "hunter2"\npassword = "secret123"\napi_key = "abc12345"\n'
    redacted, count = redact_content(src, policy="redact-match")
    assert "hunter2" not in redacted
    assert "secret123" not in redacted
    assert count == 3


# ---------------------------------------------------------------------------
# Action.yml integration tests
# ---------------------------------------------------------------------------


_action_step_by_name = action_step_by_name
_run_body = run_body


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_yml_secret_flags_forwarding(tmp_path: Path):
    """Verify action.yml passes --include-secrets and --secret-policy when configured."""
    action_yml = REPO_ROOT / "action.yml"
    body = _run_body(_action_step_by_name(action_yml.read_text(encoding="utf8"), "Build the graph"))

    log = tmp_path / "r2g-calls.log"
    script = (
        'repo2graph() { printf "%s\\x1f" "$@" >> "$R2G_LOG"; printf "\\n" >> "$R2G_LOG"; echo \'{"nodes": 1, "edges": 0, "chunks": 1}\'; }\n'
        + body
    )
    env = dict(os.environ)
    env.update(
        GH_TOKEN="",
        R2G_REPO="",
        R2G_REF="",
        R2G_PATH=".",
        R2G_OUT=str(tmp_path / "out"),
        R2G_FORMATS="jsonl",
        R2G_HISTORY="0",
        R2G_INCLUDE="",
        R2G_EXCLUDE="",
        R2G_INCLUDE_SECRETS="True",  # test case-insensitive truthiness
        R2G_SECRET_POLICY="exclude-file",
        R2G_LOG=str(log),
        GITHUB_OUTPUT=str(tmp_path / "github_output.txt"),
        SUMMARY_FILE=str(tmp_path / "summary.json"),
    )
    (tmp_path / "summary.json").write_text(
        '{"nodes": 1, "edges": 0, "chunks": 1}\n', encoding="utf8"
    )

    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    calls = []
    for line in log.read_text(encoding="utf8").split("\n"):
        if line:
            calls.append(line.split("\x1f")[:-1])

    assert len(calls) == 1
    call = calls[0]
    assert "--include-secrets" in call
    assert "--secret-policy" in call
    policy_idx = call.index("--secret-policy")
    assert call[policy_idx + 1] == "exclude-file"


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_yml_multiline_include_exclude_forwarding(tmp_path: Path):
    """C7: Verify multi-line include/exclude inputs apply in full."""
    action_yml = REPO_ROOT / "action.yml"
    body = _run_body(_action_step_by_name(action_yml.read_text(encoding="utf8"), "Build the graph"))

    log = tmp_path / "r2g-calls.log"
    script = (
        'repo2graph() { printf "%s\\x1f" "$@" >> "$R2G_LOG"; printf "\\n" >> "$R2G_LOG"; echo \'{"nodes": 1, "edges": 0, "chunks": 1}\'; }\n'
        + body
    )
    env = dict(os.environ)
    env.update(
        GH_TOKEN="",
        R2G_REPO="",
        R2G_REF="",
        R2G_PATH=".",
        R2G_OUT=str(tmp_path / "out"),
        R2G_FORMATS="jsonl",
        R2G_HISTORY="0",
        R2G_INCLUDE="src/**\nlib/**",
        R2G_EXCLUDE="secret_dir/**\n**/passwords/**",
        R2G_INCLUDE_SECRETS="false",
        R2G_SECRET_POLICY="redact-match",
        R2G_LOG=str(log),
        GITHUB_OUTPUT=str(tmp_path / "github_output.txt"),
        SUMMARY_FILE=str(tmp_path / "summary.json"),
    )
    (tmp_path / "summary.json").write_text(
        '{"nodes": 1, "edges": 0, "chunks": 1}\n', encoding="utf8"
    )

    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    calls = []
    for line in log.read_text(encoding="utf8").split("\n"):
        if line:
            calls.append(line.split("\x1f")[:-1])

    assert len(calls) == 1
    call = calls[0]
    # Check that both lines of include are forwarded
    assert "--include" in call
    inc_idx = call.index("--include")
    assert "src/**" in call[inc_idx:]
    assert "lib/**" in call[inc_idx:]

    # Check that both lines of exclude are forwarded
    assert "--exclude" in call
    exc_idx = call.index("--exclude")
    assert "secret_dir/**" in call[exc_idx:]
    assert "**/passwords/**" in call[exc_idx:]


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_yml_resource_caps_and_secret_rules_forwarding(tmp_path: Path):
    """C11: Verify action.yml passes resource caps and secret rule flags."""
    action_yml = REPO_ROOT / "action.yml"
    body = _run_body(_action_step_by_name(action_yml.read_text(encoding="utf8"), "Build the graph"))

    log = tmp_path / "r2g-calls.log"
    script = (
        'repo2graph() { printf "%s\\x1f" "$@" >> "$R2G_LOG"; printf "\\n" >> "$R2G_LOG"; echo \'{"nodes": 1, "edges": 0, "chunks": 1}\'; }\n'
        + body
    )
    env = dict(os.environ)
    env.update(
        GH_TOKEN="",
        R2G_REPO="",
        R2G_REF="",
        R2G_PATH=".",
        R2G_OUT=str(tmp_path / "out"),
        R2G_FORMATS="jsonl",
        R2G_HISTORY="0",
        R2G_INCLUDE="",
        R2G_EXCLUDE="",
        R2G_INCLUDE_SECRETS="false",
        R2G_SECRET_POLICY="redact-match",
        R2G_MAX_CHUNKS="100",
        R2G_MAX_NODES="500",
        R2G_MAX_TOTAL_BYTES="1048576",
        R2G_MAX_BUILD_SECONDS="30",
        R2G_LIMIT_POLICY="warn",
        R2G_SECRET_KEYWORDS="apikey internal_cred",
        R2G_SECRET_DIRS="super_secret_dir",
        R2G_SMOKE_CHECK="false",
        R2G_LOG=str(log),
        GITHUB_OUTPUT=str(tmp_path / "github_output.txt"),
        SUMMARY_FILE=str(tmp_path / "summary.json"),
    )
    (tmp_path / "summary.json").write_text(
        '{"nodes": 1, "edges": 0, "chunks": 1}\n', encoding="utf8"
    )

    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    calls = []
    for line in log.read_text(encoding="utf8").split("\n"):
        if line:
            calls.append(line.split("\x1f")[:-1])

    assert len(calls) == 1
    call = calls[0]
    assert "--max-chunks" in call and call[call.index("--max-chunks") + 1] == "100"
    assert "--max-nodes" in call and call[call.index("--max-nodes") + 1] == "500"
    assert "--max-total-bytes" in call and call[call.index("--max-total-bytes") + 1] == "1048576"
    assert "--max-build-seconds" in call and call[call.index("--max-build-seconds") + 1] == "30"
    assert "--limit-policy" in call and call[call.index("--limit-policy") + 1] == "warn"
    assert "--secret-keyword" in call and "apikey" in call
    assert "--secret-keyword" in call and "internal_cred" in call
    assert "--secret-dir" in call and "super_secret_dir" in call


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_yml_smoke_check(tmp_path: Path):
    """Smoke check fails when discovery is not git or symbols is 0."""
    action_yml = REPO_ROOT / "action.yml"
    body = _run_body(_action_step_by_name(action_yml.read_text(encoding="utf8"), "Build the graph"))

    out_dir = tmp_path / "out"
    agent_dir = out_dir / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    stats_file = agent_dir / "stats.json"

    # Case 1: Non-git discovery mode fails
    stats_file.write_text(json.dumps({"discovery": "walk", "symbol:function": 5}), encoding="utf8")
    log = tmp_path / "r2g-calls.log"
    script = (
        'repo2graph() { printf "%s\\x1f" "$@" >> "$R2G_LOG"; printf "\\n" >> "$R2G_LOG"; echo \'{"nodes": 1, "edges": 0, "chunks": 1}\'; }\n'
        + body
    )
    env = dict(os.environ)
    env.update(
        GH_TOKEN="",
        R2G_REPO="",
        R2G_REF="",
        R2G_PATH=".",
        R2G_OUT=str(out_dir),
        R2G_FORMATS="jsonl",
        R2G_HISTORY="0",
        R2G_INCLUDE="",
        R2G_EXCLUDE="",
        R2G_INCLUDE_SECRETS="false",
        R2G_SECRET_POLICY="redact-match",
        R2G_SMOKE_CHECK="true",
        R2G_LOG=str(log),
        GITHUB_OUTPUT=str(tmp_path / "github_output.txt"),
        SUMMARY_FILE=str(tmp_path / "summary.json"),
    )
    (tmp_path / "summary.json").write_text(
        '{"nodes": 1, "edges": 0, "chunks": 1}\n', encoding="utf8"
    )

    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode != 0
    assert "Smoke check failed: discovery mode was 'walk', expected 'git'" in proc.stderr

    # Case 2: Zero symbols fails
    stats_file.write_text(json.dumps({"discovery": "git"}), encoding="utf8")
    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode != 0
    assert "Smoke check failed: index produced 0 symbols" in proc.stderr

    # Case 3: Valid discovery git with symbols passes
    stats_file.write_text(json.dumps({"discovery": "git", "symbol:function": 10}), encoding="utf8")
    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_yml_incremental_and_parse_policy_forwarding(tmp_path: Path):
    """Verify action.yml passes --incremental, --parse-policy, and --max-call-candidates (#346)."""
    action_yml = REPO_ROOT / "action.yml"
    body = _run_body(_action_step_by_name(action_yml.read_text(encoding="utf8"), "Build the graph"))

    log = tmp_path / "r2g-calls.log"
    script = (
        'repo2graph() { printf "%s\\x1f" "$@" >> "$R2G_LOG"; printf "\\n" >> "$R2G_LOG"; echo \'{"nodes": 1, "edges": 0, "chunks": 1}\'; }\n'
        + body
    )
    env = dict(os.environ)
    env.update(
        GH_TOKEN="",
        R2G_REPO="",
        R2G_REF="",
        R2G_PATH=".",
        R2G_OUT=str(tmp_path / "out"),
        R2G_FORMATS="jsonl",
        R2G_HISTORY="0",
        R2G_INCLUDE="",
        R2G_EXCLUDE="",
        R2G_INCLUDE_SECRETS="false",
        R2G_SECRET_POLICY="redact-match",
        R2G_INCREMENTAL="TRUE",  # case-insensitive check
        R2G_PARSE_POLICY="strict",
        R2G_MAX_CALL_CANDIDATES="3",
        R2G_LOG=str(log),
        GITHUB_OUTPUT=str(tmp_path / "github_output.txt"),
        SUMMARY_FILE=str(tmp_path / "summary.json"),
    )
    (tmp_path / "summary.json").write_text(
        '{"nodes": 1, "edges": 0, "chunks": 1}\n', encoding="utf8"
    )

    proc = subprocess.run(
        [BASH, "-c", script], cwd=str(tmp_path), env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    calls = []
    for line in log.read_text(encoding="utf8").split("\n"):
        if line:
            calls.append(line.split("\x1f")[:-1])

    assert len(calls) == 1
    call = calls[0]
    assert "--incremental" in call
    assert "--parse-policy" in call
    assert call[call.index("--parse-policy") + 1] == "strict"
    assert "--max-call-candidates" in call
    assert call[call.index("--max-call-candidates") + 1] == "3"


# ---------------------------------------------------------------------------
# PEM pairing: correctness, and the cost of getting it wrong
#
# The single-pattern form (BEGIN, then a lazy [\s\S]*? to an optional END) is
# quadratic on input that repeats BEGIN without ever supplying an END: each
# BEGIN re-scans the whole remaining text before the optional group gives up.
# Repository content is attacker-supplied on every build and max_file_bytes
# defaults to 1.5 MB, so one committed file cost minutes of CPU per build.
# ---------------------------------------------------------------------------

BEGIN_PEM = "-----BEGIN RSA PRIVATE KEY-----"  # 31 chars
END_PEM = "-----END RSA PRIVATE KEY-----"  # 29 chars


def test_a_complete_pem_block_spans_begin_through_end():
    """Offsets hand-derived: 31 + len("\nBODY\n") + 29 == 66."""
    text = BEGIN_PEM + "\nBODY\n" + END_PEM
    assert len(text) == 66
    assert security._pem_spans(text) == [(0, 66)]
    assert ("private_key", 0, 66) in security.scan_content_secrets(text)


def test_an_unterminated_pem_block_spans_only_its_header():
    """No END means the header alone, which is what the optional group gave."""
    text = BEGIN_PEM + "\nnot actually a key\n"
    assert security._pem_spans(text) == [(0, 31)]


def test_a_begin_nested_inside_a_block_is_not_reported_twice():
    """finditer never restarts inside a match it already made; nor does this."""
    text = BEGIN_PEM + "\n" + BEGIN_PEM + "\n" + END_PEM
    spans = security._pem_spans(text)
    assert len(spans) == 1
    assert spans[0] == (0, len(text))


def test_two_separate_pem_blocks_pair_independently():
    one = BEGIN_PEM + "\nA\n" + END_PEM
    text = one + "\nfiller\n" + one
    spans = security._pem_spans(text)
    assert spans == [(0, len(one)), (len(one) + 8, len(text))]


def test_repeated_begin_without_end_stays_linear():
    """The detector for the quadratic form.

    At 200k characters the paired scan takes tens of milliseconds; the lazy
    single-pattern form took ~8 seconds, and ~8 minutes at the 1.5 MB file
    ceiling. The bound below sits far from both, so it survives a slow CI box
    without going vacuous.
    """
    text = (BEGIN_PEM + "\n") * (200_000 // 32)

    start = time.process_time()
    findings = security.scan_content_secrets(text)
    elapsed = time.process_time() - start

    assert elapsed < 3.0, f"scan took {elapsed:.2f}s; the quadratic form is back"
    # Every BEGIN is still reported -- fast and wrong would be worse.
    assert len(findings) == 200_000 // 32
    assert {f[0] for f in findings} == {"private_key"}


def test_repeated_incomplete_begin_header_stays_linear():
    """`PEM_BEGIN_RE` itself must not backtrack, which the test above cannot see.

    That one feeds *complete* `-----BEGIN RSA PRIVATE KEY-----` headers, which
    match on the first try with no backtracking -- it detects the `_pem_spans`
    pairing fix, not the anchor regex. The quadratic input is an *incomplete*
    header: `[-A-Z0-9_ ]` contains every character of `PRIVATE KEY`, so at each
    of the n/11 offsets where `-----BEGIN ` matches, the engine walks the whole
    remaining tail before failing. Measured on the unbounded `*` form: 1.10 s at
    107 KB, 17.6 s at 440 KB, ~90 s at 1 MB -- all inside the HTTP server's
    1 MB `MAX_BODY_BYTES`, and reachable *before* authentication because
    `_reject` sanitises the rejected request's own fields on the way to the 401.

    Input size is chosen so the two regimes cannot overlap on a slow box. At
    440 KB this whole scan measures ~0.21 s bounded and ~17.6 s unbounded, so the
    5 s ceiling sits ~24x above the fixed cost and ~3.5x below the regression --
    and a slower box pushes the unbounded number *up*, so it only sharpens.

    A 110 KB input would not work: the unbounded form takes ~1.07 s there, which
    passes a 2 s assertion. An earlier draft of this test did exactly that and
    stayed green against the very regex it was written to catch.
    """
    # 440 KB of incomplete headers, still inside the server's 1 MB body cap.
    text = "-----BEGIN " * 40_000

    start = time.process_time()
    findings = security.scan_content_secrets(text)
    elapsed = time.process_time() - start

    assert elapsed < 5.0, (
        f"scan took {elapsed:.2f}s on {len(text) // 1024}KB of incomplete "
        f"'-----BEGIN ' headers; PEM_BEGIN_RE's label quantifier is unbounded again"
    )
    # An incomplete header is not a secret, so nothing is reported.
    assert findings == []


@pytest.mark.parametrize(
    "label", ["", "RSA ", "DSA ", "EC ", "OPENSSH ", "ENCRYPTED ", "ENCRYPTED RSA "]
)
def test_every_real_pem_label_is_still_matched(label):
    """Bounding the quantifier must not narrow what counts as a private key."""
    header = f"-----BEGIN {label}PRIVATE KEY-----"
    assert security.PEM_BEGIN_RE.fullmatch(header), header
    assert security.PEM_END_RE.fullmatch(header.replace("BEGIN", "END"))


def test_redact_content_on_repeated_begin_stays_linear():
    """redact_content runs the scan and then rewrites; both must stay bounded.

    Sized at 200k, not 100k: at 100k the quadratic form takes ~2s, which slips
    under this bound and makes the test a detector in name only. At 200k the
    fixed form takes ~0.8s and the quadratic one ~8s.

    CPU time, not wall clock, in all three tests here: under `-n auto` on a
    shared Windows runner, preemption alone pushed the fixed form to 13s.
    """
    text = (BEGIN_PEM + "\n") * (200_000 // 32)

    start = time.process_time()
    redacted, count = security.redact_content(text)
    elapsed = time.process_time() - start

    assert elapsed < 5.0, f"redact took {elapsed:.2f}s"
    assert count == 200_000 // 32
    assert BEGIN_PEM not in redacted
    assert len(text.split("\n")) == len(redacted.split("\n"))


# ---------------------------------------------------------------------------
# NON_SECRET_KEYS: the audit log must stay readable
#
# SECRET_KEY_RE matches by substring, so `auth_modes` (which auth is in force)
# and `budget_tokens` (a count) were redacted -- costing an operator the two
# fields they most want when reading the log back, and telling them nothing.
# ---------------------------------------------------------------------------


def test_shape_describing_fields_are_not_redacted():
    """These name a shape; they never hold a credential."""
    assert sanitize_value("auth_modes", ["none", "token"]) == ["none", "token"]
    assert sanitize_value("budget_tokens", "4000") == "4000"
    assert sanitize_value("result_tokens", "1234") == "1234"


@pytest.mark.parametrize(
    "key",
    [
        "auth",
        "auth_token",
        "authorization",
        "password",
        "passwd",
        "api_key",
        "apikey",
        "secret",
        "credential",
        "session",
        "cookie",
        "bearer",
        "signature",
        "access_key",
        "private_key",
        "AUTH_TOKEN",
        "Authorization",
    ],
)
def test_the_allowlist_does_not_weaken_the_key_rule(key):
    """Every credential-shaped name still redacts, in any casing."""
    out = sanitize_value(key, "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345")
    assert out.startswith(f"[redacted:key:{key}"), out


def test_an_allowlisted_key_still_has_its_value_inspected():
    """Allowlisting the *name* must not blind the value checks.

    A credential that turns up under one of these names is still caught by the
    shape rules -- the allowlist skips the name test, not the rest.
    """
    got = sanitize_value("auth_modes", "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345")
    assert got.startswith("[redacted:github_token")

    got_url = sanitize_value("budget_tokens", "postgres://u:pw123456@host/db")
    assert got_url.startswith("[redacted:")
    assert "pw123456" not in got_url


def test_every_allowlisted_key_actually_matches_the_regex():
    """An entry that does not match SECRET_KEY_RE is dead weight.

    It would silently suggest the name is dangerous when the general rule
    never flagged it, which is how an allowlist rots into a list of guesses.
    """
    from repo2graph.security import NON_SECRET_KEYS, SECRET_KEY_RE

    for key in NON_SECRET_KEYS:
        assert SECRET_KEY_RE.search(key), f"{key!r} never needed allowlisting"
        assert key == key.lower(), f"{key!r} must be lowercased to be matched"


# ---------------------------------------------------------------------------
# Terraform state / vars and JSON `"password": "..."` pairs (audit round 1)
# ---------------------------------------------------------------------------

TF_PASSWORD = "Xq9vLm2PzR7tKw4N"
JSON_PASSWORD = "Hk3pQz8WmN2vLr7T"


@pytest.mark.parametrize(
    "path",
    [
        "terraform.tfstate",
        "infra/terraform.tfstate.backup",
        "prod.tfvars",
        "terraform.tfvars",
        "env/staging.auto.tfvars",
        "vars.tfvars.json",
        "auth.json",
        "wp-config.php",
        "config/credentials.yml.enc",
        "keys/proj-firebase-adminsdk-a1b2c.json",
        "firebase-adminsdk.json",
        "htpasswd",
        ".htpasswd",
        "key.json",
    ],
)
def test_terraform_and_vendor_credential_files_are_secret(path):
    assert _is_secret_path(path), path


@pytest.mark.parametrize(
    "path",
    [
        "main.tf",
        "variables.tf",
        "src/auth.py",
        "keys.json",
        "keymap.json",
        "tokenizer.json",
        "adminsdk.py",
        "wp-content/functions.php",
        "backup.py",
        "notes.py.backup.py",
    ],
)
def test_neighbouring_ordinary_files_stay_indexable(path):
    assert not _is_secret_path(path), path


@pytest.mark.parametrize(
    "text",
    [
        f'{{"password": "{JSON_PASSWORD}"}}',
        f'"db_password":"{JSON_PASSWORD}"',
        f'  "client_secret" : "{JSON_PASSWORD}",',
        f'"apiKey": "{JSON_PASSWORD}"',
        f'"access_key": "{JSON_PASSWORD}"',
        # JSON escapes inside the value: `\n` and `\"` as two characters each.
        rf'"private_key": "-----BEGIN\n{JSON_PASSWORD}"',
        rf'"password": "a\"{JSON_PASSWORD}"',
    ],
)
def test_json_credential_pairs_are_redacted(text):
    out, n = redact_content(text)
    assert n == 1
    assert JSON_PASSWORD not in out
    assert "[REDACTED:CREDENTIAL_JSON]" in out
    assert out.count("\n") == text.count("\n")


@pytest.mark.parametrize(
    "text",
    [
        '"password": "Enter your password"',  # i18n prose
        '"password": "Passwort"',  # i18n label: no digit, two classes
        '"tokenType": "access-token"',
        '"client_secret": "${CLIENT_SECRET}"',
        '"password": "{{ vault_password }}"',
        '"apiKey": "********"',
        '"max_tokens": "12345678"',  # a number, not a credential
        '"password": "short1"',  # under 8 characters
    ],
)
def test_json_placeholders_and_prose_are_left_alone(text):
    assert redact_content(text) == (text, 0)


def test_json_pair_redaction_preserves_lines_across_a_wrapped_pair():
    text = f'{{\n  "password":\n    "{JSON_PASSWORD}"\n}}\n'
    out, n = redact_content(text)
    assert n == 1 and JSON_PASSWORD not in out
    assert out.count("\n") == text.count("\n")


def test_terraform_state_and_json_passwords_never_reach_any_output(tmp_path):
    """The reviewer's fixture: a default build must not carry the tfstate or
    tfvars password anywhere, and a JSON `"password"` in an ordinary config
    file is redacted -- in chunks.jsonl, pack_context and MCP repo_search."""
    from repo2graph import mcp
    from repo2graph.query import Index

    src = tmp_path / "src"
    src.mkdir()
    (src / "main.py").write_text("def main():\n    return connect_database()\n", encoding="utf8")
    (src / "terraform.tfstate").write_text(
        json.dumps(
            {
                "version": 4,
                "resources": [
                    {
                        "type": "aws_db_instance",
                        "instances": [
                            {"attributes": {"username": "admin", "password": TF_PASSWORD}}
                        ],
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf8",
    )
    (src / "terraform.tfstate.backup").write_text(
        (src / "terraform.tfstate").read_text(encoding="utf8"), encoding="utf8"
    )
    (src / "prod.tfvars").write_text(
        f'db_password = "{TF_PASSWORD}"\nregion = "us-east-1"\n', encoding="utf8"
    )
    (src / "config.json").write_text(
        json.dumps(
            {"database": {"host": "db.internal", "user": "admin", "password": JSON_PASSWORD}},
            indent=2,
        ),
        encoding="utf8",
    )
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out), "--formats", "jsonl,overview"]) == 0

    chunks_text = (out / "agent" / "chunks.jsonl").read_text(encoding="utf8")
    assert "config.json" in chunks_text  # the config file *is* indexed ...
    assert JSON_PASSWORD not in chunks_text  # ... with its password redacted
    assert TF_PASSWORD not in chunks_text
    assert "tfstate" not in chunks_text and "tfvars" not in chunks_text
    for artefact in out.rglob("*"):
        if artefact.is_file():
            data = artefact.read_bytes()
            assert TF_PASSWORD.encode() not in data, artefact
            assert JSON_PASSWORD.encode() not in data, artefact

    idx = Index(out)
    for query in ("database password admin", "aws_db_instance password", "db_password region"):
        pack = idx.pack_context(query, budget_chars=0, exclude_secrets=True)
        assert JSON_PASSWORD not in pack["markdown"]
        assert TF_PASSWORD not in pack["markdown"]
        tool_out = mcp.tool_repo_search(idx, query)
        assert JSON_PASSWORD not in tool_out
        assert TF_PASSWORD not in tool_out
    # The redacted config chunk is still retrievable -- the fix is redaction, not loss.
    pack = idx.pack_context("database password admin", budget_chars=0, exclude_secrets=True)
    assert "[REDACTED:CREDENTIAL_JSON]" in pack["markdown"]


# ---------------------------------------------------------------------------
# Audit round 2: --include-secrets lifts the PATH refusal only
# ---------------------------------------------------------------------------

LIVE_KEY = "sk-live-" + "Zq8Wm3Nv7Lr2Tk9Pb4Xc6Yh1"


def _secret_repo(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "settings.py").write_text(
        f'OPENAI_API_KEY = "{LIVE_KEY}"\n\n\ndef load_settings():\n    return OPENAI_API_KEY\n',
        encoding="utf8",
    )
    (src / "config.json").write_text(
        json.dumps({"database": {"host": "db", "password": JSON_PASSWORD}}, indent=2),
        encoding="utf8",
    )
    (src / ".env").write_text(f"OPENAI_API_KEY={LIVE_KEY}\n", encoding="utf8")
    return src


def test_include_secrets_keeps_content_redaction_on(tmp_path):
    from repo2graph import mcp
    from repo2graph.query import Index

    src = _secret_repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out), "--formats", "jsonl", "--include-secrets"]) == 0
    chunks_text = (out / "agent" / "chunks.jsonl").read_text(encoding="utf8")
    assert ".env" in chunks_text  # the path refusal is lifted ...
    assert LIVE_KEY not in chunks_text  # ... content scanning is not
    assert JSON_PASSWORD not in chunks_text
    idx = Index(out)
    for query in ("OPENAI_API_KEY load_settings", "database password"):
        pack = idx.pack_context(query, budget_chars=0)
        assert LIVE_KEY not in pack["markdown"] and JSON_PASSWORD not in pack["markdown"]
        tool_out = mcp.tool_repo_search(idx, query)
        assert LIVE_KEY not in tool_out and JSON_PASSWORD not in tool_out


def test_policy_off_index_is_redacted_at_serve_time_for_agents(tmp_path):
    """--secret-policy off stores raw text; the agent path scans it on the way out."""
    from repo2graph import mcp
    from repo2graph.query import Index

    src = _secret_repo(tmp_path)
    out = tmp_path / "out"
    assert (
        main(["build", str(src), "-o", str(out), "--formats", "jsonl", "--secret-policy", "off"])
        == 0
    )
    assert LIVE_KEY in (out / "agent" / "chunks.jsonl").read_text(encoding="utf8")
    idx = Index(out)
    human = idx.pack_context("OPENAI_API_KEY load_settings", budget_chars=0)
    assert LIVE_KEY in human["markdown"]  # a human chose `off`
    agent = idx.pack_context("OPENAI_API_KEY load_settings", budget_chars=0, exclude_secrets=True)
    assert LIVE_KEY not in agent["markdown"]
    assert "[REDACTED:" in agent["markdown"]
    got = idx.retrieve("OPENAI_API_KEY load_settings", exclude_secrets=True)
    assert got and all(LIVE_KEY not in (c.get("text") or "") for c in got)
    assert LIVE_KEY not in mcp.tool_repo_search(idx, "OPENAI_API_KEY load_settings")


def _symbol_secret_repo(tmp_path: Path) -> Path:
    """A repo whose secret lives inside a function, so it lands in a symbol chunk."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "settings.py").write_text(
        f'def load_settings():\n    key = "{LIVE_KEY}"\n    return key\n',
        encoding="utf8",
        newline="\n",
    )
    return src


def test_repo_read_redacts_at_serve_time_like_repo_search_does(tmp_path):
    """`repo_read` sliced `index.chunks` straight back to the caller.

    Every other agent-facing path routes through `Index._served`, which
    re-redacts when the index was built with `off` or `warn-only`. `repo_read`
    did not, so the same bytes came back in clear from one MCP tool and redacted
    from another -- while docs/mcp.md stated without qualification that chunks
    "have already passed secret-path exclusion and content redaction".
    """
    from repo2graph import mcp
    from repo2graph.query import Index

    # The secret has to sit inside a function body, not at module level:
    # `repo_read` deliberately refuses a span covered only by a `file_residual`
    # chunk, so a module-level constant is unreachable through this tool and
    # would make the test pass for the wrong reason.
    src = _symbol_secret_repo(tmp_path)
    out = tmp_path / "out"
    assert (
        main(["build", str(src), "-o", str(out), "--formats", "jsonl", "--secret-policy", "off"])
        == 0
    )
    idx = Index(out)
    # Precondition: the stored text really is unredacted, so this proves serve
    # time is doing the work rather than build time having already done it.
    assert LIVE_KEY in (out / "agent" / "chunks.jsonl").read_text(encoding="utf8")

    read = mcp.tool_repo_read(idx, "settings.py", start_line=1, end_line=3)
    assert not isinstance(read, mcp.ToolError), read
    assert LIVE_KEY not in read
    assert "[REDACTED:" in read
    # And the two tools now agree.
    assert LIVE_KEY not in mcp.tool_repo_search(idx, "load_settings key")


def test_repo_read_leaves_text_alone_when_build_time_redaction_applied(tmp_path):
    """Under the default policy there is nothing left to redact, so no double pass."""
    from repo2graph import mcp
    from repo2graph.query import Index

    src = _symbol_secret_repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out), "--formats", "jsonl"]) == 0
    idx = Index(out)
    read = mcp.tool_repo_read(idx, "settings.py", start_line=1, end_line=3)
    assert not isinstance(read, mcp.ToolError), read
    assert LIVE_KEY not in read
    assert "def load_settings" in read


@pytest.mark.parametrize(
    "text",
    [
        '"tokenUrl": "https://auth.example.com/oauth2/token"',
        '"token_endpoint": "/oauth2/v1/tok3n"',
        '"tokenizer": "t5-small"',
        '"secretName": "db-creds-v2"',
        '"passwordField": "input#password1"',
        '"api_key_header": "X-API-Key-V2"',
        '"token_type": "Bearer2x"',
        '"password_policy": "min8-upper1"',
        '"client_secret_url": "https://vault.local/v1/x"',
    ],
)
def test_json_credential_properties_are_not_redacted(text):
    assert redact_content(text) == (text, 0)


def test_json_secret_url_value_is_redacted():
    text = '"client_secret": "https://vault.local/v1/x"'
    assert redact_content(text) == ('"client_secret": "[REDACTED:CREDENTIAL_JSON]"', 1)


@pytest.mark.parametrize(
    "text",
    [
        f"{{'password': '{JSON_PASSWORD}'}}",  # Python dict literal
        f'db_password: "{JSON_PASSWORD}"',  # YAML
        f"  - api_key: '{JSON_PASSWORD}'",  # YAML list item
        f'"password": "it\'s{JSON_PASSWORD}"',  # the other quote inside the value
    ],
)
def test_single_quoted_and_yaml_credential_pairs_are_redacted(text):
    out, n = redact_content(text)
    assert n == 1 and JSON_PASSWORD not in out
    assert out.count("\n") == text.count("\n")


@pytest.mark.parametrize(
    ("path", "secret"),
    [
        ("locales/en/auth.json", False),
        ("src/i18n/de/auth.json", False),
        ("public/lang/fr/auth.json", False),
        ("app/translations/auth.json", False),
        ("auth.json", True),
        ("config/auth.json", True),
        ("locales/en/.env", True),
    ],
)
def test_auth_json_under_a_translation_dir_is_not_secret(path, secret):
    assert _is_secret_path(path) is secret


# --------------------------------------------------------------------------
# SEC-01: artifact file mode when redaction is disabled
# --------------------------------------------------------------------------


def _artifact_modes(out: Path) -> dict[str, int]:
    """{relative path: permission bits} for every written artifact."""
    return {
        str(p.relative_to(out)): p.stat().st_mode & 0o777 for p in out.rglob("*") if p.is_file()
    }


@pytest.mark.skipif(
    os.name == "nt",
    reason="chmod moves only the read-only bit on Windows; the mode bits are a POSIX measure",
)
@pytest.mark.parametrize("policy", ["warn-only", "off"])
def test_unredacted_artifacts_are_owner_only(tmp_path: Path, policy):
    """`warn-only` and `off` write secrets through, so the index must not be
    left at the umask's discretion -- 0644 under a typical one, readable by
    every local account on the machine."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "client.py").write_text(
        "def connect():\n    token = 'ghp_0123456789abcdefghijklmnopqrstuvwxyz'\n    return token\n",
        encoding="utf8",
    )
    out = tmp_path / "out"
    rc = main(["build", str(src), "-o", str(out), "--formats", "jsonl", "--secret-policy", policy])
    assert rc == 0

    modes = _artifact_modes(out)
    assert modes, "no artifacts were written"
    too_open = {rel: oct(mode) for rel, mode in modes.items() if mode & 0o077}
    assert not too_open, f"group/other can read unredacted artifacts: {too_open}"


@pytest.mark.skipif(
    os.name == "nt",
    reason="chmod moves only the read-only bit on Windows; the mode bits are a POSIX measure",
)
def test_redacting_build_leaves_artifact_modes_alone(tmp_path: Path):
    """The default policy redacts, so there is nothing to protect and the
    tightening must not fire -- an index nobody can share is its own problem."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "client.py").write_text("def ok():\n    return 42\n", encoding="utf8")
    out = tmp_path / "out"
    rc = main(
        [
            "build",
            str(src),
            "-o",
            str(out),
            "--formats",
            "jsonl",
            "--secret-policy",
            "redact-match",
        ]
    )
    assert rc == 0

    modes = _artifact_modes(out)
    assert modes, "no artifacts were written"
    assert any(mode & 0o044 for mode in modes.values()), (
        "every artifact came out owner-only under the redacting default; "
        "the SEC-01 tightening is firing when it should not"
    )


@pytest.mark.parametrize(
    ("policy", "include_secrets", "expect_restricted"),
    [
        ("redact-match", False, False),
        ("exclude-file", False, False),
        ("warn-only", False, True),
        ("off", False, True),
        # --include-secrets indexes credential files wholesale, so the index is
        # sensitive whatever the content policy says.
        ("redact-match", True, True),
    ],
)
def test_restrict_decision_matches_the_policy(tmp_path, policy, include_secrets, expect_restricted):
    """Which policies tighten the artifact mode, asserted without needing POSIX.

    The mode-bit tests above are skipped on Windows, which would leave the
    decision itself unexercised on a Windows checkout. This drives the helper
    directly and records the attempt, so the mapping from policy to "tighten"
    is covered on every platform.
    """
    from repo2graph import export

    class _Cfg:
        secret_policy = policy
        include_secrets = False

    class _G:
        config = _Cfg()

    _G.config.include_secrets = include_secrets

    artifact = tmp_path / "agent" / "nodes.jsonl"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{}\n", encoding="utf8")

    chmodded: list[int] = []
    original = Path.chmod

    def spy(self, mode, **kw):
        chmodded.append(mode)
        return original(self, mode, **kw)

    try:
        Path.chmod = spy
        export._restrict_if_unredacted(_G(), tmp_path)
    finally:
        Path.chmod = original

    assert bool(chmodded) is expect_restricted, (
        f"policy={policy} include_secrets={include_secrets}: "
        f"chmod calls {chmodded}, expected restricted={expect_restricted}"
    )
    if expect_restricted:
        # The whole staging tree: 0600 for the artifact, 0700 for the
        # directory holding it, which keeps the owner's traverse bit.
        assert sorted(chmodded) == [0o600, 0o700]


def test_repo_read_redacts_when_manifest_policy_does_not_match_chunks(tmp_path):
    """The manifest may describe another generation than the chunks read: never a bypass."""
    from repo2graph import mcp
    from repo2graph.query import Index

    src = tmp_path / "src"
    src.mkdir()
    # Inside a function, so the key is in a chunk `repo_read` can serve.
    (src / "settings.py").write_text(
        f'def load_settings():\n    OPENAI_API_KEY = "{LIVE_KEY}"\n    return OPENAI_API_KEY\n',
        encoding="utf8",
    )
    out = tmp_path / "out"
    args = ["build", str(src), "-o", str(out), "--formats", "jsonl", "--secret-policy", "off"]
    assert main(args) == 0
    assert LIVE_KEY in (out / "agent" / "chunks.jsonl").read_text(encoding="utf8")
    idx = Index(out)
    idx.manifest = {**idx.manifest, "secret_filter_policy": "redact-match"}
    read = mcp.tool_repo_read(idx, "settings.py", start_line=1, end_line=3)
    assert not isinstance(read, mcp.ToolError)
    assert LIVE_KEY not in read
    assert "[REDACTED:" in read
    pack = idx.pack_context("load settings OPENAI_API_KEY", repo_map=False, exclude_secrets=True)
    assert LIVE_KEY not in pack["markdown"]


@pytest.mark.parametrize(
    "line",
    [
        'export const dbPassword: string = "hunter2xyz";',
        'password: str = "hunter2xyz"',
        'let password: &str = "hunter2xyz";',
        'let password: &\'static str = "hunter2xyz";',
        'password := "hunter2xyz"',
        'api_token: Optional[str] = "zz9Xq8w7e6r5"',
        'var password string = "hunter2xyz"',
        "apiKey := `zz9Xq8w7e6r5`",
    ],
)
def test_a_typed_or_walrus_credential_assignment_is_redacted(line):
    from repo2graph.security import redact_content

    out = redact_content(line)
    out = out[0] if isinstance(out, tuple) else out
    assert "hunter2xyz" not in out and "zz9Xq8w7e6r5" not in out, out


@pytest.mark.parametrize(
    "line",
    [
        'token_type: str = "bearer"',
        'password_label: str = "Enter password"',
        "token := getToken(ctx)",
        'password reset = "Click here"',
        "secret_key = self.secret_keys[-1]",
        "connect(password=auth_info[2])",
        "connect(user=auth[0], password=auth[2], token=self.token)",
        "f(password=auth[2],b=1)",
        'compass = "n0rth12x"',
        'bypass = "abc123def"',
    ],
)
def test_a_typed_non_credential_is_left_alone(line):
    from repo2graph.security import redact_content

    out = redact_content(line)
    assert (out[0] if isinstance(out, tuple) else out) == line


def test_a_bare_pass_key_is_a_password():
    from repo2graph.security import redact_content

    assert "s3cr3tP@ss" not in redact_content('db_pass = "s3cr3tP@ss"')[0]


@pytest.mark.parametrize(
    "line",
    [
        'pwd = "Sup3rS3cretPassw0rd!x"',
        # No other keyword in the value: only a hint for `pw` itself lets the rule run.
        'pw = "Sup3rS3cretW0rd!x"',
        'db_pw := "Sup3rS3cretW0rd!x"',
        '{"pw": "Sup3rS3cretW0rd!x"}',
        '{"db_pass": "Sup3rS3cretW0rd!x"}',
        'const userPwd = "Sup3rS3cret9";',
    ],
)
def test_a_quoted_pwd_or_pw_is_a_password(line):
    from repo2graph.security import redact_content

    assert "Sup3rS3cret" not in redact_content(line)[0], line


@pytest.mark.parametrize("line", ['power = "abc123def"', "pwd = os.getcwd()", 'npw = "abc123def"'])
def test_a_pw_look_alike_is_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize("line", ["f(\n    password=password,\n)", "f(\n    token=self.token,\n)"])
def test_a_wrapped_keyword_argument_is_code(line):
    """requests `adapters.py:288`: black puts each argument on its own line."""
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line
    assert "hunter2" not in redact_content("f(\n    password=hunter2,\n)")[0]


@pytest.mark.parametrize(
    "line",
    [
        "      - DB_PW=Xq7mZ2vLr9Tb",
        "    pw: Xq7mZ2vLr9Tb",
        "ENV DB_PW=Xq7mZ2vLr9Tb",
        'settings["password"] = "Xq7mZ2vLr9Tb"',
        'os.environ["DB_PASSWORD"] = "Xq7mZ2vLr9Tb"',
        "config['api_key'] = 'Xq7mZ2vLr9Tb'",
    ],
)
def test_an_unquoted_pw_or_a_subscript_key_is_a_credential(line):
    from repo2graph.security import redact_content

    assert "Xq7mZ2vLr9Tb" not in redact_content(line)[0], line


@pytest.mark.parametrize(
    "line",
    [
        "pwm=abc123def",
        "npw=abc123def",
        'x["password"] = get()',
        "pw=self.pw",
        # pexpect: `pw` inside a longer name is not a password.
        "expecter.spawn.async_pw_transport = pattern_waiter, transport",
    ],
)
def test_an_unquoted_pw_look_alike_or_code_is_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


_T = "Zx8qP2mN7vR4tY6wK1jH3gF5dS9aL0cB"


@pytest.mark.parametrize(
    "line",
    [
        f'headers = {{"Authorization": "Bearer {_T}"}}',
        f'req.Header.Set("Authorization", "Bearer {_T}")',
        f'SECRET_KEY = os.environ.get("SECRET_KEY", "django-insecure-{_T}")',
        f'tok = os.getenv("TOKEN") or "{_T}"',
        f'const token = process.env.TOKEN ?? "{_T}"',
        f'private_key = "{_T}"',
        f'signing_key = "{_T}"',
        f'        - name: DB_PASSWORD\n          value: "{_T}"',
        f'{{"name": "DB_PASSWORD", "value": "{_T}"}}',
        f"ENCRYPTION_KEY={_T}",
        f"private_key: {_T}",
        f'SECRET_KEY = env("SECRET_KEY", default="django-insecure-{_T}")',
        f'config("SECRET_KEY", default="{_T}")',
        f'env.str("SECRET_KEY", "{_T}")',
        f'{{"Authorization": "Token {_T}"}}',
        f"curl -H 'Authorization: token {_T}'",
        # Spring Boot property names.
        f"stripe.api.key={_T}",
        f"aws.access.key = {_T}",
        f'{{"stripe.api.key": "{_T}"}}',
    ],
)
def test_header_tokens_env_fallbacks_and_key_names_are_redacted(line):
    from repo2graph.security import redact_content

    assert _T not in redact_content(line)[0], line


@pytest.mark.parametrize(
    "line",
    [
        'f"Bearer {token}"',
        '"Bearer " + token',
        "Use Bearer authentication for requests",
        'home = os.environ.get("HOME", "/root/x1")',
        'timeout = os.environ.get("TOKEN_TIMEOUT", "30")',
        "private_key = load_key(path)",
        "  - name: LOG_LEVEL\n    value: debug123",
        "  - name: DB_PASSWORD\n    valueFrom:\n      secretKeyRef: x",
        'DEBUG = env("DEBUG", default="false")',
        'name = config("APP_NAME", default="my-app-12")',
        "the token 9944b09199c62bcf9418ad846dd0e4bbdfc6ee4b in prose",
        "client_key = self.client_key",
        "server.ssl.key-store=classpath:keystore.p12",
        "k = self.api.key",
    ],
)
def test_header_and_env_look_alikes_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    "line",
    [
        "relationship(\n    Child,\n    passive_deletes=False,\n)",
        "    passive=PassiveFlag.PASSIVE_NO_INITIALIZE,",
        "app.run(passthrough_errors=True)",
        "   Never pass :data:`~flask.current_app` as sender",
    ],
)
def test_words_starting_with_pass_are_not_passwords(line):
    """sqlalchemy lost 60 `passive=` arguments, flask its `passthrough_errors`."""
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    "line", ["DB_PASS=Xq7mZ2vLr9Tb", "passphrase: Xq7mZ2vLr9Tb", "smtp_pass: Xq7mZ2vLr9Tb"]
)
def test_unquoted_pass_keys_are_still_passwords(line):
    from repo2graph.security import redact_content

    assert "Xq7mZ2vLr9Tb" not in redact_content(line)[0]


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("ENV DB_PASSWORD Dk3rPw9Zq2Lm7Xv4", "Dk3rPw9Zq2Lm7Xv4"),
        ("  - run: deploy --password Gw9aPq2Lm7Zx4Kv3", "Gw9aPq2Lm7Zx4Kv3"),
        ("aws configure --secret-key Ab3dEf9hIjKl", "Ab3dEf9hIjKl"),
        ("mysql -u root -pMy7sQl2Lm9Zx4Kv6 db", "My7sQl2Lm9Zx4Kv6"),
    ],
)
def test_dockerfile_env_and_command_line_secrets_are_redacted(line, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(line)[0]


@pytest.mark.parametrize(
    "line",
    [
        "ENV NODE_ENV production",
        "ARG API_TOKEN $TOKEN",
        "deploy --token ${{ secrets.TOKEN }}",
        "--api-key YOUR_API_KEY",
        'parser.add_argument("--password", help="x")',
        "--token-file path/to/f1",
    ],
)
def test_command_line_placeholders_are_not_secrets(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("curl -u deploy:9fK2mQx7LpWz https://x", "9fK2mQx7LpWz"),
        ('curl --user "ci-bot:Zq8vN3rT6yHb" https://x', "Zq8vN3rT6yHb"),
        ("sshpass -p 'Mz4kW8nQ2xLp' ssh host", "Mz4kW8nQ2xLp"),
        ("redis-cli -a Rq7tY3uP9wEx ping", "Rq7tY3uP9wEx"),
        ("smbclient //h/s -U admin%Lp3kX9mN2qWz", "Lp3kX9mN2qWz"),
        ("PRIVATE_KEY=0x4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a", "4c0883a6"),
    ],
)
def test_tool_credentials_on_a_command_line_are_redacted(line, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(line)[0]


@pytest.mark.parametrize(
    "line",
    [
        "curl -u $USER:$TOKEN https://x",
        "POLICY_CREATE_SECRET = 0x00000020",
        'cparams["attrs_before"] = {SQL_COPT_SS_ACCESS_TOKEN: token_struct}',
        "ENV API_KEY_HEADER X-Api-Key",
        "--api-key=$API_KEY",
        "--password=${DB_PASSWORD}",
    ],
)
def test_references_constants_and_header_names_are_not_secrets(line):
    """paramiko `_winapi.py` and sqlalchemy `mssql/pyodbc.py` lost real code to these."""
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("<password>MvnServerPw34</password>", "MvnServerPw34"),
        ("  <passphrase>GpgPassPhr45</passphrase>", "GpgPassPhr45"),
        ("docker login -u deployer -p Hu7Ksd91LmQz3VbX registry.x", "Hu7Ksd91LmQz3VbX"),
        ('echo "Pw9xLm2Qz7" | docker login -u u --password-stdin r', "Pw9xLm2Qz7"),
        ("az login --service-principal -u app -p AzSpPw88xyz --tenant t", "AzSpPw88xyz"),
        ('c = DriverManager.getConnection(url, "app", "JavaConnPw11");', "JavaConnPw11"),
        ("vault login s.Abc123Def456Ghi789Jkl0", "Abc123Def456Ghi789Jkl0"),
        ("htpasswd -b -c .htpasswd admin HtPassPw22", "HtPassPw22"),
        ("openssl enc -aes256 -k OpenSslPw33x -in f", "OpenSslPw33x"),
    ],
)
def test_devops_config_and_login_credentials_are_redacted(line, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(line)[0]


@pytest.mark.parametrize(
    "line",
    [
        "<password>${env.MVN_PW}</password>",
        "<passwordPolicy>strict</passwordPolicy>",
        'echo "$PW" | docker login --password-stdin',
        "docker login -p $TOKEN",
        "vault login -method=github",
    ],
)
def test_devops_references_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        (
            '<property name="javax.persistence.jdbc.password" value="PersistPw_4412"/>',
            "PersistPw_4412",
        ),
        (
            '<property name="jakarta.persistence.jdbc.password">PersistBodyPw_3390</property>',
            "PersistBodyPw_3390",
        ),
        ('props.setProperty("password", "SetPropPw_2210");', "SetPropPw_2210"),
        ('cfg.setPassword("HikariSetterPw_9001");', "HikariSetterPw_9001"),
        ('DataSourceBuilder.create().password("BuilderPw_7342").build();', "BuilderPw_7342"),
        (
            'new BasicAWSCredentials("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG")',
            "wJalrXUtnFEMI",
        ),
        ('Jwts.builder().signWith(HS256, "JwtSignInlinePw_4471")', "JwtSignInlinePw_4471"),
        ('requests.get(url, auth=("svc-billing", "Pr0d-B1ll1ng-2024!x"))', "Pr0d-B1ll1ng"),
        ('httpx.BasicAuth("svc", "HttpxBasicPw-99x!")', "HttpxBasicPw"),
        ('s.auth = ("svc", "SessionAuthPw-77q!")', "SessionAuthPw"),
    ],
)
def test_java_config_and_positional_http_auth_are_redacted(line, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(line)[0]


@pytest.mark.parametrize(
    "line",
    [
        'cfg.setPassword(System.getenv("DB_PW"));',
        "auth=(user, password)",
        'props.put("password.policy", "strict")',
        '<property name="password" value="${db.password}"/>',
    ],
)
def test_java_and_auth_references_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


def test_a_chained_calls_receiver_is_redacted_in_the_parse_cache(tmp_path):
    """`boto3.client(..., aws_secret_access_key="...").list_buckets()`: the receiver text
    went raw into `parse.cache.json`, which the Action uploads with the index."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "s3.py").write_text(
        "import boto3\n\n\ndef run():\n"
        '    return boto3.client("s3", aws_secret_access_key="AwsChainSecret_77812345").list()\n',
        encoding="utf-8",
    )
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out)])
    leaked = [p.name for p in out.rglob("*") if p.is_file() and b"AwsChainSecret" in p.read_bytes()]
    assert leaked == []


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("define('DB_PASSWORD', 'PhpA_NoSpace1r1r');", "PhpA_NoSpace1r1r"),
        ('define( "API_KEY", "PhpC_Dq3r3r3r" );', "PhpC_Dq3r3r3r"),
        ('new PDO("mysql:host=x", "root", "PhpD_Pdo4r4r")', "PhpD_Pdo4r4r"),
        ('new mysqli("localhost", "root", "PhpE_Mysqli5r5r", "db")', "PhpE_Mysqli5r5r"),
        ('pymysql.connect("x", "root", "PyMyD_4q4q4q4q", "db")', "PyMyD_4q4q4q4q"),
        ("new Sequelize('db', 'root', 'JsSequelizePw_x4y5z6', {})", "JsSequelizePw_x4y5z6"),
        ('r.SetBasicAuth("admin", "GoBasicAuthPw_u1v2w3")', "GoBasicAuthPw_u1v2w3"),
        ('new UsernamePasswordAuthenticationToken("u", "JavaUpatPw_g4h5i6")', "JavaUpatPw_g4h5i6"),
        ("Set `export API_TOKEN=ReadmeA_8u8u8u8u8u` before running.", "ReadmeA_8u8u8u8u8u"),
    ],
)
def test_php_defines_connect_arguments_and_inline_code_are_redacted(line, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(line)[0]


@pytest.mark.parametrize(
    "line",
    [
        "define('WP_DEBUG', true);",
        "define('PLUGIN_VERSION', '1.2.3');",
        "define('DB_PASSWORD', getenv('DB_PW'));",
        "   Never pass :data:`~flask.current_app` as sender",
    ],
)
def test_php_constants_and_sphinx_roles_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            'variable "db_password" {\n  sensitive = true\n  default = "TfVarPw44190"\n}\n',
            "TfVarPw44190",
        ),
        ("$config = array('password' => 'PhpArrPw5521');", "PhpArrPw5521"),
        ('DB = { :password => "RbRocketPw4412" }', "RbRocketPw4412"),
        (
            '$password = ConvertTo-SecureString "PsPlainPw771zz" -AsPlainText -Force',
            "PsPlainPw771zz",
        ),
        ('<add key="DbPassword" value="CsAppSettPw88" />', "CsAppSettPw88"),
        ('<add key="ClearTextPassword" value="NuGetPw9921" />', "NuGetPw9921"),
        ('<entry key="db.password">EntryPw4471</entry>', "EntryPw4471"),
        ("  password: ${DB_PASSWORD:SpringDefPw881}", "SpringDefPw881"),
        ("CREATE USER app WITH PASSWORD 'SqlCreateUserPw44';", "SqlCreateUserPw44"),
        ("GRANT ALL ON db.* TO 'a'@'%' IDENTIFIED BY 'GrantPw8812';", "GrantPw8812"),
        ('TWILIO_KEY = "SK' + '0123456789abcdef0123456789abcdef"', "SK0123456789abcdef"),
        ("machine api.example.com login me password NetrcPw11902", "NetrcPw11902"),
    ],
)
def test_terraform_hash_rocket_powershell_xml_spring_sql_and_netrc_secrets_are_redacted(
    text, secret
):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


@pytest.mark.parametrize(
    "line",
    [
        "$password = Read-Host -AsSecureString",
        'const f = (token) => "abc12345678";',
        'CACHE_KEY = "users:list:v2"',
        'x="${API_TOKEN:?API_TOKEN must be set}"',
        "'password' => $request->input('password'),",
    ],
)
def test_cmdlets_arrows_cache_keys_and_shell_guards_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


def test_a_shell_default_keeps_its_closing_brace():
    from repo2graph.security import redact_content

    out = redact_content('PW="${DB_PASSWORD:-BashDefPw551}"')[0]
    assert "BashDefPw551" not in out and out.endswith('}"')


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            'variable "admin_password" {\n  validation {\n    condition = true\n  }\n'
            '  default = "TfDef1Pw9921x"\n}\n',
            "TfDef1Pw9921x",
        ),
        ('variable "github_token" {\n  default = <<EOT\nTfDef6Pw9921x\nEOT\n}\n', "TfDef6Pw9921x"),
        ("db_password = <<-EOT\n  TfDef7Pw9921x\nEOT\n", "TfDef7Pw9921x"),
        ('"password"\n    => "PhpArr5Pw77x",', "PhpArr5Pw77x"),
        ("my %c = (password => 'Perl1Pw55x');", "Perl1Pw55x"),
        ("my $dbh = DBI->connect($dsn, 'root', 'Perl2Pw55x');", "Perl2Pw55x"),
        ('  password: <%= ENV.fetch("DB_PASSWORD") { "RbErb1Pw55x" } %>', "RbErb1Pw55x"),
        ("  password: <%= ENV['DB_PASSWORD'] || 'RbErb2Pw55x' %>", "RbErb2Pw55x"),
        ('config.password = ENV.fetch("SMTP_PASSWORD", "RbRock1Pw55x")', "RbRock1Pw55x"),
        ("$pw = ConvertTo-SecureString -AsPlainText -Force -String 'PsSec2Pw88x'", "PsSec2Pw88x"),
        ('$p = ConvertTo-SecureString `\n    "PsSec6Pw88x" -AsPlainText -Force', "PsSec6Pw88x"),
        ('<add key="SmtpPassword"\n     value="NetAdd1Pw44x" />', "NetAdd1Pw44x"),
        ('<add value="NetAdd2Pw44x" key="ApiKey" />', "NetAdd2Pw44x"),
        (
            '<setting name="ApiToken" serializeAs="String"><value>NetAdd4Pw44x</value></setting>',
            "NetAdd4Pw44x",
        ),
        ("  password: ${DB_PASS:Spring2Pw33x}", "Spring2Pw33x"),
        ("CREATE ROLE app LOGIN PASSWORD 'Sql3Pw22x';", "Sql3Pw22x"),
        ("CREATE LOGIN app WITH PASSWORD = N'Sql4Pw22x';", "Sql4Pw22x"),
        ("ALTER USER 'app'@'%' IDENTIFIED BY \"Sql5Pw22x\";", "Sql5Pw22x"),
        ("SET PASSWORD FOR 'app'@'localhost' = 'Sql6Pw22x';", "Sql6Pw22x"),
        (
            "CREATE USER MAPPING FOR app SERVER s OPTIONS (user 'x', password 'Sql11Pw22x');",
            "Sql11Pw22x",
        ),
        ('GOOGLE_MAPS_KEY = "VendKey6.abcdef0123456789"', "abcdef0123456789"),
        ("'key' => 'base64:PhpArr4Pw77xQwertyAsdfZxcv1234567890abcd=',", "PhpArr4Pw77xQwerty"),
        ('machine a.com login bob password "Netrc4Pw11x"', "Netrc4Pw11x"),
        ("default login bob password Netrc5Pw11x account x", "Netrc5Pw11x"),
        (
            'client.DefaultRequestHeaders.Add("X-Api-Key", "CsHdr0Abcdef1234567890");',
            "CsHdr0Abcdef",
        ),
        ('Environment.SetEnvironmentVariable("API_TOKEN", "Cs0Pw11xxx");', "Cs0Pw11xxx"),
        ('credentials {\n    password "Gradle0Pw11"\n}', "Gradle0Pw11"),
        ("ansible_password: \"{{ vault_pw | default('Ans1Pw11xx') }}\"", "Ans1Pw11xx"),
    ],
)
def test_nested_multiline_and_reordered_credential_forms_are_redacted(text, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


@pytest.mark.parametrize(
    "line",
    [
        "    'password' => 'required|string|min:8|confirmed',",
        "'api_key' => 'nullable|string|max:255',",
        "'password' => 'The provided password is incorrect.',",
        'STORAGE_KEY = "app-settings-persisted-v2"',
        'REDIS_KEY = "session:user:abcdefgh12345"',
        'PARTITION_KEY = "TenantId/RegionCode/Year"',
        'SETTINGS_KEY = "com.example.app.settings.v1"',
        'TOKEN="${GITHUB_TOKEN:-${GH_TOKEN}}"',
        'SECRET_FILE="${SECRET_FILE:-/run/secrets/db_password}"',
        "CREATE USER app WITH PASSWORD :'app_password';",
        "SELECT * FROM t WHERE password_hash IS NULL;",
        '<add key="PasswordMinLength" value="12345678" />',
        "$pw = ConvertTo-SecureString $env:ADMIN_PASSWORD -AsPlainText -Force",
        "machine learning password recovery flow",
    ],
)
def test_validation_rules_storage_keys_and_shell_paths_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('<string name="weather_api_key">MobStrKey81xQz</string>', "MobStrKey81xQz"),
        (
            '<meta-data android:name="com.example.API_KEY"\n    android:value="MobManKey82xQz"/>',
            "MobManKey82xQz",
        ),
        ("<key>WEATHER_API_KEY</key>\n<string>MobPlistKey83xQz</string>", "MobPlistKey83xQz"),
        (
            'buildConfigField("String", "WEATHER_API_KEY", "\\"MobGradKey84xQz\\"")',
            "MobGradKey84xQz",
        ),
        ('signingConfigs {\n  release {\n    storePassword "GrStPw71xQz"\n  }\n}', "GrStPw71xQz"),
        ('signingConfigs { release { keyPassword "GrKyPw72xQz" } }', "GrKyPw72xQz"),
        ('req.Header.Set("X-Api-Key", "GoHdrKey73xQz")', "GoHdrKey73xQz"),
        ("$headers = @{ 'X-Api-Key' = 'PsHdrKey74xQz' }", "PsHdrKey74xQz"),
        ('.header("X-Api-Key", "OkHdrKey75xQz")', "OkHdrKey75xQz"),
        ('http.Header{"X-Api-Key": []string{"GoMapKey76xQz"}}', "GoMapKey76xQz"),
        ('h.Headers.Add("Ocp-Apim-Subscription-Key", "ApimKey77xQz")', "ApimKey77xQz"),
        ("{{ lookup('env','DB_PASSWORD') | default('AnsLk78xQz', true) }}", "AnsLk78xQz"),
        ("my %c = (\npassword => 'PerlLn79xQz',\n);", "PerlLn79xQz"),
        ('<item key="ApiKey" value="ItemKey80xQz"/>', "ItemKey80xQz"),
    ],
)
def test_mobile_config_signing_configs_and_header_apis_are_redacted(text, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        "users = session.query(User).options(joinedload(User.orders))\n"
        'if u.name == "Order 1 shipped":\n    pass\n',
        'r = client.options(server.url)\nassert response.text == "Hello, world!"\n',
        "ALTER ROLE app SET search_path = 'app1,public';",
        "let kind = TokenKind::Whitespace;",
        "Route::post('/reset', [NewPasswordController::class, 'store']);",
        'variable "secret_name" {\n  default = "app-db-credentials-v2"\n}\n',
        'variable "kms_secret_arn" {\n  default = "arn:aws:secretsmanager:us-east-1:123456789012:secret:x"\n}\n',
        "token-uri: ${OAUTH_TOKEN_URI:http://localhost:8080/oauth/token}",
        "issuer: ${JWT_SECRET_ISSUER:auth-server-2}",
        "expiry: ${TOKEN_TTL:86400s}",
        "{{ vault_token_url | default('http://127.0.0.1:8200') }}",
        "'password_reset' => 'auth.password_reset_v2',",
        "    'password' => 'Hash::make(...)',",
    ],
)
def test_orm_options_scope_paths_and_secret_property_names_are_left_alone(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R26 = "Fk99vLm2pRz9tKw4nBy6cHf3"


@pytest.mark.parametrize(
    "text",
    [
        '    "openai.api_key = \\"%s\\"\\n",'.replace("%s", _R26),
        '    "c = Client(token=\\"%s\\")\\n",'.replace("%s", _R26),
        "password: |\n  %s\n".replace("%s", _R26),
        "tls.key: |-\n  %s\n".replace("%s", _R26),
        'dsn := "app:%s@tcp(db:3306)/app"'.replace("%s", _R26),
        'return jwt.encode(payload, "%s", algorithm="HS256")'.replace("%s", _R26),
        "crypto.createHmac('sha256', '%s')".replace("%s", _R26),
        'h = hmac.new(b"%s", msg, hashlib.sha256)'.replace("%s", _R26),
        'f = Fernet(b"%s")'.replace("%s", _R26),
        'server.login("bot@example.com", "%s")'.replace("%s", _R26),
        'var c = new NetworkCredential("bot@example.com", "%s");'.replace("%s", _R26),
        'given().auth().basic("admin", "%s")'.replace("%s", _R26),
        'ks.load(in, "%s".toCharArray());'.replace("%s", _R26),
        "config.pepper = '%s'".replace("%s", _R26),
    ],
)
def test_notebook_escapes_block_scalars_dsns_and_positional_keys_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R26 not in redact_content(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        "  password: process.env.DB_PASSWORD,",
        "  apiKey: config.apiKeyForService,",
        "existingSecret: app-db-credentials",
        "adminPasswordKey: postgres-password",
        "tokenSecretName: app-token",
        "password_validators = [MinimumLengthValidator, CommonPasswordValidator]",
    ],
)
def test_member_paths_secret_object_names_and_name_lists_are_left_alone(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


def test_escaped_quote_spans_map_back_to_the_original_text():
    from repo2graph.security import scan_content_secrets

    text = 'x = \\"a\\" ; "password = \\"%s\\"\\n"'.replace("%s", _R26)
    assert [text[a:b] for _, a, b in scan_content_secrets(text)] == [_R26]


_R27 = "Qm7vR2xKp9LwT4zN8bYc"


@pytest.mark.parametrize(
    "text",
    [
        'os.Setenv("DB_PASSWORD", "%s")',
        'secret := getEnv("JWT_SECRET", "%s")',
        'map.set("apiKey", "%s");',
        'let api_key = String::from("%s");',
        'let password = SecretString::new("%s".into());',
        "pulumi config set --secret dbPassword %s",
        'dotnet user-secrets set "Stripe:SecretKey" "%s"',
        'gh secret set API_TOKEN --body "%s"',
        "vercel env add SECRET %s",
        "aws configure set aws_secret_access_key %s",
        "redis-server --requirepass %s",
        "masterauth %s",
        'client = Client("AC' + '0123456789abcdef0123456789abcdef", "%s")',
        "const client = require('twilio')(accountSid, '%s');",
        'sg = SendGridAPIClient("%s")',
        'new Octokit({ auth: "%s" })',
        'process.env["DB_PASSWORD"] ??= "%s";',
        "mysql::server { 'db': password => '%s' }",
        "| `DB_PASSWORD` | `%s` |",
    ],
)
def test_env_setters_rust_wrappers_secret_clis_and_vendor_clients_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R27 not in redact_content(text.replace("%s", _R27))[0]


@pytest.mark.parametrize(
    "text",
    [
        "  MasterUserPassword: '{{resolve:secretsmanager:Db:SecretString:password}}'",
        "  MasterUserPassword: !GetAtt DbSecretResource.SecretString",
        'password = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/db-AbCdEf"',
        'password: "op://Production/Database/password"',
        'SECURITY_TOKEN_HEADER = "X-Amz-Security-Token"',
        'API_KEY_HEADER = "X-Goog-Api-Key"',
        't.Setenv("API_TOKEN_URL", "https://auth.example.com/token")',
    ],
)
def test_secret_references_yaml_tags_and_header_names_are_left_alone(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    "text",
    [
        "    pub token: String,",
        "    pub password: Option<String>,",
        "function makeCreds(username: string, token: string, secret: Buffer) {",
        "def connect(host: str, secret: bytes, password: SecretStr, port: int = 5432):",
        "\t\tAPIKey:   apiKey,",
        "app.use(session({ secret: sessionSecret, resave: false }));",
        "res.json({ token: accessToken, user: req.user.id });",
        "PathToken._intern = {token: PathToken(token) for token in _PATH_TOKENS}",
        'raise exc.ArgumentError(f"invalid token: {token}")',
    ],
)
def test_typed_fields_passed_variables_and_interpolations_are_left_alone(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            "git clone https://3f9a2b7c1d4e5f60718293a4b5c6d7e8f9012345@github.com/o/r.git",
            "3f9a2b7c",
        ),
        (
            "pip install --extra-index-url https://Zq8vLm3TxR7wKp2NbY4cQ9@pypi.fury.io/a/ x",
            "Zq8vLm3T",
        ),
        ("PWD={MyS3cretPw};", "MyS3cretPw"),
        ("password: CorrectHorseBatteryStaple,", "CorrectHorse"),
    ],
)
def test_url_userinfo_tokens_odbc_braces_and_pascal_passwords_stay_redacted(text, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


_R29 = "Tz4Wq9Lm2Xk7Vp3Rb8Nc5Hj1"


@pytest.mark.parametrize(
    "text",
    [
        'SECRET_KEY = b"%s"',
        'var jwtKey = []byte("%s")',
        'const secret = Buffer.from("%s");',
        'var key = Encoding.UTF8.GetBytes("%s");',
        'IssuerSigningKey = new SymmetricSecurityKey(Encoding.UTF8.GetBytes("%s"))',
        '"Jwt": { "Key": "%s", "Issuer": "shop" },',
        '"JwtKey": "%s",',
    ],
)
def test_key_bytes_and_aspnet_jwt_keys_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R29 not in redact_content(text.replace("%s", _R29))[0]


@pytest.mark.parametrize(
    "text",
    [
        'if pem.startswith("-----BEGIN PRIVATE KEY-----"):\n    return True',
        'HEADER = "-----BEGIN RSA PRIVATE KEY-----"\nFOOTER = "-----END RSA PRIVATE KEY-----"',
        "PASSWORD_RESET_TIMEOUT = 259200",
        "MAX_TOKENS = 128000",
        "maxTokens: 200000,",
        "jwt.token-validity-in-seconds: 2592000",
        'tokenizer_name = "meta-llama/Llama-2-7b-hf"',
        'TOKENIZER = "cl100k_base"',
        'e1 = e.execution_options(logging_token="track1")',
    ],
)
def test_pem_marker_constants_numeric_limits_and_tokenizers_are_left_alone(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R30 = "Py8Wq3Lz9Nx2Rk5Tm7VpDz"


@pytest.mark.parametrize(
    "text",
    [
        '    stripe_api_key: SecretStr = SecretStr("%s")',
        '    database_password: str = Field(default="%s", alias="DB_PASSWORD")',
        '    db_password: SecretStr = Field(default=SecretStr("%s"))',
        '    password: str = field(default="%s")',
        "        secret: configService.get<string>('JWT_SECRET', '%s'),",
        '    val jwtSecret = System.getenv("JWT_SECRET") ?: "%s"',
        "$apiKey = getenv('API_KEY') ?: '%s';",
        'let k = ProcessInfo.processInfo.environment["API_KEY"] ?? "%s"',
    ],
)
def test_settings_wrappers_generic_getters_and_env_fallbacks_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R30 not in redact_content(text.replace("%s", _R30))[0]


_R31 = "Mk7Wq2Lz9Nx4Rk5Tm8VpDz"


@pytest.mark.parametrize(
    "text",
    [
        "API_KEY := %s",
        "SECRET_KEY ::= %s",
        "override API_TOKEN := %s",
        "API_KEY ?= %s",
        '        proxy_set_header X-Api-Key "%s";',
        "        add_header X-Auth-Token %s;",
        '  RequestHeader set X-API-Key "%s"',
        "  SetEnv DB_PASSWORD %s",
        '  fastcgi_param DB_PASSWORD "%s";',
        "password: SecretValue.unsafePlainText('%s'),",
        '        .bearer_auth("%s")',
        '        .basic_auth("admin", Some("%s"))',
        'ws.url(url).withAuth("admin", "%s", WSAuthScheme.BASIC)',
        'credentials += Credentials("Nexus", "nexus.corp.com", "deploy", "%s")',
        'ws.url(url).addHttpHeaders("X-Api-Key" -> "%s")',
        'wandb.login(key="%s")',
        'co = cohere.Client("%s")',
        "const supabase = createClient(url, 'sb_secret_%s')",
    ],
)
def test_make_web_server_cdk_and_client_auth_secrets_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R31 not in redact_content(text.replace("%s", _R31))[0]


_R32 = "Xq7vR2pLm9KtW4zN8bYc3Hf"
_R32_HEX = "8f3a2b1c9d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f6071829304a5b6c7d8"


@pytest.mark.parametrize(
    "text",
    [
        '#define WIFI_PASSWORD "%s"',
        'api_token <- "%s"',
        'GITHUB_PAT <- "%s"',
        '"%s" -> api_token',
        'static NSString * const kStripeSecretKey = @"%s";',
        'Dim password As String = "%s"',
        '(def api-token "%s")',
        '{:user "app" :password "%s"}',
        '{db_password, "%s"}',
        '{api_key, <<"%s">>}',
        "CREATE USER app IDENTIFIED BY %s;",
        "CREATE DATABASE LINK l CONNECT TO u IDENTIFIED BY %s USING 'x';",
        "bindpw %s",
        "rootpw %s",
        "ldap_default_authtok = %s",
        "bind_credentials: %s",
        '"password": %s',
        "api_token: !!str %s",
        "password: &db_pw %s",
        'setx OPENAI_API_KEY "%s"',
        "setx DB_PASSWORD %s /M",
        'const char password[] = "%s";',
        'password = """%s"""',
        "<password><![CDATA[%s]]></password>",
        'API_KEY = base64.b64decode("%s")',
        '{"kty":"oct","k":"%s"}',
    ],
)
def test_secrets_behind_any_separator_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R32 not in redact_content(text.replace("%s", _R32))[0]


@pytest.mark.parametrize(
    "text",
    [
        'ENCRYPTION_KEY = bytes.fromhex("%s")',
        'const wallet = new ethers.Wallet("0x%s");',
        'acct = Account.from_key("0x%s")',
    ],
)
def test_hex_keys_in_decoders_and_wallets_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R32_HEX not in redact_content(text.replace("%s", _R32_HEX))[0]


@pytest.mark.parametrize(
    "text",
    [
        'secret_name = "prod/db/credentials2024"',
        'client_secret_file = "client_secret_123.json"',
        'private_key_path = "/etc/ssl/private/server2.key"',
        "token := getToken(ctx)",
        "the table identified by ``table_name``.",
        'tx = "0x%s"' % ("ab" * 32),
    ],
)
def test_pointers_identifiers_and_prose_near_secret_words_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R33 = "Kq7vR2pLm9Xz4Wb8Tn3Y"


@pytest.mark.parametrize(
    "text",
    [
        "PresharedKey = %sAbCd0=",
        "gpg --batch --yes --passphrase %s --decrypt secrets.tar.gpg",
        "    user admin insecure-password %s",
        "    stats auth admin:%s",
        "@api_key ||= '%s'",
        'c.SetToken("%s")',
        'conf.set_password("%s")',
        'Client::new().with_api_key("%s")',
        'Set-Variable -Name ApiKey -Value "%s"',
    ],
)
def test_wireguard_gpg_haproxy_setters_and_memoised_keys_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R33 not in redact_content(text.replace("%s", _R33))[0]


@pytest.mark.parametrize(
    "text",
    [
        "secretstorage==3.3.3",
        "django-rest-passwordreset==1.4.1",
        "token-bucket==0.3.0",
        'get_token("user_access")',
    ],
)
def test_version_pins_of_secret_named_packages_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R34 = "Xk9mQ2vL7pR4wZtBq3NdaB1c"


@pytest.mark.parametrize(
    "text",
    [
        '<add key="AWSSecretKey" value="%s" />',
        '<add key="EncryptionKey" value="%s" />',
        '<env name="STRIPE_SECRET" value="%s"/>',
        '<Environment name="DB_PASSWORD" value="%s" />',
        '<param name="apiKey" value="%s"/>',
        'client.run("MTA4NzY1NDMyMTA5ODc2NTQzMg.GhIjKl.%s0123456789ab")',
    ],
)
def test_appsettings_key_names_xml_env_and_discord_tokens_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R34 not in redact_content(text.replace("%s", _R34))[0]


@pytest.mark.parametrize(
    "text",
    [
        'const USDC_TOKEN_ADDRESS = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"',
        "TOKEN_ADDRESS=0x6B175474E89094C44Da98b954EedeAC495271d0F",
        '  token: "0x6B175474E89094C44Da98b954EedeAC495271d0F",',
        "address token = 0x6B175474E89094C44Da98b954EedeAC495271d0F;",
        'TOKEN_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"',
    ],
)
def test_public_token_contract_addresses_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R35 = "Ab3dE6gH9jK2mN5pQ8sT1vW4"


@pytest.mark.parametrize(
    "text",
    [
        '{ "key": "api_key", "value": "%s", "type": "secret", "enabled": true },',
        '{"key":"x-api-key","value":"%s"}',
        '"adminPassword": {"value": "%s"}',
        '{"ParameterKey": "DBPassword", "ParameterValue": "%s"}',
        "- key: STRIPE_SECRET\n  value: %s",
        '{"Name": "/prod/db/password", "Value": "%s", "Type": "SecureString"}',
        "aws ssm put-parameter --name /prod/db/password --value %s",
        '  key = "api_token"\n  value = "%s"',
    ],
)
def test_key_value_pairs_postman_arm_cloudformation_and_ssm_are_redacted(text):
    from repo2graph.security import redact_content

    assert _R35 not in redact_content(text.replace("%s", _R35))[0]


@pytest.mark.parametrize(
    "text",
    [
        "clientSecret: process.env.GITHUB_CLIENT_SECRET!,",
        "  secret: process.env.AUTH_SECRET!",
        'API_KEY_HEADER = "X-API-Key"',
        'apiKeyHeader: "X-API-Key"',
        'CSRF_TOKEN_HEADER = "X-CSRF-Token"',
        'secret_header = "X-Hub-Signature-256"',
        '{"key": "username", "value": "admin"}',
    ],
)
def test_ts_non_null_env_reads_and_header_name_constants_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    "text",
    [
        "      POSTGRES_PASSWORD_FILE: /run/secrets/postgres_password",
        "    bearer_token_file: /var/run/secrets/kubernetes.io/serviceaccount/token",
        "SECRET_KEY_FILE=/run/secrets/django_secret_key",
        "password_file: ./secrets/db_password.txt",
    ],
)
def test_secret_file_paths_are_left_alone(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R36 = "Q7vK2mX9pL4wR8tN3zB6"
_R36_AWS = "wJ7vK2mX9pL4wR8tN3zB6yC1dE5fG0hJkLmN/pQr"


@pytest.mark.parametrize(
    "text",
    [
        'test: ["CMD", "mysqladmin", "ping", "-u", "root", "-p%s"]',
        'test: ["CMD", "redis-cli", "-a", "%s", "ping"]',
        'test: ["CMD", "/opt/mssql-tools18/bin/sqlcmd", "-S", "localhost", "-U", "sa", "-P", "%s"]',
        'sqlcmd -S localhost -U sa -P %s -C -Q "SELECT 1"',
        "bcp dbo.T out t.dat -S db -U sa -P %s -c",
        'mongosh "mongodb://db:27017" -u admin -p %s',
        "twine upload -u __token__ -p %s dist/*",
        "mosquitto_pub -h h -u dev -P %s -t x",
        'var c = new AmazonS3Client("AKIAZ3XQ7VK2MX9PL4WR", "%A", RegionEndpoint.USEast1);',
        'boto3.Session("AKIAZ3XQ7VK2MX9PL4WR", "%A")',
        'requests.post("https://api.telegram.org/bot6123456789:AAHz7vK2mX9pL4w%s/send")',
        'es = Elasticsearch("https://es:9200", basic_auth=("elastic", "%s"))',
        'es = OpenSearch(hosts, http_auth=("admin", "%s"))',
        "c = pika.PlainCredentials('app', '%s')",
        'd = GraphDatabase.driver(uri, auth=basic_auth("neo4j", "%s"))',
        'a = PlainTextAuthProvider("cassandra", "%s")',
        'o.Authenticator = new HttpBasicAuthenticator("svc", "%s");',
        'curl_setopt($ch, CURLOPT_USERPWD, "svc:%s");',
        'c.Authorization = new AuthenticationHeaderValue("Bearer", "%s");',
        'Algorithm a = Algorithm.HMAC256("%s");',
        'Key k = new SecretKeySpec("%s".getBytes(UTF_8), "HmacSHA256");',
        'Key k = Keys.hmacShaKeyFor("%s".getBytes());',
        's, err := token.SignedString([]byte("%s"))',
        """buildConfigField "String", "API_KEY", '"%s"'""",
    ],
)
def test_healthcheck_arrays_db_clis_positional_keys_and_auth_helpers_are_redacted(text):
    from repo2graph.security import redact_content

    out = redact_content(text.replace("%s", _R36).replace("%A", _R36_AWS))[0]
    assert _R36 not in out and _R36_AWS not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "image: bitnami/sealed-secrets-controller:v0.24.0",
        "    image: ghcr.io/org/token-service:v1.2.3",
        'const TOKEN_KEY = "myapp.auth.token.v1";',
        'export const ACCESS_TOKEN_KEY = "myapp-access-token-v1";',
        'REFRESH_TOKEN_COOKIE = "refresh_token_2fa"',
        'PASSWORD_RESET_TEMPLATE = "emails/password_reset_v2.html"',
    ],
)
def test_image_tags_and_storage_key_labels_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R37 = "Q7vK2mX9pL4wR8tN3zB6"


@pytest.mark.parametrize(
    "text",
    [
        "EMAIL_HOST_PASSWORD = 'xkqz plmw rtyb vncd'",
        "EMAIL_HOST_PASSWORD = 'xkqzplmwrtybvncd'",
        "SMTP_PASSWORD=xkqzplmwrtybvncd",
        'server.login("me@gmail.com", "xkqz plmw rtyb vncd")',
        "DB_PASSWORD=XkqzPlmwRtybVncdQwer",
        'password: "XkqzPlmwRtybVncd"',
        'server.login(SENDER, "%s")',
        "mail.login(EMAIL, '%s')",
        'server.login(os.environ["USER"], "%s")',
        "<param-name>db.password</param-name><param-value>%s</param-value>",
        "<init-param>\n  <param-name>db.password</param-name>\n  <param-value>%s</param-value>",
        "<env-entry-name>apiKey</env-entry-name><env-entry-value>%s</env-entry-value>",
        '<variable name="DB_PASSWORD" value="%s"/>',
        '<environmentVariable name="API_KEY" value="%s" />',
        '<Setting Name="Password" Value="%s" />',
        '<input name="api_key" type="hidden" value="%s">',
        '<input type="password" name="pwd" value="%s">',
    ],
)
def test_letter_passwords_login_variables_and_xml_name_value_pairs_are_redacted(text):
    from repo2graph.security import redact_content

    text = text.replace("%s", _R37)
    out = redact_content(text)[0]
    for secret in (_R37, "xkqz plmw rtyb vncd", "xkqzplmwrtybvncd", "XkqzPlmwRtybVncd"):
        assert not (secret in text and secret in out), out


@pytest.mark.parametrize(
    "text",
    [
        'token_encoding = "cl100k_base"',
        'password_scheme = "pbkdf2_sha256"',
        'password_storage_scheme = "SSHA512"',
        'password_hash_algorithm: "bcrypt2b"',
        'signing_key_algorithm = "ed25519"',
        'PASSWORD_HASHER = "argon2id"',
        "secret_store: vault01",
        'password: "Passwort"',
    ],
)
def test_algorithm_scheme_and_store_names_under_secret_keys_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R38 = "xR7mQ2vK9pL4wN8tZ3bF6hJ1sD5gC0yE"


@pytest.mark.parametrize(
    "text",
    [
        'API_KEY = f"%s"',
        'SECRET_KEY = r"%s"',
        'API_KEY = u"%s"',
        "password = R'%s'",
        'if x_api_key != "%s":',
        'if token != "%s" {',
        'if (req.headers["x-api-key"] !== "%s") {',
        'if request.headers.get("X-API-Key") != "%s":',
        'assert token == "%s"',
        'expect(token).toBe("%s");',
        'ALLOWED_API_KEYS = [\n    "%s",\n]',
        'VALID_API_KEYS = {"%s"}',
        'api_keys = ["%s"]',
        'secrets:\n  - "%s"',
        "api_keys:\n  - %s",
        '{"apiKeys": ["%s"]}',
        'keys = {"api_key": ["%s"]}',
        'auth := smtp.PlainAuth("", "alerts@acme.io", "%s", "smtp.gmail.com")',
        'd := gomail.NewDialer("smtp.gmail.com", 587, "me@gmail.com", "%s")',
        'd := gomail.NewDialer("smtp.gmail.com", 587, "me@gmail.com", "xkqz plmw rtyb vncd")',
    ],
)
def test_string_prefixes_comparisons_key_lists_and_go_mail_helpers_are_redacted(text):
    from repo2graph.security import redact_content

    text = text.replace("%s", _R38)
    out = redact_content(text)[0]
    for secret in (_R38, "xkqz plmw rtyb vncd"):
        assert not (secret in text and secret in out), out


@pytest.mark.parametrize(
    "text",
    [
        "token = token[1:]",
        "password_bytes = password[:72]",
        "token = data[offset:offset+16]",
        'url = f"{base}/cb?access_token={access_token}"',
        'redirect(f"/reset?token={reset_token}")',
        'logger.debug(f"token={token!r}")',
        'TOKENS = ["IDENT", "NUMBER_2"]',
        'if token != "EOF":',
    ],
)
def test_slices_fstring_fields_and_token_kind_lists_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R39 = "Qz7vR2kP9mX4nT8w"
_R39_AWS = "wJalrXUtnFEMI/K7NqVwYS81VP7Hb1DX8pPd5khx"


@pytest.mark.parametrize(
    "text",
    [
        "Access key ID,Secret access key\nAKIA2E0A8F3B244C9986,%a\n",
        "User name,Password,Access key ID,Secret access key\nbob,,AKIA2E0A8F3B244C9986,%a\n",
        'requests.get(u, auth=(username, "%s"))',
        'HTTPBasicAuth(username, "%s")',
        'req.SetBasicAuth(os.Getenv("USER"), "%s")',
        'h.setBasicAuth("admin", "%s");',
        'restTemplateBuilder.basicAuthentication("admin", "%s")',
        'new UsernamePasswordCredentials("admin", "%s")',
        'CURLOPT_USERPWD => "admin:%s",',
        'curl.setopt(pycurl.USERPWD, "admin:%s")',
        'const notion = new Client({ auth: "ntn_%s%s%s" });',
    ],
)
def test_aws_csv_variable_user_basic_auth_and_notion_tokens_are_redacted(text):
    from repo2graph.security import redact_content

    text = text.replace("%a", _R39_AWS).replace("%s", _R39)
    out = redact_content(text)[0]
    assert _R39_AWS not in out and _R39 not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "services:\n  web:\n    secrets:\n      - db_password_v2\n      - stripe_key_2024\n",
        'REQUIRED_SECRETS = ["STRIPE_KEY_V2", "DB_PASSWORD_2", "OPENAI_API_KEY"]',
        '"secrets": ["prod/db_password_v2", "prod/api"]',
        "    build:\n      secrets:\n        - id=npmrc2,src=.npmrc\n",
        "docker build --secret id=npmrc,src=$HOME/.npmrc .",
        'TOKEN_PATTERN = r"ghp_[A-Za-z0-9]{36}"',
        'PASSWORD_RE = r"^(?=.*\\d)(?=.*[A-Z]).{12,}$"',
        'token = f"{user.id}:{secrets.token_hex(16)}"',
        'password = f"{user}_{date:%Y%m%d}"',
        'tokenCookieName: "next_auth_v2"',
        'api_key_secret_name = "openai_api_key_v2"',
        'token_type = "refresh_v2"',
        "secretRef: jwt_signing_key_v2",
    ],
)
def test_secret_names_buildkit_secrets_patterns_and_code_fstrings_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R40 = "Hq7vR2mXk9LpT4wZ8nBc3YdF6sJe1Ua5"


@pytest.mark.parametrize(
    "text",
    [
        'SECRET_KEY_FALLBACKS = [\n    "%s",\n]',
        'FERNET_KEYS = ["%s"]',
        'JWT_SECRET_KEYS = ["%s"]',
        "signing_keys:\n  - %s\n",
        "keytool -genkey -keystore release.jks -storepass %w -keypass %w",
        "jarsigner -keystore release.jks -storepass %w app.apk app",
        'requests.get(url, auth=(os.environ["JIRA_USER"], "%s"))',
        'HTTPBasicAuth(os.environ["U"], "%s")',
        'password = f"%w"',
        '"password": f"%w"',
        "ACCESSKEY\tAKIA2E0A8F3B244C9986\t2024-01-02T03:04:05+00:00\twJalr%s/Ka\tActive",
        "| AKIA2E0A8F3B244C9986 | wJalr%s/Ka |",
    ],
)
def test_key_lists_keytool_subscript_users_plain_fstrings_and_aws_rows_are_redacted(text):
    from repo2graph.security import redact_content

    text = text.replace("%s", _R40).replace("%w", "Kx9#mQ2vL!pz")
    out = redact_content(text)[0]
    assert _R40 not in out and "Kx9#mQ2vL!pz" not in out, out


@pytest.mark.parametrize(
    "text",
    [
        'd = {"token": f"{prefix}_{uuid4().hex}"}',
        '"api_key": f"{settings.API_KEY}",',
        "cmd -keypass-file f.txt",
    ],
)
def test_fstring_fields_in_dicts_and_pass_file_flags_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("AIRFLOW__CORE__FERNET_KEY: 'mtuBWmJrw1vzifjfJkgng1Um_i061zueOGItnxoKpqA='", "mtuBWmJrw1"),
        ("fernet_key = mtuBWmJrw1vzifjfJkgng1Um_i061zueOGItnxoKpqA=", "mtuBWmJrw1"),
        ("mysqldump -u root -p'Harbor#2291' --all-databases", "Harbor#2291"),
        (
            "Invoke-Sqlcmd -ServerInstance db01 -Username sa -Password 'Quartz5%reef'",
            "Quartz5%reef",
        ),
        ("const smtpPass = 'Mango77$tide';", "Mango77$tide"),
        ('adminPass := "Mango77$tide"', "Mango77$tide"),
        ('passphrase = "Lantern9!oak"', "Lantern9!oak"),
        ('"passphrase": "Lantern9!oak"', "Lantern9!oak"),
        ("$pdo = new PDO($dsn, 'shop', 'Kestrel42!vb');", "Kestrel42!vb"),
        ('new mysqli($servername, $username, "Kestrel42!vb", $dbname)', "Kestrel42!vb"),
        ('string password = @"Winter61!Xy";', "Winter61!Xy"),
        ('db, err := sql.Open("mysql", "root:Falcon58%Xy@/app")', "Falcon58%Xy"),
    ],
)
def test_fernet_quoted_mysql_p_powershell_camel_pass_passphrase_pdo_and_dsn(text, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        "openssl pkcs12 -export -in c.pem -out c.p12 -password pass:$P12_PASS",
        "openssl pkcs12 -in c.p12 -password env:P12_PASS",
        'var msg = $"Hello {user.Name}";',
        "Invoke-Sqlcmd -Password $SecurePw",
        "bypass = 'Mango77tide'",
    ],
)
def test_openssl_password_references_and_csharp_interpolation_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("FERNET_KEY = b'IKUeT83Iq97H0DnDV_BolMIoMbb1z46-L2_609IAeis='", "IKUeT83Iq97H0DnDV"),
        ("ENCRYPTION_KEY = b'Kx9#mQ2vL!pz'", "Kx9#mQ2vL!pz"),
        ("AES_KEY = rb'aB3dE5gH7jK9mN1pQ3sT5vX7'", "aB3dE5gH7jK9mN1pQ3sT5vX7"),
        ("$c = ['pass' => 'Rocket42!qz'];", "Rocket42!qz"),
        ("opts = { :passphrase => 'Summer24$k9' }", "Summer24$k9"),
        ("$c = ['DB_PASS' => 'Rocket42!qz'];", "Rocket42!qz"),
        ("$c = ['pwd' => 'Rocket42!qz'];", "Rocket42!qz"),
        ("$c = ['smtpPass' => 'Rocket42!qz'];", "Rocket42!qz"),
        ("my %c = (db_pass => 'Rocket42!qz');", "Rocket42!qz"),
    ],
)
def test_bytes_literal_keys_and_hash_rocket_pass_names_are_redacted(text, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        'const renderPass = "ShadowMap_01";',
        "let lightingPass = 'deferred_v2';",
        'var compilerPass = "inline-2";',
        'string tokenPattern = @"[A-Za-z0-9_-]{20,}";',
        'private const string PasswordRegex = @"^(?=.*[A-Z])(?=.*\\d).{8,}$";',
        'New-LocalUser -Name svc -Password (Read-Host -AsSecureString "Enter password")',
        "Set-X -Password (ConvertTo-SecureString $pw -AsPlainText -Force)",
        "validToken = `fresh-token-${refreshCount}`",
        "let token = `tok_${crypto.randomUUID()}`",
        'url = f"postgresql://{user}:{password}@{host}/db"',
        "DATABASE_URL=postgres://app:${DB_PASSWORD}@db/app",
        "const u = `mongodb://${user}:${pass}@${host}`",
    ],
)
def test_render_passes_csharp_patterns_ps_expressions_and_url_placeholders_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('const vpnPass = "Tunn3l$ecure";', "Tunn3l$ecure"),
        ('servicePass = "Tunn3l$ecure"', "Tunn3l$ecure"),
        (
            '<Connector port="8443" keystoreFile="c.jks" keystorePass="Tomc@t2024!" />',
            "Tomc@t2024!",
        ),
        ('<Connector truststorePass="Tomc@t2024!" />', "Tomc@t2024!"),
        ('headers: { Authorization: "Basic " + btoa("erpsvc:Orders#2024") }', "Orders#2024"),
        ('const a = Buffer.from("admin:Summer57!k9").toString("base64")', "Summer57!k9"),
        ('tok = base64.b64encode(b"admin:Summer57!k9")', "Summer57!k9"),
        (
            'String a = Base64.getEncoder().encodeToString("admin:Summer57!k9".getBytes());',
            "Summer57!k9",
        ),
        ("PASSWORD: ${PASSWORD:-Rocket42!qz}", "Rocket42!qz"),
    ],
)
def test_store_and_vpn_pass_names_inline_basic_auth_and_compose_defaults_are_redacted(text, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        'PASSWORD_PROMPT = b"Password: "',
        "PASSWORD_PROMPT = b'Password:'",
        'SYNC_TOKEN = b"\\x00\\x01\\x02\\x03"',
        "git clone https://x-access-token:$GITHUB_TOKEN@github.com/org/repo.git",
        'url = "postgres://user:$DB_PASSWORD@db/app"',
        'u = "mysql://root:%(password)s@db/app"',
        'u = "postgres://user:%s@db/app" % pw',
        'u = "postgres://user:<password>@db/app"',
        "TOKEN=${TOKEN:-${GH_TOKEN}}",
        'x = btoa(user + ":" + pass)',
    ],
)
def test_byte_prompts_escape_bytes_and_url_variable_placeholders_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


def test_a_compose_default_in_a_url_is_redacted_without_the_host():
    from repo2graph.security import redact_content

    text = "DATABASE_URL: postgres://postgres:${POSTGRES_PASSWORD:-Rocket42qz}@db:5432/app"
    out = redact_content(text)[0]
    assert "Rocket42qz" not in out
    assert out.endswith("}@db:5432/app")


@pytest.mark.parametrize(
    "text",
    [
        '$auth = base64_encode("svc_report:%P");',
        "const a = btoa(`${user}:%P`)",
        'tok = b64encode(f"{user}:%P".encode())',
        'tok = base64.urlsafe_b64encode(b"admin:%P")',
        'a := base64.StdEncoding.EncodeToString([]byte("admin:%P"))',
        'var a = Convert.ToBase64String(Encoding.ASCII.GetBytes("admin:%P"));',
        'String a = Base64.encodeBase64String("admin:%P".getBytes());',
        'AUTH=$(echo -n "deploy:%P" | base64)',
        "DBPASS=%P",
        "dbpass: %P",
        "$dbpass = '%P';",
        'smtppass = "%P"',
        'const certPass = "%P";',
        'jenkinsPass = "%P"',
        'ADMIN_PASSWORD="${1:-%P}"',
        "DATABASE_URL: postgres://app:${PGPW:-%P}@db:5432/app",
        "BROKER_URL: amqp://guest:${RABBIT:-%P}@rabbit:5672//",
    ],
)
def test_base64_helpers_glued_pass_names_and_positional_or_url_defaults_are_redacted(text):
    from repo2graph.security import redact_content

    secret = "Qu1et#River9"
    assert secret not in redact_content(text.replace("%P", secret))[0]


@pytest.mark.parametrize(
    "text",
    [
        "MAX_TOKENS: ${MAX_TOKENS:-409600}",
        "JWT_TOKEN_LIFETIME: ${JWT_TOKEN_LIFETIME:-86400s}",
        "PASSWORD_AUTH: ${PASSWORD_AUTH:-enabled}",
        "TOKEN_STORAGE: ${TOKEN_STORAGE:-localStorage}",
        "PRIVATE_KEY_FORMAT: ${PRIVATE_KEY_FORMAT:-pkcs8-pem}",
        "const b = Buffer.from('http://localhost:3000/callback')",
        'const b = Buffer.from("data:image/png;base64,iVBORw0KGgoAAAANSUhEUg")',
        'Buffer.from("12:34:56:78:9a:bc")',
        'expect(btoa("hello:world123")).toBe("x")',
        "const u = btoa(`${user}:${password}`)",
        'const renderPass = "ShadowMap_01";',
        'var compilerPass = "inline-2";',
        'clientPassThrough = "enabled-01"',
    ],
)
def test_setting_defaults_non_auth_base64_strings_and_render_passes_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    "text",
    [
        "domainPass: %P",
        "  developerPass: %P",
        "spring.mail.domainPass=%P",
        'mainPass = "%P"',
        'certPass = "%P"',
        'let creds = STANDARD.encode("svc_api:%P");',
        'BASE64_STANDARD.encode(b"admin:%P")',
        """AUTH=$(printf '%s' "admin:%P" | base64)""",
        'echo -n "admin:%P" | openssl base64',
        'base64 <<< "admin:%P"',
        "Base64.encode('admin:%P')",
        'DatatypeConverter.printBase64Binary("admin:%P".getBytes())',
    ],
)
def test_glued_pass_names_with_password_values_and_more_base64_helpers_are_redacted(text):
    from repo2graph.security import redact_content

    secret = "Winter42!qz"
    assert secret not in redact_content(text.replace("%P", secret))[0]


@pytest.mark.parametrize(
    "text",
    [
        'gbufferPass = "gbuffer_pass_01"',
        'highPass = "HP_200Hz"',
        'testPass = "test-01"',
        'expectedPass = "Expected-01"',
        'boardingPass = "BP-2024-0815"',
        'const char* blurPass = "GaussianBlur5x5";',
        "renderPass: ShadowMap_01",
        'btoa("Node:User123!")',
        'Buffer.from("Product:SKU-9X2!")',
    ],
)
def test_pass_named_labels_and_relay_ids_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    "text",
    [
        'api_key = args.api_key or "%P"',
        'password = settings.get("password") or "%P"',
        'const apiKey = opts.apiKey ?? "%P";',
        'let password = env::var("DB_PASSWORD").unwrap_or("%P".to_string());',
        'let password = std::env::var("P").unwrap_or_else(|_| "%P".into());',
        'parser.add_argument("--password", default="%P")',
        '@click.option("--token", default="%P")',
        '#[arg(long, default_value = "%P")]\n    password: String,',
        'const password = isProd ? "%P" : "dev";',
        'password = (\n    "%P"\n)',
        'password = \\\n    "%P"',
        "ppk: |\n  PuTTY-User-Key-File-3: ssh-rsa\n  Private-Lines: 1\n  %P\n  Private-MAC: 3f9a1b\n",
        'String key = "-----BEGIN PRIVATE KEY-----\\n"\n    + "MIIEow%P0123456789abcdefABCDEF\\n"\n'
        '    + "-----END PRIVATE KEY-----";',
        "const key = [\n  '-----BEGIN PRIVATE KEY-----',\n  'MIIEow%P0123456789abcdefABCDEF',\n"
        "  '-----END PRIVATE KEY-----',\n].join('\\n');",
    ],
)
def test_fallbacks_flag_defaults_split_values_and_built_keys_are_redacted(text):
    from repo2graph.security import redact_content

    secret = "Hq7vR2mXp9Lw4Kz8"
    assert secret not in redact_content(text.replace("%P", secret))[0]


@pytest.mark.parametrize(
    "text",
    [
        'token = request.headers.get("Authorization") or ""',
        'api_key = args.api_key or os.environ.get("API_KEY")',
        "const token = isAuth ? getToken() : null;",
        'parser.add_argument("--token-file", default="token.txt")',
        'const tokenType = data.token_type ?? "Bearer";',
        'if s.startswith("-----BEGIN RSA PRIVATE KEY-----"):\n    pass',
        'export const TOKEN_STORAGE_KEY = "myAppAuthTokenV2";',
        'const ACCESS_TOKEN_KEY = "accessTokenV2";',
        'REFRESH_TOKEN_COOKIE = "refreshToken2"',
    ],
)
def test_code_fallbacks_format_checks_and_storage_key_names_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


def test_many_findings_on_one_long_line_stay_linear():
    import time

    from repo2graph.security import redact_content

    def cpu(n: int) -> float:
        line = "{" + ",".join(f'"password{i}": "Kx9mQ2vLpz{i:04d}"' for i in range(n)) + "}"
        start = time.process_time()
        redact_content(line)
        return time.process_time() - start

    # A look back to the line start made this quadratic. Scaling, not seconds:
    # a loaded CI runner is several times slower than a desktop.
    small, large = cpu(1500), cpu(6000)
    assert large < 1 or large < 10 * small  # 4x the input: linear is 4x, quadratic 16x


@pytest.mark.parametrize(
    "text",
    [
        'headers["Authorization"] = "Token %P"',
        'headers = {"Authorization": f"ApiKey %P"}',
        'curl -H "Authorization: %PCd34" https://x',
        'def get_api_key():\n    return "%P"',
        '  get apiKey() { return "%P"; }',
        'func apiKey() string { return "%P" }',
        'const getApiKey = () => "%P";',
        '    private val password by lazy { "%P" }',
        '    password: Some("%P".into()),',
        '    password: Some(String::from("%P")),',
        'let k = env::var("API_KEY").unwrap_or(String::from("%P"));',
        'x = "dckr_pat_%P12345678"',
        'tok = "ya29.a0%P"',
        'password = lambda: "%P"',
        'password: {{ .Values.db.password | default "%P" | b64enc | quote }}',
        'password = models.CharField(default="%P")',
        'std::string token{"%P"};',
    ],
)
def test_headers_getters_wrappers_vendor_prefixes_and_template_defaults_are_redacted(text):
    from repo2graph.security import redact_content

    secret = "Zq9xPt4vLm2wRk8sAb12"
    assert secret not in redact_content(text.replace("%P", secret))[0]


@pytest.mark.parametrize(
    "text",
    [
        "$password = $config['password'];",
        "$apiKey = $_ENV['API_KEY'] ?? null;",
        "my $password = $ENV{DB_PASSWORD};",
        "my $token = $cfg->{token};",
        'get_token = lambda: os.environ["TOKEN"]',
        'headers = {"Authorization": f"Bearer {token}"}',
        "Authorization: ${{ secrets.GH_TOKEN }}",
        '  get tokenType() { return "Bearer"; }',
        "password = models.CharField(max_length=128)",
        'def get_api_key():\n    return os.environ["API_KEY"]',
    ],
)
def test_array_and_hash_reads_lambdas_and_header_expressions_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


@pytest.mark.parametrize(
    "text",
    [
        'public string ApiKey { get; set; } = "%P";',
        'public required string Password { get; init; } = "%P";',
        'let token: String = String::from("%P");',
        'let token: Option<String> = Some("%P".to_string());',
        'var apiKey: String? = "%P"',
        'APIKey string `envconfig:"API_KEY" default:"%P"`',
        'Password string `env:"DB_PASSWORD" envDefault:"%P"`',
        'new BasicAWSCredentials(\n    "AKIAZQ9XK2MPW8RTY4NB",\n    "%PAbCdEfGhIjKlMnOpQ")',
    ],
)
def test_typed_declarations_auto_properties_tag_defaults_and_split_aws_pairs_are_redacted(text):
    from repo2graph.security import redact_content

    secret = "Zq9xK2mPw8RtY4nB7vLc3Hd"
    assert secret not in redact_content(text.replace("%P", secret))[0]


@pytest.mark.parametrize(
    "text",
    [
        "data class Cfg(val apiKey: String?, val password: String?)",
        "func auth(token: String?) -> Bool",
        '@field:JsonProperty("api_key") val apiKey: String?,',
        "var apiKey: String? = BuildConfig.API_KEY",
        'public string ApiKey { get; set; } = "";',
    ],
)
def test_nullable_type_annotations_are_kept(text):
    from repo2graph.security import redact_content

    assert redact_content(text)[0] == text


_R49 = "Xk9vQ2mPz7Lr4Tn8Wq3e"


@pytest.mark.parametrize(
    "text",
    [
        # URL userinfo with an empty user (Heroku Redis TLS, NATS, any scheme)
        "REDIS_TLS_URL=rediss://:%P@ec2-1-2-3-4.compute-1.amazonaws.com:6380",
        'x = "nats://:%P@h:4222"',
        "https://:%P@h/x",
        # a spaced label
        '"API Key": "%P"',
        "Secret Key: %P",
        "Private Key: %P",
        # salts and peppers
        "      WORDPRESS_NONCE_SALT: %P",
        "define('NONCE_SALT', '%P');",
        "HASH_SALT=%P",
        "'salt' => '%P',",
        'pepper = "%P"',
        # pre-shared keys
        'network={\n    ssid="office"\n    psk="%P"\n}',
        "[wifi-security]\npsk=%P",
        ': PSK "%P"',
        # a credential column in a CSV/TSV/Markdown table
        "name,url,username,password\nprod,https://x,admin,%P",
        "id\tapi_key\towner\n1\t%P\tbob",
        "| env | user | password |\n|---|---|---|\n| prod | admin | %P |",
        # labelled values in documents
        "**Password:** %P",
        "<b>Token:</b> %P",
        "Password - %P",
        "Default password is `%P`",
    ],
)
def test_round_49_secret_shapes_are_redacted(text):
    assert _R49 not in redact_content(text.replace("%P", _R49))[0]


@pytest.mark.parametrize(
    "text",
    [
        "DB_PASSWORD: op://vault/item/password",  # a 1Password reference
        "export API_KEY=op://dev/stripe/credential",
        "            password,\n            hide_input=True,\n            err=True,",  # code, not CSV
        "salt = os.urandom(16)",
        "basalt: granite",
        "Get an API key from the dashboard",
        "Password - required",
        "http://host:443?contact=a@b",
    ],
)
def test_round_49_lookalikes_stay_visible(text):
    assert redact_content(text)[0] == text


def test_a_run_of_spaces_after_a_key_is_scanned_in_linear_time():
    start = time.perf_counter()
    list(security.UNQUOTED_SECRET_RE.finditer("api_key:" + " " * 300_000))
    assert time.perf_counter() - start < 1.2  # 2.4 s when every space started a 40-char key


def test_per_match_line_scans_are_bounded_on_a_one_line_file():
    text = "x" * 10_000 + "\n" + "y" * 10_000
    assert security._line_start(text, 20_000) == 20_000 - 4096
    assert security._line_start(text, 10_500) == 10_001
    # A possessive value: `password=password=...` cannot backtrack 1024 characters per match.
    assert "{16,1024}+)" in security._LOOSE_SECRET_RE.pattern


@pytest.mark.parametrize(
    "text",
    [
        # An XML secret element with attributes, a `<Value>` child, a short tag, pretty-printed
        '<Pass encoding="base64">%P</Pass>\n',
        '<wsse:Password Type="http://docs.oasis-open.org/wss#PasswordText">%P</wsse:Password>\n',
        "<AdministratorPassword>\n  <Value>%P</Value>\n  <PlainText>true</PlainText>\n"
        "</AdministratorPassword>\n",
        "<pwd>%P</pwd>\n",
        "<SecretKey>%P</SecretKey>\n",
        "<keyPass>%P</keyPass>\n",
        "<password>\n    %P\n</password>\n",
        "<key>password</key>\n<data>%P</data>\n",
        '<data name="ApiKey" xml:space="preserve">\n  <value>%P</value>\n</data>\n',
        '<string name="google_maps_key" translatable="false">%P</string>\n',
        # A vendor key named for its service
        'consumer_key = "%P"\n',
        'const weatherKey = "%P";\n',
        "params = {'appid': '%P'}\n",
        'url = f"https://api.openweathermap.org/data/2.5/weather?q=x&appid=%P"\n',
        'headers = {"Ocp-Apim-Subscription-Key": "%P"}\n',
        "x-functions-key: %P\n",
        # CloudFormation: a password parameter's default
        "Parameters:\n  DBPassword:\n    Type: String\n    NoEcho: true\n    Default: %P\n",
    ],
)
def test_round_50_secret_shapes_are_redacted(text):
    assert _R49 not in redact_content(text.replace("%P", _R49))[0]


@pytest.mark.parametrize(
    "token",
    [
        # Each token split in two: an invented fixture GitHub's push protection reads as real.
        "xai-" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z5BcDeFgHiJkLmNoPqRsTuVwXyZ0123456789abcdefghij",
        "r8_aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z5BcD",
        "secret_aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z5BcDeFgH",
        "dp.st." + "prd.aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z5BcDeFgHi",
        "sk." + "eyJ1IjoiYm9iIiwiYSI6ImNrMWFiY2RlZjAxMjM0NTY3ODkwYWJjZCJ9.aB3dE5fG7hJ9kL1mN3pQ5r",
        "aB3dE5fG7hJ9kL.atlasv1.aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z5BcDeFgHiJkLmNoPqRsTuVwXyZ0123456789ab",
    ],
)
def test_a_vendor_token_is_redacted_with_no_key_naming_it(token):
    assert token not in redact_content(f'client = Client("{token}")\n')[0]


@pytest.mark.parametrize(
    "text",
    [
        # Design tokens, prices and labels under a "token" column are no credentials
        "| Token | Value |\n|---|---|\n| color.brand.500 | #ff0000 |\n| font.size.h1 | 2.5rem |\n",
        "| Model | Input token | Output token |\n|---|---|---|\n| gpt-4o | $2.50/1M | $10.00/1M |\n",
        "endpoint,auth_token,rate\n/api,OAuth2,100\n/v2,APIKey-v2,50\n",
        "| Rule | Password |\n|---|---|\n| min length | 12 characters |\n",
        "<bypass>localhost-only</bypass>\n",
        'cache_key = "user:profile:12345678:v2"\n',
    ],
)
def test_round_50_lookalikes_stay_visible(text):
    assert redact_content(text)[0] == text


def test_a_run_of_underscores_is_scanned_in_linear_time():
    start = time.perf_counter()
    redact_content("_" * 200_000)
    redact_content("__a" * 60_000)
    assert time.perf_counter() - start < 3.0


@pytest.mark.parametrize(
    "pattern",
    [r"(?i)api[-_]?key|password", r"\bsb_secret_[A-Za-z0-9]{20}", r"(?:abc|cde)fg", r"abc(?!x)def"],
)
def test_a_rule_needle_is_held_by_every_match(pattern):
    rx = re.compile(pattern)
    needles = security._required_literals(rx)
    assert needles is not None
    for sample in ("API-KEY", "PASSWORD", "sb_secret_" + "A" * 20, "abcfg", "cdefg", "abcdef"):
        if rx.search(sample):
            assert any(n in security._fold(sample) for n in needles)


def test_a_rule_needle_survives_letters_case_folding_maps_to_ascii():
    # `(?i)` matches U+0131 and U+0130 as `i`, U+017F as `s`: the needle check must too
    text = "pr\u0131vate_key = 'Xk9vQ2mPz7Lr4Tn8Wq3e'"
    rx = re.compile(r"(?i)private_key")
    assert rx.search(text)
    assert all(n in security._fold(text) for n in security._required_literals(rx) or ())
    assert "secret" in security._fold("\u017fecret") and "pin" in security._fold("P\u0130N")


def test_only_rules_that_cannot_span_lines_are_scanned_from_keyword_lines():
    assert security._line_local(r"""(?P<value>[^"'\s]{6,99})""")
    assert not security._line_local(r"a[^>]{0,200}?b")
    assert not security._line_local(r"a\s*b")
    assert not security._line_local(r"a\Wb")
    multi = [rx for rx in security._CLI_KEYWORD_RULES if not security._line_local(rx.pattern)]
    assert multi == []


def test_a_name_then_value_flag_pair_is_scanned_in_linear_time():
    # CodeQL py/redos: the flags between `--name` and `--value` once matched many ways
    start = time.perf_counter()
    list(security.WRAPPED_VALUE_RE.finditer("--name password" + "\t=!\t---" * 5000))
    list(security.WRAPPED_VALUE_RE.finditer("--name password" + " --a =b" * 20000))
    assert time.perf_counter() - start < 1.0
    text = f"aws ssm put-parameter --name /prod/db/password --type SecureString --value {_R49}"
    assert _R49 not in redact_content(text)[0]


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ('<add key="DbPassword" value="Sup3rS3cretV4lue!" />', "Sup3rS3cretV4lue!"),
        ('<add key="ApiKey" value="Sup3rS3cretV4lue!" />', "Sup3rS3cretV4lue!"),
        ('<add key="ClientSecret" value="Sup3rS3cretV4lue!" />', "Sup3rS3cretV4lue!"),
        ('<add key="ConnectionToken" value="Sup3rS3cretV4lue!" />', "Sup3rS3cretV4lue!"),
        ('<add value="Sup3rS3cretV4lue!" key="DbPassword" />', "Sup3rS3cretV4lue!"),
        ("<add key='DbPassword' value='Sup3rS3cretV4lue!' />", "Sup3rS3cretV4lue!"),
        ("{ 'secret': `Sup3rS3cretV4lue9` }", "Sup3rS3cretV4lue9"),
        ("{ apiKey: `abcDEF123456ghiJKL` }", "abcDEF123456ghiJKL"),
        ("const c = { password: `Sup3rS3cretV4lue9` };", "Sup3rS3cretV4lue9"),
    ],
)
def test_appsettings_and_template_literal_secrets_are_redacted(line, secret):
    from repo2graph.security import redact_content

    assert secret not in redact_content(line)[0]


@pytest.mark.parametrize(
    "line",
    [
        '<add key="PageSize" value="20" />',
        "const c = { password: `${process.env.X}` };",
        "const c = { 'secret': `pre${x}` };",
    ],
)
def test_appsettings_and_template_literal_non_secrets_are_left_alone(line):
    from repo2graph.security import redact_content

    assert redact_content(line)[0] == line
