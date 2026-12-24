"""The secret scan's shortcuts find exactly what the full scan finds (#456).

`scan_content_secrets` skips a vendor pattern when the text lacks the literal
that pattern cannot match without, and runs the key-based rules only from lines
holding a credential keyword. A rule with a gate (`_GATES`) runs only on a text its
gate is in. All exist for speed; none may change a result.
"""

from __future__ import annotations

import hashlib
import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from repo2graph import security
from repo2graph.security import CONTENT_SECRET_PATTERNS, scan_content_secrets

SAMPLES = {
    "aws_access_key": "AKIA" + "ABCDEFGHIJKLMNOP",
    "github_fine_grained_pat": "github_pat_" + "a" * 30,
    "github_token": "ghs_" + "a" * 30,
    "gitlab_token": "glpat-" + "a" * 24,
    "slack_token": "xoxb-" + "1" * 20,
    "anthropic_key": "sk-ant-" + "a" * 30,
    "openai_key": "sk-" + "a" * 30,
    "google_key": "AIza" + "a" * 35,
    "notion_token": "ntn_" + "a" * 46,
    "google_oauth_client_secret": "GOCSPX-" + "a" * 24,
    "stripe_key": "rk_live_" + "a" * 24,
    "stripe_webhook_secret": "whsec_" + "a" * 24,
    "npm_token": "npm_" + "a" * 24,
    "pypi_token": "pypi-AgEIcHlwaS5vcmc" + "a" * 24,
    "huggingface_token": "hf_" + "a" * 24,
    "digitalocean_token": "dop_v1_" + "a" * 24,
    "shopify_token": "shpss_" + "a" * 24,
    "sendgrid_key": "SG." + "a" * 20 + "." + "b" * 20,
    "hashicorp_vault_token": "hvb." + "a" * 24,
    "azure_storage_sas_token": "sv=2022-11-02&sp=r&sig=" + "a" * 24,
    "url_signature": "?X-Amz-Signature=" + "a" * 24,
    "session_cookie": "Cookie: sid=" + "a" * 12,
    "slack_webhook_url": "https://hooks.slack.com/services/" + "A" * 24,
    "teams_webhook_url": "https://x.webhook.office.com/webhookb2/" + "a" * 24,
    "discord_webhook_url": "https://discord.com/api/webhooks/1/" + "a" * 24,
    "putty_private_key": "PuTTY-User-Key-File-3:",
    "jwt": "eyJ" + "a" * 12 + ".eyJ" + "b" * 12 + ".c",
    "basic_auth_url": "https://user:pw@host",
    "vendor_token": "dckr_pat_" + "a1" * 14,
    "embedded_token": "hook_ghp_" + "a1" * 18,
    "prefixed_token": "doo_v1_" + "a1" * 32,
    "azure_client_secret": "abc8" + "Q~" + "a1" * 17,
}

ATOMS = [
    *SAMPLES.values(),
    "password", "Token", "api_key", "SECRET", "pwd", "dockerconfigjson", "key",
    " = ", "=", ": ", ":", "'", '"', "\n", "\n\n", " ", "\t", "-", "(", ")",
    "hunter2x9", "abc123def456", "${X}", "self._token", "_", ".",
    "\u00e9", "P\u0130N", "\u017fecret", "to\u212aen", "password to ", "-ne ", "shouldBe ",
    '[ "$', "setPasscode(", "config set ", "resource ", "kind: Secret", "jwt.sign(", "-p",
]  # fmt: skip


def _full_scan(text, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(security, "_PATTERN_NEEDLES", {})
        m.setattr(security, "_GATES", {})
        m.setattr(security, "_keyword_matches", lambda p, t, w: list(p.finditer(t)))
        # not `scan_content_secrets`: it answers a short text from its cache
        return security._scan_content_secrets(text, "", _unescaped=False)


@pytest.mark.parametrize("stype", sorted(security._PATTERN_NEEDLES))
def test_every_needle_belongs_to_a_pattern_and_its_sample_is_found(stype):
    assert stype in dict(CONTENT_SECRET_PATTERNS)
    found = {t for t, _s, _e in scan_content_secrets(f"x = {SAMPLES[stype]} \n")}
    assert stype in found, found


@settings(
    max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(st.lists(st.sampled_from(ATOMS), max_size=40).map("".join))
def test_shortcuts_find_what_the_full_scan_finds(monkeypatch, text):
    assert scan_content_secrets(text) == _full_scan(text, monkeypatch)


X = "Zk9" + "vQ2mPz7Lr4"
#: Per gate, texts its rule matches: one per way through the rule.
GATE_SAMPLES = {
    "telegram_bot_token": ["12345678:" + "a" * 35, "/bot123456789:" + "-" * 34 + "a"],
    "discord_bot_token": ["M" + "a" * 23 + "." + "b" * 6 + "." + "c" * 27],
    security.NAME_VALUE_RE: [
        f'{{"name": "db_password", "value": "{X}"}}',
        f"- NAME: DB_PASSWORD\r\n  value={X}",
        f"Key=token\n\n   'ParameterValue' : {X}",
        f"\u212aey: token,\tvalue: {X}",
    ],
    security._TYPED_BYTES_RE: [f'KEY: &[u8; 16] = *b"{X}"', f"key:[u8]  ='{X}'"],
    security._BARE_PAIR_RE: [f'password to "{X}"', f"  password\tto\n\n'{X}'"],
    security._SHELL_TEST_RE: [f'[ "$PASSWORD" = "{X}" ]', f'test ${{pw}}\t!= "{X}"'],
    security._REVERSED_TEST_RE: [f'[[ "{X}" == "$PASSWORD" ]]', f"test '{X}' != $pw"],
    security._COMPARE_RE: [f'pw -{op} "{X}"' for op in ("eq", "ne", "ceq", "cne")]
    + [f'pw {op} "{X}"' for op in ("shouldBe", "shouldEqual", "should \tbe", "should equal")],
    security._CASE_WHEN_RE: [f'case password\n when "{X}"'],
    security._EXTRA_CALL_RE: [
        f"set{name}('{X}')"
        for name in ("Passcode", "_AES_KEY ", "-salt", "Account_Key", "SmtpPass", "OTP-Seed")
    ]
    + [f"\u017fet_p\u017fk ( '{X}'"],
    security._TUPLE_RE: [
        'password, user = "x", "y"',
        "const [token, id] = [a, b]",
        "(a.b ,\t$c ) := 1",
    ],
    security._HCL_BLOCK_RE: ['resource "aws_x" "y" {', '  data \t "a" "b"  {'],
    security._CONFIG_SET_RE: [
        f"npm config  set //r/:_authToken {X}",
        f"CONFIG\tSET auth-token {X}",
    ],
}


def test_every_gate_is_in_what_its_rule_matches():
    assert set(GATE_SAMPLES) == set(security._GATES)
    for key, samples in GATE_SAMPLES.items():
        rule = dict(CONTENT_SECRET_PATTERNS)[key] if isinstance(key, str) else key
        for sample in samples:
            assert rule.search(sample), (key, sample)
            folded = security._fold(sample) if rule.flags & re.IGNORECASE else sample
            assert security._gate_open(key, folded), (key, sample)


def _cli_rule(marker):
    (rule,) = [rx for rx in security.CLI_SECRET_RES if marker in rx.pattern]
    return rule


#: A gate or a hand-written needle list is sound for this exact pattern. A change to the
#: pattern fails here: check the gate or needles against it, then update the hash.
PINNED = {
    "telegram": (dict(CONTENT_SECRET_PATTERNS)["telegram_bot_token"], "898d938dba5a"),
    "discord": (dict(CONTENT_SECRET_PATTERNS)["discord_bot_token"], "ae349f151e4c"),
    "name_value": (security.NAME_VALUE_RE, "26d495f56209"),
    "typed_bytes": (security._TYPED_BYTES_RE, "09d0c5aecaaa"),
    "bare_pair": (security._BARE_PAIR_RE, "36269acd468d"),
    "shell_test": (security._SHELL_TEST_RE, "fcc1f4c228e3"),
    "reversed_test": (security._REVERSED_TEST_RE, "89109220b9c4"),
    "compare": (security._COMPARE_RE, "324568c31773"),
    "case_when": (security._CASE_WHEN_RE, "8800b5334ff2"),
    "extra_call": (security._EXTRA_CALL_RE, "65d834588a52"),
    "tuple": (security._TUPLE_RE, "2f3606bd4834"),
    "hcl_block": (security._HCL_BLOCK_RE, "b8d71ef79115"),
    "config_set": (security._CONFIG_SET_RE, "ca10762489cc"),
    "cli_getter": (_cli_rule("(?:\\{|=>)[ \\t]*(?:return"), "32919cd3c05d"),
    "cli_dash_p": (_cli_rule("""(?:["']-p["']"""), "5580a7f787b1"),
    "cli_app_password": (_cli_rule("(?i:password|passwd|pass|pwd)\\w{0,20}"), "10a57e097df5"),
    "cli_dsn": (_cli_rule("(?:(?:tcp|unix|udp)"), "317a8d02f675"),
    "cli_db_connect": (_cli_rule("(?:pymysql|MySQL"), "2378541c5ad4"),
}


@pytest.mark.parametrize("name", PINNED)
def test_a_gated_rule_is_checked_again_when_it_changes(name):
    rule, pinned = PINNED[name]
    assert hashlib.sha256(rule.pattern.encode()).hexdigest()[:12] == pinned


def test_every_needle_holds_the_piece_it_is_grouped_under():
    grouped = [(piece, needle) for piece, group in security._NEEDLE_GROUPS for needle, _ in group]
    assert all(piece in needle for piece, needle in grouped)
    assert sorted(n for _, n in grouped) == sorted(security._RULES_BY_NEEDLE)


def test_keyword_lines_of_non_ascii_text_are_those_the_hint_matches():
    text = "caf\u00e9\nP\u0130N to\u212aen\nnone\n\u017fecret = 1\nPA\u017f\u017f: 2\n"
    for hint in (security._KEYWORD_HINT_RE, security._LOOSE_HINT_RE, security._CONTEXT_HINT_RE):
        want = [i for i, line in enumerate(text.split("\n")) if hint.search(line)]
        got = [text.count("\n", 0, start) for start, _ in security._hint_lines(text, hint)]
        assert got == want
