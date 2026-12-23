Reference 1 of 3: severity rubric and KNOWN list for reviewers. Do not reply; keep working on step 1. Save it outside the repo so subagents can read it. The 'being fixed right now' items refer to work that is in the pushed branches.
  
  # Severity rubric (report P0-P2 only)
  - P0: data loss or deletion of user files; a secret or secret-dir content served to an LLM/MCP client or written to a committed artifact; crash or hang on common, valid input; release/CI pipeline broken; a confidence-1.0 edge or test selection that is wrong on common code.
  - P1: crash on uncommon but valid input; a documented feature producing wrong output; >10x slowdown on realistic input (seconds -> minutes); exception/traceback shown to a user for a usage error; affected-test selection silently missing tests.
  - P2: wrong edge-case output; misleading or wrong error/warning message; docs contradicting behaviour; risky new branch with no test; nondeterministic output.
  - NOT REPORTED (P3): style, naming, comments, heuristic precision tradeoffs of call resolution (low-confidence guesses), performance under 2x, anything already listed in KNOWN below.
  
  # KNOWN / decided (do not report)
  - MCP numeric args (k=-1, hops=-1, limit=0, min_confidence=5) accepted silently.
  - A git rename counts as a deleted file for affected-tests (intentional: callers of the old path are unseen).
  - Secrets split across string concatenation ("A" + "B"); zero-width/fullwidth chars inside secret KEY names; repo2graph's own code false positives (token_count_method etc.).
  - Untracked files are not in `diff --affected-tests` (an in-repo index dir is untracked, so flagging it fires on every run).
  - `--force` deletes every file in the output dir (documented); home, its ancestors, drive roots and dirs holding .git are refused.
  - graph diff over-reports a file move when only some symbols paired (GD-4); backslash in POSIX filenames normalised to / (GD-7).
  - Same-size same-mtime edit missed by index-status (documented limit).
  - docs/mcp.md "fourteen gallery repositories" ambiguity range (measured on 14; not re-measured).
  - A cut piece of one very long (minified) line is marked `[fragment: ...]` in its cite but does NOT set the pack's `truncated` (a larger budget would not help).
  - The multi-line secret rule does not redact a passphrase containing spaces inside a YAML block or triple-quoted string (prose would otherwise be redacted); single-line rules still apply.
  - Dynamic dispatch (`getattr(module, name)`, `importlib`, string-keyed registries) is unseen by the graph and by affected-test selection (documented in README).
  - A vite/vitest config with an unrelated `include:` may flag affected-test selection incomplete (a false positive, safe side).
  - Rust inline tests reached by a change are flagged incomplete rather than selected by name.
  
  ## KNOWN after round 3 (do not report)
  - `diff OLD NEW` (two index dirs) flags `truncated` whenever either build skipped files (dotfiles, binaries, vendor, include/exclude filters): neither build hashes what it skipped. By design until builds record skipped-file hashes.
  - A file containing `kind: Secret` has all its `data:`/`stringData:` values redacted, even where the match is a reference (over-redaction is the safe direction).
  - Two routes that differ only in a secret value merge into one node after redaction.
  - Kotlin calls inside receiver lambdas (`x.apply { m() }`) do not bind to the receiver's method (no type inference for lambda receivers).
  - The unique-global-name tier: a method call on an untyped receiver binds to the only same-named method in the repo (e.g. `builder.use` -> `Sinatra.use`). Core design; report only if a specific narrower rule (builtins, stdlib, self-class preference) is wrong.
  - A function calling both `foo()` and `foo!()` (Rust) loses the macro edge. Go `var a, b = f, g` is skipped. Scala 2 brace `given x: T with {` is a grammar parse error.
  - Symbols that exist only in a non-taken `#if`/`#else` branch may be dropped when blanking that branch parses better.
  - Ruby bare calls in conditions/arguments (`if valid`, `puts helper`) are not calls; only statement-position bare calls to a same-class method.
  - Lua calls through a require alias with a different name (`m.f()` for table `M`) get no edge.
  
  ## KNOWN after round 4 (do not report)
  - Pattern-based redaction misses values with no secret-looking name or context: Go `k := []byte("X")`, Markdown prose like `admin / X`, JSON `private_key_id` (an identifier; `private_key` itself is redacted). Report a leak only if the surrounding text names it as a secret (key/column/flag/header/attribute name) or the value has a known token prefix/format.
  - SQL `INSERT` without a column list is not redacted by column.
  - Rust: a generic type parameter is recognised by short name only; methods reached through blanket impls or `Deref` are not resolved; primitive paths (`f64::x`) behave as before.
  - Java chained calls on JDK results are low-confidence guesses (even when the repo method is right); a bare `iterator()` under a JDK superclass is not covered.
  - JS/TS `this.x()` reaches an object-literal property in another file only if the caller imports that file.
  - TESTS edges are recorded on the class, not propagated to its constructors.
  - Two-dir `diff OLD NEW` is advisory (flags incomplete whenever builds skipped files).
  
  ## KNOWN after round 5 (do not report)
  - By design since round 5: a member call `x.m()` on a receiver whose type is unknown that matches a single repo method by name is confidence 0.5 + ambiguous, not 1.0. This applies even when the guess happens to be right (Go factory returns, Rust builder chains, DI). Report a 0.5 guess only if it is WRONG and a narrower rule could exclude it cheaply (stdlib/DOM/framework receivers), as P2. Report a 1.0 edge on an unknown receiver as a bug.
  - `rag` defaults to `--min-conf 1.0`, so it does not expand through 0.5 guesses (documented).
  - Secret-context rule precision trade-offs: literals < 8 chars (unless a specific rule catches them), comment lines, values after `=>`, backtick literals as later arguments are not redacted by the general rule.
  - `setupFiles: [SETUP]` with a non-literal entry flags every JS/TS change incomplete; unittest `load_tests` is flagged, not selected; Rakefile test tasks and Cypress default supportFile are not read.
  - A test-runner config that imports app code makes changes to that code select all tests under the config's folder (errs toward more tests).
  
  ## Added in round 7 (accepted, do not report)
  - A receiver local bound to a call result (`router := New()`, `let x = f()`) is not typed: no return-type inference. Edges through it are 0.5/ambiguous, not 1.0.
  - Receiver type lookup falls back to the whole file when the enclosing function and class fields say nothing.
  - `query`/`rag`/MCP serve an index with an old parse cache format without a note (`index-status` flags it; `doctor` has no freshness check by design).
  - Junction-loop dedupe in git mode is Windows-only (POSIX symlink handling unchanged).
  
  ## Added in round 8 (accepted, do not report)
  - `x = f()` leaves x untyped only when f is a repo-defined function; an unknown `name(` still counts as a constructor/type.
  - Go interface conversion `w := ResponseWriter(writer)` types w as the interface (no implementor inference).
  - A builtin-method name (e.g. `fetch`) stays 0.2 even with a typed receiver.
  - Secrets: an unquoted capitalised identifier after a secret key followed by `,` `)` `|` `=` is a type annotation, kept. Under a secret YAML key, name-like lowercase values with separators (`pkcs8-pem`) are kept. In multi-line `{`/`[` blocks only quoted letter+digit values are redacted. `password: !Ref SomeName` is redacted.
  - Affected-tests: jest/vitest bare directory args are filters (add no tests). vitest `include` in a `--config` file is flagged, not applied. Gradle source sets found by regex; a source set with neither `@Test` nor declared `srcDir` (Spock under src/e2e/groovy) is missed.
  - An MCP request containing a lone surrogate gets no reply (the mcp SDK drops it); the server survives.
  - `doctor` has no freshness check by design.
  
  ## Added in round 9 (accepted, do not report)
  - Locals declared in a function (incl. loop vars, lambda params, `x = f()` without a visible unique return type) are untyped: edges through them are 0.5, never borrowed from elsewhere. Java dotted receivers score 0.2.
  - A bare-name receiver in Java/C# that is a field declared in an external base can still use the whole-file fallback. A local on the same line as a one-line constructor signature reads as a field.
  - Secrets: a 1 MB run of repeated `--password-` is linear but slow (minutes): artificial. A quoted flag value with spaces, and all-letters passwords after flags/setters/pipes, are not redacted. `set PASSWORD=%DB_PASS%` is over-redacted. Redaction of 1 MB pathological single-line files takes up to ~8 s (linear).
  - Affected-tests: a runner behind a wrapper not in `_WRAPPERS` (concurrently, start-server-and-test) is not read from scripts (runner defaults still apply). Karma global-script changes are flagged incomplete, not selected.
  
  ## Added in round 10 (accepted after round 9 fixes, do not report)
  - A receiver type borrowed through the whole-file fallback caps the edge at 0.5 + ambiguous. Module-level declarations count as the caller's own scope only when every use in the function is a member access (PHP, Ruby, Java, C# excluded). A global the function rebinds or passes as an argument stays 0.5.
  - Pytest fixtures type a parameter only when exactly one fixture of that name is visible; a fixture taking another fixture (`app_ctx(app)`) is not typed; a class-level override of a conftest fixture stays 0.5.
  - A module-level `v = New()` gets no return type. Scoping is textual, with no block scopes.
  - `self`/`$this`/bare member call missing from the class and its repo bases, under an external base, is 0.5 + ambiguous (one known lost correct edge: `$this->x` inside a rebound PHP closure).
  - Go without go.mod: an import whose first path element has no dot makes no IMPORTS edge, even an in-repo `myproj/internal/x`.
  - Affected-tests: a reached handler with no test is flagged incomplete (strict). Laravel `Route::resource` / invokable controllers and Django `views/` packages are not recognised as handlers: report only if that causes a SILENT miss (selection not flagged incomplete).
  - Secrets: JWT secrets held in variables, and plain-word flag values, are not redacted.
  
  ## Added in round 11 (accepted after round 10 fixes, do not report)
  - Go without go.mod: a dotless import whose first element is not a stdlib package is matched on its last path segment (an unlisted third-party dotless import may link a same-named repo folder).
  - Rust: a type name with one definition repo-wide owns all same-named impl blocks (incl. an impl for a dependency's type of that name).
  - Laravel `routes/api.php` handlers keep the bare path as well as `/api/...`; custom apiPrefix and `Route::prefix` groups are not joined.
  - Secrets: after `vault write`, any mixed letter+digit `k=v` value is redacted (e.g. `type=aes256-gcm96`): safe-side over-redaction.
  
  ## Added in round 12 (accepted after round 11 fixes, do not report)
  - Local detection for Go/Rust/Kotlin/Swift/Scala/C/C++/C# is textual: a `{` or `;` ends an initialiser (`let f = unsafe { f() };` loses its edge). A C# nested `namespace A { namespace B {` reads as `B`.
  - A bare Go/Rust call whose name is also a method's, with one free function found only by name, is a 0.2 guess.
  - Affected-tests: a helper many Go `init()`s reach selects all those packages and importers. C# `using static` readers match by bare name (over-selects on a same-named local).
  - Secrets: 1 MB of repeated `api-key-` takes ~11 s (artificial). SSM SDK rule: only one nested object level (<=200 chars) between Value and Type; a `;` between Java `.value` and `.type` stops the match; Kotlin builders may over-redact across adjacent statements.
  
  ## Added in round 13 (accepted after round 12 fixes, do not report)
  - Positional secret arguments are covered by the `_POSITIONAL_SECRETS` table. Not covered: bare `encoder.encode`/`ph.hash`, ldap3 `Connection`, paramiko positional connect, Go `sql.Open`, itsdangerous serializers, paren-less Ruby `put_parameter`, a comment between `(` and the literal. Positional values that are plain lowercase words, under 6 characters, or contain a placeholder word (example, changeme, dummy, placeholder) are kept.
  
  ## Being fixed right now (do not report)
  - R12T-1..3 in <local, not copied>/r12/tw.md: method-body edit selecting every reader of the class name; module-level calls through 2+ dots; Rust associated consts (and class-body initialisers in other languages) set by a call.
  - R12G-1..4 in <local, not copied>/r12/graph.md: type names in Kotlin/Scala/Swift patterns and function types read as locals; Go/Rust `for`/`if` header bindings kept after their block; Rust turbofish calls inside macros; `_calls_local` quadratic in function size.
  

