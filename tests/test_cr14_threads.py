"""PR thread items on secret redaction (T26, T27, T32-T35, T49)."""

from __future__ import annotations

import time

import pytest

from repo2graph.security import _is_secret_path, redact_content

# Built at runtime: no secret-shaped literal in the file.
BACKSLASH = "A7qz" + "\\" + "m9x"
BRACES = "Winter" + "2026{}"
RANDOM = "Zq7mXw9" + "KpL2vTs"


@pytest.mark.parametrize(
    "text",
    [
        "echo '@' | docker login --password-stdin\n",
        'echo "@" | docker login -u x --password-stdin\n',
        "echo '@' | sudo -S make\n",
    ],
)
def test_backslash_password_piped_to_stdin(text: str) -> None:
    out = redact_content(text.replace("@", BACKSLASH), path="a.sh")[0]
    assert "A7qz" not in out and "m9x" not in out


@pytest.mark.parametrize("path", [".env.example", "a.sh", "a.properties", "a.txt", "a.py"])
def test_password_ending_in_braces(path: str) -> None:
    assert "Winter" not in redact_content(f"PASSWORD={BRACES}\n", path=path)[0]


def test_go_empty_literal_is_kept() -> None:
    text = "token = sha256Token{}\n"
    assert redact_content(text, path="a.go")[0] == text


@pytest.mark.parametrize("kind", ["ant-api03", "proj", "svcacct"])
def test_model_key_with_underscores_names_no_file(kind: str) -> None:
    key = f"sk-{kind}-" + "A7mZ_2qV9_kLp8Rt5wYbN3cXz1Qd6Fg"
    assert _is_secret_path(f"docs/{key}.txt")


def test_bare_key_entry_with_a_random_value() -> None:
    out = redact_content(f'{{"name":"key","value":"{RANDOM}"}}\n', path="a.json")[0]
    assert RANDOM not in out
    kept = '{"name":"key","value":"production-eu"}\n'
    assert redact_content(kept, path="a.json")[0] == kept


def test_context_stops_at_a_statement_end() -> None:
    text = 'token = read_token(); emit("Payment' + 'Ready42")\n'
    assert redact_content(text, path="a.py")[0] == text


@pytest.mark.parametrize(
    "text",
    [
        "password:\n  description: |\n    The admin login phrase.\n  type: string\n",
        "password:\n  meta: {description: the-admin-one2, type: string}\n",
    ],
)
def test_metadata_under_a_secret_key_is_kept(text: str) -> None:
    assert redact_content(text, path="a.yml")[0] == text


@pytest.mark.parametrize("quote", ["'", '"'])
def test_unterminated_sql_string_is_linear(quote: str) -> None:
    def cpu(count: int) -> float:
        text = "INSERT INTO u (password) VALUES (" + quote + ("\\" + quote) * count
        start = time.process_time()
        redact_content(text, path="a.sql")
        return time.process_time() - start

    small = max(cpu(4000), 0.01)
    assert cpu(16000) < small * 10
