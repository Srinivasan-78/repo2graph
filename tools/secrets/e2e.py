import json, os, random, shutil, string, subprocess, sys, uuid, gzip
BASE = "SCRATCH/secrets/e2e"
REPO, OUT = BASE + "/repo", BASE + "/out"
shutil.rmtree(BASE, ignore_errors=True); os.makedirs(REPO)
rng = random.Random(77)
def tail(n=10): 
    while True:
        s = "".join(rng.choices(string.ascii_letters + string.digits, k=n))
        if any(c.isdigit() for c in s) and any(c.isupper() for c in s) and any(c.islower() for c in s): return "Zq7" + s
hx = lambda n: "".join(rng.choices("0123456789abcdef", k=n))
files, secrets, kept = {}, {}, []
def add(item, path, template, value=None):
    value = value or tail()
    assert "@@" in template, item
    files[path] = files.get(path, "") + template.replace("@@", value)
    secrets.setdefault(item, []).append((path, value))
def code(item, path, template, value=None):
    add(item, path, template, value)
# SC
add("SC-1", "sc1/app.yml", "password: @@\n", "Ab1;" + tail())
add("SC-1", "sc1/app.properties", "db.password=@@\n", "K9&m" + tail())
add("SC-1", "sc1/Dockerfile", "FROM x\nENV DB_PASSWORD=@@\n", "Pa(ss)" + tail())
add("SC-1", "sc1/Makefile", "DB_PASSWORD := @@\n", "Ab1)" + tail())
add("SC-1", "sc1/Makefile", "OTHER_PASSWORD += @@\n", "Ab1'" + tail())
add("SC-1", "sc1/README.md", "# Setup\n\n```\nDB_PASSWORD=@@\n```\n", "Ab1;" + tail())
add("SC-1 Procfile", "sc1/Procfile", "web: DB_PASSWORD=@@ node a.js\n", "Ab1&" + tail())
add("SC-1 Procfile", "sc1/Procfile", "worker: API_TOKEN=@@ node w.js\n", "Ab1;" + tail())
add("SC-1 Procfile", "sc1/Procfile", "clock: run --password @@\n", "Ab1'" + tail())
add("SC-1 doc call", "sc1/guide.md", "# A\n\npassword: @@\n", "Winter2031(Summer%s)" % rng.randrange(100, 999))
add("SC-1 doc call", "sc1/guide.rst", "A\n=\n\n::\n\n    password: @@\n", "Autumn2032(Spring%s)" % rng.randrange(100, 999))
add("SC-1 doc call", "sc1/guide.adoc", "= A\n\n----\npassword: @@\n----\n", "Monsoon2033(Frost%s)" % rng.randrange(100, 999))
add("SC-2", "sc2/app.yml", "'password': @@\n", tail() + "!")
add("SC-3", "sc3/run.sh", "curl -u admin:@@ https://x.io\n", "P@ss" + tail())
add("SC-3", "sc3/use.md", "# Use\n\ncurl --user 'elastic:@@' http://localhost:9200\n", "Sup3r@" + tail())
for p, t in [("sc4/app.properties","db.password @@\n"),("sc4/cont.properties","db.password=\\\n  @@\n"),("sc4/httpd.conf","AuthLDAPBindPassword @@\n"),("sc4/Caddyfile","a {\n  header_up X-API-Key @@\n}\n"),("sc4/Caddyfile","basicauth {\n    admin @@\n}\n"),("sc4/Caddyfile","tls {\n  dns cloudflare @@\n}\n"),("sc4/.fetchmailrc",'poll x user "a" password "@@"\n'),("sc4/userlist.txt",'"dbuser" "@@"\n'),("sc4/a.http","Authorization: Basic user @@\n"),("sc4/pgpass.sample","db:5432:app:app:@@\n"),("sc4/.pgpass.sample","db:5432:app:app:@@\n"),("sc4/redis.conf","masterauth @@\n"),("sc4/.yarnrc",'"//r/:_authToken" "@@"\n')]:
    add("SC-4", p, t)
for p, t in [("sc5/env.csv","name,value\nDB_PASSWORD,@@\n"),("sc5/users.csv","user;password\na;@@\n"),("sc5/dump.sql","COPY public.users (id, password) FROM stdin;\n1\t@@\n\\.\n"),("sc5/schema.sql","CREATE TABLE t (api_key text DEFAULT '@@');\n"),("sc5/a.rst","=====  ==================\nUser   Password\n=====  ==================\nadmin  @@\n=====  ==================\n")]:
    add("SC-5", p, t)
for p, t in [("sc6/prometheus.yml","authorization:\n  credentials: @@\n"),("sc6/flow.yml","authorization: {credentials: @@}\n"),("sc6/am.yml",'- routing_key: "@@"\n'),("sc6/machine.xml",'<machineKey validationKey="@@" />\n'),("sc6/trace.har",'{"name": "Cookie", "value": "sessionid=@@"}\n')]:
    add("SC-6", p, t)
add("SC-7", "sc7/app.yml", "credentials:\n  admin: @@\nauth:\n  basic:\n    bob: @@\n")
for n in ["vault_pass.txt","api_key.txt","apikey.txt","tokens.json","apikeys.json","shadow","settings-security.xml",".yarnrc"]:
    add("SC-8", "sc8/" + n, "@@\n")
add("SC-9", "sc9/config.json", '{"password": "@@"}\n', "84729105")
add("SC-9", "sc9/app.yml", 'db_password: "@@"\n', "59301847")
refs = "password: !vault secret/data/app\nother_password: vault:secret/data/app#password\nthird_password: ref+vault://secret/data/app\nfourth_password: sm://proj/db-password\nfifth_secret: projects/p/secrets/db/versions/latest\npasswordFile: ./conf/pw.txt\n"
files["sc10/app.yml"] = refs; kept += [("SC-10", l) for l in refs.splitlines()]
# S1
B = tail
def body(n): return (tail(n))[-n:]
for i, t in enumerate(["p8e-"+body(32), "doo_v1_"+hx(64), "rubygems_"+hx(48), "shpca_"+hx(32), "xkeysib-"+hx(64)+"-"+body(16), "glrt-"+body(22), "A"*0+"sntryu_"+hx(64), "sgp_"+hx(40), body(3)+"8Q~"+body(34), "LTAI"+body(20)]):
    add("S1", "s/s1.js", "function f%d() {\n  return connect(\"@@\"); // vendor\n}\n" % i, t)
# S2
add("S2", "s/S2.kt", 'fun a() = mapOf("password" to "@@")\n')
add("S2", "s/S2.scala", 'object B { val m = Map("access_key" -> "@@") }\n')
add("S2 split", "s/S2b.kt", 'fun b() = mapOf(\n  "password" to\n  "@@"\n)\n')
add("S2 split", "s/S2c.kt", 'fun c() = mapOf(\n  "password"\n  to "@@"\n)\n')
add("S2", "s/S2d.kt", 'fun d() {\n  password to "@@"\n}\n')
# S3
add("S3", "s/s3.js", 'function t(cfg) {\n  assert(cfg.client_secret == "@@");\n  setPassword("@@");\n}\n', str(uuid.UUID(int=rng.getrandbits(128), version=4)))
# S4
add("S4", "s/s4.rb", 'config.password "@@"\nconfig.api_key "@@"\nset_password "admin" "@@"\nlogin "admin", "@@"\n')
add("S4", "s/s4.lua", 'client:set_password "@@"\n')
add("S4", "s/s4.ps1", 'Set-ApiKey -Value "@@"\n')
add("S4 camel-shaped", "s/s4b.rb", 'config.password "@@"\n', "xlTrKqrXzWdIz5")
add("S4 camel-shaped", "s/s4c.lua", 'client:set_password "@@"\n', "pQzXvKrtWqBnHj7")
# S5
for p, t in [("s/s5.rs",'fn a() { let password = r#"@@"#; }\n'),("s/s5.py",'def a():\n    password = """@@"""\n    return password\n'),("s/S5.cs",'class A { string P() { var password = """@@"""; return password; } }\n'),("s/S5.java",'class S5 { String password = """@@"""; }\n'),("s/s5.kt",'val password = """@@""".trimIndent()\n'),("s/s5.swift",'let password = #"@@"#\n'),("s/s5.c",'const char *password = u8"@@";\n'),("s/s5.cpp",'auto password = L"@@";\n'),("s/s5.sql","SET @password = N'@@';\n"),("s/s5.rb",'password = %q(@@)\n'),("s/s5b.rb",'password = <<~S\n  @@\nS\n'),("s/s5.ps1",'$password = @"\n@@\n"@\n')]:
    if p == "s/s5.sql":
        v = tail(); files[p] = "SET @password = N'" + v + "';\n"; secrets.setdefault("S5", []).append((p, v))
    elif p == "s/s5.ps1":
        v = tail(); files[p] = '$password = @"\n' + v + '\n"@\n'; secrets.setdefault("S5", []).append((p, v))
    else: add("S5", p, t)
# S6
add("S6", "s/s6.rb", 'assert_equal "@@", cfg.password\ncfg.password shouldBe "@@"\ncase password when "@@"\n  1\nend\n')
add("S6", "s/s6.sh", '[ "$PASSWORD" = "@@" ]\ntest "$SECRET" != "@@"\n[ "@@" = "$PASSWORD" ]\n')
add("S6", "s/s6.ps1", '$password -ne "@@"\n')
# S7
for p, t in [("s/S7.java",'class S7 {\n  @Value("@@")\n  private String password;\n}\n'),("s/S7.kt",'class S7k {\n  @Value("@@")\n  lateinit var secret: String\n}\n'),("s/S7.cs",'class S7c {\n  [DefaultValue("@@")]\n  public string Password { get; set; }\n}\n'),("s/S7.php","<?php\nclass S7p {\n  #[DefaultValue('@@')]\n  public string $password;\n}\n"),("s/S7b.java",'class S7b {\n  @Column(name = "p", defaultValue = "@@")\n  String password;\n}\n'),("s/s7.js",'program.option("--password <p>", "desc", "@@");\n'),("s/s7.sql","CREATE TABLE u (password VARCHAR(64) DEFAULT '@@');\n"),("s/s7.py","password = Column(String, server_default='@@')\n")]:
    add("S7", p, t)
# S8
for p, t in [("s/S8.java",'class S8 {\n  String getPassword() {\n    return "@@";\n  }\n}\n'),("s/s8.rb",'def password\n  "@@"\nend\n'),("s/s8.swift",'var password: String {\n  "@@"\n}\n'),("s/s8.lua",'local function get_password()\n  return "@@"\nend\n'),("s/s8.rs",'fn api_key() -> String {\n    "@@".to_string()\n}\n'),("s/s8.go",'package s\n\nfunc Password() string {\n\treturn "@@"\n}\n'),("s/s8b.kt",'fun password() =\n  "@@"\n')]:
    add("S8", p, t)
# S9
for n in ["aes_key","crypto_key","storage_key","subscription_key","passcode","mnemonic","seed_phrase","pin_code","otp_seed"]:
    add("S9", "s/s9.py", n + ' = "@@"\n')
for n in ["passphrase","db_pass","dbPass","smtp_pass","adminPass","psk","salt","pepper","account_key"]:
    add("S9", "s/s9b.py", "def f_%s(x):\n    x.set_%s(\"@@\")\n" % (n, n))
o1 = 'tokenize = "whitespace_tokenizer_v2"\ntokenized = "word_level_v2x"\n'
o2 = "api_key = settings.API_KEY_V2\npassword = config.db.password2\npassword = form.password1.data\nsecret = Config.SECRET_V2\n"
files["s/o.py"] = o1 + o2
kept += [("O1", l) for l in o1.splitlines()] + [("O2", l) for l in o2.splitlines()]
files["flow/app.yml"] = "a: {requests: {tokens: 100000}}\n"; kept.append(("flow", "a: {requests: {tokens: 100000}}"))
add("flow", "flow/sec.yml", "tls: {secret: @@}\nb: {c: {password: @@}}\n")
for p, t in files.items():
    f = os.path.join(REPO, p); os.makedirs(os.path.dirname(f), exist_ok=True); open(f, "w").write(t)
# run
R = sys.argv[1]
env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
def run(*a):
    p = subprocess.run([R, *a], capture_output=True, text=True, env=env, timeout=600)
    return p.returncode, p.stdout + p.stderr
rc, log = run("build", REPO, "-o", OUT)
print("build rc", rc); print(log[-600:])
def leaked(blob, v): return v in blob or v[-9:] in blob if len(v) > 9 else v in blob
allv = [(i, p, v) for i, l in secrets.items() for p, v in l]
bad = set(); nfiles = 0; corpus = ""
for root, _, names in os.walk(OUT):
    for n in names:
        b = open(os.path.join(root, n), "rb").read()
        if b[:2] == b"\x1f\x8b": b = gzip.decompress(b)
        t = b.decode("utf-8", "replace"); nfiles += 1; corpus += t
        for i, p, v in allv:
            if leaked(t, v): bad.add((i, p, v, n))
print("output files searched", nfiles, "values", len(allv), "items", len(secrets))
for x in sorted(bad): print("LEAK-FILE", x)
chunks = [json.loads(l) for l in open(OUT + "/agent/chunks.jsonl")]
paths = {c.get("path") for c in chunks}
print("files", len(files), "with chunks", len(paths & set(files)), "not indexed:", sorted(set(files) - paths))
served = {"rag": [], "query": []}
for cmd in served:
    queries = ["password secret token api_key credentials connect"] + [p for p in sorted(paths) if p in files]
    for q in queries:
        extra = ["-k", "300" if q.startswith("password ") else "8", "--budget", "0"]
        rc, out = run(cmd, "-o", OUT, *extra, q)
        if rc: print(cmd, "rc", rc, q, out[-300:])
        served[cmd].append(out)
    blob = "\n".join(served[cmd])
    hits = [(i, p, v) for i, p, v in allv if leaked(blob, v)]
    seen = {p for p in paths if p in files and p in blob}
    print(cmd, "queries", len(queries), "chars", len(blob), "indexed files cited", len(seen), "/", len(paths & set(files)), "leaks", hits)
    for item, line in kept:
        if line not in blob: print(cmd, "NOT-VISIBLE", item, line)
