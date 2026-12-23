from repo2graph.security import redact_content, _is_secret_path
import time
BS="\\"
P="A7qz"+BS+"m9x"; W="Winter"+"2026{}"; K="Zq7mXw9"+"KpL2vTs"
def t(path,text,sec):
    o,n=redact_content(text,path=path); print("LEAK" if sec in o else "ok  ",path,repr(o))
t("a.sh",f"echo '{P}' | docker login --password-stdin\n","A7qz")
t("a.sh",f'echo "{P}" | docker login -u x --password-stdin\n',"A7qz")
for p in [".env.example","a.sh","a.properties","docker-compose.yml","a.txt","a.py","a.go"]:
    t(p,f"PASSWORD={W}\n",W[:-2])
t("a.json",f'{{"name":"key","value":"{K}"}}\n',K)
print(_is_secret_path("docs/sk-"+"ant-api03-A7mZ_2qV9_kLp8Rt5wYbN3cXz1Qd6Fg.txt"))
t("a.py",'token = read_token(); emit("Payment'+'Ready42")\n',"PaymentReady42")
t("a.yml","password:\n  description: |\n    The admin login phrase.\n  type: string\n","admin login")
t("a.yml","password:\n  meta: {description: the-admin-one2, type: string}\n","the-admin")
for n in (4000,16000):
    s="CREATE USER a IDENTIFIED BY x; INSERT INTO u (password) VALUES ('"+"\\'"*n
    a=time.process_time(); redact_content(s,path="a.sql"); print("sql",n,time.process_time()-a)
