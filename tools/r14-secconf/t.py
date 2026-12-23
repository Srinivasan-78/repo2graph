import sys
sys.path.insert(0,"/home/user/wt/rev-sec")
from repo2graph.security import redact_content
H,T="Qz7a","mK9v"
def t(path,text):
    o,n=redact_content(text.replace("V!",H+"3k"+T).replace("«",H).replace("»",T),path=path)
    leak=H in o or T in o or "83171234" in o
    print("LEAK" if leak else "ok  ", path, repr(o))
for s in ["password: « <»","password: «<»","password=!«»","password=:«»","password==«»","password=$«»","password=«`»","password: «;x=»","password: aBcDeFgHiJkLmN","password=aBcDeFgHiJkLmN","password: correcthorsebattery","DB_PASSWORD=correcthorsebattery","password: «.»","password: «<x>»", "password: «$»","password: $«»"]:
    path = ".env.example" if "=" in s.split(":")[0] else "app.yaml"
    t(path,s+"\n")
print("make")
for k in ["password","DB_PASS","smtp_pass","JWT_KEY","private_key","DB_PASSWORD","API_KEY","SECRET_KEY","salt"]:
    for op in ["=",":=","?=","+=","::="]:
        o,_=redact_content(f"{k} {op} {H}3k{T}\n",path="Makefile")
        if H in o: print("  LEAK",k,op)
print("cut in non-line-start")
t("r.http","@password = «;»\n"); t("app.yaml","db: {user: bob, password: «&»}\n"); t("app.yaml","db: {user: bob, password: «'»}\n"); t("postgresql.conf","primary_conninfo = 'host=a password=«;» port=1'\n")
t("Jenkinsfile","withEnv(['PASSWORD=«;»']) {}\n"); t("notes.md","Run `PASSWORD=«(»` first.\n"); t("notes.md","run: PASSWORD=«&» ./x\n"); t("docker-compose.yml",'command: server --x PASSWORD=«;»\n'); t("Dockerfile","FROM x\nRUN echo hi && PASSWORD=«(» make\n")
t("app.yaml",'env:\n  - "PASSWORD=«;»"\n'); t("docker-compose.yml",'environment:\n  - "DB_PASSWORD=«;»"\n'); t("docker-compose.yml",'environment:\n  - DB_PASSWORD=«;»\n')
print("quote esc")
t("app.yaml","password: '«''»'\n"); t("a.sql","ALTER USER a PASSWORD '«''»';\n"); t("p.json",'[{"name": "password", "value": "«\\"»"}]\n'); t("p.json",'{"key": "password", "value": "«${x}»"}\n');t("p.json",'[{"ParameterKey": "password", "ParameterValue": "«,»"}]\n'); t("p.json",'[{"name": "DB_PASSWORD", "value": "«{x}»"}]\n'); t("p.json",'{"password": "«${x}»"}\n');t("app.yaml",'password: "«\\"»"\n');t("a.toml",'password = "«\\"»"\n');t("a.toml",'password = "«://»"\n'); t("a.yaml",'password: "«://»"\n'); t("a.tf",'password = "«://»"\n')
print("tables")
for k in ["password","dbPassword","DB_PASS","pwd","clientSecret","MYSQL_ROOT_PASSWORD","aws_secret_access_key","db.password","credentials","authToken","Admin Password"]:
    for path,tx in [("u.csv",f"id,{k}\n1,V!\n"),("t.md",f"| u | {k} |\n|---|---|\n| b | V! |\n"),("t2.md",f"| name | value |\n|---|---|\n| {k} | V! |\n"),("a.sql",f"INSERT INTO s (key, value) VALUES ('{k}', 'V!');\n"),("a.sql",f"COPY t (id, {k}) FROM stdin;\n1\tV!\n\\.\n"),("v.csv",f"{k},V!\n"),("s.sql",f"CREATE TABLE t (\n {k} varchar(64) DEFAULT 'V!'\n);\n")]:
        o,_=redact_content(tx.replace("V!",H+"3k"+T),path=path)
        if H in o: print("  LEAK",k,path,tx.split("\n")[0])
t("t.adoc","|===\n|user |password\n\n|bob |V!\n|===\n")
print("kind-less")
for p in ["a.jsonc","a.json5","main.tf","p.tfvars.example","j.hcl","Info.plist","n.ipynb","a.json","a.yaml"]:
    t(p,'"password": "83171234"\n' if "tf" not in p and "hcl" not in p and "plist" not in p else 'password = "83171234"\n' if "plist" not in p else "<key>password</key>\n<string>83171234</string>\n")
print("digits")
t("app.yaml","password: |\n  83171234\n"); t("redis.conf","requirepass 83171234\n"); t("u.csv","id,password\n1,83171234\n"); t("a.sql","INSERT INTO u (id, password) VALUES (1,'83171234');\n"); t("t.md","| u | password |\n|---|---|\n| b | 83171234 |\n"); t("Makefile","PASSWORD := 83171234\n")
