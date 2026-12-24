"""Review round 5: a literal in a statement that names a secret, and the precision guards."""

from __future__ import annotations

import pytest

from repo2graph.security import _is_secret_path, redact_content

FAKE = "Zq" + "7mXw9Kp" + "L2vTs"  # built at runtime: no token literal in the file

LEAKS = [
    # R5S-1: collections under a plural secret name
    'passwords := []string{\n\t"@",\n}',
    'var validTokens = []string{"@", "@"}',
    'val apiKeys = listOf("@")',
    'List<String> apiKeys = List.of("@");',
    'const apiKeys = new Set(["@"]);',
    '$api_keys = array("@");',
    'let tokens = vec!["@".to_string()];',
    'const validTokens = new Set([\n  "@",\n]);',
    # R5S-2: comparisons
    'if password == "@" {',
    'assert user.password == "@"',
    'if (token !== "@") {}',
    'if "@".equals(password) {}',
    'if (password.equals("@")) {}',
    'hmac.compare_digest(token, "@")',
    'expect(user.password).to eq("@")',
    # R5S-3: setters
    'user.set_password("@")',
    'client.SetPassword("@")',
    'set_token("@")',
    'builder.withPassword("@")',
    'keyring.set_password("svc", "u", "@")',
    'config.set("auth", "password", "@")',
    'set :password, "@"',
    # R5S-4: schemeless Authorization values
    'headers = {"Authorization": "@"}',
    'headers["Authorization"] = "@"',
    'req.Header.Set("Authorization", "@")',
    'headers.set("Authorization","@")',
    'curl -H "Authorization: @" https://api.invalid',
    'fetch(u, {headers: {Authorization: "@"}})',
    # R5S-5: positional credential constructors
    'new ClientSecretCredential("t", "c", "@")',
    'ClientSecretCredential(t, c, "@")',
    'new AWS.Credentials("AKIDEXAMPLE1234", "@")',
    'new SqlCredential("u", ToSecure("@"))',
    'cred = ClientSecretCredential(\n    tenant,\n    client,\n    "@",\n)',
    # R5S-6: Spring XML
    '<property name="password">\n  <value>@</value>\n</property>',
    # R5S-7: wrapped literals
    'PASSWORD = base64.b64decode("@")',
    'const password = z.string().default("@")',
    'password := cmp.Or(os.Getenv("PW"), "@")',
    '@pytest.mark.parametrize("password", ["@"])',
    '{"github-oauth":{"github.com":"@"}}',
]


@pytest.mark.parametrize("template", LEAKS)
def test_secret_context_literal_is_redacted(template: str) -> None:
    text = template.replace('"@"', f'"{FAKE}"').replace(">@<", f">{FAKE}<")
    out, count = redact_content(text.replace("Authorization: @", f"Authorization: {FAKE}"))
    assert count and FAKE not in out, out


KEPT = [
    # prose and messages
    'raise ValueError("invalid password for Retry2 Later")',
    'log.error("Token_Expired9x")',
    'raise AuthError("E401_TokenExpired")',
    # key and name words, short values
    'form.get("password")',
    'if token == "Ab1!x":',
    'opts.password_field = "userPassword2"',
    'TOKEN_STORAGE_KEY = "myAppAuthTokenV2"',
    'headers.get("X-Auth-Token-V2")',
    'jwt.encode(claims, secret, algorithm="HS256")',
    'SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")',
    'password = codecs.decode(raw, "base64")',
    # placeholders, references, paths, URLs, format strings
    'set_password("changeme123!")',
    'set_password("your-Password1")',
    'set_password("<Password-1>")',
    'set_password("${PASSWORD_1}x")',
    'set_password("{{ Vault.pw1 }}")',
    'token_log("%sToken9!%d")',
    'auth = load("/etc/App1/Token.pem")',
    'token_docs = fetch("https://Example9.invalid/v2/Tokens")',
    # environment variable names
    'password = os.environ["DB_PASSWORD_2"]',
    'token = ENV.fetch("API_KEY_V2")',
    # counts, labels and settings are not secrets
    'max_tokens = settings.get("Limit_9x!A")',
    'token_type = guess("Ident9Value!")',
    'kind = tokenizer.encode("Hello9World!")',
    'author = lookup("Jane-Doe_99X")',
    # a code block is not an argument list
    'describe("auth", () => {\n  const id = "Build9Id!x";\n});',
    # a key, not a value
    'auth_map = {\n  "Region9_Name!": region,\n}',
    # prose and code around a secret word
    "see `HttpBasicAuthenticator` and `CURLOPT_USERPWD` for auth:\n`Buffer9Id!x`",
    'token = connect(Options{Addr: ":6379", Password: "bar"})',
    'auth_cache = load("cl100k_base_v2")',
    'const f = (token) => "abc12345678";',
    # R5S-8: Go code
    "opts.Password = e2eTopology.Password",
    "token = fdOutcomeToken{}",
    "var secretConfigParams = []string{",
    'Passwords:   []string{"5e88"},',
    '{Key: "key1", Value: "hello1"},',
    '{Key: "key2", Value: v[i+1]},',
    '{name: "page_token", value: "cursor123abc"}',
]


@pytest.mark.parametrize("text", KEPT)
def test_ordinary_code_is_kept(text: str) -> None:
    assert redact_content(text) == (text, 0)


# R5G-4: `sk-` file names are not vendor keys
@pytest.mark.parametrize(
    "path",
    [
        "docs/sk-learn-pipeline-migration-guide-2024.md",
        "styles/sk-fading-circle-spinner-12-dots-animation.css",
        "src/sk-SK_locale_strings_for_checkout_v2.ts",
    ],
)
def test_sk_file_names_are_indexed(path: str) -> None:
    assert not _is_secret_path(path)


def test_sk_file_name_in_content_is_kept() -> None:
    text = "img_sk-estimator-wrapper-for-python-3-release"
    assert redact_content(text) == (text, 0)


@pytest.mark.parametrize("prefix", ["sk-", "sk-proj-", "sk-ant-api03-"])
def test_sk_key_shaped_path_is_still_dropped(prefix: str) -> None:
    assert _is_secret_path(f"dumps/{prefix}{FAKE * 3}.json")
