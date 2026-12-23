"""Review round 13: secrets in source syntax (vendor prefixes, pairs, calls, decorators, getters)."""

from __future__ import annotations

import time

import pytest

from repo2graph.security import redact_content

# Built at runtime: no token literal in the file.
FAKE = "Zq" + "7Kd9fLm2" + "Xc8Vb"
UUID = "-".join(("3f2b9c1e", "7a4d", "4e8b", "9c2a", "1d5e6f7a8b9c"))
ALNUM = "a1B2c3D4" * 40
HEX = "0a1b2c3d" * 20


def _t(prefix: str, n: int, body: str = ALNUM) -> str:
    return prefix + body[:n]


TOKENS = [
    _t("p8" + "e-", 32),
    _t("pat", 14) + "." + HEX[:64],
    _t("LT" + "AI", 20),
    _t("AKC" + "p", 69),
    _t("cmV" + "md", 59),
    _t("AB" + "SK", 120) + "=",
    "bedrock-api-" + "key-YmVkcm9jay5hbWF6b25hd3MuY29t" + ALNUM[:100],
    _t("laZ8" + "Q~", 34),
    _t("CLOJ" + "ARS_", 60, ALNUM.lower()),
    "v1.0-" + HEX[:24] + "-" + HEX[:146],
    _t("doo" + "_v1_", 64, HEX),
    _t("duffel" + "_live_", 43),
    "dt0c" + "01." + ALNUM[:24] + "." + ALNUM[:64],
    _t("EZ" + "AK", 54),
    _t("EA" + "AM", 120),
    _t("FLWSECK" + "_TEST-", 32) + "-X",
    _t("fo1" + "_", 43),
    _t("fio-" + "u-", 64),
    _t("gl" + "dt-", 20),
    _t("gl" + "cbt-", 5) + "_" + ALNUM[:20],
    _t("GR13" + "48941", 20),
    _t("_gitlab_" + "session=", 32, ALNUM.lower()),
    _t("eyJr" + "Ijoi", 100),
    "pat." + ALNUM[:22] + "." + ALNUM[:24] + "." + ALNUM[:20],
    _t("HRKU-" + "AA", 58),
    _t("api_" + "org_", 34, "abCd" * 20),
    _t("ic" + "o-", 32),
    _t("oy" + "2", 43, ALNUM.lower()),
    _t("sha256" + "~", 43),
    _t("pscale" + "_tkn_", 43),
    _t("pnu" + "_", 36),
    _t("rdme" + "_", 70, ALNUM.lower()),
    _t("rubygems" + "_", 48, HEX),
    _t("tk-" + "us-", 48),
    "xkey" + "sib-" + HEX[:64] + "-" + ALNUM[:16],
    _t("sntr" + "yu_", 64, HEX),
    _t("sm_" + "pat_", 16),
    _t("shippo" + "_test_", 40, HEX),
    _t("shp" + "ca_", 32, HEX),
    _t("xoxe" + "-1-", 147),
    "xox" + "o-4742445056-1272795412",
    _t("S" + "K", 32, HEX),
    "sg" + "p_" + HEX[:16] + "_" + HEX[:40],
    ALNUM[:6] + "_" + ALNUM[:29] + "_m" + "mk",
    _t("AQ" + "VN", 38),
    _t("sq" + "p_", 40, HEX),
    "ts" + "key-auth-" + ALNUM[:16] + "-" + ALNUM[:32],
    _t("ke" + "y-", 32, HEX),
    HEX[:32] + "-us12",
    "A3" + "-UJZDE8-GXD6NCF10EP-F9ABC-12DEF-34GHI",
    "sc" + "_" + "a1" * 10 + ".ab12c.acc-" + "b2" * 10 + "." + "c3" * 24,
    "4b1" + "d" + "xY9z" * 9 + "q7",
    _t("AP" + "I-", 26, ALNUM.upper()),
]

# (template, value): `§` is where the value goes.
LEAKS = [
    # S2
    ('mapOf("password" to "§")', FAKE),
    ('mutableMapOf("api_key" to "§", "a" to "b")', FAKE),
    ('val m = Map("credential" -> "§")', FAKE),
    ("'signing_key' => '§',", FAKE),
    # S3
    ('assert cfg.client_secret == "§"', UUID),
    ('expect(cfg.password).toBe("§");', UUID),
    ('assertEquals("§", cfg.password);', UUID),
    ('("password", "§"),', UUID),
    ('setPassword("§");', UUID),
    (': "${PASSWORD:=§}"', UUID),
    # S4
    ('config.password "§"', FAKE),
    ('  secret_key_base "§"', FAKE),
    ('client:set_password "§"', FAKE),
    ('set_password "admin" "§"', FAKE),
    ('login "admin", "§"', FAKE),
    ('Set-ApiKey -Value "§"', FAKE),
    # S5
    ('let password = r#"§"#;', FAKE),
    ('password = """§"""', FAKE),
    ('val password = """§""".trimIndent()', FAKE),
    ('let password = #"§"#', FAKE),
    ('char password[] = u8"§";', FAKE),
    ('wchar_t* password = L"§";', FAKE),
    ("SET @password = N'§';", FAKE),
    ("password = %q(§)", FAKE),
    ("password = <<~S\n  §\nS", FAKE),
    ('$password = @"\n§\n"@', FAKE),
    # S6
    ('assert_equal "§", cfg.password', FAKE),
    ('cfg.password shouldBe "§"', FAKE),
    ('[ "$PASSWORD" = "§" ]', FAKE),
    ('test "$SECRET" != "§"', FAKE),
    ('if ($password -ne "§") {}', FAKE),
    ('case password\nwhen "§"', FAKE),
    ('[ "§" = "$PASSWORD" ]', FAKE),
    ('case password when "§"', FAKE),
    ('password to "§"', FAKE),
    # S7
    ('@Value("§")\nprivate String password;', FAKE),
    ('[DefaultValue("§")]\npublic string Password { get; set; }', FAKE),
    ('@Column(name = "p", defaultValue = "§")\nString password;', FAKE),
    ('.option("--password <p>", "desc", "§")', FAKE),
    ("password VARCHAR(64) DEFAULT '§',", FAKE),
    ("ALTER TABLE t ALTER COLUMN password SET DEFAULT '§';", FAKE),
    ("Column('password', String, server_default='§')", FAKE),
    # S8
    ('String getPassword() {\n    return "§";\n}', FAKE),
    ('def password\n  "§"\nend', FAKE),
    ('def password; "§"; end', FAKE),
    ('var password: String {\n    return "§"\n}', FAKE),
    ('fn api_key() -> String {\n    "§".to_string()\n}', FAKE),
    ('function get_password()\n  return "§"\nend', FAKE),
    ('func Password() string {\n    return "§"\n}', FAKE),
    ('fun password() =\n    "§"', FAKE),
    # S9
    ('aes_key = "§"', FAKE),
    ('c = {"subscription_key": "§"}', FAKE),
    ('set_passphrase("§")', FAKE),
    ('set_dbPass("§");', FAKE),
    (
        'mnemonic = "§"',
        "abandon ability able about above absent absorb abstract absurd abuse access accident",
    ),
]

MUST_NOT_CHANGE = [
    # S1: ordinary identifiers, hashes and package names
    "SK_LIVE_MODE = SKIP_VERIFICATION_FOR_TESTS",
    "dapiserver-client-connection-pool-manager",
    'sha = "4b1d' + "0" * 36 + '"',
    "import 'glft-some-long-css-class-name-here';",
    "sm_pat_something_long_name()",
    "cache-key-" + HEX[:32],
    # S2
    'mapOf("password" to passwordField, "token" to tokenType)',
    'mapOf("password" to "user_password")',
    '"password" -> "Enter your password"',
    'redirect("password" to "/reset/v2")',
    # S3
    f'user_id = "{UUID}"',
    f'primary_key = "{UUID}"',
    f'assert order.id == "{UUID}"',
    # S4
    'label "Password"',
    "validates :password, presence: true",
    'def set_password "x"',
    'describe "password reset flow" do',
    'the password "field" is required',
    'secrets "github.com/Azure/azure-sdk-for-go/Secrets2"',
    'password_field "user_password_2"',
    # S6-S8
    'cfg.username shouldBe "' + FAKE + '"',
    '@JsonProperty("Api-Key")\nprivate String apiKey;',
    "token_type VARCHAR(16) DEFAULT 'Bearer_v2',",
    "password TEXT, region TEXT DEFAULT 'Eu-west-1a'",
    'def password_label\n  "Passw0rd-label"\nend',
    'def get_token_key():\n    return "auth_token"',
    # S9
    'STORAGE_KEY = "todos-vue-3"',
    # O1
    'tokenize = "whitespace_tokenizer_v2"',
    "tokenization_mode = 'byte_pair_v2'",
    'Tokenize: "simple_split_v2"',
    # O2
    "api_key = settings.API_KEY_V2",
    "password = config.db.password2",
    "password = form.password1.data",
    "secret = Config.SECRET_V2;",
    "password: user.password2,",
]


@pytest.mark.parametrize("token", TOKENS, ids=lambda t: t[:8])
def test_prefixed_token_needs_no_name(token: str) -> None:
    for template in ('x = "@"', 'connect("@");', "// @"):
        assert token[-14:] not in redact_content(template.replace("@", token))[0]


@pytest.mark.parametrize(("template", "value"), LEAKS)
def test_literal_is_redacted(template: str, value: str) -> None:
    text = template.replace("§", value)
    out = redact_content(text)[0]
    assert value not in out
    assert out.count("\n") == text.count("\n")


@pytest.mark.parametrize("text", MUST_NOT_CHANGE)
def test_left_alone(text: str) -> None:
    assert redact_content(text)[0] == text


HOSTILE = {
    "prefixes": "gldt-" * 1000 + " ico-" * 1000 + " key-" * 1000,
    "pairs": '"password" to "' * 1000,
    "parenless": "a." * 4000 + "\n" + "  set_password " * 500,
    "compare": "password " * 1000 + "shouldBe " * 500,
    "annotation": "@Value(x)\n" * 800,
    "annotation_open": "@Value(" * 1000,
    "default": "password default " * 800,
    "getter": 'def password(\n"Abcdef12"\n' * 500,
    "getter_long": "get(" * 2000 + '\n"Abcdef12"',
    "heredoc": "password = <<" * 800,
    "decorated": 'password = r#"' * 800,
    "decorated_lines": 'x = L"abc"\n' * 800,
    "extra": "aes_key" * 1500,
    "split_pairs": '"password" to\n' * 800,
    "split_spaces": '"password"' + " " * 4000 + "to" + " " * 4000,
}


def test_a_secret_word_after_tokenizer_still_counts() -> None:
    assert FAKE not in redact_content(f'tokenization_secret = "{FAKE}"')[0]


# A random value shaped like a camelCase name (`accessTokenV2`), and real such names.
CAMEL_SHAPED = ["xlTrKqr" + "XzWdIz5", "pQzXvKrt" + "WqBnHj7", "jvGxQzk" + "RwXpMf42"]
CAMEL_NAMES = ["accessTokenV2", "defaultArgumentValue1", "linuxArm64", "looksLikeUtf8"]
CALLS = [
    ('config.password "§"', "a.rb"),
    ('client:set_password "§"', "a.lua"),
    ('mapOf("password" to "§")', "a.kt"),
]


@pytest.mark.parametrize(("template", "path"), CALLS)
def test_random_value_shaped_like_a_name_is_redacted(template: str, path: str) -> None:
    for value in CAMEL_SHAPED:
        assert value not in redact_content(template.replace("§", value), path=path)[0]
    for name in CAMEL_NAMES:
        text = template.replace("§", name)
        assert redact_content(text, path=path)[0] == text


@pytest.mark.parametrize(
    "template",
    ['mapOf("password" to\n "§")', 'mapOf("password"\n    to "§")', 'password to\n "§"'],
)
def test_pair_split_over_two_lines(template: str) -> None:
    text = template.replace("§", FAKE)
    out = redact_content(text)[0]
    assert FAKE not in out
    assert out.count("\n") == text.count("\n")


def _cpu(text: str) -> float:
    start = time.process_time()
    redact_content(text)
    return time.process_time() - start


@pytest.mark.parametrize("shape", HOSTILE)
def test_pathological_input_is_linear(shape: str) -> None:
    # Scaling, not seconds: a loaded CI runner is several times slower than a desktop.
    text = HOSTILE[shape]
    small, large = _cpu(text), _cpu(text * 4)
    assert large < 1 or large < 10 * small  # 4x the input: linear is 4x, quadratic 16x
