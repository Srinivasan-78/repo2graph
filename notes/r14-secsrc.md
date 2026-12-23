# r14-secsrc: secrets in source code (review of /home/user/wt/rev-sec, no repo edits)

All values are fake and built at runtime. File:line refers to repo2graph/security.py unless noted.
S1-S9 are only partly closed: the forms are recognised, but several value shapes and layouts still leak (P0-1 to P0-4).

## P0

### P0-1 Context-rule rejects random values because of one edge character (base64 padding)
- Repro: `assertEquals("<base64 ending in =>", cfg.getPassword());` is unchanged. Also `[ "$PASSWORD" = "..=" ]`, `login "admin", "..="`, `fun apiKey() = "..="`, `assert_eq!("..=", cfg.secret_key)`.
- Also unchanged: a mixed value ending in `_ - . :`; a value starting `. # ~ % $` (bcrypt `$2b$10$..`) or `X-`; a value holding a backslash.
- Expected: redacted. A 32-byte base64 key always ends in `=`.
- Cause: `_CONTEXT_REJECT_RE` :3135-3146 (`[:=]$`, `[-_.]$`, `^[$%/~<{#.\[]`, `^X-`, `\\`). Every S2/S4/S6/S8 route goes through `_context_value_ok`.
- Fix: a value that is mixed-class or base64-shaped with 16+ characters (padding included) skips the name, prefix and suffix rejects. Keep them for word-like values.
- In the main matrix, base64 leaked for all 12 names in every form covered only by this rule.

### P0-2 Hyphenated passphrase next to a secret name reads as "a name"
- Repro: `client.set_password("correct-horse-battery-staple-42")` is unchanged. So are `config.setPassword(..)`, `os.getenv("PASSWORD") or ".."`, `{"password": ".."}` in Go and py, and `assert cfg.password == ".."`. Plain `password = ".."` is redacted.
- `rag` returns it (e2e `passph`).
- Cause: `_CONTEXT_NAME_VALUE_RE` :3176 in `_context_value_ok` :3197. S3 exempted only UUIDs.
- Fix: exempt values with 3+ separated words plus a digit segment when the naming word is password, passwd, pwd or passphrase. `db-credentials-v2` under secretName/key names stays.

### P0-3 Code lines starting `#` or `*` are skipped as comments
- Repro (value a UUID): `#expect(cfg.password == "U")` (Swift), `#define LOGIN() client_set_password("U")` (C), `#[test] fn t() { assert_eq!(cfg.password, "U"); }` (Rust), `*password == "U"` (Go/C). All unchanged. `expect(..)` without `#` is redacted.
- `rag` returns it (e2e `swift_expect`, `go_deref`).
- Cause: `_COMMENT_LINE_RE` :3173, used by `_context_spans` :3317.
- Fix: a comment is `//`, `/*`, `*` followed by space, `/` or end of line, and `#` only when not followed by `[`, `define`, `expect` or `require`. Better: pass the path and treat `#` as a comment only in hash-comment languages.

### P0-4 Secret name and literal separated by ordinary declaration syntax
All unchanged, mixed value:
- `password: str = \` then `"X"` on the next line (also `self.password: str`, `Optional[str]`). The untyped form and the `(`-wrapped form are redacted.
- Rust `const PASSWORD: &[u8] = b"X";`, `&[u8; 18] = b"X"`, `&'static [u8] = b"X"`, `[u8; 18] = *b"X"`.
- Allman getters (C# default style, also Java, C++): `string GetPassword()` / `{` / `return "X";` / `}`. All 9 value shapes leaked. The same-line brace is redacted for mixed values.
- Go getter with a comment line between head and `return`.
- Attribute defaults in an object or array: `@Column({ default: "X" })` / `password: string;`, `@Prop({ type: String, default: "X" })`, PHP `#[ORM\Column(options: ['default' => 'X'])]` / `private string $password;`.
- Text block closing on the value line: `String password = """` / `    X""";`.
- `rag` returns it (e2e `annot_cont`, `rust_bytes`).
- Cause: `_BODY_LITERAL_RE` :4091 and `_GETTER_HEAD_RE` below it look one line up only. `_DEFAULT_ARGUMENT_RE` :4066 wants `default=`, not `default:` or `=>`. The assignment rules do not cross `\`+newline after a type annotation and do not accept `[u8]` types with `b"`.
- Fix: before the name rules, normalise a logical line. Join `\` continuations, skip lone `{` and comment lines when looking for a getter head, accept `:` and `=>` after `default` in annotation args, and let a `[..]` type sit between name and `=`.

### P0-5 JS/TS export statements with only backtick literals are written raw to parse.cache.json
- Repro: a `.ts` file with `export class K {` / ``  private apiKey = `X`; `` / `}`. Run `build`. `agent/parse.cache.json` holds X in `parsed.import_details[].raw` and `.name`. `chunks.jsonl` is correctly redacted.
- Also reproduced with `export function connect() { const password = `X`; ... }` and `export default { apiKey: `X`, }`.
- Expected: no index file holds X. Actual: written to the index (not seen served by `rag`).
- Cause: repo2graph/parse.py:1440 `_safe_import` scans the whole statement only if it contains `"` or `'`. Otherwise it judges `\w{16,}` words with no context.
- Also hit by comments in quote-less imports (`from x import (y,  # password=X`, Rust `use a::{ b, // secret_key = X`).
- Fix: run `redact_content(raw)` on the whole statement whenever it has a quote, backtick, `=` or comment marker. Word-by-word only for a bare single-line import. Apply the same to `name`/`alias`.

## P2

### P2-1 Type annotations and code references redacted as unquoted values (breaks cited code)
- `struct A { tokens: TokenStream, }`, `fn f(mut token: TokenTree, ..)`, Swift `serverKeys: [SecKey])`, `let tokens: [String]`, Kotlin `password: CharArray,`, TS `f(token: TokenKind2)`.
- `let token = Token::Whitespace;`, `let token = tokens[pos_1];`, PHP `const INVALID_TOKEN = PasswordBroker::INVALID_TOKEN;`, `"token={$this->token}"`.
- Go `var secrets = gin.H{`, `var apiKey = [...]byte{"X"}` (the `[...]byte{` is eaten), Python `pass_context = jinja2.contextfunction`, `LicenseKey = MalformedKey,`.
- Cause: `_unquoted_spans` :2837 and `_is_annotation_or_reference` :1610.
- Fix: keep a value that is a whole type or reference expression (`A::B`, `a.b`, `a[i]`, `[T]`, `T{`, `{$x->y}`, PascalCase identifier before `,` `)` `}`), allowing digits in identifiers.

### P2-2 Quoted non-secrets redacted
- `token_url = "/api/v1/oauth2/token"`, `password_field = "password1"` (the non-secret-suffix test applies only to non-plain values, :4362 in `scan_content_secrets`).
- `publicKeyToken="89845dcd8080cc91"` (every .NET config or assembly reference).
- Swift interpolation `accessToken: "a\(refreshCount)"`.
- `'password' => ['SQLCMDPASSWORD' => $x]`, `assertSame('argon2id', password_get_info($v)['algoName'])`, `LicenseKey = Tests.WellFormedKey,`, a commit hash in a Markdown link on a line mentioning "token".
- Fix: apply `_NON_SECRET_SUFFIX_RE`/`_POINTER_SUFFIX_RE` regardless of `plain`. Add `publickeytoken` to the never-secret keys. Treat `\(`, `{$` and `#{` interpolation and env-style ALL_CAPS names as references.

### P2-3 A closing quote is read as an opening quote
- PHP `$x = 'DB_PASSWORD='.$encrypter->encryptString('1')."\n";` becomes `'DB_PASSWORD='[REDACTED:CREDENTIAL_ASSIGNMENT]'1')`. Code is redacted and the quoting is broken (5 corpus lines in laravel).
- Cause: the quoted-value rules (`ASSIGNMENT_RE` :1389 area) match `=` inside a literal, then the quote that ends it.
- Fix: reject a match whose key and separator sit inside a literal that the "opening" quote closes (check against the line's literal spans).

### P2-4 Not idempotent: a second pass relabels vendor markers, and `rag` does this
- `password = "sk_live_..."` gives `[REDACTED:stripe_key]`. Running again gives `[REDACTED:CREDENTIAL_ASSIGNMENT]` and count 1. Same for github and aws keys.
- e2e: chunks.jsonl says `stripe_key`, `rag` prints `CREDENTIAL_ASSIGNMENT`. 1982 of 25596 matrix cells were non-idempotent.
- Cause: no rule skips `[REDACTED:..]` values (`redact_content` :4897; query.py `_redact_once` re-runs it).
- Fix: drop findings whose span is exactly a `[REDACTED:\w+]` marker.

## Covered
- Main matrix: 25,596 cells (14 language groups, about 260 forms, 12 names, 9 value shapes).
- S4-S9 and layout forms: 1,674 cells.
- CRLF, tab-indent, tab-separator, unicode-prefix and long-prefix variants of about 8,500 cells each: no CRLF or tab leaks, no line-count or CR-count changes. Long-suffix and U+2028 variants: 2,133 cells each, no line-count changes.
- Must-not-change: 130 cases.
- Corpus: 8,466 files, 349 redactions on 342 changed lines, line counts intact, 4 files non-idempotent. Judged by collapsed pattern: most are fake or test credentials (URL userinfo, fixture passwords, JWTs, cookies). The false positives are the ones listed in P2.
- Real `build` + `rag`: 10-file repo with a 1,400-line function, a minified line, CRLF and a triple-quoted value. Those last three were redacted.
- Incremental vs clean build: chunks, nodes, edges and bm25 are byte-identical (only timestamps, build_id and checksums in manifest, changelog and local.json differ).
- CPU: 56 adversarial units for the new rules at about 48 kB and 192 kB, as .py and .kt. None superlinear (ratio over 7) or over 5 s.

## Not covered
- MCP server output.
- Dart, Elixir, R, Objective-C. Vue, Svelte, ipynb, HCL.
- UTF-16/BOM files.
- Vendor-token formats from S1 (only sk_live, ghp and AKIA were touched).
- Config and data formats (other slice).
- Full pytest, ruff and mypy (review only).

Scripts are next to this file: gen.py, var.py, var2.py, fp.py, corpus.py (output corpus.txt), e2e.py, exp.py, cpu.py, p*.py.
