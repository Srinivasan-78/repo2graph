"""Leaks found by the round-14 config review: quoting, `$`-led and cut-off values, narrow key lists."""

from __future__ import annotations

import pytest

from repo2graph.security import redact_content

# built at runtime, so no token literal is in this file
X = "Qz7a" + "3kmK9vTr"
D = "8317" + "1234"

LEAKS = [
    # curl -u in every quoting form
    ("d.sh", f"curl -u bob:'{X}' u"),
    ("d.sh", f'curl -u bob:"{X}" u'),
    ("d.sh", f"curl --user bob:'{X}' u"),
    ("d.sh", f"curl -u \"$U\":'{X}' u"),
    ("d.sh", f"curl -ubob:{X} u"),
    ("d.sh", f"curl -u 'bob:ab\"{X}' u"),
    # a quoted value holding the other quote
    ("d.sh", f"tool --password 'Qz\"{X}'"),
    ("d.sh", f'tool --password "Qz\'{X}"'),
    ("s.ps1", f"ConvertTo-SecureString 'Qz\"{X}' -AsPlainText -Force"),
    ("build.gradle", f"password 'Qz\"{X}'"),
    # nginx variables
    ("a.conf", f'set $password "{X}";'),
    ("a.conf", f"set $db_password {X};"),
    ("a.conf", f'set $api_key "{X}";'),
    # `$` + mixed text is not a reference in a data file
    ("a.json", f'{{"passwords": ["${X}"]}}'),
    ("a.json", f'{{"password": ["${X}"]}}'),
    ("a.tf", f"password = <<-EOT\n    ${X}\n  EOT\n"),
    ("c.toml", f'password = """\n${X}"""\n'),
    ("c.xml", f"<c>\n<password>\n ${X}\n</password>\n</c>\n"),
    # values cut at a delimiter
    ("a.ini", f"password:abc1;{X}"),
    ("ssh_config", f"SetEnv PASSWORD=abc1;{X}"),
    (".htaccess", f"SetEnv PASSWORD abc1;{X}"),
    ("R.md", f"Use `password: abc1;{X}` here."),
    ("a.json", f'{{"c":"Server=a;Password=abc1&{X};"}}'),
    ("a.bat", f'set "PASSWORD=abc1&{X}"'),
    ("a.sh", f"PASSWORD='abcdefgh1'\\''{X}'"),
    ("t.yaml", f'password: {{{{ .Values.x | default "abcdefg1\\"{X}" }}}}'),
    # one list of names for every rule
    (".htaccess", f"SetEnv SMTP_PASS {X}"),
    (".htaccess", f"SetEnv PRIVATE_KEY {X}"),
    ("app.properties", f"smtp_pass=\\\n    {X}"),
    ("app.properties", f"pwd=\\\n    {X}"),
    ("c.toml", f'smtp_pass = """\n{X}!a"""'),
    ("main.tf", f"smtp_pass = <<-EOT\n    {X}\n  EOT"),
    ("build.gradle", f"smtp_pass '{X}'"),
    # prose naming the key
    ("R.md", f"The db_password is `{X}!a`."),
    ("R.md", f"The clientSecret is `{X}`."),
    # niche forms
    ("a.conf", f'map $http_x_api_key $ok {{\n  "{X}" 1;\n}}\n'),
    ("a.conf", f'secure_link_md5 "$uri {X}";'),
    ("a.conf", f'secure_link_md5 "{X}$uri";'),
    ("Dockerfile", f"RUN useradd -p {X} bob"),
    ("a.sh", f"useradd -m -p '{X}' bob"),
    ("a.js", f'login("admin", "{X}")'),
    # single quotes never expand
    ("a.sh", f"curl -u bob:'${X}' u"),
    ("a.sh", f"tool --password '${X}'"),
    ("a.ps1", f"ConvertTo-SecureString '${X}' -AsPlainText -Force"),
    # a header token with a bracket or quote in it
    ("a.py", f'h = {{"Authorization": "Bearer {X}{{{X}"}}'),
    ("a.sh", f'curl -H "X-Api-Key: {X}({X}" u'),
    # a settings file has no calls
    ("a.yaml", f"password: {X}(word)"),
    ("app.properties", "password=" + X + "(word)"),
    # call-shaped
    ("c.yaml", f"password: ab14gky({X})"),
    ("u.csv", f'id,password\n1,"abc1def({X})"'),
]


@pytest.mark.parametrize(("path", "text"), LEAKS)
def test_value_never_survives(path: str, text: str) -> None:
    out = redact_content(text, path=path)[0]
    assert X not in out, out
    assert out.count("\n") == text.count("\n")


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("c.toml", f'password = """\n{D}"""\n'),
        ("a.json", f'{{"passwords":["{D}"]}}'),
        ("main.tf", f"password = <<-EOT\n    {D}\n  EOT"),
        ("c.xml", f"<password>\n {D}\n</password>"),
        ("app.properties", f"password=\\\n    {D}"),
        ("a.conf", f"set $password {D};"),
    ],
)
def test_digits_over_several_lines(path: str, text: str) -> None:
    assert D not in redact_content(text, path=path)[0]


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.conf", "set $password $arg_password;"),
        ("a.json", '{"passwords": ["$DB_PASSWORD", "${OTHER}"]}'),
        ("a.json", '{"secrets": ["db-credentials", "api-key"]}'),
        ("d.sh", 'tool --password "$DB_PASSWORD"'),
        ("d.sh", 'curl -u "$USER:$PASSWORD" u'),
        ("R.md", "The password is `required` here."),
        ("a.py", "password = get2fa(user)"),
    ],
)
def test_references_and_labels_stay(path: str, text: str) -> None:
    assert redact_content(text, path=path)[0] == text


@pytest.mark.parametrize("key", ["password", "DB_PASS", "api key", "pwd", "x_token_v2", "Secret"])
@pytest.mark.parametrize("arrow", ["' => ", "'=>", "'\n    => "])
def test_hash_arrow_rule_is_not_gated_away(key, arrow):
    value = "Zq8vLm2" + "Rt5xWn9p"
    text = "  x => y,\n" * 3 + f"  '{key}{arrow}'{value}',\n"
    assert value not in redact_content(text, path="config.php")[0]
