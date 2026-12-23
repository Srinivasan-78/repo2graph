import sys, base64
sys.path.insert(0, "/home/user/wt/rev-sec")
from repo2graph.security import redact_content as rc
def t(src, path="m.py"):
    o,n = rc(src, path=path); print(repr(src), "->", "SAME" if o==src else repr(o))
v = "Q7m" + "x/9Lp+2Rk8Vz4Tn6Wb1Yc3Hd5Jf0Gs" + "aZqE" ; b = base64.b64encode(bytes(range(100,132))).decode()
pp = "-".join(["correct","horse","battery","staple","42"]); m="aB3xK9"+"mQ2vL8pRt5Zn"
print(b)
for path, s in [
 ("a.py", f'assert cfg.password == "{b}"'),
 ("a.go", f'client.SetApiKey("{b}")'),
 ("a.java", f'assertEquals("{b}", cfg.getPassword());'),
 ("a.py", f'assert cfg.password == "{m}_"'),
 ("a.py", f'assert cfg.password == "{m}."'),
 ("a.py", f'password = "{b}"'),
 ("a.py", f'assert cfg.password == "{pp}"'),
 ("a.py", f'client.set_password("{pp}")'),
 ("a.go", f'm := map[string]string{{"password": "{pp}"}}'),
 ("a.java", f'config.setPassword("{pp}");'),
 ("a.py", f'password = os.getenv("PASSWORD") or "{pp}"'),
 ("a.py", f'password = "{pp}"'),
 ("a.py", f'password = \\\n    "{m}"'),
 ("a.py", f'self.password: str = \\\n    "{m}"'),
 ("a.py", f'password: str = \\\n    "{m}"'),
 ("a.sh", f'PASSWORD=\\\n"{m}"'),
 ("a.rs", f'const PASSWORD: &[u8] = b"{m}";'),
 ("a.rs", f'const PASSWORD: &str = "{m}";'),
 ("a.rs", f'const PASSWORD: &[u8] = "{m}";'),
 ("a.rs", f'let password = b"{m}";'),
 ("a.rs", f'const PASSWORD: [u8; 18] = *b"{m}";'),
 ("a.go", f'var password []byte = []byte("{m}")'),
 ("a.ts", f'const password: Array<string> = "{m}";'),
 ("a.swift", f'#expect(cfg.password == "{m}")'),
 ("a.go", f'*password = "{m}"'),
 ("a.go", f'\t*password = "{m}"'),
 ("a.c", f'*secret_key = "{m}";'),
 ("a.go", f'\t*c.Password = "{m}"'),
 ("a.c", f'#define PASSWORD_CHECK(x) strcmp(x, "{m}")'),
 ("a.rs", f'#[cfg(test)] fn t() {{ assert_eq!(cfg.password, "{m}"); }}'),
 ("a.py", f'/**/ x = 1; password = "{m}"'),
 ("a.ts", f'/* prod */ client.setPassword("{m}");'),
]:
    t(s+"\n", path)
print("--- idem")
for s in ['password = "sk_'+'live_'+m+'abcdEFGH12345678"', 'api_key = "gh'+'p_'+"a1B2"*9+'"', 'token: "AKIA'+"ABCDEFGH12345678"+'"','password="'+m+'"','url = "postgres://u:'+m+'@h/db"']:
    o=rc(s,path="a.py")[0]; o2=rc(o,path="a.py")[0]; print(o, "|", o2)
