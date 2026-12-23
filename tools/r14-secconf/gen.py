import json, random, re, os
R = random.Random(14)
A = "abcdefghijkmnoprstuvwxyzABCDEFGHJKLMNPRSTUVWXY"
def frag(p):
    while True:
        s = p + "".join(R.choice(A+"23456789") for _ in range(5))
        if any(c.isdigit() for c in s[2:]): return s
def jd(v): return json.dumps(v)[1:-1]
def ys(v): return v.replace("'", "''")
def xm(v): return v.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;").replace("'","&apos;")
def sq(v): return v.replace("'", "''")

# ---------- value shapes: (name, value_factory(h,t))
PUNCT = list(";&()'\"#!$@,{}:=%^*<>|`\\~?./-_[]+")
SHAPES = [("mixed", lambda h,t: h+"7k"+t)]
for p in PUNCT: SHAPES.append(("mid"+p, lambda h,t,p=p: h+p+t))
for p in "!@#$%&*(-./~{[;<?|>,:=^+_":
    SHAPES.append(("lead"+p, lambda h,t,p=p: p+h+t))
for p in "!;),\"'}]>&#\\|$@(":
    SHAPES.append(("trail"+p, lambda h,t,p=p: h+t+p))
for m in ["()","(x)",";x=","&x=","$x$","${x}","{x}","//","://",": "," #"," ","#!","';'","\"q\"","@h.io:", "==", "@@", "<x>"]:
    SHAPES.append(("multi"+m, lambda h,t,m=m: h+m+t))
SHAPES += [("short6", lambda h,t: h[:2]+h[2:5]+t[2]), ("long", lambda h,t: h+"Ab3+/"*20+t+"=="),
           ("uuid", lambda h,t: "%08x-1a2b-4c3d-9e8f-%012x"%(R.getrandbits(32),R.getrandbits(48))),
           ("hex40", lambda h,t: "%040x"%R.getrandbits(160)),
           ("digits8", lambda h,t: "8317"+"%04d"%R.randrange(10000)),
           ("digits12", lambda h,t: "8317"+"%08d"%R.randrange(10**8)),
           ("letters", lambda h,t: "".join(R.choice("abcdefghjkmnpqrstvwxz") for _ in range(14))),
           ("LettersMixed", lambda h,t: "".join(R.choice(A) for _ in range(14))),
           ("phrase", lambda h,t: h+" river "+t)]

# ---------- formats: id -> (filename, fn(k,v) -> text or None if value invalid for syntax)
def yaml_plain(v):
    if v[0] in "!&*{[|>'\"%@`#,?-:]}" and not (v[0] in "?-:" and len(v)>1 and v[1]!=" "): return False
    return ": " not in v and " #" not in v and not v.endswith(":")
def flow_plain(v): return yaml_plain(v) and not set(v)&set(",[]{}")
def envbare(v): return " " not in v and not v.startswith(("#",'"',"'"))
def shellbare(v): return not set(v)&set(" ;&()'\"#$<>|`\\")
def nosp(v): return " " not in v
def noq(q): return lambda v: q not in v
def F(fn, tmpl, ok=None, enc=lambda v:v):
    def make(k,v):
        if ok and not ok(v): return None
        return tmpl.replace("«K»",k).replace("«V»",enc(v))
    return (fn, make)
nodq_bs = lambda v: '"' not in v and "\\" not in v
esc = lambda v: v.replace("\\","\\\\").replace('"','\\"')
FM = {
 "y_block": F("app.yaml", "server:\n  host: example.com\n  «K»: «V»\n  port: 80\n", yaml_plain),
 "y_top": F("app.yml", "«K»: «V»\n", yaml_plain),
 "y_dq": F("app.yaml", 'server:\n  «K»: "«V»"\n', None, esc),
 "y_sq": F("app.yaml", "server:\n  «K»: '«V»'\n", None, ys),
 "y_qkey": F("app.yaml", '"«K»": «V»\n', yaml_plain),
 "y_flow": F("app.yaml", "db: {user: bob, «K»: «V», port: 1}\n", flow_plain),
 "y_flow_dq": F("app.yaml", 'db: {user: bob, «K»: "«V»"}\n', None, esc),
 "y_flow_first": F("app.yaml", "db: {«K»: «V»}\n", flow_plain),
 "y_flowseq": F("app.yaml", "items: [{«K»: «V»}, {a: b}]\n", flow_plain),
 "y_anchor": F("app.yaml", "x:\n  «K»: &pw «V»\ny: *pw\n", yaml_plain),
 "y_multidoc": F("app.yaml", "a: 1\n---\nb: 2\n---\n«K»: «V»\n", yaml_plain),
 "y_blocklit": F("app.yaml", "server:\n  «K»: |\n    «V»\n  port: 1\n", nosp),
 "y_blockfold": F("app.yaml", "server:\n  «K»: >-\n    «V»\n", nosp),
 "y_nextline": F("app.yaml", "server:\n  «K»:\n    «V»\n", yaml_plain),
 "y_seqitem": F("app.yaml", "users:\n  - name: bob\n    «K»: «V»\n", yaml_plain),
 "y_comment": F("app.yaml", "server:\n  «K»: «V»  # prod\n", yaml_plain),
 "y_commented": F("app.yaml", "server:\n  # «K»: «V»\n", yaml_plain),
 "y_tagstr": F("app.yaml", "«K»: !!str «V»\n", yaml_plain),
 "compose_map": F("docker-compose.yml", "services:\n  db:\n    environment:\n      «K»: «V»\n", yaml_plain),
 "compose_list": F("docker-compose.yml", "services:\n  db:\n    environment:\n      - «K»=«V»\n", yaml_plain),
 "compose_list_q": F("compose.yaml", 'services:\n  db:\n    environment:\n      - "«K»=«V»"\n', None, esc),
 "k8s_env": F("deploy.yaml", "spec:\n  containers:\n  - env:\n    - name: «K»\n      value: «V»\n", yaml_plain),
 "k8s_env_q": F("deploy.yaml", 'spec:\n  containers:\n  - env:\n    - name: «K»\n      value: "«V»"\n', None, esc),
 "k8s_env_flow": F("deploy.yaml", "env:\n  - {name: «K», value: «V»}\n", flow_plain),
 "k8s_cm": F("configmap.yaml", "kind: ConfigMap\ndata:\n  «K»: «V»\n", yaml_plain),
 "k8s_cm_env": F("configmap.yaml", "kind: ConfigMap\ndata:\n  app.env: |\n    «K»=«V»\n", envbare),
 "helm_values": F("values.yaml", "postgresql:\n  auth:\n    «K»: «V»\n", yaml_plain),
 "helm_default": F("templates/d.yaml", "env:\n  - name: X\n    value: {{ .Values.x | default \"«V»\" }}\n  «K»: {{ .Values.y | default \"«V»\" }}\n", nodq_bs),
 "helm_args": F("templates/e.yaml", "args:\n  - --«K»=«V»\n", yaml_plain),
 "ansible": F("playbook.yml", "- hosts: all\n  vars:\n    «K»: «V»\n", yaml_plain),
 "ansible_kv": F("tasks.yml", "- name: x\n  mysql_user: name=bob «K»=«V» state=present\n", lambda v: yaml_plain(v) and shellbare(v)),
 "gha_env": F(".github/workflows/ci.yml", "jobs:\n  b:\n    env:\n      «K»: «V»\n", yaml_plain),
 "gha_with": F(".github/workflows/ci.yml", "jobs:\n  b:\n    steps:\n      - uses: x/y@v1\n        with:\n          «K»: '«V»'\n", None, ys),
 "gha_run": F(".github/workflows/ci.yml", "jobs:\n  b:\n    steps:\n      - run: |\n          export «K»='«V»'\n          make\n", noq("'")),
 "gitlab": F(".gitlab-ci.yml", "variables:\n  «K»: «V»\nbuild:\n  script:\n    - make\n", yaml_plain),
 "gitlab_val": F(".gitlab-ci.yml", 'variables:\n  «K»:\n    value: "«V»"\n    description: x\n', None, esc),
 "circle": F(".circleci/config.yml", "jobs:\n  b:\n    docker:\n      - image: x\n        environment:\n          «K»: «V»\n", yaml_plain),
 "azure": F("azure-pipelines.yml", "variables:\n  - name: «K»\n    value: «V»\n", yaml_plain),
 "jenkins_env": F("Jenkinsfile", "pipeline {\n  environment {\n    «K» = '«V»'\n  }\n}\n", noq("'")),
 "jenkins_withenv": F("Jenkinsfile", "node {\n  withEnv(['«K»=«V»']) { sh 'x' }\n}\n", lambda v: "'" not in v and "\\" not in v),
 "j_obj": F("config.json", '{\n  "db": {\n    "«K»": "«V»"\n  }\n}\n', None, jd),
 "j_min": F("config.json", '{"a":1,"«K»":"«V»","b":2}\n', None, jd),
 "j5": F("config.json5", "{\n  // c\n  «K»: '«V»',\n}\n", noq("'"), lambda v:v.replace("\\","\\\\")),
 "j5_dq": F("config.json5", '{\n  «K»: "«V»",\n}\n', None, jd),
 "jsonc": F("settings.jsonc", '{\n  /* c */ "«K»": "«V»", // t\n}\n', None, jd),
 "j_namevalue": F("params.json", '[{"name": "«K»", "value": "«V»"}]\n', None, jd),
 "j_keyvalue": F("params.json", '[{"ParameterKey": "«K»", "ParameterValue": "«V»"}]\n', None, jd),
 "postman": F("api.postman_collection.json", '{"variable":[{"key":"«K»","value":"«V»","type":"string"}]}\n', None, jd),
 "postman_auth": F("api2.postman_environment.json", '{"values":[\n {\n  "key": "«K»",\n  "value": "«V»",\n  "enabled": true\n }\n]}\n', None, jd),
 "har_header": F("t.har", '{"request":{"headers":[{"name":"«K»","value":"«V»"}]}}\n', None, jd),
 "har_post": F("t.har", '{"request":{"postData":{"params":[{"name":"«K»","value":"«V»"}]}}}\n', None, jd),
 "nb": F("n.ipynb", '{"cells":[{"cell_type":"code","source":["«K» = \\"«V»\\"\\n"]}],"nbformat":4}\n', nodq_bs, jd),
 "nb_env": F("n2.ipynb", '{"cells":[{"cell_type":"code","source":["%env «K»=«V»\\n"]}],"nbformat":4}\n', nosp, jd),
 "toml": F("config.toml", '[db]\n«K» = "«V»"\n', None, jd),
 "toml_lit": F("config.toml", "[db]\n«K» = '«V»'\n", noq("'")),
 "toml_inline": F("config.toml", 'db = { user = "b", «K» = "«V»" }\n', None, jd),
 "toml_qkey": F("config.toml", '"«K»" = "«V»"\n', None, jd),
 "ini": F("app.ini", "[db]\n«K» = «V»\nport = 1\n", lambda v: " #" not in v and not v.startswith(('"',"'"))),
 "ini_nospace": F("setup.cfg", "[db]\n«K»=«V»\n", nosp),
 "ini_colon": F("app.cfg", "[db]\n«K»: «V»\n", nosp),
 "ini_q": F("app.ini", '[db]\n«K» = "«V»"\n', None, esc),
 "props": F("application.properties", "«K»=«V»\n", nosp),
 "props_colon": F("application.properties", "«K»: «V»\n", nosp),
 "props_sp": F("application.properties", "«K» «V»\n", nosp),
 "props_dotted": F("application.properties", "spring.datasource.«K»=«V»\n", nosp),
 "env": F(".env.example", "«K»=«V»\n", envbare),
 "env_sample": F("env.sample", "A=1\n«K»=«V»\nB=2\n", envbare),
 "env_export": F("sample.env.example", "export «K»=«V»\n", shellbare),
 "env_dq": F(".env.template", '«K»="«V»"\n', None, esc),
 "env_sq": F(".env.dist", "«K»='«V»'\n", noq("'")),
 "env_comment": F(".env.example", "«K»=«V» # prod\n", envbare),
 "tf": F("main.tf", 'resource "x" "y" {\n  «K» = "«V»"\n}\n', None, esc),
 "tfvars": F("prod.tfvars", '«K» = "«V»"\n', None, esc),
 "tf_var": F("variables.tf", 'variable "«K»" {\n  type    = string\n  default = "«V»"\n}\n', None, esc),
 "tf_map": F("locals.tf", 'locals {\n  env = {\n    «K» = "«V»"\n  }\n}\n', None, esc),
 "hcl": F("nomad.hcl", 'env {\n  "«K»" = "«V»"\n}\n', None, esc),
 "dk_env": F("Dockerfile", "FROM x\nENV «K»=«V»\nRUN make\n", shellbare),
 "dk_env_sp": F("Dockerfile", "FROM x\nENV «K» «V»\n", nosp),
 "dk_env_q": F("Dockerfile", 'FROM x\nENV «K»="«V»"\n', None, esc),
 "dk_env_multi": F("Dockerfile", 'FROM x\nENV A=1 \\\n    «K»=«V» \\\n    B=2\n', shellbare),
 "dk_env_punct": F("Dockerfile", 'FROM x\nENV «K»=«V»\n', lambda v: nosp(v) and not set(v)&set("'\"$\\`")),
 "dk_arg": F("app.dockerfile", "FROM x\nARG «K»=«V»\n", shellbare),
 "dk_run": F("Dockerfile", "FROM x\nRUN «K»='«V»' ./setup.sh\n", noq("'")),
 "nginx": F("nginx.conf", "server {\n    proxy_set_header «K» «V»;\n}\n", lambda v: not set(v)&set(" ;{}'\"#$\\")),
 "nginx_q": F("nginx.conf", 'server {\n    proxy_set_header «K» "«V»";\n}\n', None, esc),
 "apache": F("httpd.conf", "<VirtualHost *:80>\n  «K» «V»\n</VirtualHost>\n", nosp),
 "apache_q": F("apache2.conf", 'SetEnv «K» "«V»"\n', None, esc),
 "apache_setenv": F("vhost.conf", 'SetEnv «K» «V»\n', nosp),
 "caddy": F("Caddyfile", "x.com {\n  reverse_proxy {\n    header_up «K» «V»\n  }\n}\n", lambda v: not set(v)&set(" {}'\"#")),
 "redis": F("redis.conf", "port 6379\n«K» «V»\n", nosp),
 "redis_q": F("redis.conf", '«K» "«V»"\n', None, esc),
 "pg": F("postgresql.conf", "primary_conninfo = 'host=a «K»=«V» port=1'\n", lambda v: nosp(v) and "'" not in v),
 "pg_kv": F("postgresql.conf", "«K» = '«V»'\n", noq("'")),
 "mycnf": F("my.cnf", "[client]\nuser=bob\n«K»=«V»\n", nosp),
 "mycnf2": F("mysqld.cnf", "[client]\n«K» = «V»\n", nosp),
 "systemd": F("app.service", "[Service]\nEnvironment=«K»=«V»\n", lambda v: nosp(v) and not set(v)&set("'\"")),
 "systemd_q": F("app.service", '[Service]\nEnvironment="«K»=«V»" "B=2"\n', lambda v: '"' not in v),
 "make": F("Makefile", "«K» = «V»\nall:\n\techo\n", lambda v: nosp(v) and "#" not in v),
 "make_colon": F("Makefile", "«K» := «V»\n", lambda v: nosp(v) and "#" not in v),
 "make_q": F("config.mk", "export «K» ?= «V»\n", lambda v: nosp(v) and "#" not in v),
 "make_recipe": F("Makefile", "run:\n\t«K»='«V»' ./x\n", noq("'")),
 "procfile": F("Procfile", "web: «K»=«V» ./run\n", shellbare),
 "procfile_q": F("Procfile", "web: «K»='«V»' ./run\n", noq("'")),
 "procfile_punct": F("Procfile.dev", "web: env «K»=«V» ./run\n", lambda v: nosp(v) and not set(v)&set("'\"$`\\")),
 "xml_el": F("conf.xml", "<config>\n  <«K»>«V»</«K»>\n</config>\n", None, xm),
 "xml_attr": F("conf.xml", '<server «K»="«V»" port="1"/>\n', None, xm),
 "xml_add": F("app.config", '<appSettings>\n  <add key="«K»" value="«V»" />\n</appSettings>\n', None, xm),
 "xml_prop": F("hibernate.xml", '<property name="«K»">«V»</property>\n', None, xm),
 "plist": F("Info.plist", "<dict>\n\t<key>«K»</key>\n\t<string>«V»</string>\n</dict>\n", None, xm),
 "maven": F("pom.xml", "<server>\n  <id>r</id>\n  <username>u</username>\n  <«K»>«V»</«K»>\n</server>\n", None, xm),
 "xml_cdata": F("c2.xml", "<«K»><![CDATA[«V»]]></«K»>\n", None),
 "webconfig_conn": F("app2.config", '<add name="d" connectionString="Server=a;User Id=b;«K»=«V»;" />\n', lambda v: not set(v)&set(';"<&')),
 "sql_insert": F("seed.sql", "INSERT INTO users (id, name, «K») VALUES (1, 'bob', '«V»');\n", None, sq),
 "sql_create_user": F("init.sql", "CREATE USER app WITH PASSWORD '«V»';\n-- «K»\n", None, sq),
 "sql_identified": F("init.sql", "CREATE USER 'a'@'%' IDENTIFIED BY '«V»';\n", None, sq),
 "sql_set": F("u.sql", "UPDATE settings SET «K» = '«V»' WHERE id=1;\n", None, sq),
 "sql_default": F("s.sql", "CREATE TABLE t (\n  «K» varchar(64) NOT NULL DEFAULT '«V»'\n);\n", noq("'")),
 "pg_dump_copy": F("dump.sql", "COPY public.users (id, «K») FROM stdin;\n1\t«V»\n\\.\n", lambda v: "\\" not in v),
 "sql_kvrow": F("cfg.sql", "INSERT INTO settings (key, value) VALUES ('«K»', '«V»');\n", None, sq),
 "csv": F("users.csv", "id,user,«K»\n1,bob,«V»\n", lambda v: not set(v)&set(',"')),
 "csv_q": F("users.csv", 'id,user,«K»\n1,bob,"«V»"\n', None, lambda v:v.replace('"','""')),
 "csv_kv": F("vars.csv", "«K»,«V»\n", lambda v: not set(v)&set(',"\'')),
 "csv_semi": F("u2.csv", "id;user;«K»\n1;bob;«V»\n", lambda v: not set(v)&set(';"')),
 "tsv": F("users.tsv", "id\tuser\t«K»\n1\tbob\t«V»\n", None),
 "tsv_kv": F("vars.tsv", "«K»\t«V»\n", lambda v: not set(v)&set('"\'')),
 "http_hdr": F("r.http", "GET https://x.com\n«K»: «V»\n", nosp),
 "http_bearer": F("r.http", "GET https://x.com\nAuthorization: Bearer «V»\n# «K»\n", nosp),
 "http_var": F("r.rest", "@«K» = «V»\nGET https://x.com\n", nosp),
 "http_body": F("r.http", 'POST https://x.com\nContent-Type: application/json\n\n{"«K»": "«V»"}\n', None, jd),
 "http_form": F("r2.http", 'POST https://x.com\nContent-Type: application/x-www-form-urlencoded\n\nuser=a&«K»=«V»\n', lambda v: nosp(v) and "&" not in v),
 "md_fence": F("README.md", "# T\n\n```bash\nexport «K»='«V»'\n```\n", noq("'")),
 "md_fence_env": F("setup.md", "```\n«K»=«V»\n```\n", envbare),
 "md_yaml": F("guide.md", "```yaml\n«K»: «V»\n```\n", yaml_plain),
 "md_inline": F("notes.md", "Set `«K»=«V»` in the shell.\n", lambda v: nosp(v) and "`" not in v),
 "md_table": F("t.md", "| name | «K» |\n|------|------|\n| bob | «V» |\n", lambda v: "|" not in v),
 "md_kvtable": F("t2.md", "| setting | value |\n|---|---|\n| «K» | «V» |\n", lambda v: "|" not in v),
 "md_label": F("l.md", "- **«K»**: «V»\n", nosp),
 "md_json": F("j.md", '```json\n{"«K»": "«V»"}\n```\n', None, jd),
 "rst_block": F("g.rst", "Setup::\n\n    «K» = «V»\n", nosp),
 "rst_field": F("f.rst", ":«K»: «V»\n", nosp),
 "rst_table": F("tb.rst", "=====  ==========\nuser   «K»\n=====  ==========\nbob    «V»\n=====  ==========\n", None),
 "rst_code": F("c.rst", ".. code-block:: ini\n\n   «K»=«V»\n", nosp),
 "adoc_block": F("g.adoc", "[source,yaml]\n----\n«K»: «V»\n----\n", yaml_plain),
 "adoc_attr": F("a.adoc", ":«K»: «V»\n", nosp),
 "adoc_table": F("t.adoc", "|===\n|user |«K»\n\n|bob |«V»\n|===\n", lambda v: "|" not in v and nosp(v)),
 "txt": F("notes.txt", "«K»: «V»\n", nosp),
}
KEYS = ["password","PASSWORD","Password","db_password","DB_PASSWORD","db-password","db.password","dbPassword","DbPassword","passwd","pwd","DB_PASS","smtp_pass","secret","client_secret","clientSecret","CLIENT_SECRET","secretKey","SECRET_KEY","api_key","apiKey","API_KEY","api-key","apikey","access_key","secret_access_key","aws_secret_access_key","token","auth_token","authToken","GITHUB_TOKEN","access_token","private_key","encryption_key","jwt_secret","JWT_KEY","passphrase","credentials","app_password","MYSQL_ROOT_PASSWORD","requirepass","x-api-key","X-Auth-Token","signing_secret","webhook_secret","sessionSecret","pgPassword","PGPASSWORD","redis_auth_token","admin_pw","salt","secret_token"]
