p='repo2graph/security.py'
s=open(p).read()
def sub(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)
def block(start,end,new):
    global s
    a=s.index(start); b=s.index(end,a); s=s[:a]+new+s[b:]

# --- one decision for a literal in a secret context
block('_CONTEXT_REJECT_RE = re.compile(', '#: `curl -H "Authorization: X"`: the header and its value', '''#: What a literal beside a secret name is when it is not the secret: a reference, a
#: placeholder, a type or code. Labels and names are told apart by their words (`_is_label`).
_CONTEXT_REFERENCE_RE = re.compile(
    r"^(?:\\$\\{?[A-Za-z_]\\w*(?:->\\w+)*\\}?$|%[A-Za-z_]\\w*%$|\\{.*\\}$|<.*>$|\\[.*\\]$|\\d{4}-\\d\\d-\\d\\d)"
    r"|://|\\$\\{|\\{\\$|#\\{|\\{[^{}]*\\}|%[-\\d.]*[sdvqwxf]\\b|<\\w+>|\\[[^\\]]*[-=][^\\]]*\\]"  # format, selector
    r"|\\\\[nrtdwsbDSWB.()\\[\\]{}^$*+?|/\\\\-]"  # escapes of a regex, a message or an interpolation
    r"|^[A-Za-z_][\\w.]*\\(.*\\)$|^[A-Za-z_]+\\[[A-Za-z_]*$"  # code
    r"|^[a-z0-9-]+(?:\\.[a-z0-9-]+)*:\\d{1,5}$"  # host:port
    r"|^(?:application|text|image|audio|video|multipart|font)/[\\w.+-]+$"  # a MIME type
    r"|(?i:example|change[-_]?me|placeholder|dummy|^your[-_]|x{6}|\\*{3}|\\[REDACTED)"
    # algorithm and encoding names: `PBKDF2WithHmacSHA256`, `aes-256-gcm`, `base64`
    r"|^(?i:pbkdf2|hmac|sha|aes|rsa|md5|ecdsa|hs|rs|es|utf|base|oauth)[-_]?\\d*(?:(?i:with)\\w+|[-_][\\w-]+)?$"
)
#: Separators of a name's parts: `db-credentials`, `auth.token.v2`, `/api/v1/token`.
_LABEL_SPLIT_RE = re.compile(r"[-_./:|,= ]+|\\\\")
#: One part: a word, words run together, a constant, or either with a short number.
_LABEL_PART_RE = re.compile(r"(?:[A-Z]?[a-z]+(?:[A-Z][a-z]+)*|[A-Z]+)\\d{0,3}")
#: Three or more lowercase words and numbers joined: a passphrase when a password names it.
_PASSPHRASE_RE = re.compile(r"(?:[a-z]{2,}|\\d+)(?:[-_](?:[a-z]{2,}|\\d+)){2,}")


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


def _is_passphrase(value: str) -> bool:
    """`correct-horse-battery-staple`: four words, or three with a number."""
    if not _PASSPHRASE_RE.fullmatch(value) or re.search(r"pass|pwd|secret|token|key", value):
        return False
    parts = re.split(r"[-_]", value)
    words = sum(p.isalpha() for p in parts)
    return words >= 4 or (words >= 3 and words < len(parts))


''')
sub('''def _context_value_ok(value: str) -> bool:
    """A literal that reads as a secret's value: not prose, a name, a placeholder or a path."""
    return (
        8 <= len(value) <= 512
        and not any(c.isspace() for c in value)
        and not _CONTEXT_REJECT_RE.search(value)
        # a UUID reads as a name, but next to a secret name it is the secret
        and (_UUID_RE.fullmatch(value) is not None or not _CONTEXT_NAME_VALUE_RE.fullmatch(value))
        and not _DOTTED_PATH_RE.fullmatch(value)
        and not _camel_label(value)  # `accessTokenV2`: a storage key's name
        and _json_secret_value_ok(value)
    )''','''def _context_value_ok(value: str, password: bool = False) -> bool:
    """A literal in a secret's context is the secret unless it is recognised as something
    else: a reference, a placeholder, a label or a type. `password`: one is named."""
    if not 8 <= len(value) <= 512 or any(c.isspace() for c in value):
        return False
    if password and _is_passphrase(value):
        return True
    if not _json_secret_value_ok(value):
        return False
    if _UUID_RE.fullmatch(value):
        return True
    return not (
        _CONTEXT_REFERENCE_RE.search(value)
        or _DOTTED_PATH_RE.fullmatch(value)
        or _ENUM_VALUE_RE.fullmatch(value)
        or _is_label(value)
    )''')
sub('''#: One letter case, separated words, none of them long: a name (`tiktoken:cl100k_base`).
_CONTEXT_NAME_VALUE_RE = re.compile(
    r"(?=.*[_./=:-])(?!.*[A-Za-z0-9]{21})(?:[A-Z0-9_./=:,-]+|[a-z0-9_./=:,-]+)"
)
''','''#: A name that makes a passphrase of a hyphenated value.
_PASSWORD_WORD_RE = re.compile(r"(?i)passw|passphrase|pwd")
''')
sub('''    group = m.lastgroup
    if group is None or not _context_value_ok(m[group]):
        return None''','''    group = m.lastgroup
    if group is None:
        return None
    # the name is on the literal's line, or on the line that opens its collection
    head = text[max(0, m.start() - 200) : m.start()]
    named = _PASSWORD_WORD_RE.search(head[head.rfind("\\n", 0, -1) + 1 :]) or _PASSWORD_WORD_RE.search(
        text, m.end(), min(len(text), m.end() + 60)
    )
    if not _context_value_ok(m[group], named is not None):
        return None
    if _SHORT_HASH_RE.fullmatch(m[group]) and text.startswith("](", m.end()):
        return None  # a commit in a Markdown link''')
sub('''_UUID_RE = re.compile(''','''_SHORT_HASH_RE = re.compile(r"[0-9a-f]{7,12}")
_UUID_RE = re.compile(''')

# --- P0-3: what a comment line is
sub('''_COMMENT_LINE_RE = re.compile(r"[ \\t]*(?:#|//|/\\*|\\*)")''','''# `#[test]`, `#define`, Swift's `#expect` and `*ptr ==` are code
_COMMENT_LINE_RE = re.compile(
    r"[ \\t]*(?:#(?!\\[|(?:define|expect|require)\\b)|//|/\\*|\\*(?=[ \\t/]|\\r?$))"
)''')

# --- P0-4: ordinary declaration syntax
sub('''_DEFAULT_ARGUMENT_RE = re.compile(r"""\\bdefault(?:Value)?[ \\t]*=[ \\t]*""" + _LIT)''','''_DEFAULT_ARGUMENT_RE = re.compile(
    r"""\\bdefault(?:Value)?["']?[ \\t]*(?:=>|[=:])[ \\t]*""" + _LIT
)
#: `name: str = \\` with the literal on the next line.
_CONTINUED_ASSIGN_RE = re.compile(
    r"""(?m)^(?P<name>[^\\n]{0,200}?)(?<![=!<>])=[ \\t]*\\\\\\r?\\n[ \\t]*""" + _LIT
)
#: Rust: a type between the name and `=`: `: &[u8; 18] = *b"x"`.
_TYPED_BYTES_RE = re.compile(
    r"""(?<!\\w)(?P<name>\\w{1,80})[ \\t]*:[ \\t]*&?(?:'static[ \\t]+)?\\[[^\\]\\n]{0,40}\\]"""
    r"""[ \\t]*=[ \\t]*[*&]?b?""" + _LIT
)''')
sub('''r"""(?m)^[ \\t]*+(?:@|#?\\[)(?P<ann>[\\w.]{1,60}+)''','''r"""(?m)^[ \\t]*+(?:@|#?\\[)(?P<ann>[\\w.\\\\]{1,60}+)''')
sub('''r"""[ \\t]*\\r?\\n[ \\t]*(?:["']@|"{3}|'{3}|\\w{1,20}\\b)"""''','''r"""(?:[ \\t]*\\r?\\n[ \\t]*(?:["']@|"{3}|'{3}|\\w{1,20}\\b)|(?:"{3}|'{3}))"""''')
sub('''(?P<value>\\S{6,512})"""''','''(?P<value>\\S{6,512}?)"""''')
sub('''    for needles, rule in _NAMED_LITERAL_RULES:
        if any(n in folded for n in needles):''','''    if "\\\\\\n" in folded or "\\\\\\r\\n" in folded:
        for m in _CONTINUED_ASSIGN_RE.finditer(text):
            take(m, m["name"])
    if "[" in folded and "b" in folded:
        for m in _TYPED_BYTES_RE.finditer(text):
            take(m, m["name"])
    for needles, rule in _NAMED_LITERAL_RULES:
        if any(n in folded for n in needles):''')
sub('''        for m in _BODY_LITERAL_RE.finditer(text):
            end = m.start() - 1
            head = _GETTER_HEAD_RE.search(text, _line_start(text, max(0, end), 200), max(0, end))
            if head:''','''        for m in _BODY_LITERAL_RE.finditer(text):
            if head := _getter_head(text, m.start()):''')
sub('''def _syntax_spans(text: str, folded: str)''','''#: A line between a getter's head and its body: a lone brace (Allman) or a comment.
_SKIPPED_LINE_RE = re.compile(r"[ \\t]*(?:\\{|//[^\\n]*|#[^\\n]*|/\\*[^\\n]*)?[ \\t]*\\r?")


def _getter_head(text: str, at: int) -> re.Match[str] | None:
    """The getter head above the line starting at `at`."""
    for _ in range(5):
        end = at - 1
        if end <= 0:
            return None
        start = _line_start(text, end, 200)
        if head := _GETTER_HEAD_RE.search(text, start, end):
            return head
        if not _SKIPPED_LINE_RE.fullmatch(text, start, end):
            return None
        at = start
    return None


def _syntax_spans(text: str, folded: str)''')

# --- P2-1: type and reference expressions are code
sub('''        if _is_code_argument(text, m, value) or _is_annotation_or_reference(text, m, value):
            continue''','''        if _is_code_argument(text, m, value) or _is_annotation_or_reference(text, m, value):
            continue
        if _is_code_expression(value):
            continue''')
sub('''def _unquoted_spans(text''','''#: A whole type or reference: `[String]`, `Token::Ident`, `jinja2.contextfunction`,
#: `gin.H{`, `tokens[pos_1]`, `{$this->token}`, `string|null`, a Swift selector.
_CODE_EXPRESSION_RE = re.compile(
    r"\\[[\\w.: ]*\\]?\\??|\\[\\.\\.\\.\\][\\w.]+\\{.*|\\{?\\$\\w+(?:->\\w+)+\\}?.*"
    r"|&?(?:[A-Za-z_]\\w*::)+[A-Za-z_]\\w*(?:\\(.*)?"
    r"|(?:[A-Za-z_]+\\d{0,2}\\.)+[A-Za-z_]+\\d{0,2}(?:\\{.*|\\[.*)?"
    r"|[a-z_]+\\[[\\w+\\- ]*\\]?|[A-Za-z]+\\|(?:null|undefined|None)|(?:[a-z]+:){2,}"
)
#: `TokenStream,`, `MalformedKey)`: a PascalCase name an item of a list, not a line's value.
_LISTED_TYPE_RE = re.compile(r"(?:[A-Z][a-z]+\\d?){2,}[,)\\]}>{]+")


def _is_code_expression(value: str) -> bool:
    return (
        _CODE_EXPRESSION_RE.fullmatch(value.rstrip(",;)}>")) is not None
        or _LISTED_TYPE_RE.fullmatch(value) is not None
    )


def _unquoted_spans(text''')

# --- P2-2
sub('''        if not plain and (
            _NON_SECRET_SUFFIX_RE.match(m.group("suffix"))
            or _NON_SECRET_QUOTED_RE.search(m.group())
        ):
            continue  # `token_url = "https://..."`''','''        if _NON_SECRET_SUFFIX_RE.match(m.group("suffix")) or (
            not plain and _NON_SECRET_QUOTED_RE.search(m.group())
        ):
            continue  # `token_url = "https://..."`
        if _closes_a_literal(text, m) or (
            secret.isupper() and text.startswith("=>", _after_quote(text, m.end("value")))
        ):
            continue  # `'DB_PASSWORD='.$x`; `['SQLCMDPASSWORD' => $x]` is a key''')
sub('''def scan_content_secrets(''','''def _after_quote(text: str, at: int) -> int:
    """Past the closing quote at `at` and the blanks after it."""
    at += 1
    while text[at : at + 1] in (" ", "\\t"):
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


def scan_content_secrets(''')
sub('r"(?i)tokeni[sz](?:e[rd]?|ing|ation)(?![\\w.-]{0,40}?(?:secret|passw|key))|logging_token"','r"(?i)tokeni[sz](?:e[rd]?|ing|ation)(?![\\w.-]{0,40}?(?:secret|passw|key))|logging_token"\n    r"|public[-_]?key[-_]?token"')
sub('''    return _REFERENCE_RE.fullmatch(value) is not None or "${{" in value''','''    # `${{ }}`, and the interpolations of Swift, PHP and Ruby
    return _REFERENCE_RE.fullmatch(value) is not None or any(
        opener in value for opener in ("${{", "\\\\(", "{$", "#{")
    )''')

# --- P2-4: a marker is not a secret
sub('''    findings = _drop_weak_pass_names(text, findings)''','''    findings = _drop_weak_pass_names(text, findings)
    if "[REDACTED" in text:  # already redacted: a second pass changes nothing
        findings = [f for f in findings if not _MARKER_RE.fullmatch(text, f[1], f[2])]''')
sub('''def _after_quote(''','''_MARKER_RE = re.compile(r"[\\"'`]?(?:\\[REDACTED(?::[\\w-]+)?\\])+[\\"'`,;]?")


def _after_quote(''')
open(p,'w').write(s)
