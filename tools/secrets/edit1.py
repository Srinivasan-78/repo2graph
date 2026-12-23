p='repo2graph/security.py'
s=open(p).read()
def sub(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)
sub('''_NEVER_SECRET_KEY_RE = re.compile(r"(?i)tokeni[sz](?:e|ing|ation)|logging_token")''',
'''# Not `tokenization_secret` or `tokenizer_api_key`: a secret word after it still counts.
_NEVER_SECRET_KEY_RE = re.compile(
    r"(?i)tokeni[sz](?:e[rd]?|ing|ation)(?![\\w.-]{0,40}?(?:secret|passw|key))|logging_token"
)''')
sub('''        if not _NON_SECRET_SUFFIX_RE.match(m.group("suffix"))
        and not _LABEL_SUFFIX_RE.search(m.group("suffix"))
        and _json_secret_value_ok''','''        if not _NON_SECRET_SUFFIX_RE.match(m.group("suffix"))
        and not _LABEL_SUFFIX_RE.search(m.group("suffix"))
        and not _NEVER_SECRET_KEY_RE.search(text, m.start(), m.start("vq"))
        and _json_secret_value_ok''')
# getters: Go return types, Kotlin `fun x() =`
sub('''    r"""(?:[ \\t]*\\([^()\\n]{0,80}\\))?(?:[ \\t]*(?:->|:)[^={;\\n]{0,60})?"""''',
'''    r"""(?:[ \\t]*\\([^()\\n]{0,80}\\))?"""
    r"""(?:[ \\t]*(?:->|:)[^={;\\n]{0,60}|[ \\t]+\\*?[\\w.\\[\\]]{1,40}(?=[ \\t]*\\{))?"""''')
sub('''[^={;\\n]{0,60})[ \\t]*[{:]?[ \\t]*\\r?$"""''','''[^={;\\n]{0,60})[ \\t]*[{:=]?[ \\t]*\\r?$"""''')
sub('''_CASE_WHEN_RE = re.compile(
    r"""\\bcase[ \\t]+(?P<name>[\\w.@]{1,80})[ \\t]*\\r?\\n[ \\t]*when[ \\t]+""" + _LIT
)''','''_CASE_WHEN_RE = re.compile(
    r"""\\bcase[ \\t]+(?P<name>[\\w.@]{1,80})(?:[ \\t]*\\r?\\n[ \\t]*|[ \\t]+)when[ \\t]+""" + _LIT
)
#: `[ "v" = "$PASSWORD" ]`: the literal first.
_REVERSED_TEST_RE = re.compile(
    r"""(?:\\[\\[?|\\btest)[ \\t]+"""
    + _LIT
    + r"""[ \\t]+(?:==?|!=)[ \\t]+"?\\$\\{?(?P<name>\\w{1,80})"""
)
#: `password to "x"` opening a line or an argument (Kotlin).
_BARE_PAIR_RE = re.compile(r"""(?m)(?:^|[(,{])[ \\t]*(?P<name>[A-Za-z_]\\w{0,60})[ \\t]+to[ \\t]+""" + _LIT)''')
sub('''    (("$",), _SHELL_TEST_RE),
''','''    (("$",), _SHELL_TEST_RE),
    (("$",), _REVERSED_TEST_RE),
    ((" to ",), _BARE_PAIR_RE),
''')
# config files
sub('''        or name.startswith(("env.", "dot-env", "pgpass"))''','''        or name.startswith(("env.", "dot-env"))
        or "pgpass" in name''')
sub('''(?:::?=|\\?=|[:=])[ \\t]*(?:![A-Za-z!]''','''(?:::?=|\\?=|\\+=|[:=])[ \\t]*(?:![A-Za-z!]''')
sub('''        if kind in ("doc", "make"):  # prose and code samples: the whole line, no call
            if not _END_OF_LINE_RE.match(text, m.end()) or _CALL_VALUE_RE.fullmatch(
                value.rstrip(";,")
            ):
                continue
''','''        if kind in ("doc", "make") and not _END_OF_LINE_RE.match(text, m.end()):
            continue  # prose and code samples: only a value that ends its line
        if kind == "doc" and _CALL_VALUE_RE.fullmatch(value.rstrip(";,")):
            continue
        if "routing_key" in m.group("key").lower() and not _opaque_key(value.rstrip(",;")):
            continue
''')
sub('''def _data_line_spans(text''','''#: An AMQP `routing_key` is a dotted topic name; PagerDuty's is one unbroken random token.
_OPAQUE_KEY_RE = re.compile(r"(?=[A-Za-z]*\\d)(?=\\d*[A-Za-z])[A-Za-z0-9]{12,}")
_QUOTED_ROUTING_KEY_RE = re.compile(
    r"""(?i)routing_key["']?[ \\t]*[:=][ \\t]*["'](?P<value>[A-Za-z0-9]{12,256})["']"""
)
#: A secret key inside a YAML flow mapping, where the value ends at `,` or a brace.
_FLOW_VALUE_RE = re.compile(
    r"(?i)[{,][ \\t]*[\\w.-]{0,40}?(?:password|passwd|secret|token|api[-_]?key|credentials)"
    r"""(?P<suffix>[\\w.-]{0,20}?)[ \\t]*:[ \\t]+(?P<value>[^\\s,{}\\[\\]"'$*&!<|>]{6,1024})(?=[ \\t]*[,}])"""
)


def _opaque_key(value: str) -> bool:
    return _OPAQUE_KEY_RE.fullmatch(value) is not None


def _data_line_spans(text''')
sub('''    add(_DIGIT_PASSWORD_RE)
''','''    add(_DIGIT_PASSWORD_RE)
    add(_QUOTED_ROUTING_KEY_RE, _opaque_key)
    if kind == "yaml":
        add(_FLOW_VALUE_RE, _json_secret_value_ok)
''')
open(p,'w').write(s)
