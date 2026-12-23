from repo2graph.security import redact_content as r, scan_content_secrets as sc
S="Zq7Kd9"+"fLm2Xc8"
bad=[]
for p in ["a.yml","a.json","a.js","a.py","a.md","a.env","a.toml",""]:
    for t in ["{password: @}","{ password: @}","{secret: @}","a: {b: {password: @}}","[password=@]","{token=@}","{api_key: @, user: bob}","{password: @,user: bob}","[{password: @},{x: 1}]","f({password:@});","x = {token: @}","ENV{PASSWORD=@}","{DB_PASSWORD: @}]","- {name: a, secret: @}","{PASSWORD: '@'}",'{"password": "@"}','conn = {Password=@};',"<a k={token=@}>","{client_secret:@}}}","{apikey: @}   # c"]:
        x=t.replace("@",S); o,n=r(x,path=p)
        if o!=x and any(x.count(c)!=o.count(c)-o.count("[REDACTED")*(c in "[]") for c in "{}[]"): bad.append((p,t,o))
        if S in o: print("LEAK/KEPT",p,t,o)
for b in bad[:60]: print("BAD",b)
print(len(bad))
for t in ["{tokens: 100000}","{max_tokens: 100000}","a: {requests: {tokens: 100000}}","{password: Ab}cd12345}","PASSWORD=Zq7Kd9}","password: x9Kd}Lm2Qp"]:
    print(repr(t), repr(r(t,path="a.yml")[0]))
