p='repo2graph/security.py'
s=open(p).read()
def sub(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)
def block(start,end,new):
    global s
    a=s.index(start); b=s.index(end,a); s=s[:a]+new+s[b:]
sub('''        if _is_code_argument(text, m, value) or _is_annotation_or_reference(text, m, value):
            continue
        if _is_code_expression(value):
            continue''','''        if (
            _is_code_argument(text, m, value)
            or _is_annotation_or_reference(text, m, value)
            or _is_code_expression(value, m.group("key"))
        ):
            continue''')
sub('''def _is_code_expression(value: str) -> bool:
    return (
        _CODE_EXPRESSION_RE.fullmatch(value.rstrip(",;)}>")) is not None
        or _LISTED_TYPE_RE.fullmatch(value) is not None
    )''','''def _is_code_expression(value: str, key: str = "") -> bool:
    bare = value.rstrip(",;)}>")
    return (
        _CODE_EXPRESSION_RE.fullmatch(bare) is not None
        or _LISTED_TYPE_RE.fullmatch(value) is not None
        # `tokens: Tokens,`: the type named like its field
        or (value.endswith(",") and bare[:1].isupper() and bare.lower().rstrip("s") == key.lower().rstrip("s"))
    )''')
sub('|[a-z_]+\\[[\\w+\\- ]*\\]?|[A-Za-z]+\\|(?:null|undefined|None)|(?:[a-z]+:){2,}"','|[a-z_]+\\[[\\w+\\- ]*\\]?|[A-Za-z]+\\|(?:null|undefined|None)|(?:[a-z]+:)+(?=$)"')
# the declaration rules join the named literal table
sub('''    if "\\\\\\n" in folded or "\\\\\\r\\n" in folded:
        for m in _CONTINUED_ASSIGN_RE.finditer(text):
            take(m, m["name"])
    if "[" in folded and "b" in folded:
        for m in _TYPED_BYTES_RE.finditer(text):
            take(m, m["name"])
''','')
sub('''    (("def ",), _ONE_LINE_DEF_RE),
)''','''    (("def ",), _ONE_LINE_DEF_RE),
    (("\\\\\\n", "\\\\\\r\\n"), _CONTINUED_ASSIGN_RE),
    (("[",), _TYPED_BYTES_RE),
)''')
sub('''            or _ESCAPES_ONLY_RE.fullmatch(secret)
        ):''','''            or _ESCAPES_ONLY_RE.fullmatch(secret)
            or _closes_a_literal(text, m)
        ):''')
sub('''        if _closes_a_literal(text, m) or (
            secret.isupper() and text.startswith("=>", _after_quote(text, m.end("value")))
        ):
            continue  # `'DB_PASSWORD='.$x`; `['SQLCMDPASSWORD' => $x]` is a key
''','''        if secret.isupper() and text.startswith("=>", _after_quote(text, m.end("value"))):
            continue  # `['SQLCMDPASSWORD' => $x]`: a key
''')
# code expressions under the assignment and licence-key rules
sub('''        if _key_shaped(m.group("value")) and not _camel_label(m.group("value")):''','''        value = m.group("value")
        if _key_shaped(value) and not (_camel_label(value) or _is_code_expression(value)):''')
sub('''            group = "value" if m.group("value") is not None else "body"
            if _cli_value_ok(m.group(group)) and not (''','''            group = "value" if m.group("value") is not None else "body"
            if not groups.get("vq", True) and _is_code_expression(m.group(group)):
                continue  # `token := tokens[i+1]`
            if _cli_value_ok(m.group(group)) and not (''')
sub('[ \\t]*[:=][ \\t]*[\\\\"\']?$")\n#: A key that names','[ \\t]*(?::=|[:=])[ \\t]*[\\\\"\']?$")\n#: A key that names') if False else None
i=s.index('_KEY_BEFORE_RE = re.compile('); j=s.index('\n',i)
s=s[:i]+s[i:j].replace('[ \\t]*[:=][ \\t]*','[ \\t]*(?::=|[:=])[ \\t]*')+s[j:]
open(p,'w').write(s)
