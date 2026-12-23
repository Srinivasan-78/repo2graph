import sys
sys.path.insert(0,"/home/user/wt/rev-sec")
from repo2graph import security as s
for p,t in [(".env.example","password=!Qz7a3kmK9v\n"),(".env.example","password=:Qz7a3kmK9v\n"),(".env.example","password=$Qz7a3kmK9v\n"),(".env.example","password=Qz7a3k`mK9v\n"),("app.yaml","password: Qz7a3k<mK9v\n"),("app.yaml","password: aBcDeFgHiJkLmN\n"),("a.ini","password: aBcDeFgHiJkLmN\n"),("Makefile","DB_PASS := Qz7a3kmK9v\n"),(".flaskenv","SECRET_KEY=Qz7a3k;mK9v\n")]:
    ms=list(s.UNQUOTED_SECRET_RE.finditer(t))
    print(repr(t),s._file_kind(p),[(m['key'],m['value']) for m in ms], s._unquoted_spans(t,ms), [ (m['value']) for m in s._DATA_LINE_RE.finditer(t)], s.redact_content(t,path=p)[0].strip())
    for m in ms:
        v=m['value']
        print("    points",s._points_elsewhere(t,m,v),"code_shaped",bool(s._CODE_SHAPED_VALUE_RE.fullmatch(v)),"codearg",s._is_code_argument(t,m,v),"else",s._names_something_else(m,v),"ref",bool(s._REFERENCE_OR_HEX_RE.match(v)),"fs",s._fstring_field_or_slice(t,m,v),"ns",s._unquoted_not_secret(t,m,v),"ph",bool(s._JSON_PLACEHOLDER_RE.match(v)))
