import time, re
from repo2graph import security as S
units = {
 "_PAIR_RE":['"a" ', '"a"   ', "'password' => "], "_BARE_PAIR_RE":[" to ", "(   ", "{a to ", ",a "], "_PARENLESS_RE":["a.", "a  ", 'a "x" ',"password ", "a::"], "_ONE_LINE_DEF_RE":["def a; ", "def    "],
 "_COMPARE_RE":["a.", "a -eq ", "a) ) "], "_SHELL_TEST_RE":["[ $a ", "test $a   "], "_REVERSED_TEST_RE":['[ "abcdefg" ', "[   "], "_ASSERT_EQUAL_RE":['assert_equal "abcdefg" '], "_CASE_WHEN_RE":["case a ", "case    ", "case a\n"],
 "_ANNOTATION_RE":["@a(", "@a(x)\n", "@a(x) ", "[a(\n","@a()\n@"], "_DEFAULT_ARGUMENT_RE":["default ","default = "], "_COMMANDER_RE":['.option("a",   ', '.option("a","b",\n'], "_DEFAULTED_LITERAL_RE":[],
 "_BODY_LITERAL_RE":["   ", '"abcdefgh"\n', 'return "abcdefgh" \n'], "_GETTER_HEAD_RE":["def a ", "a(", "a() ", "a() : ", "a() b", "var a:", "password() "], "_HEREDOC_RE":["a=", "a = <<", 'a=@"\n', "a: '''\n"],
 "_EXTRA_ASSIGNED_RE":["passcode ", "aes_key:      "], "_EXTRA_CALL_RE":["set_psk("], "_DECORATED_LITERAL_RE":['r#"', '%q(', '"""', "u8\"", "%( "],
 "_DATA_LINE_RE":["a=b ", "password", "- ", "# ", "a.b=", "password  ", "export a=1 ", "password=a;", "password: !a "], "_END_OF_LINE_RE":[" "], "_NEXT_PAIR_RE":[";a ", ";a"],
 "_DIRECTIVE_RE":["password ", " pass ", "a/password x "], "_CONTINUED_RE":["password\\\n", "password ", "apikey=\\\n "], "_CADDY_RE":["basicauth {", "basicauth a\n", "basicauth {\n"], "_USERLIST_RE":['"a" '], "_PGPASS_RE":["a:1:", "a:*:b:c:"],
 "_HTTP_BASIC_RE":["authorization: basic "], "_KEY_VALUE_ROW_RE":["password", "password,abc"], "_DIGIT_PASSWORD_RE":["password ", "password:{ ", 'password" , "value" : 1234 '], "_MACHINE_KEY_RE":["validationKey='"], "_HAR_COOKIE_RE":['"name":"Cookie"   ', '"name":"Cookie", '],
 "_COLUMN_DEFAULT_RE":["password ", "password text ", "a_password varchar(1) NULL "], "_COPY_RE":["COPY a ", "COPY t (a,"], "_RST_BORDER_RE":["= ", "== ="], "_CREDENTIAL_PARENT_RE":["auth:\n  ", "credentials:\n", "secrets: #\n"], "_CHILD_RE":["a: "],
 "_NEVER_SECRET_KEY_RE":["tokenization.","tokenizer"], "_OPAQUE_KEY_RE":["a1"], "_QUOTED_ROUTING_KEY_RE":["routing_key: "], "_FLOW_VALUE_RE":["{password", "{a.","{ password: aaaaaa", "{password:     "], "_SECRET_REFERENCE_RE":["vault:a/", "a/"], "_SHORT_REFERENCE_RE":["a.", "a1."],
}
def cpu(f):
    a=time.process_time(); f(); return time.process_time()-a
for name,us in units.items():
    rx=getattr(S,name)
    for u in us:
        N=20000
        def run(k):
            t=u*(k//len(u))
            if name in("_NEVER_SECRET_KEY_RE",): rx.search(t)
            elif name in ("_SECRET_REFERENCE_RE","_SHORT_REFERENCE_RE","_OPAQUE_KEY_RE","_CHILD_RE","_RST_BORDER_RE"): rx.fullmatch(t)
            else:
                for _ in rx.finditer(t): pass
        a=cpu(lambda:run(N)); b=cpu(lambda:run(4*N))
        if b>0.3 or (b>0.05 and b>6*a): print("RX",name,repr(u),round(a,3),round(b,3))
# whole pipeline per path kind
paths=["a.py","a.yml","a.conf","a.md","a.sql","Dockerfile","Makefile","a.csv","a.har","a.xml","Caddyfile","pgpass","a.http","userlist.txt","a.rst"]
allunits=sorted({u for us in units.values() for u in us}|{"password:\n","=====  =====\n","COPY t (password) FROM stdin;\n","credentials:\n  a: b\n"," credentials:\n","default ","password DEFAULT 'abcdef' ",'"password" -> "Zq7Kd9fLm2" ','def password\n  "Zq7Kd9fLm2"\n','r#"Zq7Kd9fLm2"# ','@Value("Zq7Kd9fLm2")\nString password;\n','password: !vault x\n','{password: Zq7Kd9fLm2, ','password default "Zq7Kd9fLm2" '})
worst=[]
for u in allunits:
    for p in paths:
        def run(k): S.scan_content_secrets(u*(k//len(u)),p)
        a=cpu(lambda:run(8000))
        if a>0.15 or p in("a.py","a.yml"):
            b=cpu(lambda:run(32000))
            if b>6*a and b>0.5 or b>4: worst.append((round(b,2),round(a,2),p,u))
for w in sorted(worst,reverse=True)[:30]: print("ALL",w)
print("done")
