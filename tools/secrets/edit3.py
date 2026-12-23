p='repo2graph/security.py'
s=open(p).read()
def sub(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)
def cut(a_marker,b_marker,new=""):
    global s
    a=s.index(a_marker); b=s.index(b_marker,a)
    s=s[:a]+new+s[b:]

SHARED = r'''# --- One reader for the entries of data files: a name test, a value reader, a reference test.
#
# Every structural rule of a config, data or document file locates a name and a value; the
# three below then judge them, so a shape found by one rule is judged as by every other.

#: A word in a name that says its value is a credential.
_ENTRY_WORD_RE = re.compile(
    r"(?i)pass(?:word|wd|phrase|code)?|pwd|(?<![a-z])pw(?![a-z])|secret|token(?!i[sz])"
    r"|api[-_. ]?key|(?:private|access|signing|encryption|master|client|secret|auth|account|fernet)"
    r"[-_ ]?key|(?<![a-z])(?:salt|pepper|psk)(?![a-z])|credentials?|masterauth|dockerconfigjson"
    rf"|client[-_]key[-_]data|routing_key|(?:validation|decryption)[-_]?key|{_QUALIFIED_KEY}"
)
#: What may follow that word: `password2`, `secret_access_key`, `token_prod`, not `token_url`.
_ENTRY_TAIL_RE = re.compile(
    r"(?i)(?>[-_. ]?(?>\d++|hash|value|data|production|prod|dev|staging|test|old|new|base64|b64"
    r"|access|secret|key|string|plain|raw|sha\d*+|md5|bcrypt|encrypted|s(?![a-z])))*+"
)
#: A secret word that names something else (`bypass`, `nextToken`, `publicKeyToken`,
#: the k8s `passwordKey` and `existingSecret`, which name a key or an object).
_NOT_ENTRY_NAME_RE = re.compile(
    r"(?i)bypass|compass|surpass|(?:over|under|tres)pass|page[-_]?token|next[-_]?token"
    r"|continuation|sync[-_]?token|existing|public[-_]?key[-_]?token|(?:password|passwd|token)[-_]?key$"
    r"|^(?:num|max|min|total)[-_]"
)
#: Names whose digits-only value is a password, not a count or an id.
_PASSWORD_NAME_RE = re.compile(
    r"(?i)(?:pass(?:word|wd|phrase|code)?|pwd|secret|(?<![a-z])pw|masterauth)(?:[-_.]?\d{1,3})?$"
)


def _data_name(name: str) -> bool:
    """`name` holds a credential (`dbPassword`, `smtp_pass`, `X-Auth-Token`, `requirepass`)."""
    name = name[-120:].strip()
    if _NOT_ENTRY_NAME_RE.search(name) or _NEVER_SECRET_KEY_RE.search(name):
        return False
    return any(_ENTRY_TAIL_RE.fullmatch(name, m.end()) for m in _ENTRY_WORD_RE.finditer(name))


#: A value that says where the secret is kept, or is filled in later.
_REFERENCE_RE = re.compile(
    rf"{_SECRET_REFERENCE_RE.pattern}"
    r"|\$\{[^{}]*+\}|\$\([^()]*+\)|\$env:\w+|\$(?:[A-Z_][A-Z0-9_]*+|[a-z_]++)"
    r"|%[A-Z_][A-Z0-9_]*+%|\{\{.*\}\}|<[\w .:-]*+>"
    r"|env:[A-Z_][A-Z0-9_]*+|file:/[\w./-]*+|arn:[a-z-]+:[\w-]+:\S*|(?:ssm|op|secretsmanager):\S+"
    r"|/(?:run|etc|var|opt|mnt|secrets)/[\w./-]*+|/[a-z_-]++(?:/[a-z_-]++)++"
    r"|(?:secret|kv)/(?:[a-z_-]++/)*+[a-z_-]++|ENC\[.*|sha256:[0-9a-f]{64}"
)
#: Settings written under a secret word: switches, type names, algorithms.
_ENUM_VALUE_RE = re.compile(
    r"(?i)true|false|null|none|nil|undefined|yes|no|on|off|required|optional|string|number"
    r"|integer|boolean|object|array|secret|password|hidden|inherit|include|omit|disabled"
    r"|enabled|default|changeme|argon2(?:id?|d)?|bcrypt|scrypt|pbkdf2(?:[-_]sha\d+)?|sha-?\d+"
    r"|md5|[hre]s\d{3}|aes-?\d{3}(?:-\w+)?|rsa-?\d{4}|ed25519|scram-sha-\d+|mysql_native_password"
    r"|caching_sha2_password|v?\d+(?:\.\d+)+(?:-[a-z]\w*)?|v\d+|\d{4}-\d\d-\d\d(?:[T ][\d:.Z+-]*)?"
    r"|\d+(?:ms|[smhdwy]|[KMG]i?B?)"
)
#: Names run together: `db_password_v2`, `keyVaultSecretName`.
_NAME_OF_SECRET_RE = re.compile(
    r"(?i)(?:[a-z]++[-_.]?)*?(?:password|passwd|secret|token|key|credential)s?"
    r"(?>[-_.]?(?>v?\d{1,2}(?!\d)|[a-z]++))*+"
)
#: Words joined: `my-db-secret`, `client_credentials`, `X-Api-Key`, `DB_PASSWORD`.
_JOINED_WORDS_RE = re.compile(
    r"[a-z]++(?:[-_./][a-z]++)++|[A-Z][a-z]*+(?:-[A-Z][a-z]*+)++|[A-Z]++(?:_[A-Z]++)++"
)


def _word_like(value: str) -> bool:
    """One ordinary word, or a camelCase name of words; not a random run of letters."""
    if not value.isascii():
        return value.isalpha()
    humps = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", value)
    if len(humps) == 1:
        if len(value) > 15:
            return False  # `correcthorsebattery`
    elif len(value) < 3 * len(humps):
        return False  # `aBcDeFgH`
    pairs = [h[k : k + 2].lower() for h in humps for k in range(len(h) - 1)]
    return sum(pair in _WORD_BIGRAMS for pair in pairs) >= 0.5 * len(pairs)


def _is_reference(value: str) -> bool:
    """`value` names where a secret is kept, or stands in for one."""
    return _REFERENCE_RE.fullmatch(value) is not None or "${{" in value


def _ordinary_value(value: str) -> bool:
    """A setting, a name or code: not a credential."""
    bare = value.rstrip(",;)")
    if (
        _is_reference(bare)
        or _ENUM_VALUE_RE.fullmatch(bare)
        or _JOINED_WORDS_RE.fullmatch(bare)
        or _NAME_OF_SECRET_RE.fullmatch(bare)
        or _JSON_PLACEHOLDER_RE.match(bare)
        or _SECRET_REF_OR_HEADER_RE.match(bare)
    ):
        return True
    if bare.isalpha():
        return _word_like(bare)
    if re.fullmatch(r"[*x.•]{3,}|[|>][-+0-9]*|\*[A-Za-z_][\w-]*|https?://[^@\s]*", bare):
        return True  # a mask, a YAML block head or alias, a URL with no password
    return _is_call(bare) or _secret_reference(bare)


def _data_secret(name: str, value: str, quoted: bool) -> bool:
    """The value of an entry `_data_name` accepts is a credential. A quoted value of
    letters only or under eight characters stays: it is usually a label."""
    if value.isdigit():
        return len(value) >= 4 and _PASSWORD_NAME_RE.search(name) is not None
    if "routing_key" in name.lower():
        return _opaque_key(value)
    if quoted:
        if len(value) < 8 or value.isalpha() or any(c.isspace() for c in value):
            return False
        return _json_secret_value_ok(value) and not _ordinary_value(value)
    if len(value) < 6 or _ordinary_value(value):
        return False
    # letters only: under a password, or plainly random
    return (
        not value.isalpha()
        or _PASSWORD_NAME_RE.search(name) is not None
        or any(c.isupper() for c in value[1:])
    )


_QUOTED_SCALAR_RE = re.compile(
    r""""(?P<d>(?>[^"\\\n]++|\\.)*+)"|'(?P<s>(?>[^'\\\n]++|''|\\(?:'(?=[^\n]*')|[^'\n]))*+)'"""
)
_TOKEN_RE = re.compile(r"\S{1,4096}")
#: A quote that opens a string around an entry: `"PASSWORD=x"`, `'host=a password=x'`.
_OPENING_QUOTE_RE = re.compile(r"(?<![\w\\])[\"'`]")
#: A value's end inside a line: `; make`, `&&`, a connection string's next `Key=`.
_VALUE_END_RE = re.compile(r";(?=[A-Za-z][\w .]{0,40}=)|</|\\[nr](?=[\"']|$)")
_QUERY_END_RE = re.compile(r"&(?=[\w.-]{1,40}=)")
_FLOW_ITEM_RE = re.compile(r",(?=$|[\w\"'.-]{0,60}[:=}\]{\[])")


def _unquoted_value(text: str, start: int, prefix: str) -> str:
    """The unquoted value at `start`: it runs to a space, or to the delimiter around it."""
    token = _TOKEN_RE.match(text, start)
    if token is None:
        return ""
    value = token[0]
    for quote in _OPENING_QUOTE_RE.findall(prefix):
        if prefix.count(quote) % 2:
            value = value.split(quote, 1)[0]
    if end := _VALUE_END_RE.search(value):
        value = value[: end.start()]
    if ("?" in prefix or "&" in prefix) and (end := _QUERY_END_RE.search(value)):
        value = value[: end.start()]
    if prefix.count("{") > prefix.count("}") or prefix.count("[") > prefix.count("]"):
        value = _flow_value(text, start, value)
        if end := _FLOW_ITEM_RE.search(value):
            value = value[: end.start()]
    value = value.rstrip(";,&")
    while value.endswith(")") and value.count("(") < value.count(")"):
        value = value[:-1]
    return value


def _value_at(text: str, start: int, prefix: str, kind: str) -> tuple[int, int, str, bool] | None:
    """(start, end, value, quoted) of the value written at `start`."""
    char = text[start : start + 1]
    if char in ('"', "'"):
        m = _QUOTED_SCALAR_RE.match(text, start)
        if m is None:
            return None
        group = m.lastgroup or "d"
        return m.start(group), m.end(group), m[group], True
    if char in ("[", "{") and kind in ("yaml", "data", "doc"):
        return None  # a collection
    value = _unquoted_value(text, start, prefix)
    if value.startswith(("{{", "${", "[REDACTED")) or (
        kind in ("hcl", "data", "sql") and not value.isdigit()
    ):
        return None  # an expression or a number there is no bare string
    return start, start + len(value), value, False


#: `key`, a separator of any format, then where its value starts.
_ENTRY_RE = re.compile(
    r"(?<![\w.@-])(?P<kq>[\"']?)(?P<key>@?[A-Za-z_][\w.-]{0,80}+)(?P=kq)(?P<bold>\*\*)?"
    r"(?P<gap>[ \t]*)(?P<op>::=|:=|\?=|\+=|=>|=(?!=)|=(?==)|:(?!:))(?:(?<=:)\*\*)?(?P<pad>[ \t]*)"
)
#: A YAML anchor or tag before the value. `!Ref x` and `!vault x` name one elsewhere.
_YAML_PROPERTY_RE = re.compile(r"(?:[&!][\w!./:-]{0,60}[ \t]+){0,2}")
_REFERENCE_TAG_RE = re.compile(r"!(?:Ref|vault|env_var|env|secret|ImportValue|GetAtt|Sub)\b")
_BLOCK_HEAD_RE = re.compile(r"[|>][-+0-9]*[ \t]*(?:#[^\n]*)?\r?\n[ \t]*")
#: Prose is not an entry: a document's `key: value` opens its line and the value ends it.
_DOC_LEAD_RE = re.compile(r"[ \t>*+:.#-]*(?:\d{1,3}\.[ \t]+)?(?:\*\*|__)?")
_LINE_END_RE = re.compile(r"[ \t]*(?:(?:#|-->|//)[^\n]*)?\r?$", re.M)


def _keyed_spans(text: str, kind: str) -> list[tuple[str, int, int]]:
    """Every `key: value` and `key=value` of a data file, wherever it stands on its line."""
    out: list[tuple[str, int, int]] = []
    for m in _ENTRY_RE.finditer(text):
        key = m["key"].lstrip("@")
        if not _data_name(key):
            continue
        prefix = text[_line_start(text, m.start(), 2000) : m.start()]
        start, op = m.end(), m["op"]
        glued = not m["gap"] and not m["pad"]
        if op == ":" and not (m["pad"] or m["kq"] or text[start : start + 1] in "\"'"):
            continue  # `token:abc` is one string, not a key and a value
        if kind in ("yaml", "doc"):
            prop = _YAML_PROPERTY_RE.match(text, start)
            if prop and prop.end() > start:
                if _REFERENCE_TAG_RE.search(prop[0]):
                    continue
                start = prop.end()
            if block := _BLOCK_HEAD_RE.match(text, start):
                start = block.end()
        found = _value_at(text, start, prefix + m["kq"] if not m["kq"] else prefix, kind)
        if found is None:
            continue
        a, b, value, quoted = found
        if kind == "ci" and not (quoted or (op == "=" and glued and prefix.count("'") % 2)):
            continue  # a pipeline script is code: only `'NAME=value'` is data
        if kind == "doc" and not quoted and not (op == "=" and glued):
            if not (_DOC_LEAD_RE.fullmatch(prefix) and _LINE_END_RE.match(text, b)):
                continue
        if not quoted and kind == "doc" and not (
            _json_secret_value_ok(value) or value.isalpha() or value.isdigit()
        ):
            continue
        if _data_secret(key, value, quoted):
            out.append(("CREDENTIAL_ASSIGNMENT", a, b))
    return out


#: `name`/`value` pairs: k8s and ECS env entries, Postman, HAR, CloudFormation, XML `<add>`.
_NAMED_ENTRY_RE = re.compile(
    r"""(?i)\b(?:name|key|ParameterKey)["']?[ \t]*[:=][ \t]*"""
    r"""(?:"(?P<n1>[^"\n]{1,120})"|'(?P<n2>[^'\n]{1,120})'|(?P<n3>[\w./:-]{1,120}+))"""
    r"""(?:[ \t]*,(?:[ \t]*\r?\n)?|[ \t]*\r?\n|[ \t])[ \t]*["']?"""
    r"""(?:value|ParameterValue)["']?[ \t]*[:=][ \t]*"""
)
#: `<password>x</password>`, `<property name="pwd">x</property>`, a plist's `<key>`/`<string>`.
_XML_ENTRY_RE = re.compile(
    r"<(?:(?:property|entry|add|param|setting|string|item|variable)\b[^<>\n]{0,200}?"
    r"\b(?:name|key)=[\"'](?P<attr>[^\"'<>\n]{1,120})[\"'][^<>\n]{0,200}>"
    r"|key>(?P<plist>[^<>\n]{1,120})</key>\s{0,200}<string>"
    r"|(?P<tag>[A-Za-z_][\w.:-]{0,80}+)(?:[ \t][^<>\n]{0,200})?>)"
    r"(?:<!\[CDATA\[)?(?P<value>[^<>\n\]]{1,1024})(?=(?:\]\]>)?</)"
)
#: `requirepass x`, `SetEnv DB_PASSWORD x`, `header_up X-API-Key "x"`, Dockerfile `ENV K v`.
_SPACED_ENTRY_RE = re.compile(
    r"(?m)^[ \t]*+(?:(?:SetEnv|header_up|proxy_set_header|fastcgi_param|ENV)[ \t]+)?"
    r"(?P<key>[A-Za-z_][\w.-]{0,80}+)[ \t]++(?=[^\s=:])"
)
#: HCL `variable "db_password" { default = "x" }`.
_VARIABLE_DEFAULT_RE = re.compile(
    r"""\bvariable[ \t]+"(?P<name>[\w.-]{1,120})"[ \t]*\{[^{}]{0,400}?\bdefault[ \t]*=[ \t]*"""
)
#: SQL: a `(name, value)` row of a settings table, and a column's `DEFAULT`.
_SQL_PAIR_RE = re.compile(r"""'(?P<name>[\w.-]{1,120})'[ \t]*,[ \t]*N?(?=')""")
_SQL_DEFAULT_RE = re.compile(
    r"""(?i)\b(?P<name>[A-Za-z_]\w{0,80})["`\]]?[ \t]+(?:n?varchar|n?char|text|string)"""
    r"""(?:[ \t]*\([ \t]*\d{1,6}[ \t]*\))?(?:[ \t]+(?:NOT[ \t]+)?NULL)?[ \t]+DEFAULT[ \t]+N?(?=')"""
)
#: A `name,value` row of a CSV/TSV file.
_ROW_ENTRY_RE = re.compile(
    r"""(?m)^["']?(?P<key>[A-Za-z_][\w. -]{0,80}?)["']?(?P<sep>[,;\t])(?=[^,;\t\n]*+["']?\r?$)"""
)
#: The cells of an AsciiDoc `|===` table.
_ADOC_CELL_RE = re.compile(r"\|[ \t]*(?P<cell>[^|\n]*?)[ \t]*(?=\||$)")


def _adoc_table_spans(text: str) -> list[tuple[str, int, int]]:
    """Secret columns of an AsciiDoc table, one row per line."""
    out: list[tuple[str, int, int]] = []
    inside, columns, width, pos = False, [], 0, 0
    for line in text.split("\n"):
        row = line.rstrip("\r")
        if row.startswith("|==="):
            inside, columns, width = not inside, [], 0
        elif inside and row.startswith("|"):
            cells = list(_ADOC_CELL_RE.finditer(row))
            if not width:
                width = len(cells)
                columns = [k for k, c in enumerate(cells) if _data_name(c["cell"])]
            elif len(cells) == width:
                for k in columns:
                    value = cells[k]["cell"]
                    if _data_secret("password", value, False):
                        a, b = cells[k].span("cell")
                        out.append(("credential_column", pos + a, pos + b))
        pos += len(line) + 1
    return out


def _named_spans(text: str, kind: str, name: str) -> list[tuple[str, int, int]]:
    """Entries whose name and value are written apart."""
    out: list[tuple[str, int, int]] = []

    def take(key: str, start: int, how: str) -> None:
        key = key.rstrip("/").rpartition("/")[2]
        if not _data_name(key):
            return
        prefix = text[_line_start(text, start, 2000) : start]
        found = _value_at(text, start, prefix, how)
        if found and _data_secret(key, found[2], found[3]):
            out.append(("CREDENTIAL_ASSIGNMENT", found[0], found[1]))

    for m in _NAMED_ENTRY_RE.finditer(text):
        take(m["n1"] or m["n2"] or m["n3"], m.end(), "conf")
    for m in _XML_ENTRY_RE.finditer(text) if "<" in text else ():
        key = m["attr"] or m["plist"] or m["tag"].rpartition(":")[2]
        value = m["value"].strip()
        if _data_name(key) and _data_secret(key, value, False):
            at = m.start("value") + m["value"].index(value)
            out.append(("CREDENTIAL_ASSIGNMENT", at, at + len(value)))
    if kind in ("conf", "docker"):
        for m in _SPACED_ENTRY_RE.finditer(text):
            prefix = text[_line_start(text, m.start(), 200) : m.end()]
            found = _value_at(text, m.end(), prefix, kind)
            if found and _data_name(m["key"]):
                end = _LINE_END_RE.match(text, text.find("\n", found[1]) if False else found[1])
                rest = text[found[1] : found[1] + 8].lstrip("\"';")
                if (end or not rest.strip()) and _data_secret(m["key"], found[2], found[3]):
                    out.append(("CREDENTIAL_ASSIGNMENT", found[0], found[1]))
    if kind == "hcl":
        for m in _VARIABLE_DEFAULT_RE.finditer(text):
            take(m["name"], m.end(), "hcl")
    if kind == "sql":
        for rx in (_SQL_PAIR_RE, _SQL_DEFAULT_RE):
            for m in rx.finditer(text):
                take(m["name"], m.end(), "sql")
    if name.endswith((".csv", ".tsv")):
        for m in _ROW_ENTRY_RE.finditer(text):
            take(m["key"], m.end(), "conf")
    if name.endswith((".adoc", ".asciidoc")):
        out += _adoc_table_spans(text)
    return out


'''

# --- replace the narrower rules
cut('#: A `Procfile` command line', '#: A connection string\'s next `Key=`')
cut('_END_OF_LINE_RE = re.compile', '_NEXT_PAIR_RE = re.compile') if '_END_OF_LINE_RE = re.compile' in s else None
cut("#: A connection string's next `Key=`", '#: An AMQP `routing_key`') if False else None
a=s.index("#: A connection string's next `Key=`") if "#: A connection string's next `Key=`" in s else None
if a is not None:
    b=s.index('#: An AMQP `routing_key`', a); s=s[:a]+s[b:]
cut('#: A secret key inside a YAML flow mapping', 'def _opaque_key(value: str)')
cut('def _data_line_spans(text', '_NAMED = r"(?:password', SHARED)
cut('_KEY_VALUE_ROW_RE = re.compile', '#: Four or more digits')
i=s.index('_COLUMN_DEFAULT_RE = re.compile'); j=s.index('\n)\n',i)+3; s=s[:i]+s[j:]
sub('(name.endswith((".csv", ".tsv")), _KEY_VALUE_ROW_RE, _json_secret_value_ok),\n','')

# config spans
a=s.index('    if kind == "procfile":\n        matches = [')
b=s.index('    add(_DIGIT_PASSWORD_RE)\n', a)
s=s[:a]+'''    if kind == "sql":
        return out + _keyed_spans(text, kind) + _named_spans(text, kind, name) + _copy_spans(text)
    out += _keyed_spans(text, kind)
    if kind == "ci":
        return out
    out += _named_spans(text, kind, name)
    if kind == "procfile":
        add(_FLAG_VALUE_RE, _cli_value_ok)
        return out
'''+s[b:]
a=s.index('    if kind == "yaml":\n        add(_FLOW_VALUE_RE')
b=s.index('\n',s.index('\n',a)+1)+1
s=s[:a]+s[b:]
sub('''#: An AMQP `routing_key`''','''#: A `Procfile` flag and its value: `--password x`, whatever punctuation it holds.
_FLAG_VALUE_RE = re.compile(
    r"(?i)(?<![\\w-])--?[\\w.-]{0,40}?(?:password|passwd|secret|token|api[-_]?key)[ \\t]+(?!-)"
    r"(?P<value>[^\\s\\"'$`]{6,1024})"
)
#: An AMQP `routing_key`''')

# kinds
sub('''    if name == "procfile" or name.startswith("procfile."):''','''    if name == "jenkinsfile" or name.endswith(".jenkinsfile"):
        return "ci"
    if name.endswith((".tf", ".tfvars", ".hcl")):
        return "hcl"
    if name == "procfile" or name.startswith("procfile."):''')
sub('''        ".env" in name
        or name.startswith(("env.", "dot-env"))''','''        ".env" in name
        or name in (".flaskenv", ".dev.vars")
        or name.startswith(("env.", "dot-env"))''')
sub('_DATA_SUFFIXES = (".json", ".toml",','_DATA_SUFFIXES = (".json", ".jsonc", ".json5", ".ipynb", ".plist", ".toml",')

# table key cells, sql columns
sub('def _table_value_ok(key: str, value: str) -> bool:','''def _key_cell(cell: str) -> bool:
    """A table header or row key that names a credential."""
    return _TABLE_KEY_CELL_RE.fullmatch(cell) is not None or _data_name(cell.strip(" \\t\\"'`*_"))


def _table_value_ok(key: str, value: str) -> bool:''')
sub('''    short = 6 if re.search(r"(?i)pass|psk", key) else 16
    return (''','''    word = key.strip(" \\t\\"'`*_").lower()
    short = 16 if word in ("token", "tokens", "key") else 6
    if value.isdigit():
        return len(value) >= 4 and _PASSWORD_NAME_RE.search(word) is not None
    return (''')
sub('''        and _json_secret_value_ok(value)
    )


def _doc_secret_spans''','''        and (_json_secret_value_ok(value) or _PASSWORD_NAME_RE.search(word) is not None)
        and not _ordinary_value(value)
    )


def _doc_secret_spans''')
sub('if _TABLE_KEY_CELL_RE.fullmatch(key) and _table_value_ok(key, value):','if _key_cell(key) and _table_value_ok(key, value):')
sub('if _TABLE_KEY_CELL_RE.fullmatch(head[a:b])]','if _key_cell(head[a:b])]')
sub('if _TABLE_KEY_CELL_RE.fullmatch(lines[i + 1][a:b].strip())','if _key_cell(lines[i + 1][a:b].strip())')
sub('if _SQL_SECRET_COLUMN_RE.search(name)}','if _SQL_SECRET_COLUMN_RE.search(name) or _data_name(name)}')
sub('if _SQL_SECRET_COLUMN_RE.search(n)]','if _SQL_SECRET_COLUMN_RE.search(n) or _data_name(n)]')
sub('if len(cells[k]) >= 6 and cells[k] != "\\\\N":','if cells[k] != "\\\\N" and len(cells[k]) >= (4 if cells[k].isdigit() else 6):')

# global reference filter
sub('''    if _SECRET_REFERENCE_RE.fullmatch(text[start:end].strip("\\"',")):
        return True''','''    value = text[start:end].strip("\\"',")
    if _is_reference(value):
        return True
    key = _KEY_BEFORE_RE.search(text, _line_start(text, start, 120), start)
    if key and _POINTER_NAME_RE.search(key["key"]) and _POINTED_VALUE_RE.fullmatch(value):
        return True  # `passwordFile: /run/x`, `existingSecret: db-auth-v2`''')
sub('''def _is_secret_reference(text''','''_KEY_BEFORE_RE = re.compile(r"(?P<key>[\\w.-]{1,80})[\\"']?[ \\t]*[:=][ \\t]*[\\"']?$")
#: A key that names where a secret is, or which one, and the values such a name takes.
_POINTER_NAME_RE = re.compile(
    r"(?:File|Path|SecretName|SecretRef|PasswordKey|[Ee]xisting[Ss]ecret)$|[_.-](?i:file|path|ref)$"
    r"|(?i:publickeytoken)$"
)
_POINTED_VALUE_RE = re.compile(r"[a-z0-9_.-]++(?:/[a-z0-9_.-]++)*+|[~.]{0,2}/[\\w./-]*+|[0-9a-f]{16}")


def _is_secret_reference(text''')
sub('(?:user|username|login|email|name|file|path|dir|url|uri|host|server|type|id|ref|region"\n    r"|provider','(?:user|username|login|email|name|file|path|dir|url|uri|host|server|type|id|ref|region|arn|kind"\n    r"|endpoint|algorithm|alg|profile|scope|audience|issuer|provider') if False else None
sub('provider|source|target|mode|namespace|version|description|registry|method|realm|image)$','provider|source|target|mode|namespace|version|description|registry|method|realm|image"\n    r"|endpoint|arn|kind|algorithm|profile|scope|audience|issuer)$')
# R7: SQL and env pairs
# R6
sub('''        "api_key.txt",
        "apikey.txt",''','''        "api_key.txt",
        "apikey.txt",
        "api-key.txt",
        "api-keys.txt",
        "api_keys.txt",
        "api-keys.json",
        "api_keys.json",
        "vault-pass",
        "vault-pass.txt",
        ".vault-pass",
        ".vault_pass.txt",
        "vault-password.txt",
        "vault_password.txt",
        ".dev.vars",''')
open(p,'w').write(s)
