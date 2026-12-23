Reference 3 of 3: secrets findings to finish (SC on r13/secconf, S and O on r13/secsrc). All values are fake. Do not reply; keep working.
  
  # r13 sec-config: redaction in config/infra/CI/data/docs files (snapshot 26ecadfe)
  
  Method: sec-config/matrix.py (437 templates, 1403 cells, 71 must-not-change), wave2.py (punctuation/short/letters/digits/CRLF, 5244 cells), wave3.py (file names, extra layouts).
  All through a real `build`, checked against every index file; rag spot-checked. Every failing cell: sec-config/failing_cells.tsv (waves 1-2); wave 3 cells are listed below.
  Code: repo2graph/security.py.
  
  ## SC-1 P0 Unquoted value is cut at ; & ( ) ' "  (very common: strong passwords use these)
  `password: Winter2024;Summer99` -> `password: [REDACTED];Summer99`. Head under 6 chars leaks whole: `password: Ab1;Winter2024`, `password: Pa(ss)w0rd123`, `DB_PASSWORD=K9&mQ2vL8pRt`, `password: Winter2024(Summer99)` (nothing redacted).
  Cause: `_UNQUOTED_VALUE_CHAR` (:1322) is used for every file type. About 175 templates each for ; ( &: dotenv samples, YAML of every dialect, compose, CI, k8s ConfigMap, ansible, properties, ini/cfg/my.cnf, Dockerfile ENV/ARG, Makefile, Procfile, systemd, .npmrc-like, md/rst/adoc code blocks (tsv: *:semi|paren|amp).
  Fix: in line-based data formats the unquoted value runs to whitespace/EOL. Keep the narrow class for code. Keep `;Word=` (connection strings) and a `)` that closes an opener as stops.
  
  ## SC-2 P0 Quoted key with unquoted YAML value (common)
  `'password': Winter2024!`, `"db-password": Winter2024!`, `"api_key": v`. Nothing redacted. JSON_SECRET_RE (:1306) wants a quoted value; UNQUOTED_SECRET_RE (:1323) wants `[:=]` straight after the key.
  Fix: allow an optional closing quote between key and separator in UNQUOTED_SECRET_RE.
  
  ## SC-3 P0 `curl -u user:pa@ss` with @ in the password (common)
  `curl -u admin:P@ssw0rd123 https://x` and `--user 'admin:Welcome@4029'`, `-u elastic:Sup3r@Secret1` are unchanged in .sh and .md, and `rag` returns them. `#`, `!`, `$` are redacted.
  Fix: the `-u/--user` value is the whole shell token after the first ':'.
  
  ## SC-4 P0 "name value" separated by whitespace or layout (common in daemon configs)
  properties `db.password X` and `db.password=\<newline> X`; Apache `AuthLDAPBindPassword X`; Caddy `header_up X-API-Key X`, `basicauth { admin X }`, `dns cloudflare T`; yarn v1 `"//r/:_authToken" "X"` (also `_password` in .yarnrc); .fetchmailrc `password "X"`; redis `masterauth X` (and `requirepass` for some shapes); pgbouncer userlist `"user" "X"`; .http `Authorization: Basic user X`; nginx `map $http_x_api_key ... "X" 1;`, `secure_link_md5 "$uri X"`; Dockerfile `useradd -p X`; .pgpass-style `host:port:db:user:X` (.sample).
  Cells: c_props_space, c_props_cont, w_ap_ldap, w_caddy, w_caddy_tls, w_caddy_hdr2, c_yarnrc1, c_pgbouncer, y_k_masterauth, y_k_requirepass, w_http_basic, w_rest_basic, w_ngx_map, w_ngx_secure, d_run_pw, u_pgpass_like.
  Fix: one directive rule for config files: a line whose first or second token is a secret name (incl. *Password, *auth, header names) redacts the following token(s). The niche ones (nginx map, useradd) can be skipped.
  
  ## SC-5 P0 Tables and SQL (common in dumps and fixtures)
  `key,value` / `DB_PASSWORD,X`; `;`-separated CSV with a password column; `COPY t (id, password) FROM stdin;` rows (pg_dump default); `api_key text DEFAULT 'X'`; RST simple table with a Password column.
  Cells: v_kv, v_semi, s_copy, s_default, m_rst_table.
  Fix: extend the existing column logic (`_doc_secret_spans`/`_sql_insert_spans`) to `;` CSV, name,value rows, COPY blocks, column DEFAULT, RST simple tables.
  
  ## SC-6 P0 Secret names missing from the vocabulary (moderately common)
  `credentials: Winter2024!` (and prometheus `authorization: {credentials: X}`, all shapes), pagerduty `routing_key:`, web.config-style `validationKey=`/`decryptionKey=`, HAR `{"name":"Cookie","value":"sessionid=X"}`.
  Cells: y_k_credentials, y_prom_bearer, y_alert_pd, x_machinekey, j_har_cookie.
  Fix: add `credentials` to UNQUOTED_SECRET_RE, routing_key and validation/decryption key to _QUALIFIED_KEY vocabulary, run the cookie rule on name/value pairs.
  
  ## SC-7 P0 Mapping under a credentials/auth parent (moderately common)
  `credentials:\n  admin: Winter2024!`, `auth:\n  basic:\n    admin: Winter2024!` unchanged (`secrets:\n database: X` is caught).
  Fix: treat scalar children of a `credentials:`/`secrets:`/`basic_auth` mapping as secret, except known non-secret child names (username, user, *name, *file).
  
  ## SC-8 P0 Secret files that are indexed with the value in clear (moderately common)
  Confirmed leaking: vault_pass.txt (only `.vault_pass` is listed), api_key.txt, apikey.txt, tokens.json (`token` must be a whole word), apikeys.json, shadow, settings-security.xml (Maven master password), .yarnrc (see SC-4). keys.json also leaks but the code comment says it is kept on purpose.
  Also not classified, but content rules covered my sample: netrc, .dockerconfigjson, .dev.vars, .flaskenv, rclone.conf, sftp.json, wg0.conf, group_vars/*/vault.yml.
  Fix: add these exact names to SECRET_EXACT_NAMES (:90).
  
  ## SC-9 P2 (policy decision) Letters-only, digits-only and short values under an explicit secret key
  `"password": "84729105"`, `password = "qwfpabcdezxv"`, `"password": "Ab13!x"` (6 chars) unchanged in quoted/JSON/code-like forms (277 templates lower, 246 digits, 89 short). Unquoted YAML digits are redacted, so behaviour differs by quoting. Deliberate i18n guard in `_json_secret_value_ok` (:1579).
  Possible fix: in data config files (not locale dirs/*.json i18n), when the key is exactly password/passwd/pwd (with affixes), redact any single token of 6+ chars that is not the key word or a placeholder.
  
  ## SC-10 P2 Over-redaction of references and ordinary config
  `password: !vault secret/data/app`, `vault:secret/data/app#password`, `ref+vault://...`, `sm://...`, `projects/p/secrets/db/versions/latest`, `passwordFile: ./conf/pw.txt`, `SECRETS_DIR := ./deploy/secrets-v2`, apt `passwd=1:4.13+dfsg1-4`, `editor.semanticTokenColors: monokai-v2`.
  Fix: treat `scheme://`/`scheme:path#key` references, `./` paths and `projects/*/secrets/*` as non-secret.
  
  ## Smallest rule set
  1. Format-aware unquoted value end (SC-1). 2. Quoted key + unquoted value (SC-2). 3. curl -u takes the whole token (SC-3).
  4. Directive "name value" rule (SC-4, part of SC-6). 5. Table/COPY/DEFAULT columns (SC-5). 6. Vocabulary + credentials-mapping children (SC-6, SC-7). 7. Filename list (SC-8).
  
  ## Not covered
  MCP server output, bm25/overview beyond byte search, CRLF beyond rand/human values (no CRLF-only leaks seen), UTF-16/BOM files, minified/huge files, performance, YAML anchors referencing across documents.
  Design notes, not findings: .env*, .envrc, .vscode/, *secret*.yaml, *credential*.toml are skipped from the index entirely (so Helm templates/secret.yaml is not indexed).
  
  # sec-source: redact_content on source code (26ecadfe)
  
  Scripts and full cell lists in `sec-source/`: `gen.py` (18 languages x forms x 15 names x 5 spellings, 23607 cells), `cells-matrix.txt` (every leaked matrix cell), `run2.py` (value shapes, connection strings), `run3.py`/`cells-forms.txt` (targeted forms), `run4.py`/`cells-tokens.txt` (gitleaks token formats), `run5.py` (names, must-not-change), `e2e.py` (build + rag + artifacts). Line numbers are repo2graph/security.py.
  e2e: one example each for S1-S9 is served by `rag` and written to the artifacts.
  
  In the matrix, `connection_string`/`pass` as bare names with a random value make up most leaked cells (not reported: a real connection string is a URL/DSN and those are all redacted; `pass` is ambiguous). Comment lines, `=>` and concatenation failures are KNOWN.
  
  ## S1 P0 - vendor token formats with no surrounding name are served (common in code: client constructors, lists, comments)
  Repro: `redact_content('x = "gldt-' + <20 alnum> + '"')` -> unchanged (also `f("..")`, `// ..`, bare). Observed for ~90 gitleaks formats; full list in `cells-tokens.txt` (drop `slack-app`: the real `xapp-1-A...` form is redacted).
  Distinctive (safe to add as prefix rules): p8e-, pat<14>.<64hex>, LTAI, AKCp, cmVmd, ABSK, bedrock-api-key-, <3>8Q~<34>, CLOJARS_, v1.0-<24hex>-<146hex>, dapi<32>, doo_v1_, dor_v1_, duffel_live_/test_, dt0c01., EZAK/EZTK, EAA[MC], FLWSECK, fo1_, fio-u-, glcbt- gldt- glffct- glft- glimt- glagent- gloas- glptt- GR1348941 glrt- glsoat- _gitlab_session=, eyJrIjoi, pat.<22>.<24>.<20>, HRKU-AA, api_org_, ico-, oy2<43>, sha256~, pscale_(pw|tkn|oauth)_, pnu_, rdme_, rubygems_, tk-us-, xkeysib-, sntryu_, sm_aat_/sm_pat_, shippo_live_/test_, shpca_/shppa_, xoxe-1-, xoxo-, SK<32hex>, sgp_, <..>_mmk, AQVN, sqp_/squ_, tskey-, key-<32hex>, <32hex>-us<N>, A3-.. (1Password), sc_..acc- (authress), 4b1d<38> (clickhouse), API-<26 A-Z0-9>.
  Lower priority / FP-prone: s.<24> (vault legacy), t1., YC, <15digits>|<27> (facebook), base64-wrapped JWT, `curl -u user:pw` inside a plain string.
  Fix: extend CONTENT_SECRET_PATTERNS (:~60-226) and _PATTERN_NEEDLES (:444) from this list, keep each length-exact.
  
  ## S2 P0 - `to` / `->` pairs (Kotlin, Scala)
  `mapOf("password" to "X")`, `mutableMapOf("api_key" to "X")`, `Map("password" -> "X")` (scala: access_key, private_key, pwd, signing_key, encryption_key, credential), `password to "X"`, multi-line mapOf. Very common in Kotlin/Scala.
  Cause: `to` and `->` are not value separators (_VALUE_BEFORE_RE :2995 and the assignment rules). Fix: accept `\sto` and `->` there.
  (Related, borderline KNOWN: `"signing_key" => "X"` / `credential` in PHP/Ruby hashes leak while `password =>` is redacted.)
  
  ## S3 P0 - lowercase UUID secrets read as "a name" by the context rule
  `assert cfg.client_secret == "3f2b9c1e-7a4d-4e8b-9c2a-1d5e6f7a8b9c"` leaks, 500/500 random UUIDv4. Same for `===`, `.equals`, `assertEquals("<uuid>", cfg.password)`, `expect(..).toBe`, `XCTAssertEqual`, `EXPECT_EQ`, tuple/pair lists `("password", "<uuid>")`, `[["password", "<uuid>"]]`, `.orElse`, ternary, and bare `setPassword("<uuid>")` / `SetApiKey("<uuid>")` (JS, Go, C#): 201 cells in `cells-uuid.txt` (every one where a mixed value is redacted only by the context rule).
  Cause: _CONTEXT_NAME_VALUE_RE (:3007) fullmatches any hyphenated lowercase hex with segments <=20; used by _context_value_ok (:3023). Fix: exempt the 8-4-4-4-12 UUID shape there.
  
  ## S4 P0 - paren-less calls (Ruby, Lua, shell, PowerShell)
  `config.password "X"`, `config.api_key "X"`, `secret_key_base "X"`, `set_password "X"` (ruby/lua/sh), `client:set_password "X"`, `set_password "admin" "X"`, `login "admin", "X"`, `Set-Password "X"`, `Set-ApiKey -Value "X"`. (Line-start `password "X"` and `set :password, "X"` are fine.) Common in Chef/Capistrano/Rails DSLs.
  Fix: treat `<secret name>[ \t]+"literal"` (dotted/colon/`set_` receiver at statement start) as a positional secret argument.
  
  ## S5 P0 - literal prefixes/delimiters between `=` and the text
  Rust `r#"X"#`; one-line `"""X"""` / `'''X'''` (py, C#, Java, Kotlin, incl. `"""X""".trimIndent()`); Swift `#"X"#`; C/C++ `u8"X"`, `L"X"`; SQL `N'X'`; Ruby `%q(X)`, `%(X)`, `<<~S`; PowerShell here-string `@"`.
  Common: `"""`, `N'..'`, `r#`; rest uncommon. Fix: let the quoted-value rules allow a prefix `(?:r#*|u8|[LN]|#)?` and triple quotes; `%q(`/`%(` as a quote pair.
  
  ## S6 P2 - comparisons/assertions not covered by _VALUE_AFTER_RE / _VALUE_BEFORE_RE
  `assert_equal "X", cfg.password` (ruby paren-less), `cfg.password shouldBe "X"`, shell `[ "$PASSWORD" = "X" ]`, `!=`, `test "$SECRET" = "X"`, PowerShell `$password -ne "X"`, `case password when "X"`. Fix: add `shouldBe`, `-eq|-ne`, `[ .. ] =/!=`, and the paren-less assert_equal form.
  
  ## S7 P2 - annotation / default value on the line(s) before or after the secret name
  `@Value("X")\nprivate String password;` (java, kotlin `lateinit var secret`, js), `[DefaultValue("X")]\npublic string Password`, `#[DefaultValue('X')]`, `@Column(.., defaultValue = "X")\nString password;`, commander `.option("--password <p>", "desc", "X")`; SQL column default `password VARCHAR(64) DEFAULT 'X'`, `SET DEFAULT`, SQLAlchemy `server_default=`.
  Fix: one rule "annotation literal binds to the declaration that follows"; one for `<secret column> <type> .. DEFAULT '..'`.
  
  ## S8 P2 - getter whose literal is on its own line
  `String getPassword() {\n return "X";\n}`, Ruby `def password\n "X"\nend`, Swift computed var, Lua, Rust `fn api_key() -> String {\n "X".to_string()`. One-line forms are redacted (except C# `=> "X"`, KNOWN `=>`).
  
  ## S9 P2 - secret names missing
  assignment/dict/call: aes_key, crypto_key, storage_key, subscription_key, passcode, mnemonic, seed_phrase (also pin_code, otp_seed). Call only (`set_X("..")`): passphrase, db_pass, dbPass, smtp_pass, adminPass, psk, salt, pepper, account_key.
  Fix: add to _QUALIFIED_KEY (:191) / _CONTEXT_NAME_RE (:2948).
  
  ## O1 P2 - over-redaction: tokenizer settings
  `tokenize = "whitespace_tokenizer_v2"`, `tokenized = ..`, `tokenization_mode = ..`, `Tokenize: ".."` are redacted. Fix: _NEVER_SECRET_KEY_RE (:1446) `tokeni[sz]` instead of `tokeni[sz]er`.
  
  ## O2 P2 - over-redaction: dotted references containing a digit
  `api_key = settings.API_KEY_V2`, `password = config.db.password2`, `password = form.password1.data`, `secret = Config.SECRET_V2;`, `password: user.password2,` become [REDACTED:CREDENTIAL_UNQUOTED] (Django's password1 is common).
  Fix: in _unquoted_not_secret (:2655) keep a _DOTTED_PATH_RE value whose segments are short identifiers.
  
  CPU: 8 adversarial units at n=2000 and 8000 all scale linearly (max 3.9 s at n=8000 lines of UUID comparisons).
  
  Not covered: gitleaks rules that need context (keyword + generic value), multi-value positional APIs, Dart/Elixir/R/Objective-C.
  

