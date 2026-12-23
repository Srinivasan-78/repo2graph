import random, string, base64, uuid, json, sys, re, collections
sys.path.insert(0, "/home/user/wt/rev-sec")
from repo2graph.security import redact_content
R = random.Random(7)
def rnd(a, n): return "".join(R.choice(a) for _ in range(n))
def mixed():
    while True:
        v = rnd(string.ascii_letters + string.digits, 20)
        if any(c.isdigit() for c in v) and any(c.isupper() for c in v) and any(c.islower() for c in v): return v
SHAPES = {
 "mixed": mixed,
 "hex": lambda: rnd("0123456789abcdef", 40),
 "b64": lambda: base64.b64encode(R.randbytes(32)).decode(),
 "b64url": lambda: base64.urlsafe_b64encode(R.randbytes(24)).decode(),
 "uuid": lambda: str(uuid.UUID(int=R.getrandbits(128), version=4)),
 "punct": lambda: "Tr0ub4dor&" + rnd(string.ascii_letters, 4) + "!9#",
 "passph": lambda: "-".join(R.choice(["correct","horse","battery","staple","orbit","maple"]) for _ in range(3)) + "-" + str(R.randrange(10,99)),
 "vendor": lambda: "sk_" + "live_" + rnd(string.ascii_letters+string.digits, 30),
 "short": lambda: "Xk9#" + rnd(string.ascii_lowercase, 4),
}
NAMES = ["password","db_password","api_key","secret","client_secret","auth_token","access_token","private_key","signing_key","pwd","encryption_key","webhook_secret"]
def camel(n): a=n.split("_"); return a[0]+"".join(x.title() for x in a[1:])
def pascal(n): return "".join(x.title() for x in n.split("_"))
def upper(n): return n.upper()
def spell(n): return {"s":n,"c":camel(n),"p":pascal(n),"u":upper(n)}
# {s} snake {c} camel {p} pascal {u} upper {v} value
F = {
"py": ['{s} = "{v}"','{u} = \'{v}\'','{s}: str = "{v}"','self.{s} = "{v}"','def f(x, {s}="{v}"):\n    pass','def f({s}: str = "{v}"):\n    pass','def f({s}: Optional[str] = "{v}"):','connect(host, {s}="{v}")','cfg = {{"{s}": "{v}"}}','cfg = dict({s}="{v}")','if cfg.{s} == "{v}":','assert cfg.{s} == "{v}"','self.assertEqual(cfg.{s}, "{v}")','self.assertEqual("{v}", cfg.{s})','{s} = os.environ.get("{u}", "{v}")','{s} = os.getenv("{u}") or "{v}"','client.set_{s}("{v}")','{u}S = ["{v}"]','{s}: Final = "{v}"','{s} = (\n    "{v}"\n)','conf["{s}"] = "{v}"','headers = {{"X-{p}": "{v}"}}','{s} = b"{v}"','if (x := "{v}") != {s}:','monkeypatch.setenv("{u}", "{v}")','os.environ["{u}"] = "{v}"','{s}, other = "{v}", 1','x = 1; {s} = "{v}"','self.{s}: str = \\\n    "{v}"'],
"js": ['const {c} = "{v}";','let {u} = \'{v}\';','const {c} = `{v}`;','this.{c} = "{v}";','function f({c} = "{v}") {{}}','const o = {{ {c}: "{v}" }};','const o = {{ "{s}": "{v}" }};','if (cfg.{c} === "{v}") {{}}','expect(cfg.{c}).toBe("{v}");','expect(cfg.{c}).toEqual("{v}");','assert.strictEqual(cfg.{c}, "{v}");','const {c} = process.env.{u} || "{v}";','const {c} = process.env.{u} ?? "{v}";','client.set{p}("{v}");','const {u}S = ["{v}"];','const {c}: string = "{v}";','class A {{ private {c}: string = "{v}"; }}','class A {{ static {c} = "{v}"; }}','process.env.{u} = "{v}";','headers["{p}"] = "{v}";','const {{ {c} = "{v}" }} = opts;','const x = cond ? env.{c} : "{v}";','export default {{\n  {c}:\n    "{v}",\n}};','const {c} =\n  "{v}";','<Input {c}="{v}" />','const {c}: Secret<string> | undefined = "{v}";'],
"go": ['{c} := "{v}"','var {c} = "{v}"','const {p} = "{v}"','var {c} string = "{v}"','cfg.{p} = "{v}"','c := Config{{{p}: "{v}"}}','m := map[string]string{{"{s}": "{v}"}}','if cfg.{p} == "{v}" {{','assert.Equal(t, "{v}", cfg.{p})','require.Equal(t, cfg.{p}, "{v}")','client.Set{p}("{v}")','{c}s := []string{{"{v}"}}','{c} := getEnv("{u}", "{v}")','const (\n\t{p} = "{v}"\n)','os.Setenv("{u}", "{v}")','{c} := []byte("{v}")','t.Setenv("{u}", "{v}")','if got != "{v}" {{ t.Fatal({c}) }}','{p}: `{v}`,','var {c} = flag.String("{s}", "{v}", "usage")'],
"rs": ['let {s} = "{v}";','const {u}: &str = "{v}";','static {u}: &str = "{v}";','let {s}: String = "{v}".to_string();','let {s} = String::from("{v}");','let c = Config {{ {s}: "{v}".into() }};','assert_eq!(cfg.{s}, "{v}");','assert_eq!("{v}", cfg.{s});','client.set_{s}("{v}");','let {s} = env::var("{u}").unwrap_or("{v}".to_string());','let {s} = env::var("{u}").unwrap_or_else(|_| "{v}".into());','let {s} = Some("{v}");','if cfg.{s} == "{v}" {{','("{s}", "{v}"),','const {u}: &[u8] = b"{v}";','client.{s}("{v}");'],
"java": ['String {c} = "{v}";','private static final String {u} = "{v}";','this.{c} = "{v}";','config.set{p}("{v}");','Map.of("{s}", "{v}");','map.put("{s}", "{v}");','if (cfg.get{p}().equals("{v}")) {{','assertEquals("{v}", cfg.get{p}());','assertThat(cfg.get{p}()).isEqualTo("{v}");','String[] {c}s = {{"{v}"}};','var {c} = System.getenv().getOrDefault("{u}", "{v}");','builder.{c}("{v}")','char[] {c} = "{v}".toCharArray();','Optional.ofNullable(x).orElse("{v}"); // {c}','String {c} = Optional.ofNullable(x).orElse("{v}");','@Value("${{{s}:{v}}}")\nprivate String {c};','System.setProperty("{s}", "{v}");','new BasicCredentials("admin", {c}="{v}");','String {c} =\n        "{v}";'],
"cs": ['var {c} = "{v}";','public string {p} {{ get; set; }} = "{v}";','public const string {p} = "{v}";','config.{p} = "{v}";','new Options {{ {p} = "{v}" }};','["{s}"] = "{v}",','Assert.Equal("{v}", cfg.{p});','cfg.{p}.Should().Be("{v}");','if (cfg.{p} == "{v}")','var {c} = Environment.GetEnvironmentVariable("{u}") ?? "{v}";','client.Set{p}("{v}");','var {c} = @"{v}";','Foo({c}: "{v}");','public string {p} => "{v}";','{{ "{s}", "{v}" }},','public void F(string {c} = "{v}") {{}}'],
"rb": ['{s} = "{v}"','{u} = \'{v}\'','@{s} = "{v}"','config.{s} = "{v}"','{{ {s}: "{v}" }}','{{ "{s}" => "{v}" }}','{{ :{s} => "{v}" }}','expect(cfg.{s}).to eq("{v}")','expect(cfg.{s}).to eq "{v}"','assert_equal "{v}", cfg.{s}','{s} = ENV.fetch("{u}", "{v}")','{s} = ENV["{u}"] || "{v}"','def f({s}: "{v}")\nend','def f({s} = "{v}")\nend','config.{s} "{v}"','set :{s}, "{v}"','client.set_{s}("{v}")','{s} = <<~S\n  {v}\nS','ENV["{u}"] = "{v}"','{u}S = %w[{v}]','if cfg.{s} == "{v}"'],
"php": ['${s} = "{v}";','$this->{c} = \'{v}\';','const {u} = "{v}";','define(\'{u}\', \'{v}\');','[\'{s}\' => \'{v}\'];','\'{s}\' => env(\'{u}\', \'{v}\'),','public function f(string ${c} = "{v}") {{}}','$this->assertEquals(\'{v}\', $cfg->{c});','$this->assertSame(\'{v}\', $cfg->{c});','if ($cfg->{c} === \'{v}\') {{','$client->set{p}(\'{v}\');','private ?string ${c} = \'{v}\';','${c} = getenv(\'{u}\') ?: \'{v}\';','${c} = $_ENV[\'{u}\'] ?? \'{v}\';','$cfg[\'{s}\'] = \'{v}\';'],
"kt": ['val {c} = "{v}"','private const val {u} = "{v}"','var {c}: String = "{v}"','var {c}: String? = "{v}"','config.{c} = "{v}"','mapOf("{s}" to "{v}")','assertEquals("{v}", cfg.{c})','cfg.{c} shouldBe "{v}"','val {c} = System.getenv("{u}") ?: "{v}"','fun f({c}: String = "{v}") {{}}','Config({c} = "{v}")','client.set{p}("{v}")','val {c}s = listOf("{v}")','if (cfg.{c} == "{v}") {{}}','val {c} = """{v}"""'],
"swift": ['let {c} = "{v}"','static let {c} = "{v}"','var {c}: String = "{v}"','var {c}: String? = "{v}"','config.{c} = "{v}"','["{s}": "{v}"]','XCTAssertEqual(cfg.{c}, "{v}")','XCTAssertEqual("{v}", cfg.{c})','#expect(cfg.{c} == "{v}")','let {c} = env["{u}"] ?? "{v}"','func f({c}: String = "{v}") {{}}','Config({c}: "{v}")','client.set{p}("{v}")','let {c}s = ["{v}"]','guard cfg.{c} == "{v}" else {{ return }}'],
"scala": ['val {c} = "{v}"','val {c}: String = "{v}"','Map("{s}" -> "{v}")','cfg.{c} shouldBe "{v}"','val {c} = sys.env.getOrElse("{u}", "{v}")','def f({c}: String = "{v}") = 1','Config({c} = "{v}")','assert(cfg.{c} == "{v}")'],
"c": ['#define {u} "{v}"','const char *{s} = "{v}";','static const char {s}[] = "{v}";','char {s}[64] = "{v}";','cfg->{s} = "{v}";','struct c x = {{ .{s} = "{v}" }};','if (strcmp({s}, "{v}") == 0)','setenv("{u}", "{v}", 1);','strcpy(cfg.{s}, "{v}");','std::string {s} = "{v}";','std::string {s}{{"{v}"}};','const std::string {s}("{v}");','EXPECT_EQ(cfg.{s}, "{v}");','client.set_{s}("{v}");','const char *{s} =\n    "{v}";','void f(std::string {s} = "{v}");'],
"sh": ['{u}="{v}"','{u}={v}','export {u}="{v}"','export {u}=\'{v}\'','local {s}="{v}"','{u}="${{{u}:-{v}}}"',': "${{{u}:={v}}}"','[ "${u}" = "{v}" ]','readonly {u}="{v}"','mysql --{s}="{v}" db','{u}="{v}" ./run.sh','declare -x {u}="{v}"'],
"lua": ['local {s} = "{v}"','config.{s} = "{v}"','local t = {{ {s} = "{v}" }}','if cfg.{s} == "{v}" then','client:set_{s}("{v}")','assert.are.equal("{v}", cfg.{s})','local {s} = os.getenv("{u}") or "{v}"','t["{s}"] = "{v}"','local {s} = [[{v}]]'],
}
EXT = {"py":"py","js":"ts","go":"go","rs":"rs","java":"java","cs":"cs","rb":"rb","php":"php","kt":"kt","swift":"swift","scala":"scala","c":"cpp","sh":"sh","lua":"lua"}
if __name__ == "__main__":
    leaks = collections.defaultdict(list); total = 0; lc_bad=[]; idem=[]
    for lang, forms in F.items():
        for fi, t in enumerate(forms):
            for name in NAMES:
                for sh, mk in SHAPES.items():
                    v = mk(); total += 1
                    src = t.format(v=v, **spell(name)) + "\n"
                    out,_ = redact_content(src, path="m." + EXT[lang])
                    if out.count("\n") != src.count("\n"): lc_bad.append(src)
                    o2,_ = redact_content(out, path="m." + EXT[lang])
                    if o2 != out: idem.append((src,out,o2))
                    if v in out: leaks[(lang,fi)].append((name,sh,v,out))
    print("cells", total, "leaked", sum(map(len,leaks.values())), "linecount", len(lc_bad), "nonidem", len(idem))
    for k,l in sorted(leaks.items()):
        sh = collections.Counter(x[1] for x in l); nm = collections.Counter(x[0] for x in l)
        print(k, len(l), "/", len(NAMES)*len(SHAPES), repr(F[k[0]][k[1]]), dict(sh), dict(nm) if len(nm)<6 else len(nm))
    for x in idem[:8]: print("IDEM", x)
    print(collections.Counter((x[0].split()[0] if x[0].split() else "") for x in idem).most_common(8))
