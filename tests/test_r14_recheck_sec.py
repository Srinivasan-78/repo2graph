"""Leaks found rechecking the combined round-14 secret fixes: wrapped calls, getter shapes,
`smtp_pass` in code, shell profile files and arrays."""

from __future__ import annotations

import pytest

from repo2graph.security import redact_content

# built at runtime, so no token literal is in this file
X = "Qz7a" + "3kmK9vTr"
H = "0f1e2d3c4b5a69788796" * 2

LEAKS = [
    # a call whose arguments a formatter wrapped
    ("a.java", f'Jwts.builder().signWith(HS256,\n    "{X}");'),
    ("a.cs", f'new AuthenticationHeaderValue(\n    "Bearer",\n    "{X}");'),
    ("a.java", f'Algorithm.HMAC256(\n    "{X}");'),
    ("a.cs", f'new SymmetricSecurityKey(\n  Encoding.UTF8.GetBytes(\n    "{X}"));'),
    ("a.php", f"define('DB_PASSWORD',\n    '{X}');"),
    ("a.py", f'x = crypt(\n    "{X}", salt)'),
    ("a.java", f'props.setProperty("password",\n    "{X}");'),
    ("a.cs", f'Headers.Add(\n    "X-Api-Key",\n    "{X}");'),
    ("a.py", f'wandb.login(\n    key="{X}")'),
    ("a.py", f'co = cohere.Client(\n    "{X}")'),
    ("a.py", f'sg = SendGridAPIClient(\n    "{X}")'),
    ("a.py", f'Client(\n    "AC{H[:32]}",\n    "{X}")'),
    ("a.js", f"require('twilio')(\n  sid,\n  '{X}')"),
    ("a.go", f'd := gomail.NewDialer(\n\thost,\n\t587,\n\tuser,\n\t"{X}")'),
    ("a.py", f'parser.add_argument(\n    "--api-key",\n    help="h",\n    default="{X}",\n)'),
    ("a.rs", f'let password = env::var("P")\n    .unwrap_or(\n        "{X}".to_string());'),
    ("a.rs", f'let password = env::var("P")\n    .unwrap_or_else(|_|\n        "{X}".to_string());'),
    ("a.py", f'password = given or \\\n    "{X}"'),
    ("a.kt", f'val password = env["X"] ?:\n    "{X}"'),
    # getters
    ("a.kt", f'val password: String\n    get() = "{X}"'),
    ("a.kt", f'val password: String\n    get() {{\n        return "{X}"\n    }}'),
    ("a.kt", f'val password: String\n    get() =\n        "{X}"'),
    ("a.kt", f'val password: String\n    by lazy {{\n        "{X}"\n    }}'),
    ("a.cs", f'public string Password {{\n    get => "{X}";\n}}'),
    ("a.cs", f'public string Password {{\n    get {{ return "{X}"; }}\n}}'),
    ("a.cs", f'public string Password\n{{\n    get\n    {{\n        return "{X}";\n    }}\n}}'),
    ("a.cs", f'public string Password =>\n    "{X}";'),
    ("a.cs", f'public string GetPassword() => "{X}";'),
    ("a.swift", f'var password: String {{\n  get {{\n    return "{X}"\n  }}\n}}'),
    ("a.js", f'const getPassword = () => {{\n  return "{X}";\n}};'),
    ("a.js", f'exports.getPassword = function () {{\n  return "{X}";\n}};'),
    ("a.js", f'm = {{\n  password: function () {{\n    return "{X}";\n  }},\n}};'),
    ("a.lua", f'M.get_password = function()\n  return "{X}"\nend'),
    ("a.py", f'def get_password(self):\n    with lock:\n        return "{X}"'),
    ("a.py", f'def get_password(self):\n    match x:\n        case 1:\n            return "{X}"'),
    ("a.py", f'def get_password():\n    y = """abc"""\n    return "{X}"'),
    ("a.py", f'def get_password(self):\n    r"""See fetch()."""\n    return "{X}"'),
    ("A.java", f'public String getPassword() throws Exception {{\n  log();\n  return "{X}";\n}}'),
    ("a.cpp", f'const std::string& password() const override {{\n  return "{X}";\n}}'),
    ("a.m", f'- (NSString *)password {{\n    return @"{X}";\n}}'),
    ("a.m", f'+ (NSString *)password\n{{\n    return @"{X}";\n}}'),
    ("a.m", f'NSString *Password(void) {{\n    return @"{X}";\n}}'),
    ("a.m", f'[req setValue:@"{X}" forHTTPHeaderField:@"Authorization"];'),
    ("a.m", f'[req addValue:@"Token {X}"\n    forHTTPHeaderField:@"X-Api-Key"];'),
    # a service's `pass`
    ("a.py", f'def get_smtp_pass():\n    return "{X}"'),
    ("a.go", f'func GetSmtpPass() string {{\n\treturn "{X}"\n}}'),
    ("a.ts", f'if (req.smtpPass === "{X}") {{}}'),
    ("a.cpp", f'auto smtp_pass = std::string("{X}");'),
    ("a.kt", f'val m = mapOf("db_pass" to "{X}")'),
    ("a.xml", f'<a><property name="mail.smtp.pass">\n<value>{X}</value></property></a>'),
    ("a.js", f'const smtpPass2 = "{H}";'),
    # shell files and arrays
    ("a.ksh", f"DB_PASSWORD=\\\n{X}"),
    (".profile", f"export DB_PASSWORD=ab1;{X}"),
    (".bash_profile", f"export DB_PASSWORD=ab1;{X}"),
    (".zshenv", f"export DB_PASSWORD=ab1;{X}"),
    ("a.sh", f"PASSWORDS=({X} two)"),
    ("a.sh", f"DB_PASSWORDS=(\n  # prod\n  {X}\n)"),
]

KEPT = [
    # a one-line `\"\"\"` statement is not the end of an earlier string
    (
        "a.py",
        f'def get_password():\n    """doc"""\n\ndef label():\n    y = """abc"""\n    return "{X}"',
    ),
    ("a.py", f'def build_label():\n    """See get_password()."""\n    return "{X}"'),
    ("a.py", f'def render_pass():\n    return "{X}"'),
    ("a.sh", "SECRET_NAMES=(db_password api_key)"),
    ("a.sh", 'PASSWORDS=("$A" $B)'),
    ("a.sh", "TOKENS=(alpha beta gamma)"),
    ("a.m", f'[req setValue:@"{X}" forHTTPHeaderField:@"Content-Type"];'),
]


@pytest.mark.parametrize(("path", "text"), LEAKS)
def test_value_is_redacted(path: str, text: str) -> None:
    out = redact_content(text + "\n", path=path)[0]
    assert X not in out
    assert H not in out
    assert out.count("\n") == text.count("\n") + 1


@pytest.mark.parametrize(("path", "text"), KEPT)
def test_value_is_kept(path: str, text: str) -> None:
    assert redact_content(text + "\n", path=path)[0] == text + "\n"
