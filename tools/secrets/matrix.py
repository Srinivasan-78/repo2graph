import random, string, uuid
from repo2graph.security import redact_content
random.seed(5)
def rnd(n, ab=string.ascii_letters+string.digits):
    while True:
        s=''.join(random.choice(ab) for _ in range(n))
        if n<6 or (any(c.isdigit() for c in s) and any(c.isupper() for c in s) and any(c.islower() for c in s)): return s
hx=lambda n:''.join(random.choice('0123456789abcdef') for _ in range(n))
up=lambda n:''.join(random.choice(string.ascii_uppercase+string.digits) for _ in range(n))
low=lambda n:''.join(random.choice(string.ascii_lowercase+string.digits) for _ in range(n))
res={}
def check(tag, path, tmpl, val, gone=None):
    text=tmpl.replace('@',val) if '@@' not in tmpl else tmpl.replace('@@',val)
    out,_=redact_content(text,path=path)
    leak = (gone or val) in out
    res.setdefault(tag,[0,[]]); res[tag][0]+=1
    if leak: res[tag][1].append((path,tmpl,val,out))
def keep(tag,path,text):
    out,_=redact_content(text,path=path)
    res.setdefault(tag,[0,[]]); res[tag][0]+=1
    if out!=text: res[tag][1].append((path,text,'',out))
TAIL="Zq7wLm2x"
vals=["Winter2024;Summer99","Ab1;Winter2024","Pa(ss)w0rd123","K9&mQ2vL8pRt","Winter2024(Summer99)","Ab1&"+TAIL,"Ab1'"+TAIL,'Ab1"'+TAIL,"Ab1)"+TAIL]
P=[("app.yml","password: X\n"),("x.env","DB_PASSWORD=X\n"),(".env.sample","DB_PASSWORD=X\n"),("app.properties","db.password=X\n"),("a.ini","password = X\n"),("my.cnf","password=X\n"),
("Dockerfile","ENV DB_PASSWORD=X\n"),("Dockerfile","ARG DB_PASSWORD=X\n"),("Makefile","DB_PASSWORD=X\n"),("Makefile","DB_PASSWORD ?= X\n"),("x.mk","DB_PASSWORD += X\n"),("app.service","Environment=DB_PASSWORD=X\n"),(".npmrc","_password=X\n"),
("README.md","```\nDB_PASSWORD=X\n```\n"),("a.rst","::\n\n    password: X\n"),("a.adoc","----\npassword=X\n----\n"),("docker-compose.yml","    - POSTGRES_PASSWORD=X\n"),(".github/workflows/ci.yml","      DB_PASSWORD: X\n"),("Procfile","web: DB_PASSWORD=X node a.js\n")]
for v in vals:
    for p,t in P: check("SC1",p,t.replace('X','@@'),v, v[-6:]); check("SC1",p,t.replace('X','@@'),v, v[:4])
for k in ["'password'",'"db-password"','"api_key"']:
    for v in ["Winter2024!",rnd(12)]:
        for p in ["app.yml","a.md"]: check("SC2",p,k+": @\n",v)
for p in ["x.sh","a.md"]:
    for t in ["curl -u admin:@ https://x\n","curl --user 'admin:@' https://x\n",'curl -u "elastic:@" https://x\n',"wget --user admin:@ x\n"]:
        for v in ["P@ssw0rd123","Welcome@4029","Sup3r@Secret1","Ab#1cdefgh","Ab!1cdefgh"]: check("SC3",p,t,v, v[-6:])
v=rnd(16)
SC4=[("a.properties","db.password @\n"),("a.properties","db.password=\\\n    @\n"),("httpd.conf","AuthLDAPBindPassword @\n"),("Caddyfile","    header_up X-API-Key @\n"),("Caddyfile","basicauth {\n  admin @\n}\n"),("Caddyfile","dns cloudflare @\n"),
(".yarnrc",'"//r/:_authToken" "@"\n'),(".yarnrc",'_password "@"\n'),(".fetchmailrc",'poll x user "a" password "@"\n'),(".fetchmailrc",'    password "@"\n'),("redis.conf","masterauth @\n"),("redis.conf","requirepass @\n"),("userlist.txt",'"user" "@"\n'),("a.http","Authorization: Basic user @\n"),("a.rest","Authorization: Basic user @\n"),
("nginx.conf",'map $http_x_api_key $ok {\n  "@" 1;\n}\n'),("nginx.conf",'secure_link_md5 "$uri @";\n'),("Dockerfile","RUN useradd -p @ bob\n"),("pgpass.sample","h:5432:db:u:@\n"),(".pgpass.sample","h:5432:db:u:@\n")]
for p,t in SC4: check("SC4 "+p+" "+t.split()[0],p,t,v)
for p,t in [("a.csv","key,value\nDB_PASSWORD,@\n"),("a.csv","id;user;password\n1;bob;@\n"),("a.tsv","name\tpassword\nbob\t@\n"),("d.sql","COPY public.t (id, password) FROM stdin;\n1\t@\n\\.\n"),("d.sql","CREATE TABLE t (\n  api_key text DEFAULT '@'\n);\n"),
 ("d.sql","ALTER TABLE t ALTER COLUMN password SET DEFAULT '@';\n"),("d.sql","password VARCHAR(64) NOT NULL DEFAULT '@',\n"),("a.rst","=====  ================\nuser   password\n=====  ================\nbob    @\n=====  ================\n"),("a.md","| user | password |\n|---|---|\n| bob | @ |\n")]:
    check("SC5 "+p+" "+t[:12],p,t,v)
for p,t in [("app.yml","credentials: @\n"),("p.yml","authorization:\n  credentials: @\n"),("p.yml",'authorization: {credentials: @}\n'),("p.yml",'credentials: "@"\n'),("a.yml","routing_key: @\n"),("a.yml",'routing_key: "@"\n'),("web.config",'<machineKey validationKey="@" />\n'),("web.config",'<machineKey decryptionKey="@" />\n'),("x.har",'{"name":"Cookie","value":"sessionid=@"}\n'),("x.har",'{"name": "Set-Cookie", "value": "a=1; sessionid=@"}\n'),("x.har",'{\n "name": "Cookie",\n "value": "sessionid=@"\n}\n')]:
    check("SC6 "+t[:14],p,t,v)
for t in ["credentials:\n  admin: @\n","auth:\n  basic:\n    admin: @\n","secrets:\n database: @\n","basic_auth:\n  admin: '@'\n",'basicAuth:\n  - admin: "@"\n',"credentials:\n  # c\n\n  admin: @\n"]:
    for x in [v,"Winter2024!"]: check("SC7","a.yml",t,x)
from repo2graph import security as S
import inspect


for n in ["vault_pass.txt","api_key.txt","apikey.txt","tokens.json","apikeys.json","shadow","settings-security.xml",".yarnrc"]:
    res.setdefault("SC8",[0,[]]); res["SC8"][0]+=1
    if not S._is_secret_path(n): res["SC8"][1].append((n,'','',''))
for t,x in [('"password": "@"\n',"84729105"),('password = "@"\n',"84729105")]:
    for p in ["a.json","config.toml","a.yml"]: check("SC9 digits",p,t,x)
for p,t in [("a.yml","password: !vault secret/data/app\n"),("a.yml","password: vault:secret/data/app#password\n"),("a.yml","password: ref+vault://secret/data/app#password\n"),("a.yml","password: sm://proj/db-password\n"),("a.yml","password: projects/p/secrets/db/versions/latest\n"),("a.yml","passwordFile: ./conf/pw.txt\n"),("Makefile","SECRETS_DIR := ./deploy/secrets-v2\n"),("a.txt","passwd=1:4.13+dfsg1-4\n"),("settings.json",'"editor.semanticTokenColors": "monokai-v2"\n'),("a.yml","editor.semanticTokenColors: monokai-v2\n"),
  ("a.yml",'password: "vault:secret/data/app#password"\n'),("a.yml",'password: "ref+vault://s/a#p"\n'),("a.env","DB_PASSWORD=sm://proj/db-password\n"),("a.yml","password: ${DB_PASSWORD}\n"),("a.yml","password: %env(DB_PASSWORD)%\n")]:
    keep("SC10",p,t)
# S1
B=lambda n:rnd(n)
toks={"p8e":"p8e-"+B(32),"pat":"pat"+B(14)+"."+hx(64),"LTAI":"LTAI"+B(20),"AKCp":"AKCp"+B(69),"cmVmd":"cmVmd"+B(59),"ABSK":"ABSK"+B(120),"bedrock":"bedrock-api-key-YmVkcm9jay5hbWF6b25hd3MuY29t"+B(40),"azure":B(3)+"8Q~"+B(34),"CLOJARS":"CLOJARS_"+low(60),"v1.0":"v1.0-"+hx(24)+"-"+hx(146),"dapi":"dapi"+hx(32),"doo":"doo_v1_"+hx(64),"dor":"dor_v1_"+hx(64),"duffel":"duffel_live_"+B(43),"duffel_t":"duffel_test_"+B(43),"dt0c01":"dt0c01."+up(24)+"."+up(64),"EZAK":"EZAK"+B(54),"EZTK":"EZTK"+B(54),"EAAM":"EAAM"+B(120),"FLW":"FLWSECK-"+hx(32)+"-X","FLWT":"FLWSECK_TEST-"+hx(12),"fo1":"fo1_"+B(43),"fio":"fio-u-"+B(64),"GR":"GR1348941"+B(20),"gitlabs":"_gitlab_session="+low(32),"eyJrIjoi":"eyJrIjoi"+B(70),"pat.":"pat."+B(22)+"."+B(24)+"."+B(20),"HRKU":"HRKU-AA"+B(58),"api_org":"api_org_"+''.join(random.choice(string.ascii_letters) for _ in range(34)),"ico":"ico-"+B(32),"oy2":"oy2"+low(43),"sha256~":"sha256~"+B(43),"pscale":"pscale_tkn_"+B(40),"pnu":"pnu_"+B(36),"rdme":"rdme_"+low(70),"rubygems":"rubygems_"+hx(48),"tkus":"tk-us-"+B(48),"xkeysib":"xkeysib-"+hx(64)+"-"+B(16),"sntryu":"sntryu_"+hx(64),"smaat":"sm_aat_"+B(16),"smpat":"sm_pat_"+B(16),"shippo":"shippo_live_"+hx(40),"shpca":"shpca_"+hx(32),"shppa":"shppa_"+hx(32),"xoxe":"xoxe-1-"+B(146),"xoxo":"xoxo-1234567-"+B(12),"SK":"SK"+hx(32),"sgp":"sgp_"+hx(40),"mmk":B(6)+"_"+B(29)+"_mmk","AQVN":"AQVN"+B(36),"sqp":"sqp_"+hx(40),"squ":"squ_"+hx(40),"tskey":"tskey-auth-"+B(12)+"-"+B(32),"key-":"key-"+hx(32),"us":hx(32)+"-us12","A3":"A3-"+up(6)+"-"+up(11)+"-"+up(5)+"-"+up(5)+"-"+up(5),"sc":"sc_"+low(10)+"."+low(5)+".acc_"+low(16)+"."+low(60),"4b1d":"4b1d"+B(38),"API":"API-"+up(26)}
for k in ["cbt-1_","dt-","ffct-","ft-","imt-","agent-","oas-","ptt-","rt-","soat-"]: toks["gl"+k]="gl"+k+B(22)
for name,t in toks.items():
    for tm in ['x = "@"\n','f("@")\n','// @\n','@\n','["@"]\n','# see @.\n']:
        check("S1 "+name,"a.js",tm,t)
S2=['mapOf("password" to "@")','mutableMapOf("api_key" to "@")','Map("password" -> "@")','Map("access_key" -> "@")','Map("private_key" -> "@")','Map("pwd" -> "@")','Map("signing_key" -> "@")','Map("encryption_key" -> "@")','Map("credential" -> "@")','password to "@"','mapOf(\n  "user" to "bob",\n  "password" to "@"\n)','mapOf("password"  to  "@")','mapOf("password" to\n "@")']
for t in S2: check("S2","a.kt",t+"\n",rnd(14))
S3=['assert cfg.client_secret == "@"','expect(cfg.clientSecret === "@")','cfg.password.equals("@")','assertEquals("@", cfg.password)','expect(cfg.password).toBe("@")','XCTAssertEqual(cfg.password, "@")','EXPECT_EQ(cfg.password, "@");','("password", "@")','[["password", "@"]]','x = cfg.password.orElse("@")','password = ok ? cfg.pw : "@"','setPassword("@")','SetApiKey("@");','client.SetApiKey("@")','client_secret = "@"','{"client_secret": "@"}','password: "@"']
for t in S3:
    for _ in range(5): check("S3 "+t,"a.js",t+"\n",str(uuid.UUID(int=random.getrandbits(128),version=4)))
S4=['config.password "@"','config.api_key "@"','secret_key_base "@"','set_password "@"','client:set_password "@"','set_password "admin" "@"','login "admin", "@"','Set-Password "@"','Set-ApiKey -Value "@"','  password "@"','set :password, "@"',"config.password '@'"]
for t in S4:
    for p in ["a.rb","a.lua","a.sh","a.ps1"]: check("S4 "+t,p,t+"\n",rnd(14))
S5=[('a.rs','let password = r#"@"#;'),('a.py','password = """@"""'),('a.py',"password = '''@'''"),('a.cs','var password = """@""";'),('A.java','String password = """@""";'),('a.kt','val password = """@""".trimIndent()'),('a.swift','let password = #"@"#'),('a.c','const char *password = u8"@";'),('a.cpp','auto password = L"@";'),('a.sql',"SET @password = N'@@';"),('a.sql',"password = N'@'"),('a.rb','password = %q(@)'),('a.rb','password = %(@)'),('a.rb','password = <<~S\n  @\nS'),('a.ps1','$password = @"\n@@\n"@'),('a.py','password = """\n@\n"""'),('a.php',"$password = <<<EOT\n@\nEOT;")]
for p,t in S5:
    if '@@' in t: pass
    x=rnd(14)
    if p=='a.sql' and 'SET' in t: t="SET @password = N'VAL';"; text=t.replace('VAL',x)
    elif p=='a.ps1': text='$password = @"\n'+x+'\n"@\n'
    else: text=t.replace('@',x)
    out,_=redact_content(text,path=p); res.setdefault("S5 "+p+" "+t[:20],[0,[]]); res["S5 "+p+" "+t[:20]][0]+=1
    if x in out: res["S5 "+p+" "+t[:20]][1].append((p,text,x,out))
S6=['assert_equal "@", cfg.password','cfg.password shouldBe "@"','[ "$PASSWORD" = "@" ]','[ "$PASSWORD" != "@" ]','[[ $PASSWORD == "@" ]]','test "$SECRET" = "@"','$password -ne "@"','$password -eq "@"','case password when "@"','case password\nwhen "@"','[ "@" = "$PASSWORD" ]','refute_equal "@", cfg.password','cfg.password should be ("@")']
for t in S6:
    for p in ["a.rb","a.sh"]: check("S6 "+t,p,t+"\n",rnd(14))
S7=[('A.java','@Value("@")\nprivate String password;'),('A.kt','@Value("@")\nlateinit var secret: String'),('a.js','@Value("@")\npassword;'),('a.cs','[DefaultValue("@")]\npublic string Password { get; set; }'),('a.php',"#[DefaultValue('@')]\npublic string $password;"),('A.java','@Column(name = "p", defaultValue = "@")\nString password;'),('a.js','program.option("--password <p>", "desc", "@")'),('a.sql',"password VARCHAR(64) DEFAULT '@'"),('a.sql',"ALTER TABLE u ALTER password SET DEFAULT '@';"),('a.py',"password = Column(String, server_default='@')"),('a.py',"password = Column(String, server_default=text('@'))"),('A.java','@Value("@") private String password;')]
for p,t in S7:
    x=rnd(14); text=t.replace('("@"',f'("{x}"').replace("'@'",f"'{x}'").replace('"@"',f'"{x}"')
    out,_=redact_content(text,path=p); k="S7 "+p+" "+t[:30]; res.setdefault(k,[0,[]]); res[k][0]+=1
    if x in out: res[k][1].append((p,text,x,out))
S8=[('A.java','String getPassword() {\n  return "@";\n}'),('a.rb','def password\n  "@"\nend'),('a.swift','var password: String {\n  "@"\n}'),('a.swift','var password: String {\n  return "@"\n}'),('a.lua','function M.password()\n  return "@"\nend'),('a.lua','local function get_password()\n  return "@"\nend'),('a.rs','fn api_key() -> String {\n  "@".to_string()\n}'),('a.go','func Password() string {\n  return "@"\n}'),('a.py','def password(self):\n    return "@"'),('a.js','get password() {\n  return "@";\n}'),('a.kt','fun getPassword(): String {\n  return "@"\n}'),('a.kt','fun password() =\n  "@"')]
for p,t in S8: check("S8 "+p+" "+t[:20],p,t+"\n",rnd(14))
for n in ["aes_key","crypto_key","storage_key","subscription_key","passcode","mnemonic","seed_phrase","pin_code","otp_seed"]:
    for p,t in [("a.py",n+' = "@"'),("a.js",'{"'+n+'": "@"}'),("a.js",'f({'+n+': "@"})'),("a.js",'set_'+n+'("@")')]:
        check("S9 "+n,p,t+"\n",rnd(16))
for n in ["passphrase","db_pass","dbPass","smtp_pass","adminPass","psk","salt","pepper","account_key"]:
    for t in ['set_'+n+'("@")','set'+n[0].upper()+n[1:]+'("@")','x.set_'+n+'("@")']:
        check("S9call "+n,"a.py",t+"\n",rnd(16))
for t in ['tokenize = "whitespace_tokenizer_v2"','tokenized = "word_level_v2x"','tokenization_mode = "wordpiece_v2x"','Tokenize: "simple_split_v2"']:
    keep("O1","a.py",t+"\n")
for t in ['api_key = settings.API_KEY_V2','password = config.db.password2','password = form.password1.data','secret = Config.SECRET_V2;','password: user.password2,']:
    for p in ["a.py","a.js"]: keep("O2",p,t+"\n")
for k,(n,l) in res.items():
    if l: print(k, f"{len(l)}/{n}", "|", repr(l[0][0]), repr(l[0][1])[:100], repr(l[0][3])[:160])
import re
groups={}
for k,(n,l) in res.items():
    g=k.split()[0]; a=groups.setdefault(g,[0,0]); a[0]+=n; a[1]+=len(l)
print(groups)
import os, collections
if os.environ.get("SHOW"):
    c=collections.defaultdict(set)
    for p,t,v,o in res["SC1"][1]: c[(p,t)].add((v,o.strip()[-70:]))
    for k,s in c.items(): print(k,len(s),sorted(s)[:3])
    for k,(n,l) in res.items():
        if k.startswith(os.environ["SHOW"]):
            for x in l: print(repr(x[1]),repr(x[3]))
