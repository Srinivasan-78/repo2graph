import sys, random, collections
exec(open("gen.py").read().split('if __name__')[0])
# S4-S9 forms
G = {
"rb":['config.password "{v}"','client.set_password "{v}"','set_password "admin", "{v}"','login "admin", "{v}"','def password\n  "{v}"\nend','def password; "{v}"; end','secret_key_base "{v}"','x = %q({v}) # password\n','password = %q({v})','password = %({v})','case password\nwhen "{v}"\nend','assert_equal "{v}", cfg.password'],
"sh":['[ "$PASSWORD" != "{v}" ]','test "$SECRET" = "{v}"','[[ $PASSWORD == "{v}" ]]','[ "{v}" = "$PASSWORD" ]','Set-Password "{v}"','Set-ApiKey -Value "{v}"','if ($password -ne "{v}") {{ }}','$password = @"\n{v}\n"@','PASSWORD=$(cat <<EOF\n{v}\nEOF\n)'],
"java":['@Value("{v}")\nprivate String password;','String getPassword() {{\n    return "{v}";\n}}','String password = """{v}""";','String password = """\n    {v}""";'],
"kt":['@Value("{v}")\nlateinit var secret: String','val password = """{v}""".trimIndent()','password to "{v}"','val m = mapOf(\n    "password" to "{v}",\n)','fun apiKey(): String {{\n    return "{v}"\n}}','fun apiKey() = "{v}"'],
"cs":['[DefaultValue("{v}")]\npublic string Password {{ get; set; }}','string password = N"{v}";','var password = """{v}""";','public string GetPassword()\n{{\n    return "{v}";\n}}'],
"cpp":['auto password = u8"{v}";','const wchar_t* password = L"{v}";','auto password = R"({v})";','std::string password() {{\n  return "{v}";\n}}','#define API_KEY "{v}"'],
"sql":['password VARCHAR(64) DEFAULT \'{v}\',','SELECT * FROM u WHERE password = N\'{v}\';','ALTER TABLE u ALTER COLUMN password SET DEFAULT \'{v}\';'],
"rs":['let password = r#"{v}"#;','fn api_key() -> String {{\n    "{v}".to_string()\n}}','#[arg(long, default_value = "{v}")]\npassword: String,','#[serde(default = "x")]\nlet password = r"{v}";'],
"py":["password = '''{v}'''",'password = r"{v}"','password = """\n{v}\n"""','def password():\n    return "{v}"','@click.option("--password", default="{v}")','parser.add_argument("--password", default="{v}")','password: str = Field("{v}")','password: str = Field(default="{v}")'],
"swift":['let password = #"{v}"#','var password: String {{\n    "{v}"\n}}'],
"lua":['function password()\n  return "{v}"\nend','client:set_password "{v}"'],
"js":['.option("--password <p>", "desc", "{v}")','get password() {{\n  return "{v}";\n}}','@Column({{ default: "{v}" }})\npassword: string;'],
}
EXTS={"sql":"sql","cpp":"cpp"}; EXTS.update(EXT)
res=collections.defaultdict(list); tot=0
for lang,forms in G.items():
    for fi,t in enumerate(forms):
        for sh,mk in SHAPES.items():
            for _ in range(3):
                v=mk(); tot+=1
                src=t.format(v=v)+"\n"; out,_=redact_content(src,path="m."+EXTS[lang])
                if v in out: res[(lang,fi)].append(sh)
print("forms cells",tot,"leaked",sum(map(len,res.values())))
for k,l in res.items(): print(k,repr(G[k[0]][k[1]]),dict(collections.Counter(l)))
# whitespace variants of the main matrix
def run(tr):
    R.seed(11); s=set(); lc=0; n=0
    for lang,forms in F.items():
        for fi,t in enumerate(forms):
            for name in NAMES[:4]:
                for sh,mk in SHAPES.items():
                    v=mk(); src=tr(t.format(v=v,**spell(name))+"\n"); out,_=redact_content(src,path="m."+EXT[lang]); n+=1
                    if out.count("\n")!=src.count("\n") or out.count("\r")!=src.count("\r"): lc+=1
                    if v in out: s.add((lang,fi,name,sh))
    return s,lc,n
base,lc,n=run(lambda s:s); print("base",len(base),lc,n)
import re
for nm,tr in {"crlf":lambda s:s.replace("\n","\r\n"),"tabs":lambda s:"\t\t"+s.replace("\n","\n\t\t").rstrip("\t"),
 "tabsep":lambda s:s.replace(" = ","\t=\t"),"unicode":lambda s:"// héllo 𝔘 İ ſ пароль\n"+s if False else "x = 'İİ 𝔘 ſ'; "+s,
 "long":lambda s:"z"*5000+"; "+s, "longafter":lambda s:s.rstrip("\n")+" ; "+"y "*4000+"\n",
 "uniline":lambda s:"# é\u2028 İ\n"+s}.items():
    s,lc,_=run(tr); new=s-base
    print(nm,"leaks",len(s),"new",len(new),"fixed",len(base-s),"lc_bad",lc, collections.Counter((a,b) for a,b,c,d in new).most_common(12))
