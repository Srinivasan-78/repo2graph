import sys,time,signal
sys.path.insert(0,sys.argv[1])
from repo2graph.security import redact_content
def cpu(p,t):
    a=time.process_time(); redact_content(t,path=p); return time.process_time()-a
units=['"password1": "Kx9mQ2vLpz01",','password=Kx9mQ2vLpz01;','a password= ','password:\n','password: &a !b ','"password" ','password=\\"x','<password>','<key>password</key> ','<add name="password" ','name: password, ','|password|\n','password,x\n','variable "password" { ',"'password', ",' password varchar(1) DEFAULT ','password ','Authorization: Bearer ','password=(((','password="\\\\',"password='''",'{password=[','x.y-z_','passpasspass','password_value_1_2_3','tokentokentoken=','a|default "','password:\n  value: ']
paths=['a.json','a.yml','a.env','a.conf','a.md','a.xml','a.sql','a.tf','a.csv','a.adoc','Jenkinsfile']
class TO(Exception): pass
def h(*a): raise TO
signal.signal(signal.SIGALRM,h)
for u in units:
    for p in paths:
        t=u*(8000//len(u))
        signal.alarm(8)
        try:
            a=cpu(p,t); b=cpu(p,t*4)
            if b>0.25 and b>a*6 or b>1: print(round(a,3),round(b,3),p,repr(u),flush=True)
        except TO: print("TIMEOUT",p,repr(u),flush=True)
        signal.alarm(0)
    print("done",repr(u),flush=True)
