import sys,time,signal
sys.path.insert(0,sys.argv[1])
from repo2graph.security import redact_content
def cpu(p,t):
    a=time.process_time(); redact_content(t,path=p); return time.process_time()-a
units=['password = \\\n','x = \\\n','secretname: &[u8; ','password: [','{\n','// password\n','@Column({ default: ','default=> ','#[ORM(','string Password => "','password get; set; {} ','token="abcDEF12ghIJ34"; ','"password" => ',':password => ','abc-def-ghi-','a_b_c_d_e_1_','password("correct-horse-battery-staple-42") ','= <<EOF\n','PASSWORD=$(cat <<EOF\n','key.name.a.b.c.','Token::','password="[REDACTED:CREDENTIAL_ASSIGNMENT]" ','\'DB_PASSWORD=\'.','()\n{\n//c\nreturn "Ab12cd34ef";\n','password: ((((']
paths=['a.py','a.cs','a.rb','a.sh','a.swift']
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
print("done",flush=True)
