"""Leaks found by the last config review: shell and batch cuts, short values in token
columns, a few names of passwords, and multi-line CSV cells."""

from __future__ import annotations

import pytest
from conftest import assert_linear

from repo2graph.security import _is_secret_path, redact_content

# built at runtime, so no token literal is in this file
X = "Qz7a" + "3kmK9v"
T = "Wx4p" + "Lq9s"
S = "kq7b" + "nw2zzt"  # too short and plain for the rules that need no name

LEAKS = [
    # a batch or shell value is not cut at `&`, `;` or a parenthesis
    ("a.bat", f"set PASSWORD={X}&{T}\r\n"),
    ("a.bat", f"set PASSWORD=kqzvbnxw&{T}\r\n"),
    ("a.bat", f"PASSWORD={X};{T}\n"),
    ("a.cmd", f"set SECRET={X}^&{T}\n"),
    ("a.cmd", f"setx TOKEN {X}&{T}\n"),
    ("a.bat", f"set PASSWORD=${X}({T})\n"),
    ("a.sh", f"export PASSWORD={X}&{T}\n"),
    ("a.sh", f"export PASSWORD=!{X}{T}\n"),
    ("a.sh", f"PASSWORD=\\\n{X}{T}\n"),
    (".envrc", f"export API_KEY={X}&{T}\n"),
    ("a.fish", f"set -gx API_KEY {S}\n"),
    ("a.fish", f'set -x API_KEY "{S}"\n'),
    ("Dockerfile", f"ENV PASSWORD \\\n    {X}{T}\n"),
    # registry and login files under another name
    ("npmrc.example", f"_password={X}&{T}\n"),
    ("example.npmrc", f"set PASSWORD={X}&{T}\n"),
    (".npmrc.example", f"//registry.example.com/:_auth={S}\n"),
    # password names of slapd, ldap and sssd
    ("slapd.conf", f"rootpw {S}\n"),
    ("ldap.conf", f"BINDPW {S}\n"),
    ("sssd.conf", f"ldap_default_authtok = {S}\n"),
    # a short random value in a column or row named `token`
    ("a.csv", f"user,token\nbob,{X}\n"),
    ("a.tsv", f"user\ttoken\nbob\t{X}\n"),
    ("README.md", f"| user | token |\n|---|---|\n| bob | {X} |\n"),
    ("README.md", f"| name | value |\n|---|---|\n| token | {X} |\n"),
    # a quoted CSV cell holding newlines does not end the table
    ("a.csv", f'name,notes,password\na,"one\ntwo",{X}{T}\n'),
    ("a.csv", f'name,password,notes\na,{X}{T},"one\n\ntwo"\nb,{X}{T},c\n'),
    ("a.csv", f'name,notes,password\r\na,"one\r\ntwo",z\r\nb,c,{X}{T}\r\n'),
    # prose
    ("README.md", f"Log in as `bob` with password `{X}`.\n"),
]


@pytest.mark.parametrize(("path", "text"), LEAKS)
def test_value_is_redacted_whole(path, text):
    out, _ = redact_content(text, path=path)
    assert not any(v in out for v in (X, T, S, "kqzvbnxw")), out
    assert out.count("\n") == text.count("\n")


KEPT = [
    ("a.sh", "export PASSWORD=$1\n"),
    ("a.sh", "TOKEN=$(cat /run/secrets/t)\n"),
    ("a.sh", "CREDENTIALS=~/.aws/credentials\n"),
    ("a.sh", "password=read_password_from_stdin\n"),
    ("a.sh", "MAX_TOKENS=4096\n"),
    ("a.bat", "set PASSWORD=%~1\r\n"),
    ("a.bat", "set PASSWORD=!DB_PASS!\r\n"),
    ("a.bat", "set /p PASSWORD=Enter password: \r\n"),
    ("README.md", "| token | use |\n|---|---|\n| IDENTIFIER | a name |\n| Int32Array | a type |\n"),
    ("README.md", "The token `v2.local` names the version; set `password` `field`.\n"),
    ("README.md", "Set the secret `DB_SECRET_2` first.\n"),
    ("a.yml", "authToken: ${AUTH_TOKEN}\n"),
]


@pytest.mark.parametrize(("path", "text"), KEPT)
def test_reference_or_setting_is_kept(path, text):
    assert redact_content(text, path=path)[0] == text


@pytest.mark.parametrize("path", ["a.sh", "a.bat", ".bashrc"])
def test_quoted_digits_password_in_a_script(path):
    digits = "8317" + "1234"
    assert digits not in redact_content(f'export PASSWORD="{digits}"\n', path=path)[0]


def test_auth_token_name_is_not_read_as_authtok():
    text = f"authToken: {X}{T}\n"
    assert X not in redact_content(text, path="a.yml")[0]


def test_sasl_passwd_is_a_secret_file():
    assert _is_secret_path("etc/postfix/sasl_passwd")


@pytest.mark.parametrize(
    ("path", "fragment"),
    [
        ("a.md", "password="),
        ("a.yml", "password=("),
        ("a.sh", "set -x password "),
        ("a.sh", "password=a;"),
        ("a.csv", 'x,"y\n'),
    ],
)
def test_many_entries_stay_linear(path, fragment):
    head = "name,password\n" if path == "a.csv" else ""

    def run(size):
        redact_content(head + fragment * (size // len(fragment)), path=path)

    assert_linear(run, 80_000)
