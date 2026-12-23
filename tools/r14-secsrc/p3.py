exec(open("p.py").read().split("v = ")[0])
import base64
m="aB3xK9"+"mQ2vL8pRt5Zn"; b=base64.b64encode(b"0123456789abcdefghij0123456789AB").decode()
print("== allman/annotation")
for path,s in [("a.cs",f'public string GetPassword()\n{{\n    return "{m}";\n}}'),
 ("A.java",f'String getPassword()\n{{\n    return "{m}";\n}}'),
 ("a.cpp",f'std::string password()\n{{\n  return "{m}";\n}}'),
 ("a.go",f'func password() string {{\n\t// default\n\treturn "{m}"\n}}'),
 ("a.ts",f'@Column({{ default: "{m}" }})\npassword: string;'),
 ("a.ts",f'@Prop({{ type: String, default: "{m}" }})\npassword: string;'),
 ("a.php",f"#[ORM\\Column(options: ['default' => '{m}'])]\nprivate string $password;"),
]: t(s+"\n",path)
print("== b64 padding, context-only forms", b)
for path,s in [("A.java",f'assertEquals("{b}", cfg.getPassword());'),("a.sh",f'[ "$PASSWORD" = "{b}" ]'),("a.rb",f'login "admin", "{b}"'),("a.kt",f'fun apiKey() = "{b}"'),("a.rs",f'assert_eq!("{b}", cfg.secret_key);'),("a.py",f'def password():\n    return "{b}"')]: t(s+"\n",path)
print("== interpolation / concat")
for path,s in [("a.js",'const u = \'token=\' + encodeURIComponent(\'1\');'),("a.py",'s = "DB_PASSWORD=" + enc("a1") + "x"'),("a.py","s = 'DB_PASSWORD='+enc('a1')"),("a.php","$s = 'API_KEY='.$enc->go('1');"),("a.php",'return "password={$this->pass}";'),("a.swift",'let password = "p\\(index2)"'),("a.ts",'const password = `pw-${Date.now()}-x1`;'),("a.py",'password = f"pw{uuid4().hex[:8]}"'),("a.go",'password := fmt.Sprintf("Pw%d!x", n)'),("a.ts","const tokens: TokenStream;"),("a.ts","function f(token: TokenKind2) {}")]: t(s+"\n",path)
print("== idem")
s='password = "sk_'+'live_'+m+'abcdefghij"\n'
o=rc(s,path="a.py"); o2=rc(o[0],path="a.py"); print(o,o2)
