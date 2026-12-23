p='repo2graph/security.py'
s=open(p).read()
def sub(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)
# R7: SQL strings with '' and digits in secret columns
sub('''(?P<q>["'])(?P<value>(?:(?!(?P=q))[^\\n]){4,512})(?P=q)"""''','''(?P<q>["'])(?P<value>(?:(?P=q){2}|(?!(?P=q))[^\\n]){4,512})(?P=q)"""''')
sub('''        elif tok[0] in "\\"'" and column in secret and len(tok) >= 8 and _cli_value_ok(tok[1:-1]):''','''        elif (
            tok[0] in "\\"'"
            and column in secret
            and (
                (len(tok) >= 8 and (tok[1] == "$" or _cli_value_ok(tok[1:-1])))
                or (len(tok) >= 6 and tok[1:-1].isdigit())
            )
        ):''')
sub('r"(?i)pass|pw|secret|token|key|dockerconfigjson|salt|pepper|psk")','r"(?i)pass|pw|secret|token|key|dockerconfigjson|salt|pepper|psk|credential|masterauth")') if 'r"(?i)pass|pw|secret|token|key|dockerconfigjson|salt|pepper|psk")' in s else None
# quoted CSV cells
sub('''    spans, start = [], 0
    for i, c in enumerate(line):
        if c == sep:''','''    spans, start = [], 0
    quoted = False
    for i, c in enumerate(line):
        if c == '"' and sep != "|" and (quoted or not line[start:i].strip()):
            quoted = not quoted
        elif c == sep and not quoted:''')
sub('''    shortcut: no quoted-comma handling in CSV; a header with one shifts the columns, fine
    for credential exports, upgrade if a real export splits that way."""''','''    A CSV cell opened by `"` may hold the separator."""''')
# kinds: json-like files hold no unquoted string
i=s.index('_DATA_SUFFIXES = (');j=s.index(')\n',i)+2
s=s[:i]+'_JSON_SUFFIXES = (".json", ".jsonc", ".json5", ".toml")\n'+s[i:j].replace('    ".json",\n','').replace('    ".jsonc",\n','').replace('    ".json5",\n','').replace('    ".toml",\n','')+s[j:]
sub('''    return "data" if name.endswith(_DATA_SUFFIXES) else ""''','''    if name.endswith(_JSON_SUFFIXES):
        return "json"
    return "data" if name.endswith(_DATA_SUFFIXES) else ""''')
sub('if char in ("[", "{") and kind in ("yaml", "data", "doc"):','if char in ("[", "{") and kind in ("yaml", "data", "json"):')
sub('kind in ("hcl", "data", "sql") and not value.isdigit() and "<!--" not in prefix','kind in ("hcl", "json", "sql") and not value.isdigit() and "<!--" not in prefix')
# escaped strings in a notebook, a quote escaped inside a string
sub('''    char = text[start : start + 1]
    if char in ('"', "'"):''','''    char = text[start : start + 1]
    if text.startswith('\\\\"', start) and (m := _ESCAPED_SCALAR_RE.match(text, start)):
        return m.start("v"), m.end("v"), m["v"], True
    if char in ('"', "'"):''')
sub('''    for quote in _OPENING_QUOTE_RE.findall(prefix):
        if prefix.count(quote) % 2:
            value = value.split(quote, 1)[0]''','''    for quote in _OPENING_QUOTE_RE.findall(prefix):
        if prefix.count(quote) % 2:
            value = re.split(rf"(?<!\\\\){quote}", value, maxsplit=1)[0]''')
sub('''_TOKEN_RE = re.compile(r"\\S{1,4096}")''','''_ESCAPED_SCALAR_RE = re.compile(r'\\\\"(?P<v>[^"\\\\\\n]{1,4096})\\\\"')
_TOKEN_RE = re.compile(r"\\S{1,4096}")''')
# YAML: the value on the next line
sub('''_BLOCK_HEAD_RE = re.compile(r"[|>][-+0-9]*[ \\t]*(?:#[^\\n]*)?\\r?\\n[ \\t]*")''','''_BLOCK_HEAD_RE = re.compile(r"[|>][-+0-9]*[ \\t]*(?:#[^\\n]*)?\\r?\\n[ \\t]*")
#: A plain scalar alone on the line below its key: not a list item or a nested key.
_NEXT_LINE_RE = re.compile(r"\\r?\\n(?P<indent>[ \\t]++)(?!-[ \\t]|[\\w.-]++:(?:\\s|$)|#)(?=\\S+[ \\t]*\\r?$)", re.M)''')
sub('''            if block := _BLOCK_HEAD_RE.match(text, start):
                start = block.end()''','''            if block := _BLOCK_HEAD_RE.match(text, start):
                start = block.end()
            elif (below := _NEXT_LINE_RE.match(text, start)) and len(below["indent"]) > len(
                prefix
            ) - len(prefix.lstrip(" \\t")):
                start = below.end()''')
# spaced directives: judge by what follows on the line
sub('''                end = _LINE_END_RE.match(text, text.find("\\n", found[1]) if False else found[1])
                rest = text[found[1] : found[1] + 8].lstrip("\\"';")
                if (end or not rest.strip()) and _data_secret(m["key"], found[2], found[3]):''','''                after = _CLOSERS_RE.match(text, found[1])
                if _LINE_END_RE.match(text, after.end() if after else found[1]) and _data_secret(
                    m["key"], found[2], found[3]
                ):''')
sub('''def _named_spans(text''','''_CLOSERS_RE = re.compile(r"[\\"']?;*+")
#: `password:` with the value under a `value:` key.
_NESTED_VALUE_RE = re.compile(
    r"(?m)^[ \\t]*+(?P<name>[A-Za-z_][\\w.-]{0,80}+):[ \\t]*\\r?\\n[ \\t]+value:[ \\t]*+"
)
#: A Helm or Jinja default on the line that names what it fills.
_PIPED_DEFAULT_RE = re.compile(
    r"""(?m)^[ \\t]*+(?:-[ \\t]+)?(?:--)?(?P<name>[A-Za-z_][\\w.-]{0,80}+)[ \\t]*[:=]"""
    r"""[^\\n|]{0,200}\\|[ \\t]*default[ \\t]+(?=")"""
)
#: An `Authorization` header: whatever follows the scheme is the credential.
_AUTHORIZATION_RE = re.compile(
    r"(?im)^[ \\t]*+authorization[ \\t]*:[ \\t]*(?:bearer|basic|token|apikey)[ \\t]+"
)
_CDATA_ENTRY_RE = re.compile(
    r"<(?P<tag>[A-Za-z_][\\w.:-]{0,80}+)[^<>\\n]{0,200}>\\s{0,40}<!\\[CDATA\\["
    r"(?P<value>(?:(?!\\]\\]>)[^\\n]){1,1024})"
)


def _named_spans(text''')
sub('''    for m in _NAMED_ENTRY_RE.finditer(text):''','''    for rx, how in ((_NESTED_VALUE_RE, kind), (_PIPED_DEFAULT_RE, kind)):
        for m in rx.finditer(text) if kind == "yaml" else ():
            take(m["name"], m.end(), how)
    for m in _AUTHORIZATION_RE.finditer(text):
        take("token", m.end(), "conf")
    for m in _CDATA_ENTRY_RE.finditer(text) if "<![CDATA[" in text else ():
        if _data_name(m["tag"]) and _data_secret(m["tag"], m["value"], False):
            out.append(("CREDENTIAL_ASSIGNMENT", *m.span("value")))
    for m in _NAMED_ENTRY_RE.finditer(text):''')
sub(r'|\*[A-Za-z_][\w-]*|https?://[^@\s]*"',r'|\*[A-Za-z_-]+\d?|https?://[^@\s]*"')
open(p,'w').write(s)
