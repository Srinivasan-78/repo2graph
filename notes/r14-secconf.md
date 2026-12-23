# r14-secconf: secrets in config, infra, CI, data and document files

Tree: /home/user/wt/rev-sec (38b3b54). No repo file edited. All values fake and built at runtime.
Scripts in this folder: gen.py, run.py (matrix), build.py/scan.py (real build), t.py, ref.py, n.py, o.py, corp.py, syn.py, mcp.py.
Repros are `redact_content(text, path=...)` or a `repo2graph build`; `X` = mixed letters+digits such as Qz7a3kmK9v.

## R1 P0 HCL: a quoted key puts its value into the symbol name
Repro: a.tf `env {\n  "DB_PASSWORD" = "X"\n}` or `locals {\n  "api_key" = "X"\n}`, then build.
Actual: symbol `sym:a.tf::env.DB_PASSWORD.X` in nodes/edges/chunks/bm25/parse.cache/graph.html/graphml/cypher/sqlite; served by rag, query, repo_search, repo_neighbours, repo_blast_radius. The chunk body of a secret-named entry can read [REDACTED] while the name carries the value. Unquoted HCL keys are fine.
Expected: symbol `env`; no value in any name.
Cause: parse.py:1359 `_hcl_words` takes every `string_lit` child before `block_start`; the grammar's error recovery (parse_errors 2) puts body strings there; parse.py:1405-1406 joins them.
Fix: take labels only from the header (stop at the first non-identifier/non-string child, or anything past the header's line / before the real `{`), or skip a block with parse errors there.

## R2 P0 Code heuristics run on data files (values kept whole)
Repro -> unchanged output:
- .env / .properties / .ini: `password=!X` (read as a YAML tag, security.py:2740), `password=:X` (:2874), `password==X` (:2849), `password=$X` (`_REFERENCE_OR_HEX_RE`), a backtick inside (`Qz7a`mK9v`, `_unquoted_spans` "`" skip).
- YAML: `password: :X`, `=X`, `$X`, a backtick inside, `password: Qz7a3k<mK9v` (read as a generic type by `_typed_or_named`, :1630).
- YAML/ini/.properties/http/rst/txt with `:` : letters-only `password: aBcDeFgHiJkLmN`, `password: correcthorsebattery` (read as a type/variable). The same in `.env` with `=` is redacted. SC-9's decision covers quoted values only.
- XML: `<password>$X</password>`, `<add key="password" value="$X"/>`.
Expected: redacted. Size: each of these shapes leaked in 26-67 of the 146 formats.
Fix: when `_file_kind` is yaml/conf/env/docker/make/procfile, skip the code-only tests (type annotation, code-shaped, YAML tag outside YAML, `:`/`=`/backtick prefixes, `$name` outside shell/compose/CI); keep only `${..}`, `{{..}}`, `<..>` and the reference list.

## R3 P0 SC-1 only fixed for a key at line start: value cut or missed elsewhere
Repro (left visible):
- `db: {user: bob, password: Qz7a&mK9v}` (also `'`, `"`, `$`, `<`) -> flow mapping
- `@password = Qz7a;mK9v` (.http) -> `[REDACTED];mK9v`
- `primary_conninfo = 'host=a password=Qz7a;mK9v port=1'` (postgresql.conf)
- `withEnv(['PASSWORD=Qz7a;mK9v'])` (Jenkinsfile)
- `Run `PASSWORD=Qz7a(mK9v` first.` (md, nothing redacted), `run: PASSWORD=Qz7a&mK9v ./x`
- `command: server --x PASSWORD=Qz7a;mK9v` (compose), `RUN echo && PASSWORD=Qz7a(mK9v make` (Dockerfile)
Cause: `_UNQUOTED_VALUE_CHAR` security.py:1417 still ends the value; `_DATA_LINE_RE` (:4590) needs the key at line start; `_FLOW_VALUE_RE` (:4628) excludes `&'"$*!<|>`.
Fix: in data kinds run the value to the enclosing delimiter (whitespace; the quote that opened before the key; `,`/`}` in flow) for any key position.

## R4 P0 Make `:=` `?=` `+=` `::=`: plain values leak
Repro: Makefile `DB_PASS := Qz7a3kmK9v` -> unchanged (same for smtp_pass, JWT_KEY, private_key, salt; all four operators). `DB_PASS = X` is redacted.
Cause: UNQUOTED_SECRET_RE accepts one `:`/`=`; `_DATA_LINE_RE` matches but the gate at security.py:4668 drops any value without `;&()"'`.
Fix: drop that gate for operators the narrow rule cannot read (or for all data kinds).

## R5 P0 Tables, rows, columns and named entries use a narrower key list
Repro (all unchanged):
- `id,dbPassword\n1,X` (csv/tsv/`;`), `| u | DB_PASS |` Markdown, RST simple table
- `| name | value |\n|---|---|\n| clientSecret | X |`, `pwd,X`, `credentials,X`
- `INSERT INTO s (key, value) VALUES ('DB_PASS','X');`, `COPY t (id, credentials) FROM stdin;`, `DB_PASS varchar(64) DEFAULT 'X'`
- `<property name="pwd">X</property>`, plist `<key>passwd</key>`, `variable "DB_PASS" { default = "X" }`, `"requirepass": "X"`, `**db_password**: X` (md label)
- AsciiDoc `|===` table with a password column (no rule at all)
Keys that leak in the column/row formats: dbPassword, db.password, pwd, DB_PASS, smtp_pass, clientSecret, aws_secret_access_key, authToken, MYSQL_ROOT_PASSWORD, requirepass, X-Auth-Token, sessionSecret, PGPASSWORD, admin_pw, salt, credentials.
Cause: `_DOC_KEY_ALT` :2920, `_TABLE_KEY_CELL_RE` :2925, `_SQL_SECRET_COLUMN_RE` :647, `_NAMED` :4694.
Fix: one predicate (`_secret_name` / `_ENTRY_NAME_RE` with the same suffix exclusions) for every header cell, row key, column and entry name.

## R6 P0 Whole-file secrets and config names still indexed
Repro: build with `api-key.txt`, `.vault_pass.txt`, `vault-pass` (file = the password) -> served in clear by rag and repo_read. `.flaskenv` `SECRET_KEY=Qz05w;mK9v` and `.dev.vars` `API_TOKEN=Qz06w;mK9v` -> whole value in artifacts (their `_file_kind` is "", so SC-1 does not apply).
Cause: SECRET_EXACT_NAMES security.py:90; `_file_kind` :4543. All case variants of the names already listed are skipped (checked).
Fix: add the `-`/`_`/leading-dot spellings and `.dev.vars`; give `.flaskenv`/`.dev.vars` kind env.

## R7 P1 Quoted values cut or missed at escapes and, in name/value entries, punctuation
Repro:
- YAML `password: 'Qz7a''mK9v'` -> unchanged; SQL `PASSWORD 'Qz7a''mK9v'` -> `'[REDACTED]''mK9v'`
- `[{"name":"password","value":"Qz7a\"mK9v"}]` -> `"[REDACTED]"mK9v"`
- `[{"ParameterKey":"password","ParameterValue":"Qz7a,mK9v"}]` -> unchanged; `{"key":"password","value":"Qz7a${x}mK9v"}`, `"Qz7a{x}mK9v"` (Postman, HAR, ECS) -> unchanged
- TOML/tfvars `password = "Qz7a://mK9v"` -> unchanged
Cause: NAME_VALUE_RE :877 (`[^"'\s,}]`); quoted rules end at the first quote, not knowing `''`/`\"`; `_NON_SECRET_QUOTED_RE` `://`.
Fix: one quoted-scalar pattern (`''` and backslash escapes) used by every quoted-value rule; exclude `://` only when it starts a URL.

## R8 P2 Digits-only passwords (SC-9 says redacted in data formats) stay visible
Repro: `password: |\n  83171234`; `requirepass 83171234`; `id,password\n1,83171234`; SQL INSERT `'83171234'`; md table; `PASSWORD := 83171234`; and every file of kind "" (.tf .tfvars .hcl .jsonc .json5 .ipynb .plist). 45 of 146 formats.
Cause: `_DIGIT_PASSWORD_RE` :4720 runs only from `_config_spans`, only next to its own separators; `_file_kind` :4543.
Fix: apply the digit test to the value span of every structural rule, and classify those suffixes as data.

## R9 P2 Ordinary references and settings are redacted
Repro:
- unquoted `password: /run/secrets/db_password`, `secret/data/app/db`, `arn:aws:secretsmanager:...`, `/prod/db/password`, `env:DB_PASSWORD`, `$env:DB_PASSWORD`, `password: !env_var DB_PASSWORD_2`
- `passwordFile: /run/secrets/db_password`, `existingSecret: db_password_v2`, `passwordKey: my-db-secret` (only snake/kebab `_file` is exempt)
- under `credentials:`: `role_arn: arn:aws:iam::...`, `tokenEndpoint: a.example.com/v2`, `kind: basic_v2`
- `access-tokens = github.com=${{ secrets.GITHUB_TOKEN }}` (viper CI) -> `[REDACTED] secrets.GITHUB_TOKEN }}` (syntax broken)
- .NET `publicKeyToken="89845dcd8080cc91"` (Dapper App.config)
Cause: `_SECRET_REFERENCE_RE` :4521 is narrow; `_FILE_KEY_RE` :1545 needs a separator; `_NON_SECRET_CHILD_RE` :4807.
Fix: one reference test (absolute paths under /run|/etc|/var or with 2+ segments under a pointer key, `arn:`, `env:`, `${{`), camelCase pointer suffixes (`File|Path|Key|Secret(Name|Ref)`), publicKeyToken exempt.

## Coverage
- Matrix: 146 format templates x 102 value shapes (key `password`) + x 52 key spellings = 21,438 files. 865 skipped as secret names (.env*, *.tfvars).
- All in one real `repo2graph build` (jsonl, overview, html, graphml, cypher, sqlite), every output file searched: matches the in-process run except R1 (135 extra HCL cells) and 2 fragment collisions.
- Separate builds: file names, BOM, CRLF, UTF-16; rag, query and MCP dispatch (map, search, find_symbol, read, neighbours, blast_radius, resources).
- UTF-8 BOM and CRLF: no leak specific to them. UTF-16 LE/BE without BOM skipped as binary; no leak seen from UTF-16.
- Syntax: line counts unchanged in every redacted cell; redacted text stayed inside the value except `.ipynb` `%env` (eats the `\n` escape, P3), one pg conninfo cell and one contrived SQL column.
- Markdown/RST/AsciiDoc headings and `kind: Secret`: no leak.
- Over-redaction: 26,280 generated reference cells; 1,029 corpus config/doc/data files, 121 hits (mostly real test credentials).

## Not reported / not covered
- Excluded as by design or my own artefact: quoted or block values containing spaces (JSON_SECRET_RE treats spaces as prose; single-line `"password": "a b c"` does stay visible, decide if wanted); `;Word=` cut (SC-1 keeps it); quoted letters-only and short (SC-9); Helm `default` under a non-secret name.
- Not covered: MCP over stdio, --git-history/--incremental, Neo4j push, performance, very large/minified files, rendered Helm.
