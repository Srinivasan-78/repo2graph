import sys,collections
sys.path.insert(0,"/home/user/wt/rev-sec")
from repo2graph.security import redact_content
refs=["${DB_PASSWORD}","$DB_PASSWORD","${DB_PASSWORD:?required}","${{ secrets.DB_PASSWORD }}","$(DB_PASSWORD)","{{ .Values.db.password }}","{{ vault_db_password }}","'{{ lookup(\"env\",\"X\") }}'","/run/secrets/db_password","./secrets/pw.txt","../certs/tls.key","~/.pgpass","/etc/ssl/private/server.key","vault:secret/data/app#password","secret/data/app/db","op://vault/item/password","ref+vault://secret/data/x#/pw","arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/db-Ab12Cd","projects/p1/secrets/db-pass/versions/3","sm://proj/db-pass","ssm:/prod/db/password","/prod/db/password","my-db-secret","db-credentials","DB_PASSWORD","db_password_v2","env:DB_PASSWORD","file:/etc/x","sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08","1.2.3-alpine","v2.14.0","2024-01-31","86400","3600s","10m","true","false","null","none","bcrypt","argon2id","scram-sha-256","HS256","mysql_native_password","client_credentials","authorization_code","refresh_token","Bearer","Basic","https://auth.example.com/oauth/token","sm-password-policy","changeme","<your-password>","********","ENC[AES256_GCM,data:abc123==]","!vault |","!Ref DbPassword","%env(DB_PASSWORD)%","@Microsoft.KeyVault(SecretUri=https://v.vault.azure.net/secrets/x)","$env:DB_PASSWORD","%DB_PASSWORD%","keyVaultSecretName","secretKeyRef","kubernetes.io/basic-auth","app.kubernetes.io/name","nginx.ingress.kubernetes.io/auth-secret","X-Api-Key","aes-256-gcm","rsa-4096","ed25519","password123hint","os.environ[\"DB_PASSWORD\"]","ENV['DB_PASSWORD']","process.env.DB_PASSWORD","var.db_password","local.db_password","data.aws_secretsmanager_secret_version.db.secret_string","module.db.password","random_password.db.result","aws_ssm_parameter.db.value","self.db_password","config.db.password2"]
keys=["password","DB_PASSWORD","secret","api_key","token","client_secret","secret_key","credentials","private_key","passwordFile","password_file","secretName","existingSecret","token_url","auth_token_type","password_policy","secretKeyRef","tokenizer","max_tokens","password_hash_algorithm","passwordKey","tokenTTL","secret_path","password_env"]
fm={"yaml":("app.yaml","{k}: {v}\n"),"yamlq":("app.yaml",'{k}: "{v}"\n'),"env":("x.env.example","{k}={v}\n"),"ini":("a.ini","{k} = {v}\n"),"toml":("a.toml",'{k} = "{v}"\n'),"json":("a.json",'{{"{k}": "{v}"}}\n'),"tf":("m.tf",'{k} = {v}\n'),"tfq":("m.tf",'{k} = "{v}"\n'),"props":("a.properties","{k}={v}\n"),"md":("a.md","```\n{k}: {v}\n```\n"),"docker":("Dockerfile","ENV {k}={v}\n"),"make":("Makefile","{k} := {v}\n"),"csv":("a.csv","{k},{v}\n"),"conf":("a.conf","{k} {v}\n")}
out=collections.defaultdict(list); n=0
for fid,(p,t) in fm.items():
    for k in keys:
        for v in refs:
            if ('"' in v and fid in("toml","json","yamlq","tfq")) or (v.startswith(("!","*","{","<","%","@","'")) and fid=="yaml") or (fid in ("env","ini","props","docker","make","conf","yaml","tf") and " " in v and not v.startswith("$")): continue
            x=t.format(k=k,v=v); n+=1
            o,c=redact_content(x,path=p)
            if o!=x: out[v].append((fid,k))
print("cells",n,"values redacted",len(out))
for v,l in sorted(out.items(),key=lambda kv:-len(kv[1])):
    print(repr(v),len(l),"fmts",sorted({a for a,b in l}),"keys",sorted({b for a,b in l})[:8])
print("---- reference-type keys")
R2=("passwordFile","password_file","secretName","existingSecret","token_url","auth_token_type","password_policy","secretKeyRef","tokenizer","max_tokens","password_hash_algorithm","passwordKey","tokenTTL","secret_path","password_env")
for k in R2:
    l=collections.defaultdict(set)
    for v,x in out.items():
        for f,kk in x:
            if kk==k: l[v].add(f)
    if l: print(k, {v:len(f) for v,f in l.items()})
print("---- references that name a store, under password-like keys")
for v in ["/run/secrets/db_password","secret/data/app/db","arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/db-Ab12Cd","ssm:/prod/db/password","/prod/db/password","os.environ[\"DB_PASSWORD\"]","$env:DB_PASSWORD","%DB_PASSWORD%","env:DB_PASSWORD","file:/etc/x","ENC[AES256_GCM,data:abc123==]","process.env.DB_PASSWORD"]:
    print(v, sorted({f for f,k in out.get(v,[]) if k=="password"}))
