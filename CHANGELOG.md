# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries for v1.0.0 through v1.4.0 were reconstructed from git history and the
published GitHub Releases after the fact, so they summarise what shipped rather
than being contemporaneous notes. `.github/workflows/publish.yml` now reads the
section for a version out of this file and uses it as the Release body, which
makes keeping it current a release-blocking step rather than a good intention.

## [Unreleased]

### Added

- [OpenAI Codex CLI setup](docs/mcp.md#openai-codex-cli) for the MCP server.
- `repo2graph-mcp --version`; `completion powershell` (needs `argcomplete>=3.3`).
- `explain-path` answers for a path not on disk yet ("would be INCLUDED/EXCLUDED") and for a directory.
- `rag`/MCP blocks for a route handler are tagged `[handles GET /path]` when the index has
  `--framework-edges`, and a question naming the route ranks its handler first.
- `repo_neighbours` JSON output, paged and unpaged, includes `hops`: the hop count used after
  clamping, so `hops=99` reports `4`. It also includes `cochange_truncated`, true when more
  co-edited files exist than `cochange` lists.
- `index-status` marks an index whose build hit a file, node or edge limit as `[INCOMPLETE]`
  (`index.incomplete` and `index.limits_hit` in `--json`), and reports files kept without symbols
  after a parse timeout or crash.
- MCP replies from such an incomplete index lead with `_note: this index is incomplete: ..._`, since
  an empty answer from it may be a gap rather than absence.

- Add Terraform (HCL) example: terraform-aws-modules/terraform-aws-vpc (#612).

### Changed

- A CALLS edge at confidence 1.0 now rests on a receiver type found in the caller's own scope. A type
  borrowed from elsewhere in the file gives 0.5 and `ambiguous: true`, `x = f()` is typed only when `f()`
  itself resolves at 1.0, and a Go standard-library import no longer matches a repo folder of the same name. Module- and
  package-level declarations and unambiguous pytest fixtures count as scope; a `self.m()` that only an external
  base can supply is 0.5. Without go.mod, a Go standard-library import links no repo folder.
- A member call on a receiver whose type is unknown (`x.m()` where nothing declares, constructs or imports `x`'s type) that matches a single repo method by name is now `confidence: 0.5` with `ambiguous: true`, not 1.0: confidence 1.0 means the target is certain. `rag` (default `--min-conf 1.0`) no longer expands through such edges; pass `--min-conf 0.5` to include them. `diff --affected-tests` still walks them. A declared or constructed receiver type now wins over a same-file or same-class method of another type.
- Methods are `kind: "method"` in every language but Lua, and interface or trait member signatures `kind: "method_signature"`; Python, Swift and Kotlin methods used to be
  `function`. The parse cache format changes, so the first build after upgrading reparses.
- Pack blocks are grouped by file in the order their files were first picked, not sorted by path,
  so the best match leads instead of `CHANGELOG.md` or an unrelated module header.
- The MCP auto-build reads the last 200 commits of local git history for `CO_CHANGE` edges.
- MCP `repo_search` fills to the budget / 1.2, so a reply measured in cl100k tokens stays under
  its ceiling; the docs say the count is a chars/4 estimate.
- `setup` pins the MCP launcher to the installed version (`repo2graph[mcp]==X.Y.Z`) and uses the
  current interpreter for an editable install; `server.json` and the npm launcher are pinned too.
- The Docker image installs from `uv.lock` with hashes.
- `rag --help` hides retired, deprecated and alias flags; they still parse.
- `build`, `github` and the GitHub Action write `jsonl,overview,html` by default. `graphml`
  (Gephi, yEd, NetworkX) and `cypher` (Neo4j, Memgraph) are now opt-in exports: they were about
  half of every index (repo2graph's own went from 128 MB to 60 MB, and writes from 4.8 s to
  3.0 s). To keep them, pass `--formats jsonl,graphml,cypher,overview,html` (Action input
  `formats`). `--neo4j-uri` already asks for `cypher` when it is missing.

### Fixed

- `diff --affected-tests` marks the selection incomplete when it reaches a Rust trait method that has
  no certain caller (`Display::fmt`, a visitor's `expecting`), instead of silently selecting nothing.
- PHP `$this->m()` in a class whose base comes from a package keeps its guessed link to a
  repository method, so editing a trait that package uses still selects those tests.
- Affected tests read the shell scripts a test command runs, noxfile `session.run` calls and the `addopts` of a `pytest -c` file, and say the selection is incomplete when one cannot be read.
- VS Code: a build that ends while focus is off the editor no longer leaves the view saying it is still building.
- External call names are plain identifiers again, not chunks of source text from anonymous classes, subscripted calls and immediately invoked functions.
- A method call on a parameter or local named like an imported module or a JavaScript global (`path`, `console`) keeps its link to the repository method instead of being called external.
- TypeScript `import { type Foo }`, `export { type Foo } from` and `import type Foo from` bind `Foo`, so calls on it resolve, and a package's type is not matched to a repository class of the same name.
- `const { f } = require('./m')` reaches `f: function () {}` and `f: () => {}` of an exported object again, instead of a same-named function elsewhere or nothing.
- A CommonJS barrel (`module.exports = require(..)`, `{ ...require(..) }`, `Object.assign(module.exports, require(..))`, `{ f: require(..).f }`) passes its names on to destructured and member calls.
- Ruby `K.s` reaches the method `K` inherits, extends or includes instead of a certain link to the one in another module's `K`; a method only such a namesake has is a low-confidence guess.
- A wrapped default export (`export default memo(B)`, `connect(map)(B)`, `export default B as T`) reaches `B` again instead of being called external.
- JavaScript `res.set = res.header = function` answers to `set` and `header`, so `this.set()` is no longer a guess at another file or an external call.
- A JavaScript or TypeScript name whose value is made from the repository's own names (`const { f } = api`, `const [g] = list`, `ok ? f : g`) keeps a low-confidence link instead of being called external.
- PHP and Ruby: a class's own method hides the inherited one on `$x->f()` and `C::f()`, instead of both becoming 0.5 guesses.
- A call into an external package no longer counts as evidence for a same-named call beside it in the same function.
- PHP calls on `(new A)` and on `$this->make()` take that type, and members assigned before `module.exports = obj` resolve.
- Files with Windows (CRLF) line endings now resolve the same calls as LF files: Lua modules returned by `require` and Ruby memoised readers were missed.
- A `require()` or import of an external package is no longer bound to a same-named function in the
  repository, and a base class, receiver or constructor imported as a plain value no longer resolves to a
  same-named class elsewhere.
- JavaScript and TypeScript: object properties and `o.x = function` members are not names of their file,
  an import written inside a function applies to that function only, and `this.x()` reaching another
  file's `obj.x` is 0.5. Import statements longer than 300 characters keep their IMPORTS edge. `.mts` and
  `.cts` specifiers, `export =`, `import x = require()`, `x = require()` and `{ g: impl.f }` exports resolve.
- `diff --affected-tests` no longer misses JavaScript and TypeScript tests behind `const up = u.up` or
  `const {up} = u` of a required module, behind an ES5 `X.prototype.y =` method, or behind a `x.m()` on an
  unknown value when the caller's file also has an `m`: every plausible method is kept at low confidence.
- Lua: `local` values, parameters and `local function`s are file scoped, and `local M = require(..)` then
  `M.f()` resolves to that module's function.
- Bash: a command does not call a function of the same name from a script that is never sourced; other
  unsourced matches are 0.5.
- Ruby `super` inside a module reaches what the including classes inherit. PHP `use function A\b as c`
  resolves `c()`.
- Python, JavaScript and TypeScript: a name imported from a repository file that holds no function or class
  of that name (an assigned value, a re-export of an external package) no longer resolves to a same-named
  function elsewhere. When the source does not show what the name is, the edge is kept at 0.5.
- A parameter or local that shadows a module or class name no longer gives a 1.0 edge through it.
- PHP: a base class or interface imported under an alias now gets its INHERITS edge, and an interface
  method no longer competes with the inherited class method that runs.
- Ruby: `super` now calls the ancestor's method instead of an external `super`.
- CommonJS `module.exports` and `exports.name` forms, including `require('./m').f()` and a forwarded
  `require`, now resolve.
- A bare call no longer resolves to a function nested in another function, or to a module-level definition
  that a function-local Python import replaces.
- A called function literal no longer adds an external call named by a piece of its body.
- A return type is read from a repo base method although a higher ancestor is external, and a Kotlin call inherited through `expect`/`actual` classes means the `actual` beside the caller.
- Java, Kotlin and Scala: a type written with its repository package (`a.b.Document d`) binds there although the file imports an external `Document`.
- Affected tests read the code that Makefile recipes, GitHub workflow steps, `sh -c`, `npm run` indirection, `mocha.opts`, a mocha config's folder, a jest preset folder, an imported base config, a Playwright `webServer` command and `import_plugin` load.
- `diff --affected-tests` no longer returns a short list without saying so when a test command or
  config changes which tests run or what they load: every option of the runners it reads is applied
  or marks the selection incomplete (unknown options included), now also for `composer.json`
  scripts, `tox.ini` commands, `.rspec`, `mocha.opts`, Surefire and Gradle include patterns, Cargo
  targets with `test = true` and Rake test tasks. Each jest project's `rootDir` is its own context,
  a folder's index file named as set-up code is found, and a `pytest_plugins` value that is not a
  literal is flagged in every plugin module.
- A test regex or glob from the repository that could take exponential time to match is not run; the
  selection is marked incomplete instead.
- A folder holding an index marker is no longer left out of the build whole: only the files a build
  writes there are skipped.
- A test file that `--include` rescued from an excluded folder is no longer reported as left out of
  the index, and a build's own lock file no longer counts as a skipped dotfile.
- A killed or interrupted build no longer leaves parse workers running. They waited forever and held the build's error stream open, so a script capturing its output hung.
- On a busy or slow machine, local git calls no longer give up after 5 seconds and report an unreadable git config, no provenance or an unknown index state.
- Files with Windows line ends no longer lose the type of a Ruby memoising reader, and a file with thousands of Kotlin, Java or Scala imports builds in linear time.
- An output name the filesystem rejects (such as `a<b` on Windows) is reported at once instead of
  timing out as a build lock held by someone else.

- A `bm25.jsonl` that is empty, cut short or not made of postings is recomputed from the chunks
  instead of answering "no matches".

- Secret scanning of TypeScript files is faster: the hash-arrow rule runs only where an arrow follows a secret word, with the same redactions.
- Secrets: nginx `map` keys and `secure_link_md5`, `useradd -p` and a password passed to a bare `login(user, password)` call are redacted.
- Secrets: a found secret is removed from literals, comments and chunk text even when the file also uses the word as a name; single-quoted `$` values in shell and PowerShell, header tokens holding a bracket or quote, and `word(word)` passwords in settings files are redacted.
- A found secret spelled like a function, class or imported path of the same file no longer renames symbols or drops their edges.
- Secrets: `curl -u` passwords are redacted however the user or password is quoted, as are quoted values that hold the other quote, nginx `set $name` values, cmd `set "NAME=value"` and the rest of a value behind an escaped quote.
- Secrets: in config, data and document files, values beginning with `$` or cut at `;` or `&`, values written over several lines or in lists, call-shaped passwords and prose naming a key are redacted.
- Building no longer spends more CPU on redaction than before the fragment scrubbing was added: repeated short texts are scanned once.
- Config and data files are redacted by one set of rules wherever a value stands: keys that do
  not start their line, every Makefile assignment operator, tables, rows and named entries under
  the same secret names, values holding quotes, escapes or punctuation, unquoted letters-only and
  digits-only passwords, and more secret file names. Secret-store paths, pointer keys such as
  `existingSecret` and `${{ ... }}` expressions stay readable.
- A backslash password piped into `docker login`, a password ending in `{}` outside Go, and a
  `key` entry with a random value are redacted; Anthropic and OpenAI project keys in a file name
  keep the file out of the index; an unterminated SQL string no longer takes quadratic time.
  Metadata under a secret key, and the next statement on a line, stay readable.
- In source code a literal beside a secret name is redacted unless it reads as a reference, a
  placeholder, a label or a type: base64 padding, edge punctuation and hyphenated passphrases no
  longer exempt it. `#[test]`, `#define` and `*ptr` lines are read as code, and typed, continued,
  attribute-default and Allman-getter declarations are covered. Type and reference expressions,
  interpolations and `publicKeyToken` stay readable, and redacting twice changes nothing.
- What redacting a whole source file finds is also removed from the parse cache and graph, which
  could hold a backtick literal or a commented secret of an import or export statement.
- A Terraform block's body can no longer become part of a symbol name.
- A comment closed with `--!>` keeps its end when the secret before it is redacted.
- `repo_read` no longer redacts its own cite header for files named like secrets (`password.py:120-124`).
- MCP reports an index lacking `nodes.jsonl` or `edges.jsonl`, or holding damaged files, with the rebuild
  command instead of a traceback or an internal error. A missing or damaged manifest is no longer called
  a foreign index.
- Unreadable or over-long paths, and index files holding the wrong JSON shape, give a one-line error
  instead of a traceback.
- `repo_neighbours` shows both directions of a mutual call, and paged replies label rows as unpaged ones do.
- `diff --affected-tests` with a mistyped index directory is an error.
- `repo_blast_radius` also lists tests, pytest fixture users, injectors, routes, readers, writers, type
  references and related models, and gives each row's confidence.
- `--git-history` on a subdirectory of a checkout uses that directory's own paths (it gave other files'
  co-change edges and authors), and names holding quotes keep their history.
- A shallow clone's boundary commits no longer count as having written every file; the build warns.
- `--scip` matches a definition on the line of the name, so annotated and multi-line declarations resolve.
- A garbled or cut-off LLM or Neo4j reply, a model that cannot load or encode, and a refused `github` ref or
  output directory are one-line errors instead of tracebacks.
- An answer the provider cut off (length limit, mid-stream error, stream ending early) exits with status 3,
  and is no longer used for HyDE or answer verification.
- `build --watch` reports a failed rebuild and keeps watching.
- File and symbol names render as written in the generated Markdown.
- Credentials in `OLLAMA_HOST`, `GITHUB_SERVER_URL` or a Neo4j URI are refused without being printed, and are
  removed from the recorded remote URL.
- A clean subdirectory holding its own index is no longer recorded as dirty.
- A repository nested a thousand directories deep no longer fails `build` with `RecursionError`; neither does removing such a clone, or `diff --affected-tests` over an equally long chain of test helpers.
- Lines and files made to defeat a pattern (long runs of quotes, spaces, `by`, unclosed `/*`) are read once instead of once per character, in import, config and declaration parsing.
- `index-status` names the index in its `doctor` hint, and a path holding a backslash is quoted in printed commands outside Windows.
- `doctor` and `index-status` report a deleted `nodes.jsonl` even when its checksum entry is gone too, and a build without `jsonl` re-checks under the lock before removing one.
- MCP: `--secret-keyword` hides a matching directory node, and `stats.json` drops a hub the held index does not know.
- A whole line that exactly fills a chunk is no longer marked as cut; a split caller whose joined body is too big still shows its declaring part.

- Redaction now catches many more secrets written in source code: vendor tokens recognised by
  their own prefix with no name beside them; `"password" to`/`->` pairs; UUID secrets in
  comparisons and arguments; calls without parentheses; raw, triple-quoted and other decorated
  literals; comparisons and assertions; annotation values, column defaults and getter bodies; and
  names such as `aes_key` or `mnemonic`. Tokenizer settings and dotted reads like
  `settings.API_KEY_V2` are no longer redacted.
- Redaction now reads config, infrastructure, data and document files by their format. An unquoted
  value in a line-based file runs to the next space, so a password holding `;`, `&`, parentheses or
  quotes is no longer cut or missed (shell scripts and code are unchanged). Quoted keys with unquoted
  values, `curl -u` passwords containing `@`, separator-less directives, CSV, `COPY`, column
  `DEFAULT` and RST table values, children of a `credentials:` mapping, digit-only passwords and more
  secret names are covered, and vault password, API key, token, `shadow` and `.yarnrc` files are no
  longer indexed. Secret-store references, relative paths and `%env()%` placeholders are now left as
  written. A `routing_key` is redacted only when it is one random token, so AMQP topic names
  stay visible. `Procfile` commands, a password shaped like a call in documents, random values that
  look like camelCase names and `"password" to` pairs split over lines are covered, and a redacted
  value in a `{...}` or `[...]` list no longer takes the closing bracket with it.
- GitHub Action: a set input is passed to the CLI even at its default, so it beats the repo's
  config file, and `limit-policy: fail` (the default) now fails on a truncated index. `git-history`,
  `secret-policy` and `max-call-candidates` default to blank; blank `secret-policy` still redacts
  unless the config file asks for the stricter `exclude-file`.
- GitHub Action: `incremental: true` with `repo:` no longer fails the build; it is ignored with a notice.
- VS Code extension: build and status commands act on the folder the view shows; unsaved edits are
  noted; a removed workspace folder's server is stopped; Index Status reports an incomplete or
  damaged index.
- `USES_FIXTURE` edges are listed in `manifest.json`, followed by `repo_path_between` when named, and
  shown by `repo_neighbours`. Both MCP tools now cover the reference and framework edge types too.
  Default retrieval still does not follow `USES_FIXTURE`.
- The npm launcher's README states its version pin.
- `diff --affected-tests` no longer silently misses tests for code run through a value, an instance
  or an attribute: a callback or class held where nothing calls it by name (decorator arguments,
  lists of classes, module-level instances, class bodies) is followed until a caller is found, an
  edited class attribute selects the code reading it, and an edited protocol method such as
  `__repr__` marks the selection incomplete. More selections are marked incomplete and more test
  files are selected than before.
- `diff --affected-tests` follows a JS/TS file that exports a name it imported to that file's
  importers, and no longer counts a guessed caller as knowing who calls a Go standard-library
  interface method such as `Unwrap`.
- A Python function-local import with the enclosing function's name (`def pager(): from ._impl
  import pager`) now links the call to the import, and no longer breaks calls to `pkg.pager()`.
- `diff --affected-tests` no longer silently misses tests for a JS function bound with
  `var up = require('./util').up`, or for a function held under an import alias as a parameter default.
- `diff --affected-tests` walks callers until nothing new is found (`--affected-tests-max-hops`
  now defaults to 100, was 4), so tests more than four calls away are selected.
- `diff --affected-tests` follows a Go type whose method a standard-library interface names (`Open`,
  `ServeHTTP`) to the functions that build it.
- `diff --affected-tests` selects a test file the index does not hold, applies a readable jest
  `testRegex` or vitest `include` instead of marking the selection incomplete, and forwards nothing
  through a type-only import.

- The per-file parse budget (`--parse-timeout`) now counts CPU time, so a loaded machine no longer
  drops ordinary files and builds a different graph; a parse stuck without using the CPU is
  still stopped after 30 times the budget (at least 60 s).
- Large files build much faster where many methods share a name, where classes form a deep
  hierarchy, in Kotlin files with many imports and in Terraform `locals` blocks. A Terraform
  local no longer takes the comment written above an earlier local.
- A directory, FIFO, device or deeply nested file under a manifest, config or index name
  (`go.mod`, `Cargo.toml`, `tsconfig.json`, `agent/nodes.jsonl`, ...) no longer crashes or hangs
  a build or a query; a `go.mod` with a bare `module` line, and an unparseable jest or vitest
  JSON config during affected-test selection, no longer raise.
- VS Code extension: rows for external modules are plain text instead of links that only warned, and a late reply no longer replaces the message for the file now in the editor. Docs and the CLI help now say Django `urlpatterns` routes get `ROUTES_TO` edges, and the environment variable table, the MCP `kind` filter and the module table are corrected.
- `diff --affected-tests` no longer selects every reader of a class when only the inside of one of its methods changed, and it now follows a module-level call through a longer dotted path (`app.u.build_table()`) and a Rust associated constant initialised by a call. It also no longer misses the tests reading a field deleted beside an edited method, a PHP class constant read from the same namespace without a `use`, or an edited Rust associated constant.
- A name now binds only what the source can reach. A bare call no longer links to a method or nested type of an unrelated class, to another file's `static`, `private` or unexported symbol, or to a repository symbol that shares its name with an explicitly imported external one (Java, Kotlin, Scala, C#, Rust, C++, PHP, JS/TS and Ruby `Ext::X`); where an unseen base or import could still provide it, the edge is kept at low confidence. A declared receiver type now picks its own method over same-named ones, inherited calls resolve under bases with common names such as `Base` in C#, Scala and Swift, and Scala `new X()` and Kotlin `import a.b as c` calls now have edges.
- A bare Go call now binds to the caller's own package (or a dot import), never to a same-named function of an imported package, so editing it selects its tests. Likewise a Swift module's and a C++ namespace's own declaration wins over an imported one, and a Java, Kotlin or C# `Foo.bar()` picks the `Foo` imported by name or else the one in its own package.
- A PHP method a class gets from a trait now wins over the same name in its interface or parent.
- Typed and qualified receivers narrow the candidates in PHP and Ruby and after Java `instanceof`; a PHP, Ruby or JS name bound to an external module no longer lands on a repository namesake, also through a subclass of an external base.
- Calls that had lost their edge or confidence are back: Scala package object members, imported Kotlin extension functions, extensions of external types, Kotlin and Java classes with private members, Swift `.member()` calls, C# `a?.M()` and methods of same-named generic classes.
- Secrets passed by position are now redacted: passwords typed into password fields in UI tests, literals given to password hashing and verification calls, HMAC keys (Go, PHP, Ruby, Python, .NET, Rust), `create_user`, Firebase sign-in and LDAP bind passwords, and the .NET and Ruby forms of an SSM `SecureString` parameter.
- Secret redaction now covers C, Arduino and Go array declarations of password and pre-shared-key names, Jenkins parameter defaults, the Jinja default fallback under a secret key, SSM SecureString values written through the SDK (including Java-style builders, and calls with a nested `Tags` object) and kubernetes_secret maps wrapped in a function call. A long unbroken run of dotted key names no longer takes seconds per few kilobytes to scan.
- `diff --affected-tests` no longer silently misses three changes. A change that reaches a Go
  `init()` now selects the tests of its package and of every package that imports it. A C# static
  field, constant or property edit is searched for in every `.cs` file, whatever its folder, and an
  edited C# static constructor selects the code that uses the type, including bare reads after
  `using static`. A deleted Go `init()` selects the same tests as an edited one.
- Calling a local or a parameter in Go, Rust, Kotlin, Swift, Scala, C, C++ or C# (`cancel()` after
  `ctx, cancel := ...`) no longer draws an edge to an unrelated symbol of that name, a bare Go or
  Rust call no longer reaches a method, and Rust `Some`/`Ok`/`Err`/`drop` bind only a same-file or
  imported definition. A written qualifier (C++ `a::helper()`, C# `N.MathUtil.Twice()`, Ruby
  `Billing::Invoice.build`) now picks the one it names, the parts of a C# `partial` class are one
  class, a Kotlin explicit import beats a wildcard, and Ruby `JSON.parse` or `YAML.generate` reach
  no repository method.
- Which names a function declares (Go, Rust, Kotlin, Swift, Scala, C, C++, C#) is now read off
  the syntax tree at parse time instead of its text, so a type named in a pattern or function type
  (`is Circle -> Circle(..)`, `(Item) -> Unit`) keeps its constructor edge, a `for`/`if` header
  binding ends with its block, and large functions no longer take quadratic time. A Rust turbofish
  call inside a macro (`Stack::<u8>::new()`) keeps its type.
- A PHP `use A\B\Model as BaseModel` base is found by the namespace its file declares, so PSR-4
  layouts keep certain `$this->` calls. A Rust `self.m()` sees the trait defaults of the type's other
  `impl` blocks. Without go.mod, an in-repo import such as `myproj/util` links its package again,
  so affected-test selection follows calls into it.
- Secret redaction closes more leaks: qualified key names in XML elements and name attributes and in dotted property keys; a PyJWT signing key passed by keyword, or behind a comment inside a multi-line call; every value in a Terraform Kubernetes secret's data maps; C `#define` names holding PSK, salt, pepper or ending in AUTH; camelCase secret command-line flags; and values stored by an SSM SecureString parameter, a secret-store `secrets set` or `vault write`.
- Secret redaction covers more shapes: names where `key` follows a qualifier (server, jwt, app, webhook, session and the like); C and Arduino `#define` values; value attributes in Terraform secret blocks; literal secrets passed to JWT sign, verify, encode and decode calls; values handed to secret-manager commands and npm or yarn token settings; `net user` passwords; Stripe test keys; literals piped into upper-case secret names; and Go or host-and-port DSN passwords that contain `@`. The parse cache format changes, so the next build reparses.
- `diff --affected-tests`: URL, route-name and management-command tests are found for every handler the walk reaches, not only the edited function and its direct callers, and Django literal paths are read from `urls.py` without framework edges; a reached handler no test names by URL or route name marks the selection incomplete. A test file another test imports is no longer reported as registered with a framework, and a module-level arrow or function expression in JS/TS is a definition, not a module-level value.
- `diff --affected-tests`: a `urls.py` with no `urlpatterns` is no longer read as a Django URL table, so a helper module of that name stops marking the selection incomplete, and a handler registered in Laravel `routes/api.php` is now matched by tests that request it under `/api` as well as by the bare path.

- Secret redaction covers more forms: any command-line flag whose name holds a secret word (passphrase, auth key, account key and the like, with a space or an equals sign); XML elements whose name or key attribute names a secret and carry a value attribute; Windows setx, set and PowerShell environment assignments; literals piped into a secret store; and vendor tokens after a unicode, hex or double percent escape. Several redaction passes that were quadratic on long one-line files or repeated YAML keys are now linear. The parse cache format changes, so the next build reparses.
- `diff --affected-tests` no longer reads another tool's flag values, loader modules or
  coverage globs in package.json scripts as test paths, and a file wrongly taken for a test no
  longer hides the tests that import it. PHPUnit coverage directories and Gradle production
  source sets are not tests, a change to a karma global script is reported as incomplete, and
  `index-status --check` rejects a manifest format that `query` cannot read.
- A local assigned from a call (`r := NewRouter()`) no longer borrows the type of a same-named local in
  another function, which made a wrong 1.0 `CALLS` edge. It takes the callee's declared return type when
  one repository function has that name and writes it, and is untyped otherwise. A field (`this.db`,
  `self.db`, `$this->db`, Go `c.db`) is typed only by its owner's field declarations, never by a local.
- `index-status -r` with a path that does not exist is an error instead of reporting every indexed file as removed.
- `diff --affected-tests` no longer returns a silently short list for more runner settings: PHPUnit testsuite `<file>` entries, paths, globs and configs given to mocha, jest or vitest in package.json scripts, files with `@Test` or under a declared directory in a custom Gradle source set, the pytest `python_files` override in `addopts`, and Cargo `[[test]]` paths. A runner argument it cannot apply marks the selection incomplete.
- Secret redaction follows structure instead of single shapes: quoted and `:=`/`:` placeholder defaults; everything nested under a secret-named YAML key, including `name`/`value` entries in either order and values behind anchors or tags; secret CLI flags in array and list form (redis requirepass and masterauth, ssh-keygen passphrases); `$(echo ...)`, backticks, here-strings and tuple assignment; and vendor tokens after a literal `\n` or a percent escape. Type annotations such as `token: CancellationToken,` and references such as `jinja2.pass_context` are no longer redacted. The parse cache format changes, so the next build reparses.
- Call resolution by receiver type: field types are read from the class or struct wherever it is declared (C++ headers, other Go files in the package, Rust structs, base classes); PHP typed and promoted constructor properties; smart pointers and wrappers (`unique_ptr`, `Arc`, `Mutex`, `Option`, `T* const`, `.lock().unwrap()`); Go grouped declarations; a variable typed in another function no longer outranks the enclosing function and class fields; an external type such as `strings.Builder` no longer binds a repo type of the same name.
- Receiver typing reads each file and class once per build instead of once per calling function, so large files build as fast as before. `v = New()` with a repo function no longer counts as a declared type, and a wrapper's own methods (`Lazy.isInitialized`, `weak_ptr.expired`, `Mutex.into_inner`) no longer resolve to the wrapped type.
- `diff --affected-tests` tolerates runner configs of any JSON shape (a list where an object was expected, wrong-typed `addopts` or `python_files`) instead of crashing.
- `build` and `diff` no longer crash with a `RecursionError` on a deeply nested `package.json`,
  `tsconfig.json` or runner config.
- `build --incremental` discards the parse cache when an option is turned off (reference or
  framework edges), instead of keeping what it added.
- In a git work tree, a junction pointing back into the repository no longer indexes the same
  files many times.
- `index-status` reports an index with a different parse cache format as stale, not current.
- `rag`: a graph neighbour larger than half the token budget is shown compressed instead of crowding the answer and every other neighbour out of the pack.
- Secret redaction: a string literal that looks like a value is redacted in any statement naming a secret (setters such as `set_password(...)`, comparisons, credential constructors, collections under plural secret names, `Authorization` headers without a scheme, Spring XML `<property name="password">`, wrapped literals such as `b64decode("...")`), with guards for messages, key names, placeholders and environment-variable names; fewer false positives in Go code; long `sk-...` documentation file names are indexed again.
- `diff --affected-tests` selects or flags tests behind files a test-runner config references: CRA `src/setupTests`, Django settings, Playwright `globalSetup`, Mocha `require` hooks, PHPUnit `bootstrap`, Angular `src/test.ts`, and applies PHPUnit `suffix`, Mocha `spec` and Playwright `testMatch` patterns; `path.resolve(__dirname, ...)` config entries are read; a function named in Markdown no longer marks the selection incomplete.
- Call resolution: a function exported in a shorthand object (`export const helpers = { wrap }`) is reached through `helpers.wrap()`; Rust lifetimes no longer change the graph between redacted and unredacted builds; std and external-crate paths (and aliases of them) never bind repo types; Kotlin bare calls bind top-level functions only when imported or in the same package; Ruby `A::B < A::C` headers and `X.new` resolve to the right class; C#/Java fluent `.Retry()` never targets a class named `Retry`; a Kotlin function with two `object : X by y() {}` expressions keeps its class.
- Secret redaction: route paths (and the route node ids built from them), Kubernetes `Secret` manifests in JSON, `kind: List` items and flow style, cookie values in header dicts, `document.cookie` and curl's cookie options, SQL `IDENTIFIED BY`/`PASSWORD` and secret columns of seed `INSERT`s, Markdown table rows naming a secret, JSX/HTML attributes (`token={"..."}`, password-input values, `<meta name="api-key">`), values after YAML tags (`!vault`, `!Ref`), `chpasswd`, netrc, `sudo -S` and token-on-stdin shell forms, a password flag and its value on separate list lines, and `pscp -pw`, `ldapsearch -w`, `zip -P`, `lftp -u`, `net use`. String literals no longer reach the parse cache through call receivers, bases or other call facts. A file whose path holds a known token prefix (`ghp_`, `sk_live_`, `AKIA`, ...) is skipped like a secret-named file, and such a token inside a symbol name is redacted. Fewer false positives: `$PWD:` volume mounts and `{budget}` template fields are no longer redacted. Hidden Tag characters escape to a JSON surrogate pair.
- `diff --affected-tests` no longer misses silently: Gradle tests with any class name, Spring `@SpringBootTest`/`@ContextConfiguration` tests for a changed bean, .NET `UnitTest/` folders, bats tests that run a changed script, pytest fixtures loaded through `pytest_plugins` or `-p`, markdown doctests matched by pytest's doctest glob, Rust test files loaded by `automod::dir!`/`include!`/`#[path]`, TS types whose name starts with `$`, and constructors (reached through their class). jest/vitest setup files are never reported as tests; a change reaching one selects its project's tests. It flags the selection incomplete for files the build excluded or skipped, C/C++ file-scope changes, unresolved jest `modulePaths` and vite alias imports, and edits to type aliases, macros, signatures and other definitions no call reaches. On a large TypeScript repository it runs in seconds instead of minutes (zod, 5 commits: 1032s to 9s) with the same selection.
- Call resolution: Java, C# and C++ `new X()` / `X()` is one 1.0 edge to the class, not a split with its constructors; a call with a non-`self` receiver no longer prefers the caller's own class, and an untyped receiver no longer binds another class's method at 1.0; PHP bare calls never bind a method; Kotlin bare calls bind only the enclosing class and its bases (same-package bases included); `std::` calls bind only inside `namespace std`; Ruby constant receivers bind only that class; JS/TS `recv.m()` never binds another file's free function unless `recv` is that module; Rust `T::m()` on an external type, turbofish paths and `self.m()` stay on the right type, and modules and traits are never call targets; Java chained JDK results and `this.m()` under a JDK superclass no longer bind repo methods at 1.0; Lua stdlib tables never bind repo fields.
- Extraction: Swift `extension` no longer declares a type; Rust `impl<T> W<T>` is `W`, and type aliases, unions and `macro_rules!` are symbols; C/C++ function-like macros, C++ `namespace a::b`, Go `var F = func(){}`, Scala `type` and `given`, anonymous JS `export default`, `const x = debounce(...)`, TS `declare` signatures, PHP `?->` calls, Ruby `attr_*`/`define_method`/`alias` and paren-less calls to a same-class method; Python `@overload` stubs no longer split calls. Interface and trait method signatures are `method_signature` symbols that calls never target. Types inside Swift and C# `#if` blocks and behind C++ export macros (`FMT_EXPORT`) are no longer lost, and no symbol is named after a keyword.
- CLI: `rag` with an unreachable repository or a mistyped path prints one error line instead of a traceback; `query` before any build suggests a command that works; `doctor` on a missing path fails; `stats` on a corrupt `stats.json` reports a corrupt index; printed `doctor` hints are quoted. Discovery skips an index built without `jsonl`.
- VS Code: the extension host itself sets `NoDefaultCurrentDirectoryInExePath` (libuv reads it from the parent process), and the navigator drops a cached neighbourhood when the index is rebuilt.
- Symbols and imports for common constructs that produced none: C++ reference-returning functions, operators and out-of-line methods, `typedef struct`/`union`; C/C++ `#include` resolved against the including file's directory and path; C# constructors, enums, properties, operators, indexers, delegates; PHP traits, enums, grouped `use A\{B, C}` and `require`/`include`; Ruby `include`/`extend`/`prepend`; Bash `source "$(dirname "$0")/lib.sh"`; Swift `init`/`deinit`/`subscript`, protocol requirements and `import Module`; Java static, wildcard and nested-class imports and `@interface`; Kotlin package-level imports; Scala selector imports, abstract defs, enums and package objects; Lua functions assigned to variables and fields; Rust `self::`/`super::` from a non-`mod.rs` file and grouped `use a::{b, c}`; Go type aliases; TS namespaces and abstract methods; JS object-literal function properties and class expressions; Python `metaclass=` no longer recorded as a base class. The parse cache format is 39, so existing indexes re-parse once.
- `diff --affected-tests` selects tests it silently missed: Rust in-source tests under any `#[cfg(test)]` module or `#[...::test]` attribute (flagged incomplete, as inline tests were), Go/Kotlin/Swift/Scala package-level constants, variables and types, per-package pytest configs in a monorepo, `.pytest.ini`/`pytest.toml`/`[tool.pytest]`, `python_functions`, doctests when pytest collects doctest modules, and Cypress `*.cy.*` / `*.e2e-spec.*` specs; a custom jest `testMatch` or vitest `include` flags the selection incomplete.
- `rag` finds the definition when the question names a module-level constant or class; names with combining marks (`नाम`) are searchable; `rag --index` honours `--edge-type` and `--expansion`; every index path warns when the index is stale; a piece of a cut long line is cited as a fragment. The search index format is `bm25-2`, so cached postings rebuild once.
- `build --include`/`--exclude` repeated on the command line accumulate instead of keeping the last; a closed stdout pipe (`| head`) exits quietly on Windows; printed follow-up commands quote paths with spaces; corrupt-index errors name the rebuild command; `explain` prints a file node's path without `:?-?`.
- MCP: the `stats` and `manifest` resources hide paths under the server's `--secret-dir`/`--secret-keyword`; `repo_neighbours` neither walks through nor starts from hidden nodes, and on a hub it scans the hub's edges once (10 s to well under 1 s with 12,000 callers); `repo_read` stays under its ceiling when a stale note is added.
- VS Code: the extension never runs a `repo2graph` executable checked into the workspace on Windows.
- An index built without `jsonl` is no longer reported corrupt by `index-status` and can be rebuilt; CommonJS files with many exports parse in linear time again; a Rust `pub use ... as` alias resolves through its module; secret redaction no longer redacts prose, code references (`process.env.X`), placeholders, or numbers under count keys (`total_tokens`).
- `build --formats html` (or `graphml`, `overview`) into a directory that already holds an index refuses instead of silently deleting its `nodes.jsonl` and `edges.jsonl`; add `jsonl` or pass `--force`.
- `build --force` refuses the home directory, any directory above it, and a directory holding a `.git`, as it already refused `.git` itself: `--force` empties the output directory.
- `index-status` checks the artifacts' checksums and reports `[CORRUPT]` (exit 1) for a truncated index instead of `[CURRENT]`.
- `--include` is applied before the secret-directory test, so the "not indexed" note no longer counts files the include never selected.
- `diff --affected-tests`: an edit to a build tag (`//go:build`), shebang or pragma comment is no longer read as comment-only; `git diff` gets `--`, so a file named like the revision no longer breaks it; a rename is paired only when unambiguous on both sides; an `incomplete` mark on passed-in spans is kept; a non-table pytest TOML value no longer raises; names in the text PR summary are escaped.
- Secret redaction covers YAML values on the next line or in a `|`/`>` block, triple-quoted values under a secret name, `client_secret`/`refresh_token`/`id_token`/`passwd`/`pwd` in URLs and fragments, signed-URL signatures (`sig=`, `X-Amz-Signature=`, `X-Goog-Signature=`), `Cookie`/`Set-Cookie` values, and 4+ digit numbers or nested values under a secret key. The redaction tag's fingerprint is salted per process (a weak password was recoverable from it) and its key name is escaped; a lone surrogate no longer raises.
- Hidden-Unicode detection covers Unicode Tag characters, soft hyphen, U+034F, U+180E, U+2065, U+3164 and variation selectors (except the emoji presentation selectors U+FE0E/FE0F).
- Import resolution no longer depends on Python's hash seed: duplicate Cargo crate names and a shared tsconfig alias resolved to different files on different runs.
- Build time is linear again on files with thousands of functions or `require()` calls (a 4000-function file: 58s to 3s) and on long lines with generics; a file deleted mid-build no longer raises out of `build()`.
- Rust `use crate::m::f as g; g()` resolves through the imported module, as the unaliased form does.
- `CONTRIBUTING.md` counts fifteen example repositories, and `examples/ATTRIBUTIONS.md` covers nvm and terraform-aws-vpc.
- `query`, `rag` and MCP search find non-ASCII identifiers and paths (`数据处理`, `café_ouvert`): the search tokenizer was ASCII-only, so they returned nothing.
- `rag --edge-type` is case-insensitive and rejects an unknown type; before, `calls` or a typo silently turned graph expansion off.
- `diff --base-commit` with a bad ref shows git's reason (`unknown revision`), and a missing `-r` directory says so, rather than a git argv dump or a misleading git-version hint.
- Graph `diff` reports a removed edge under the ids it had in the old graph; after a file move it showed the new file as the source of an edge from the old one.
- `fn.call()`, `fn.apply()` and `el.addEventListener()` on a receiver of unknown type are low-confidence guesses at a same-named repo function, not 1.0 calls; and `map.get(k)` keeps an imported `get` at 1.0 only when the file imports that name, not merely its module.
- `diff --base-commit --affected-tests` with an index older than the working tree sets `truncated` (reason: the index is older than the working tree), so the documented CI recipe runs the full suite instead of a selection that may miss tests. `resolution_kind` values are now documented in docs/architecture.md, and `static_type` counts as a scoped call.
- A member call on a receiver declared or built with a type (`Helper _helper;`, `pet: Pet`, `const s = new ParseStatus()`) is no guess when that type holds the method.
- Rust `io::Error::new()` after `use std::io` is std's, and `Config::default()` beside its own `struct Config` binds to that one, not a namesake elsewhere.
- In JS and TS, `z.string()` on a receiver that names no home for it is a low-confidence guess at a neighbouring class's `string`, not a confident call, as in Java, Kotlin and C#.
- `app.before_request()` stays a confident `unique_global_name` call when the name's other definitions are nested functions, which no attribute call reaches.
- A Java or Kotlin static import of a repo method binds its bare calls again, and a class's own same-named method wins over an external static import.
- C# treats only well-known .NET types (`Task`, `Math`, `Path`, ...) as external call receivers, so an inherited `Context` property's calls bind again.
- A Rust path call is external only through `std::`/`core::`/`alloc::` or a std type the repo never defines; a `use ... as` alias falls back to name resolution.
- `Child.parentStatic()` falls back to name resolution when one of `Child`'s bases is not the repo's.
- Rust `File::open()` and `HashSet::new()` no longer bind to a same-named method of the caller's own type: a path call names its type, and one the repo never defines is std's or a crate's.
- A Go member call `r.Context()` never binds to a `Context` struct.
- `diff --base-commit` warns when the index is older than the working tree: changed lines are matched to the index's symbols, so a stale one flags the wrong ones.
- Java, Kotlin and C# `Type.method()` calls bind only that type's methods, never a same-named method of the calling class or directory (`Response.success()` no longer lands on the test's own `success()`); a type with no such method, or a library type like `Task`, is an external call.
- A Java or Kotlin call of a name static-imported from a package outside the repository (`assertThat` from Truth) is an external call, not a repo method of the same name.
- A Java, Kotlin or C# `x.m()` on a receiver that names no home for `m` now guesses at a same-directory method of another class at low confidence, not 1.0. A same-class or same-file match is still taken at 1.0.
- A class never gets an INHERITS edge to itself (`class HttpException extends retrofit2.HttpException`, `PredicateBuilder : PredicateBuilder<object>`).
- A build no longer hangs for minutes on a minified JS file: every symbol on its one long line had that line as its body, and the secret scan reran on it per symbol.
- `diff --base-commit` and `--pr-mode` no longer mark every symbol of a file modified when a function is added with blank lines around it: blank added lines are module-level lines of no symbol.
- A bare Python call of a name the file never imports no longer resolves as `imported_symbol` at confidence 1.0 because another name came from the same module.
- `x.f()` on a receiver that names no home no longer binds to a top-level Python, Go or Rust function.
- `-o` refuses any `.git` directory, not only the indexed repository's own: a linked worktree's gitdir lives in the main checkout's `.git/worktrees/`.

- A Python call through an imported external module (`dataclasses.asdict`,
  `datetime(...).isoformat()`) or an external dotted base class (`urllib.request.Request`)
  no longer binds to a same-named repo function or class at confidence 1.0.
- `unique_global_name` is reported only for a name with one definition in the repository; one
  survivor of several is `ambiguous_global_name`, and on an unrelated receiver a low-confidence
  guess (axios `session.request()` had `candidate_count` 51 and "unique").
- A bare JS/TS package import (`from 'react'`) no longer binds to a same-named repo file
  (`src/react.ts`, which then imported itself); a tsconfig/jsconfig `baseUrl` now resolves
  `components/App` under it, as TypeScript does. No file imports itself in any language.
- JavaScript/TypeScript functions wrapped in `as`, `satisfies`, `!`, or a module-level
  `memo(...)`/`forwardRef(...)`-style call are symbols: zustand's `create` and `createStore`
  were missing, so 204 calls to them read as external.
- A directory named `env` is indexed: it was skipped by name as a virtualenv, which dropped
  axios's `lib/env/`. A virtualenv of any name is still skipped, by its `pyvenv.cfg`.
- JavaScript/TypeScript `obj.prop = function ...` / `= (...) => ...` definitions (CommonJS
  `res.send = function send()`, `exports.x = ...`, `Foo.prototype.bar = ...`) are symbols, so
  the calls inside them have a caller: Express's `lib/` went from 129 to 234 symbols.
- A Go import resolved through `go.mod` links every non-test file of the imported package
  (up to 100), not the alphabetically first one: "who imports `command.go`" in cobra answered nobody.
- A secret in a template literal under a quoted key (`` { 'secret': `...` } ``) is redacted, as the
  same value in `'...'` or `"..."` already was.
- Secret redaction is about 2.7x faster on source files and 2x on chunks, with byte-identical
  output: a rule that cannot span lines scans only the lines holding its literals, and
  bounded multi-line rules only the lines around them.
- `build -o <repo>/.git` is refused even with `--force`: it replaced the repository's history.
- `build --no-chunks` writes an empty chunk set, so `query`, `rag` and `doctor` read the
  graph-only index instead of failing on a missing `chunks.jsonl`.
- `setup` fills an empty `.mcp.json`, and exits 1 without "Restart your agent" when no
  agent could be connected.
- Calls of common Ruby, Rust, Fetch-API and JVM-iterator methods (`respond_to?`, `fetch`,
  `as_ref`, `unwrap`, `clone`, `text`, `next`, Go's `Error`/`String`/`Execute`, ...) on a receiver of unknown type are marked
  `untyped_receiver` at low confidence, as `get` and `append` already were. They bound to a
  same-named repo function at confidence 1.0: production `Option::as_ref` to a test helper.
- A question naming `Class.method` (or `Type::fn`) ranks that definition above same-named
  methods of other classes, test fakes among them.
- C/C++ `struct T *x;`, `enum E f()` and `struct S;` no longer create struct/enum symbols:
  only a definition with a body does.
- `repo2graph github` with a wrong repository or `--ref` prints the clone error, not a traceback.
- `explain` and `map` on a missing or corrupt index name the problem, as `query` and `rag` do,
  instead of a traceback.
- `build --formats ''` is refused: it published an index with no artifacts over a good one.
- `repo_read` past the end of a file cited one line more than the file has.
- A source line starting like a `[cite: ...]` header after `\r`, U+2028 or another line break
  other than `\n` is disarmed in `rag` packs and `repo_read`, as one after `\n` already was.
- `docs/cli.md` no longer calls `doctor --json` safe to paste in a public issue: it holds
  absolute paths. `bug-report` is the bundle for that.
- Secret redaction slowed builds badly: on sqlalchemy it took more than half the build time.
  A rule now skips any text that lacks every literal its matches must contain. The literals
  are read from the rule's own regex, so no match can be missed. Keyword-line scanning is
  limited to rules that cannot span lines. Together these make redaction about three times
  faster on real code, with the same output on the regression repos. The Terraform
  `variable "x_password" { ... default = "X" }` form, which the keyword-line scan had cut
  short, is redacted again.
- A GitHub, Slack or other vendor token assigned to a name like `pass_through` was left in clear
  by the weak-password-name filter; the filter now applies only to generic password matches.
- A PEM key written as short quoted string fragments is redacted, and a long run of backslashes
  before a quote no longer makes the escaped-quote scan recurse.
- A Rust macro call's receiver is redacted before it is shortened for the parse cache.
- `rag` no longer auto-refreshes an index built with CLI-only `--secret-dir` or
  `--secret-keyword` (the refresh would drop them), and rebuilds an auto-built index whose
  secret filters differ from the ones asked for.
- `explain-path` excluded a binary document (`.pdf`, `.docx`) only after reading it; the extension
  alone now decides.
- A Go import alias binds its alias, not the package leaf; a Rust `pub use ... as` alias no longer
  binds a call in a JavaScript file of the same name.
- An index capped by `--max-files` read as stale on an unchanged tree; freshness now picks the same
  first files the build kept. A malformed `index.state.json` no longer crashes a query.
- package.json `#imports` resolve inside the importer's own package in a monorepo.
- A one-line function kept only its signature in a chunk; a residual read of a file that got shorter
  ran past its end.
- An MCP page that came back empty said to continue with `next_cursor` when there was no next page.
- `diff --affected-tests`: a comment-like line inside a string or a Rust `///` doc comment no longer
  marks a hunk as inert, an edited dunder method keeps its class seeded, and a deleted function whose
  name the working tree still defines at that place keeps its deletion warning.
- The MCP server reloads an index whose SQLite graph is from a different build than its manifest.
- Redaction missed these secret values:
  - An XML secret element with attributes, a `<Value>` child or a short tag name: FileZilla
    `<Pass encoding="base64">`, WS-Security `<wsse:Password Type=...>`, Windows unattend
    `<AdministratorPassword><Value>`, `<pwd>`, `<SecretKey>`, `<keyPass>`.
  - An element value split across lines.
  - A plist `<data>` value, a `.resx` `<data name="ApiKey"><value>`, and Android
    `google_maps_key`.
  - A vendor key named for its service: `consumer_key`, `subscription_key`,
    `Ocp-Apim-Subscription-Key`, OpenWeatherMap `appid`, `x-functions-key`, `weatherKey`.
  - A CloudFormation password parameter's `Default:`.
  - Bare xAI, Replicate, Notion, Doppler, Mapbox-secret and Terraform Cloud tokens.
- Redaction no longer hides these values:
  - design tokens, prices and labels in a table column headed `Token`
  - table cells holding spaces
- A run of underscores no longer makes redaction take quadratic time.
- `affected-tests` missed these tests:
  - The tests of code reading an edited class attribute or enum member (`Cfg.MAX`,
    `Color.Red`) when no method changed.
  - The tests of a method passed through a typed receiver (`mapper::toDto`,
    `xs.map(this.mapper.toDto)`).
  - The users of an edited Go interface or type constraint.
  - The tests of a module loaded by `importlib.import_module("app.x")`.
- `affected-tests` no longer reads a Kotlin primary constructor as a framework base, so the
  selection is no longer marked incomplete for that reason.
- An unresolved alias import in a monorepo now matches only files of its own package.

- `affected-tests` returned an empty selection, marked complete, for a TypeScript path alias
  kept outside the root `tsconfig.json`. Aliases are now read through `extends`, through the
  `references` of a solution config (Vite's `tsconfig.app.json`), and from an Nx
  `tsconfig.base.json`. An import through an alias the index never resolved (Vite
  `resolve.alias`, Jest `moduleNameMapper`) is matched to the edited file by path suffix,
  with an incomplete note. A Java, Kotlin or C# call on a variable declared with a library
  type (`List<String> xs; xs.add(s)`) no longer binds to a same-named repo method, so editing
  `Calc.add` stops selecting every test that adds to a list. An inferred (`var`, `val x =`),
  `Object` or `Any` receiver is still a guess and is kept. A Go method implementing an
  interface no longer marks the selection incomplete, and a Rust function with a doc test
  now does, since `cargo test --doc` is what runs it.
- Redaction missed URL credentials with an empty user (`rediss://:X@host`, `nats://:X@h`),
  spaced labels (`"API Key": "X"`, `Secret Key: X`), salts and peppers (WordPress
  `NONCE_SALT`, `HASH_SALT`, `'salt' => 'X'`), Wi-Fi and IPsec pre-shared keys (`psk=`,
  `: PSK "X"`), a password or API-key column in a CSV, TSV or Markdown table, and labelled
  values in documents (`**Password:** X`, `<b>Token:</b> X`, ``the password is `X` ``). It
  no longer hides an unquoted 1Password reference (`DB_PASSWORD: op://vault/item/password`).
  Crafted one-line inputs (`token: ` repeated, a key followed by a megabyte of spaces,
  `password=` repeated) took 10 to 14 seconds per megabyte and now take under 6.
- `affected-tests` missed tests that reach code by name rather than by call. A test file
  naming the edited class (Java `Repo.class`, Kotlin `Greeter::class`, C# `typeof(Greeter)`,
  or a Ruby constant in a spec, as `RSpec.describe Author` with `create(:author)`) is now
  selected. A Django view reaches the tests that `reverse("item-list")` or `url_for` it and,
  with `--framework-edges`, those requesting its URL prefix (`client.get("/shop/")`); an
  edited `management/commands/restock.py` reaches `call_command("restock")`. An ambiguous
  Java/Kotlin call keeps only the candidates in the caller's package or its imports, so
  `a.run(1)` in `com.a` no longer selects the tests of an unrelated `com.b.B.run`. A method
  inherited from a class that is never imported is still kept, and so is every candidate
  when none is visible. A Spring handler (`@RequestMapping("/api")` plus `@GetMapping("/pay")`)
  and a Laravel controller method named in `routes/*.php` reach the tests requesting their
  path (`rest.getForObject("/api/pay")`, `$this->get('/cart/1')`), without `--framework-edges`.
- `affected-tests` marked a selection incomplete because a Python source method was named
  like a test (Flask's `Flask.test_client`). pytest collects no file outside `python_files`,
  so only other languages' in-source tests (Rust `mod tests`) now count.
- A Python package kept under `lib/` (SQLAlchemy's `where = ["lib"]`) was never an import root:
  `from sqlalchemy.orm import Session` stayed unresolved, `s = Session(); s.add(x)` lost its
  receiver type, and `affected-tests` dropped the tests calling `Session.add`. Every top-level
  folder that holds a package is now a root, checked after the importing file's own folders so
  side-by-side trees (`python2/pkg`, `python3/pkg`) each import their own copy.
- `affected-tests` dropped a test that passes a re-exported function as a value
  (`CliRunner().invoke(cli)` with `cli` from the package `__init__`): it found the test as a
  user but never recorded it. A module-level registry (`HANDLERS = {"up": f}`, even in a
  small file with no chunk for module code) is no longer credited to the next function
  below it. Reaching a constructor no longer walks up to its base class's `__init__`, which
  had pulled in the tests of every sibling exception class.
- `affected-tests` follows more value uses and Rust layouts: a function held in a
  module-level registry (`HANDLERS = {"up": fmt}`, with an incomplete note since every
  importer is walked), a qualified reference (`key=fmt.fmt_lower`), a Java/Kotlin method
  reference (`Fmt::shout`), a reference through an `__init__.py` or barrel re-export, a
  decorator argument (`@click.option(callback=f)` belongs to the decorated function), Cargo
  workspace member crates (`use my_core::shout`), and multi-file test targets
  (`tests/integration/main.rs` with `mod helpers;`). A deleted method is matched by its old
  line, so deleting `Request.summary` no longer seeds `Response.summary` in the same file.
- `affected-tests` missed tests silently in four ways. A function passed as a value
  (`xs.map(fmt)`, `map(fmt, xs)`, C# `Sum(Calculator.Gross)`) now reaches the tests of the
  code that passes it. A Rust crate-root `pub use` re-export and a `mod common;` test helper
  now reach the integration tests that use them. A deleted function seeds the walk when the
  index still holds it, and otherwise selects the tests naming it with an incomplete note.
  Deleting a whole function no longer marks every symbol in its file as modified, which had
  selected the entire suite.
- Redaction missed a secret stored as a key/value pair: Postman environments and
  collections (`{"key": "api_key", "value": "X"}`), Azure ARM parameters
  (`"adminPassword": {"value": "X"}`), CloudFormation `ParameterKey`/`ParameterValue`, CI
  `- key:`/`value:` lists, SSM exports and `aws ssm put-parameter --name ... --value X`. It
  no longer hides a TypeScript non-null env read (`process.env.AUTH_SECRET!`) or a header
  name constant (`API_KEY_HEADER = "X-API-Key"`).
- `affected-tests` silently missed tests when the walk reached a method nothing calls by
  name, such as a `@property`, a TypeScript getter, a protocol dunder (`__exit__`,
  `__iter__`) or a handler in a class-level dispatch table. It now continues through the
  class's users. A method passed as a value (`map(self._norm, xs)`,
  `mux.HandleFunc("/x", h.List)` in Go) now reaches the tests of the code that uses it.
- `affected-tests` silently missed tests in four more common shapes, now handled:
  - a closure inside a decorator factory (`route` returning `decorator`); the walk now
    continues to the enclosing function.
  - a class built only by a factory (`cls(...)` in a classmethod, Rust `Type::new()`,
    Java `Money.of`); the walk now follows the factory's callers.
  - a React component rendered as `<Button />`.
  - `@app.before_request` above a nested `def before_request` in two tests. Each was
    resolved to the other test's nested function instead of `Scaffold.before_request`.
    An attribute call no longer resolves to a function nested in another function.
- A value use was dropped whenever the user's own chunk header named the edited file
  (`# calls: src/core/Button.tsx::...`).
- `affected-tests` adds a `module_level_changes` field, and the text output adds a
  matching note, listing files changed outside any function or class, where every
  symbol counts as modified.
- Redaction missed passwords in compose healthcheck arrays (`"-pX"`, `"-a", "X"`,
  `"-P", "X"`) and on `sqlcmd`, `bcp`, `mongosh`, `twine` and `mosquitto_pub` command
  lines. It also missed:
  - an AWS secret passed right after its `AKIA` id.
  - a Telegram token inside an `api.telegram.org/bot...` URL.
  - `basic_auth=`/`http_auth=` tuples, `PlainCredentials`, `PlainTextAuthProvider`,
    `HttpBasicAuthenticator` and `CURLOPT_USERPWD`.
  - `AuthenticationHeaderValue("Bearer", X)`.
  - java-jwt/jjwt/`SecretKeySpec`/Go `SignedString` keys.
  - Gradle `buildConfigField ... '"X"'`.

  It no longer hides an image version tag (`sealed-secrets-controller:v0.24.0`) or a
  storage-key label that spells its own secret word (`TOKEN_KEY = "myapp.auth.token.v1"`).
- The graph now has edges for a React component rendered as `<Button />` and for calls
  inside Rust macro arguments (`assert_eq!(render("1"), ...)`). Before, `affected-tests`
  lost a render chain after one hop and missed most Rust test bodies.
- `affected-tests` no longer stops silently in three other cases:
  - at methods that call only each other (`get_source` and `_get_source_fast`).
  - at a handler a decorator registers (`@bp.route`, `@app.task`); it now walks to the
    code that imports the handler's module, such as the app factory.
  - at a class only a framework builds (a Django view routed by `as_view()`).

  The last two are named in the incomplete note.
- Removed the optional Rust core (`rust-scanner/`, `repo2graph._native`). No wheel, image
  or launcher shipped it; the pure-Python path, which every install already ran, is now
  the only one. `REPO2GRAPH_NO_RUST`, `make build-rust`, the doctor "Rust Core" check and
  the `rust-core` CI job are gone.
- The MCP server opens the `graph.sqlite` query cache when it is current, as
  `repo2graph query` does, and falls back to the JSONL otherwise. On a 256 MB-edges index
  loading drops from 17.9 s and 2.1 GB to 11 ms and 36 MB. A reload closes the old cache
  first, so on Windows a background refresh can replace it.
- Builds started by the MCP server (first use, refresh, setup) now write the sqlite query
  cache, as `repo2graph build` does.
- Serve-time secret redaction is memoised by exact text, with fixed bounds (2048 chunks up
  to 8K characters, 32 rejoined symbols up to 256K). Warm `pack_context` on flask goes
  from 691 ms to 9 ms with identical output.
- Incremental builds: the clean-text cache now holds 100,000 digests (was 20,000) and keeps
  a subset above that instead of none. On flask a one-file incremental rebuild takes 1.4 s
  instead of 5.6 s.
- Security: `repo_read` no longer lets a source line pose as a `### [cite: …]` header;
  such lines are escaped as the `ask` pack already did. This also fixes a truncated
  `repo_read` reply that left the real citation claiming lines it no longer showed.
- Security: `explain-path` no longer reports a credential file as indexable when its path
  is spelled with a trailing `..` (e.g. `.env/src/..` on Windows).
- A file whose parser raised was indexed with no symbols and no warning; it is now counted
  as `skipped_parse_crash` and warned about, like a crashed parse worker.
- Removed unused MCP cache-hint constants (`cache.CACHE_METADATA`, `cache_metadata()`);
  despite their comment they were never sent to clients.
- Discovery's three hand-rolled git calls now go through `integrity.run_git`.
- CI: the publish job pins `build==1.6.1` and `twine==7.0.0`.
- CI: one aggregate `CI gate` job that branch protection can require in place of every
  matrix cell.
- The secret scanner no longer rescans a whole file when it holds one `\"` (only those
  lines), and runs the key-list rules only from lines that open a list: about 2.3x
  faster on this package's own source. A test now holds the scan to a speed budget.
- Redaction now catches more ways of writing a secret:
  - a string with a prefix other than `b` (`API_KEY = f"..."`, `r"..."`, `u"..."`)
  - a comparison against a literal (`if x_api_key != "..."`, `!==`, `assert token == "..."`,
    `expect(token).toBe("...")`)
  - a list of keys under a plural secret name (`ALLOWED_API_KEYS = [...]`, YAML `api_keys:`
    items, JSON `"apiKeys": [...]`)
  - Go `smtp.PlainAuth` and `gomail.NewDialer` passwords.
- Redaction now also catches:
  - an AWS secret on the same line as its key id: the IAM console's `credentials.csv`,
    `create-access-key --output text`, a Markdown table row
  - basic auth with a variable user name (`auth=(username, "...")`,
    `auth=(os.environ["U"], "...")`, `SetBasicAuth(cfg.User, "...")`)
  - key lists for rotation: `SECRET_KEY_FALLBACKS`, `FERNET_KEYS`, `SIGNING_KEYS`,
    `ENCRYPTION_KEYS`
  - keytool and jarsigner `-storepass` / `-keypass`
  - an f-string password with no fields (`password = f"..."`, `"password": f"..."`)
  - Spring `setBasicAuth` and `basicAuthentication`
  - Apache `UsernamePasswordCredentials`
  - `CURLOPT_USERPWD =>` and pycurl `USERPWD`
  - Notion `ntn_` tokens
  - Fernet keys (Airflow `AIRFLOW__CORE__FERNET_KEY`, `fernet_key` in `airflow.cfg`)
  - `mysql -p'...'` with a quoted password
  - PowerShell `-Password '...'`
  - camelCase `*Pass` names (`smtpPass`, `certPass`, `domainPass`, Tomcat `keystorePass`)
    and glued ones with a service prefix (`dbpass`, `DBPASS`, `$mysqlpass`); a glued name
    without one (`renderPass`, `boardingPass`, `testPass`) is redacted only when its value
    looks like a password, not a label (`ShadowMap_01`, `BP-2024-0815`)
  - `passphrase` in quoted assignments and JSON keys
  - PDO, mysqli and Sequelize given variable host and user arguments
  - C# `@"..."` and `$"..."` strings
  - a Go MySQL DSN without `tcp(...)` (`root:X@/app`)
  - Python bytes-literal keys (`FERNET_KEY = b'...'`, `AES_KEY = rb'...'`)
  - PHP/Ruby/Perl `=>` keys named `pass`, `pwd`, `passphrase`, `DB_PASS` or `smtpPass`
  - basic auth built inline: `btoa("user:...")`, `Buffer.from("user:...")`,
    `b64encode(b"user:...")`, Java `encodeToString("user:...".getBytes())`, PHP
    `base64_encode`, Go `EncodeToString([]byte(...))`, C# `ToBase64String(...GetBytes(...))`,
    Rust `STANDARD.encode`, js-base64, Dart, `printBase64Binary`, `codecs.encode`, with an
    f-string or template user, and shell `echo -n` / `printf '%s'` piped to `base64` or
    `openssl base64`, and `base64 <<< "user:..."`
  - a literal default under a secret-named key (`PASSWORD: ${PASSWORD:-...}`,
    `PASS="${1:-...}"`) and in a URL's password place under any variable name
    (`postgres://app:${PGPW:-...}@db`).
  - a literal fallback or branch under a secret name (`api_key = args.api_key or "..."`,
    `opts.apiKey ?? "..."`, `isProd ? "..." : "dev"`, Rust `.unwrap_or("...")`), a value on
    the line after `password = (` or `\`, argparse/click password-flag defaults and clap
    `default_value` over a `password` field
  - an Authorization header value with any scheme or none (`headers["Authorization"] =
    "Token ..."`, `-H "Authorization: ..."`, `f"ApiKey ..."`), a function or getter
    returning a literal under a secret name (`def get_api_key(): return "..."`, `get apiKey()
    { return "..." }`, Kotlin `by lazy { "..." }`), Rust `Some("...".into())` and
    `String::from` wrappers, Helm `| default "..."`, ORM `default="..."`, C++ `token{"..."}`,
    and vendor tokens by prefix (Docker `dckr_pat_`, Groq `gsk_`, Grafana, Linear, Supabase,
    Postman, New Relic, Pulumi, Databricks, Atlassian, Square, Slack `xapp-`, Google `ya29.`,
    Tavily, Perplexity, NVIDIA, Vercel Blob, Sentry, 1Password)
  - typed declarations, wrapped or not (Kotlin/Swift `var apiKey: String? = "..."`, Rust
    `let token: Option<String> = Some("...".into())`), C# auto-properties (`{ get; set; } =
    "..."`), Go struct-tag defaults (`default:"..."`, `envDefault:"..."`), and an AWS secret
    on the line after its key id
  - a PuTTY key pasted into another file, through its `Private-MAC` line, and a PEM key
    built from string literals (`"-----BEGIN..." + "MIIE..."`, an array joined by `\n`)
- Redaction is linear on one long line holding many findings (a 120 KB one-line JSON took
  54 s), and a run of `-----` separators no longer slows it (1 MB: 10 s to 2 s).
- Redaction no longer hides openssl's `-password pass:$VAR` / `env:VAR` references.
- Redaction no longer hides any of these:
  - Python slices (`token = token[1:]`) and f-strings made of code fields
    (`f"?access_token={access_token}"`, `f"{user.id}:{secrets.token_hex(16)}"`)
  - lists of secret names (compose `secrets:`, `REQUIRED_SECRETS = ["DB_PASSWORD_2"]`)
  - BuildKit secret mounts (`docker build` with `id=npmrc,src=.npmrc`)
  - `r"..."` validation patterns and `*_RE` names
  - keys ending in `Param`, `CookieName`, `Ref`, `_type`, `_policy` or `_secret_name`
  - setting defaults under a secret-like key (`MAX_TOKENS: ${MAX_TOKENS:-409600}`,
    `PASSWORD_AUTH: ${PASSWORD_AUTH:-enabled}`)
  - render and compiler passes (`renderPass = "ShadowMap_01"`), C# `@"..."` regex
    patterns, PowerShell `-Password (Read-Host ...)` expressions
  - JS template literals made of fields (`` `tok_${crypto.randomUUID()}` ``) and URL
    placeholders (`postgres://{user}:{password}@host`, `app:${DB_PASSWORD}@db`,
    `x-access-token:$GITHUB_TOKEN@github.com`, `%(password)s`, `%s`, `<password>`)
  - PHP and Perl array or hash reads (`$config['password']`, `$ENV{DB_PASSWORD}`) and a
    Python `lambda:` under a secret name
  - nullable type annotations (`val apiKey: String?`, `func auth(token: String?)`)
  - storage and cookie names with a version (`ACCESS_TOKEN_KEY = "accessTokenV2"`)
  - byte-string prompts and escape bytes (`PASSWORD_PROMPT = b"Password: "`,
    `SYNC_TOKEN = b"\x00\x01"`) and names ending in `_prompt`
  - the host and port after a compose default in a URL
    (`postgres://u:${POSTGRES_PASSWORD:-...}@db:5432/app` keeps `@db:5432/app`).
- `affected-tests` changes:
  - `from .routers import users` now links to `routers/users.py`, not only the package
    `__init__`: the standard FastAPI layout reaches its `TestClient` tests.
  - A function given to a method's decorator (`@cached(key=cache_key)`, a multi-line
    `@retry(...)`) reaches that method's tests.
  - A Kotlin, C# or Java function used as a value from another package folder (`import
    util.logIt`, `using App.Util;`, `import com.x.util.*;`), and a Swift one anywhere in
    its module, is followed. A property or local of the same name (`item.price`, `let price`)
    is not a use of the function.
  - A typed field (`fmts: Record<string, (s: string) => string> = {`) is no longer read
    as a method, and a multi-line Java/C#/TS signature no longer turns its body into
    class-level code.
  - Calls with explicit type arguments are calls: Rust `util::ident::<i32>(x)` and Go
    `util.Generic[int](x)` now reach their callers' tests, and a function reference in a
    one-line body (Kotlin `fun f() = xs.map(::g)`, Swift `{ return xs.map(g) }`) is a use.
  - Rust: a method called on an expression (`Rect::square(1).scaled(2)`) no longer resolves
    to a test function of the same name, `super::fm()` calls resolve, and an `impl Add for
    Point` in another file reaches the tests that use `Point`.
  - An edit that reaches the constructor of a class built at load time (`CONF = Conf()`,
    `static final Conf INSTANCE = new Conf()`, an enum constant, a Kotlin `object`) reaches
    the tests of every member of that class.
  - Java and C# records are classes: a compact constructor or record method edit reaches its
    tests, and `List.of(...)` / `new List<int>().Add(1)` no longer resolve to a record's
    `of` / `Add`.
  - An edited TypeScript interface or type reaches the code that imports and names it.
  - A jest snapshot edit selects the test that owns it.
  - A jest manual mock (`src/__mocks__/api.js`) reaches the tests that mock `src/api.js`.
  - A one-letter Kotlin function reference (`xs.map(::g)`) is followed.
  - The fixture warning names `--framework-edges`, which tracks pytest fixtures.
  - Hub-class edits in large repos are faster (sqlalchemy `self_group`: 35 s to 23 s).
  - A function or class held in a class body (`fmts = {"lower": lower}`, DRF
    `serializer_class = UserSerializer`, `field(default_factory=make_retry)`, a Java
    `static final Map` of method references) now reaches the class and the methods that
    read that field.
  - Kotlin function references (`xs.map(::transform)`, `"a" to ::handleA`) are value uses.
  - Docstring examples (`client = Client()` in a module docstring, doctest lines) no
    longer count as module-level code.
  - Kotlin `fun`, Swift `public func` and Rust `const fn` bodies are no module-level code.
  - A class used as a value (`DECODERS = {"gzip": GzipDecoder}`, `retry_cls=Retry`) now
    reaches its users' tests when its constructor or class body changes; a default on the
    last parameter of any function is now seen too.
  - Java, C# and Kotlin method edits no longer mark their callers' files as module-level
    values (which walked every importer).
  - Source reads are cached per run: a sqlalchemy diff that took 148 s takes 16 s.
  - A Celery task or Flask view that a unit test calls directly now still reaches the
    tests that go through the framework (`.delay()` callers, the test client).
  - A class given to FastAPI `Depends` is now followed.
  - A same-named Rust function in another module (`list` in each axum route file) no
    longer counts as a use.
  - Module-level calls and instances (`FLAGS = load_flags()`, `client = Client()`) now
    reach the tests of the code importing that module.
  - FastAPI `PagerDep = Annotated[Pager, Depends()]` aliases are followed.
  - A handler that other code also calls (a Celery task run by a CLI and queued by a
    view) still reaches its framework-path tests.
  - Value uses through an import alias are followed: `normalize as norm`, then
    `map(norm, xs)`.
  - The framework walk no longer selects modules that import only a helper sitting next
    to a route. It still follows a registrar imported under an alias
    (`router as items_router`) or one included through a file that defines nothing
    (`api_router.include_router(items.router)`).
  - The functions that read a module-level value (`def port(): return CONFIG["port"]`)
    are now walked, so a test reaching them through a package `__init__` or a Rust crate
    path is found.
  - A Go package-level `var x = newClient()` now holds its function like other languages
    do.
- `affected-tests` follows a function named in a signature, as a parameter default
  (`cb=helper`) or a FastAPI dependency (`Depends(get_db)`). With `--framework-edges`
  it also follows `INJECTS` edges.
- `affected-tests` follows an axum handler named by a crate path
  (`get(routes::index::handler)`).
- Blueprint routes imported by a package `__init__.py` that defines nothing are no
  longer cut off from the app factory that registers them.
- Redaction missed letters-only passwords such as Gmail app passwords (`'xkqz plmw rtyb vncd'`),
  `.login(SENDER, "X")` with a variable user, `web.xml` `<param-name>`/`<param-value>`
  pairs and `name=... value=...` attributes on any XML/HTML element. It no longer hides
  algorithm, scheme, encoding or store names (`token_encoding = "cl100k_base"`,
  `PASSWORD_HASHER = "argon2id"`).
- Redaction missed .NET appSettings keys named `...SecretKey`, `EncryptionKey`, `SigningKey`
  or `PrivateKey`, secrets in phpunit `<env>`, Tomcat `<Environment>`/`<Parameter>` and
  `<param>` elements, and Discord bot tokens passed to `client.run(...)`. It no longer hides
  public token contract addresses (`USDC_TOKEN_ADDRESS = "0x..."`, Solidity `token = 0x...`,
  Solana `TOKEN_MINT`).
- Redaction missed WireGuard `PresharedKey`, an unquoted `gpg --passphrase X`, HAProxy
  `insecure-password` and `stats auth u:X`, Ruby `@api_key ||= 'X'`, setters named for the
  secret (`SetToken("X")`, `set_password("X")`, `with_api_key("X")`) and PowerShell
  `Set-Variable -Name ApiKey -Value "X"`. It no longer hides the version pin of a package
  whose name holds a secret word (`secretstorage==3.3.3`).
- Redaction now catches a secret-named key followed by a generated-looking value whatever
  the separator: C `#define`, R `<-`, Objective-C `@"..."`, VB `As String =`, Clojure/EDN,
  Erlang tuples, `bindpw`/`rootpw`, `setx`, YAML tags and anchors, TOML `"""`, XML CDATA,
  decode wrappers (`bytes.fromhex`, `b64decode`). It also catches Oracle `IDENTIFIED BY pw`,
  JWK private members, Ethereum keys handed to a wallet, and `AGE-SECRET-KEY-1`. Keys ending
  in `_name`, `_file`, `_path`, `_dir` or `_arn` are pointers and are no longer redacted.
- Redaction missed Makefile assignments (`API_KEY := X`, `?=`, `::=`, `override`), web-server
  directives that set a secret header or variable (nginx `proxy_set_header`/`add_header`/
  `fastcgi_param`, Apache `RequestHeader set`/`SetEnv`), CDK `SecretValue.unsafePlainText('X')`,
  Rust `.bearer_auth("X")`/`.basic_auth("u", Some("X"))`, Play `withAuth`, sbt `Credentials(...)`,
  Scala `"X-Api-Key" -> "X"`, `wandb.login(key="X")`, `cohere.Client("X")` and Supabase
  `sb_secret_` keys.
- Redaction missed defaults wrapped in a settings type (pydantic `SecretStr("X")`,
  `Field(default="X")`, dataclass `field(default="X")`, `attr.ib`), NestJS
  `configService.get<string>('JWT_SECRET', 'X')`, and env fallbacks written with `?:` or `??`
  (Kotlin, PHP, Swift). It no longer hides secret file paths (`POSTGRES_PASSWORD_FILE:
  /run/secrets/x`, Prometheus `bearer_token_file`).
- `affected-tests` never selected pytest-relaxed spec files (paramiko's `tests/pkey.py`, whose
  `class PKey_:` holds the tests), and followed long-shot guesses at a container method
  (`kwargs.pop(k)` linked to one of 36 project `pop` methods): one line in SQLAlchemy's
  association proxy selected 238 of 334 test files, now 15. Skipped guesses are counted in
  `incomplete_reason`.
- Redaction missed key bytes (`SECRET_KEY = b"X"`, Go `jwtKey = []byte("X")`, Node
  `Buffer.from("X")`, .NET `Encoding.UTF8.GetBytes("X")`) and ASP.NET's `"Jwt": { "Key": "X" }`.
  It no longer breaks code that names a PEM format (`s.startswith("-----BEGIN PRIVATE KEY-----")`
  lost its closing quote and the rest of the line), and keeps integer limits and durations
  (`MAX_TOKENS = 128000`, `PASSWORD_RESET_TIMEOUT = 259200`), tokenizer names and SQLAlchemy's
  `logging_token`.
- Redaction hid ordinary typed code after a secret-named key: `pub token: String,`,
  `secret: Buffer,`, `password: SecretStr`, `secret: sessionSecret,` and
  `{ token: accessToken, ... }`, and broke the syntax of f-strings (`f"invalid token: {token}"`)
  and dict comprehensions (`{token: PathToken(token) for ...}`) in SQLAlchemy. It also missed a
  token that is a URL's whole userinfo (`https://<token>@github.com/...`).
- Redaction missed a secret passed by name to any call (`os.Setenv("DB_PASSWORD", "X")`,
  `getEnv("JWT_SECRET", "X")`, `map.set("apiKey", "X")`), `process.env.X ??= "X"`, Rust
  `String::from("X")` and `SecretString::new("X")`, secrets set through the pulumi, dotnet
  user-secrets, gh, vercel and aws CLIs, Redis `requirepass`/`masterauth`, Twilio, SendGrid and
  Octokit client tokens, one-line Puppet resources and Markdown env tables. It stopped hiding
  secret references (`op://...`, Secrets Manager and SSM ARNs, CloudFormation `{{resolve:...}}`
  and `!GetAtt`) and header names (`API_KEY_HEADER = "X-Goog-Api-Key"`).
- `repo2graph query proj "..."` after `repo2graph build proj` (which writes `./.r2g`) said to run
  the build again; it now finds that index.
- `affected-tests` missed Deno and Bun tests (`greet_test.ts`, `greet_spec.ts`, `.test.cts`) and
  Vitest in-source tests (`if (import.meta.vitest)`), and a one-line edit inside a method seeded
  its whole class: on httpx, a change to `Response.iter_lines` selected 17 test files instead of
  the 2 that use it. The class still seeds when the method has no confident caller in the graph
  (a name-only guess such as flask's `@app.endpoint(...)` linked to the `Request.endpoint` property
  does not count).
- `affected-tests` selected nothing for a Go function passed as a value (cobra's `NoArgs` in
  `getCommand(NoArgs, false)`) and, for an exported one, did not say so: the same package's
  `_test.go` files that name it are now selected, and the result is marked incomplete.
- `affected-tests` missed tests that import a parent directory (`require('..')`,
  `from '../'`), that use a monorepo package's own `tsconfig.json`/`jsconfig.json` `paths`, gtest
  files kept next to their source (`util/coding_test.cc`), Gradle/KMP test source sets
  (`src/integrationTest/`, `src/commonTest/`), and specs that load the library through
  `spec_helper.rb` or the helpers `.rspec` requires. A Ruby change no Ruby test reaches (Rails
  autoloading) is now reported incomplete instead of an empty selection, and `test_helper.rb` is
  no longer listed as a test.
- Redaction missed credentials in a notebook's JSON-escaped source (`api_key = \"X\"`), in a
  YAML block scalar (`password: |`), in a Go MySQL DSN (`user:X@tcp(...)`), and passed positionally
  to `jwt.encode`/`jwt.sign`, `createHmac`, `hmac.new`, `Fernet`, `AES.new`, `.login`,
  `NetworkCredential`, `.basic`, `KeyStore.load` and Devise's `config.pepper`. It also stopped
  hiding `password: process.env.DB_PASSWORD,`, Helm Secret-object names (`existingSecret: db-creds`)
  and lists of class names. Scans got faster: PEM armor lines are no longer searched for
  assignments, and the costliest command-line rules run only when their anchor text is present.
- `repo2graph query <index-or-repo-dir> "..."` failed with the top-level usage; it now takes the
  same leading target as `rag`, without building.
- Cited blocks showed what they did not cite: a decorated symbol kept its `# decorated by:` header
  line in the quoted body, and a file's leftover text ran its lines together across the symbols
  cut out of it under one range. The cut now reads `... (lines X-Y cited separately)`.
- A bare call bound at confidence 1.0 to a function nested inside another function in another file
  (click's 345 `echo(...)` calls landed on a test's local `echo`). A function-local def is no
  longer a cross-file candidate.
- `.pdf`, `.ai`, `.eps`, `.psd` and `.xcf` files are skipped as binary: an Illustrator file opens
  as PostScript text with no NUL byte, and `rag` served its bytes as code.
- Two builds of different repositories into one `-o` at the same time both passed the ownership
  check; the ownership check now runs again under the build lock.
- `diff --affected-tests` returned no tests, and called that complete, for Jest `__tests__/*.js`,
  cargo `tests/*.rs`, PHPUnit `*Test.php`, C# `*Tests.cs` and Swift `*Tests.swift`: they are
  selected now. A test defined inside a source file (Rust `#[cfg(test)] mod tests`) marks the
  selection incomplete, since no file list can run it.
- `diff --affected-tests` follows a changed method override to the tests that call the base
  method, and no longer calls an edit inside a test file an "inline test". A fixture defined
  outside `conftest.py` (loaded through `pytest_plugins`) marks the selection incomplete, as a
  conftest fixture already did.
- `diff --affected-tests` and MCP `repo_blast_radius` step from a constructor (`__init__`,
  `__new__`, `__post_init__`, `constructor`) to the callers of its class: `Client()` is a call of
  `Client`, so a change reaching `Client.__init__` selected none of the tests that build a client.
- A method of a class defined inside a function is no longer a call target from another file:
  `t.convert(v)` bound at confidence 1.0 to a test's local `Doubling.convert`, so an edit to the
  real `convert` lost its tests.
- Redaction covers Dockerfile `ENV NAME value` (the space form), secret command-line flags
  (`deploy --password X`, `aws --secret-key X`) and `mysql -pX`; `$VAR` and `${{ ... }}`
  placeholders are left alone.
- `diff --affected-tests` selects AVA/Mocha tests named the default way (`test/main.ts`, every
  script under `test/` except `_`-prefixed files and `helpers`/`fixtures` folders), Python files
  that pytest's configured `python_files` matches (paramiko: `python_files = *`) and that
  define `test_*` functions or `Test*` classes, and Django's `tests.py`. ky's suite was walked through as helpers: a
  change to its request code selected no tests and called that complete.
- A JavaScript/TypeScript `await import('../source/index.js')` is an import edge, and so is a
  destructured CommonJS `const { add } = require('./math')`: its names were bound as local
  values, the call stayed external, and the tests of its callers were missed as complete.
- `diff --affected-tests` follows importers through a file that defines no function or class (a
  barrel `export * from './a'`, a module of constants, Express app/router wiring): the tests behind
  it were missed and the selection called complete. A package `__init__.py` is not followed
  this way; calls through its re-exports are already call edges.
- Secrets inside a chained call's receiver (`boto3.client(..., aws_secret_access_key="...").list()`)
  are redacted in `parse.cache.json`, which the Action uploads with the index.
- Redaction covers `persistence.xml` `<property name="...password" value="...">`,
  `props.setProperty("password", ...)`, `setPassword("...")`/`.password("...")` setters and
  builders, `new BasicAWSCredentials(id, "...")`, `signWith(alg, "...")`, and requests/httpx
  positional auth (`auth=("user", "...")`, `BasicAuth("user", "...")`).
- A method call on a receiver of unknown type is no longer bound with confidence 1.0 to the one
  same-named method in a file the caller imports: Rust's `pub use shapes::circle::Circle` made
  `s.area()` on a `dyn Shape` a sure call of `Circle.area`, so a change to `Rect.area` selected no
  tests. It now fans out over the candidates with the imported method first, so a Go or Java
  call on a typed receiver (`var c zz.Client; c.Do()`) still reaches it under the candidate cap.
- Library code is no longer bound to a function defined in a test file: a TypeScript test's
  object literal `{ async text() {...} }` made `response.text()` in `src/` a call into the test.
- A JS/TS name imported from a module outside the repository stays external:
  `import {join} from 'node:path'` no longer made `join(...)` a call of the repository's own
  `join`, nor `setTimeout as delay` one of its `delay`. A package importing itself by its
  `package.json` name (`from 'ky'`) still resolves into the repository.
- A JS/TS import of the repository's own package (`from 'mylib'`, `from '@acme/core/models'`)
  now resolves to its source file through `package.json` `exports`, `main` and the usual
  `src/` layout. Tests importing that way were never selected by `--affected-tests`, which
  still reported the list complete.
- `--affected-tests` walks through a barrel's `export * from` even when the barrel defines
  functions of its own; tests importing such a barrel were missed.
- pytest's `python_files` now selects matching test files outside a test folder
  (`shop/models_tests.py` under pytest-django's recipe), not only inside one.
- A call on a JS/TS runtime global (`JSON.parse`, `Promise.all`, `Object.create`), on a name
  imported from an outside package (`yaml.parse`), or on a Go package from outside the
  repository (`json.Marshal`, `fmt.Println`, `exec.Command`) is no longer a sure call of a
  same-named repository method.
- Redaction covers Terraform `variable` defaults, `=>` pairs (PHP arrays, Ruby, Perl),
  PowerShell `ConvertTo-SecureString "..."`, .NET `<add key="...Password" value="...">`,
  Spring `${DB_PASSWORD:...}` and shell `${DB_PASSWORD:-...}` fallbacks, SQL `WITH PASSWORD`
  and `IDENTIFIED BY`, vendor `*_KEY` constants with key-shaped values, and `.netrc`. A
  PowerShell cmdlet after `$password =` is no longer redacted in place of the secret.
- `--affected-tests` recognises Maven Surefire/Failsafe test classes under `src/test/`
  (`TestRepo`, `RepoIT`, `ITRepo`, `*TestCase`, `*ITCase`) and Jasmine's `*Spec.js` under
  `spec/`; they were walked through as helpers and dropped from a list reported complete.
- A package-name import binds to the real package, not a fixture or example copy sharing its
  `package.json` name; `exports` patterns (`"./utils/*": "./dist/helpers/*.js"`) and the
  `imports` field (`#priv/*`) resolve too.
- CommonJS barrels (`module.exports = {...require('./impl'), own}`,
  `Object.assign(exports, require('./impl'))`) are walked through like `export * from`.
- A Rust `pub use calc::double_it as dbl;` keeps its callers: `rsone::dbl(3)` calls `double_it`.
- Redaction also covers Terraform defaults after a nested `validation {}` block or in a
  heredoc, multi-line and value-first .NET `<add>` entries, `<setting><value>`, Perl
  bareword `=>` keys and `DBI->connect`, Rails `ENV.fetch(...)`/`ENV[...] ||` fallbacks,
  `${DB_PASS:...}`, more SQL forms (`LOGIN PASSWORD`, `N'...'`, `SET PASSWORD FOR`,
  `OPTIONS (password ...)`), Laravel `base64:` keys, `SetEnvironmentVariable`, API-key
  headers, Gradle `password "..."` and Jinja `| default('...')`. Laravel validation rules
  and translation strings after `=>`, cache and storage `*_KEY` names, and shell defaults
  that are paths or references are no longer redacted.
- `exports.x = require('./y')` records its import again; it was read as an ES `export` and lost.
  CommonJS barrels that forward through `require('./x').name`, an object pair, or a variable
  later spread into `module.exports` are walked through as well.
- A Rust `use ... as alias` is resolved per file, and beats a repository function of the same
  name: two files aliasing `op` to different functions no longer both bind to the first.
- `--affected-tests` selects test files that runners collect by content or layout: XCTest
  sources under `Tests/`, googletest sources under a test folder, cargo `tests/<dir>/main.rs`,
  Kotlin/Groovy/Scala classes under `src/test/` (Kotest `*Spec`), and .NET test projects.
- A reached unexported Go function with no callers (one used as a value: `RunE: run`,
  `map[string]func{...}`) marks the selection incomplete instead of reporting it complete.
- Every file a conditional `exports`/`imports` entry can load is a dependency, not only the
  first that exists.
- Redaction covers Android `strings.xml`, `AndroidManifest` `meta-data`, iOS `Info.plist`,
  `buildConfigField`, Gradle `storePassword`/`keyPassword`, Go `Header.Set` and `http.Header`
  literals, `.header(...)`, PowerShell header hashtables and subscription keys. ORM
  `.options(...)` calls, `Type::member` paths and names such as `secret_name`,
  `OAUTH_TOKEN_URI` and `TOKEN_TTL` are no longer redacted.
- `query` and `rag` on an index named by `-o` warn when it is stale, as `rag <folder>` already
  did: they served moved line numbers with no sign of it.
- MCP `repo_neighbours` shows each neighbour under its surest link: a 0.2 guess that `_auth`
  calls `send` (`flow.send(...)`) turned `send`'s confident call of `_auth` into "CALLS in",
  cited at the outbound call's line.
- Redaction covers PHP `define('DB_PASSWORD', '...')`, the password argument of `new PDO`,
  `new mysqli`, `pymysql.connect`/`psycopg2.connect`, `new Sequelize`, Go `SetBasicAuth` and Spring
  `UsernamePasswordAuthenticationToken`, and a Markdown inline-code `` `export API_TOKEN=...` ``
  (the closing backtick made the whole value read as reST markup).
- Redaction covers Maven-style `<password>`/`<passphrase>` tags, `docker`/`podman`/`az login -p`,
  `echo X | docker login --password-stdin`, JDBC `getConnection(url, user, "X")`, `vault login`,
  `htpasswd -b` and `openssl -k`/`pass:`.
- Redaction covers `curl -u user:pass`, `smbclient -U user%pass`, `sshpass -p` and `redis-cli -a`.
  It no longer hides `--token=$GITHUB_TOKEN`-style references, short hex constants
  (`POLICY_CREATE_SECRET = 0x00000020`), `{ACCESS_TOKEN: token_struct}` or a Dockerfile
  `ENV API_KEY_HEADER X-Api-Key`.
- Redaction no longer hides `passive=`, `passive_deletes=False`, `passthrough_errors=True` or
  Sphinx roles after the word "pass" (60 arguments in SQLAlchemy alone).
- `diff --base-commit` no longer marks every symbol of a file modified for a hunk that only adds
  blank lines or line comments.
- A cp1252 source file is decoded as cp1252, not as UTF-8 with replacement characters.
- MCP `repo_read` refused the module-level lines (imports, license headers) of a file whose
  leftover text was split into parts: each part but the last counted its final newline as one
  more line, and lines where parts overlap were dropped as fragments.
- A file indexed whole (docs, config, a small script) kept the `\r` of CRLF line endings, so a
  pack read in text mode showed a blank line after every line.
- A function on one huge minified line is one chunk, not hundreds of 4 KB slices of that line.
- Redaction leaves `secret_key = self.secret_keys[-1]` and `f(password=auth[2], b=1)` alone: an
  integer subscript is code, not a credential. A bare `*_pass` key (`db_pass = "..."`) is now
  treated as a password, and so are `pwd`/`pw` values, quoted or not (`DB_PW=...` in compose
  files and Dockerfiles). An assignment to a subscript key (`settings["password"] = "..."`,
  `os.environ["DB_PASSWORD"] = "..."`) is redacted too; it used to be indexed verbatim.
- Redaction also covers a literal token in an `Authorization: Bearer/Basic` header in any
  language, a literal fallback for a secret-named environment variable
  (`os.environ.get("SECRET_KEY", "django-insecure-...")`, django-environ `env(..., default=...)`,
  decouple `config(...)`, `process.env.TOKEN || "..."`), the `Authorization: Token` scheme, and
  `private_key`/`access_key`/`signing_key`-style names, Spring-style dotted `stripe.api.key`, and a k8s or ECS env entry whose name
  says it is a secret (`- name: DB_PASSWORD` / `value: "..."`). These were indexed verbatim.
  A black-formatted keyword argument on its own line (`password=password,`) is no longer redacted.
- A `repo_read` cut at the size ceiling cited the whole range asked for; it now cites the lines
  it shows.
- `build`'s refusal of a foreign `-o` said `--force` allowed "overwriting"; it deletes everything
  in the directory, and now says so.
- Query words ending in `-ied` and doubled consonants (`verified`, `formatted`) now also match
  `verify` and `format`.
- A budgeted pack no longer prints a method and its class (or a nested function and its parent)
  both, and no longer spends budget on neighbours of a seed the budget cut. `rag` now says how
  many matching blocks the budget left out.
- `--max-files N` keeps library source before examples, docs, tests and dotfiles.
- `build` warns when files could not be read, and `build --watch` prints a line per rebuild and
  flushes its report when stdout is redirected.
- `build` warns when `--git-history` finds no commits and when `secret-policy` is `off`; a
  repository config's `max-file-mb = inf` is refused.
- `rag` labels read `(DEFINES X)` instead of `(DEFINES in of X)`.
- `rag <source-dir> "q"` without `-o` built into the current directory's `.r2g`, replacing the
  index of whatever repo you stood in (the one `setup` and `.mcp.json` use). It now builds into
  `<source-dir>/.r2g`, refuses an `-o` holding another repository's index, and reuses a current
  index instead of re-indexing on every call (9 s to 1.5 s on this repo). A stale index it built
  itself is rebuilt; a stale one built by hand is used as it is, with the command to refresh it.
- Secret redaction missed a credential assigned with a type annotation or walrus:
  `password: str = "..."`, `const dbPassword: string = "..."`, `let password: &str = "..."`,
  `password := "..."`.
- `explain node` and `explain edge` take a name as `query` prints it (`Index.pack_context`,
  `path::qualname`) and list the candidates for an ambiguous one, instead of "not found".
- MCP: `repo_search` matching nothing said so only without the repo map; with it, the reply ended
  in a bare `---`. A paged search whose seed was larger than the page said "nothing matched" while
  results remained. `repo_cache_stats` was annotated as possibly building an index.
  `include_cochange` got two contradicting notes, and a one-string `edge_types` a wrong one. An
  error reply during a refresh now carries the refresh note. An ambiguous node is reported as
  `ambiguous node`, not `node not found`.
- `rag` said "no indexed code matched" when matches existed but the budget fit none of them; it now
  says to raise the budget. `rag --answer` with no code in the pack no longer calls the LLM (exit 1).
- `--max-file-mb nan` or `inf` raised a traceback instead of an argument error.
- A minified `.ipynb` was dropped from the index entirely; it is now indexed as text.
- `diff --affected-tests` listed helper modules under a test directory (`tests/_server.py`,
  `src/test/fixture.ts`) as tests to run; it now walks through them to the tests that call them.
- The large-graph memory warning fired at 50,000 edges, which a 400-file repo with tests reaches;
  it now fires at 500,000.
- `demo` printed commands against a temp repo it then deleted; it says so and names `--keep`.
- Pre-commit's ruff hook matches the locked ruff (it flagged code CI passes), and a test keeps them
  equal. Docs: the `--vectors` read side needs the extra that built the vectors, `explain-path`
  takes size flags, `github` does not take `--scip`, `--incremental`, `--watch` or `--neo4j-uri`,
  `--embed-backend` defaults to the index's backend, `explain retrieval` traces `query`'s ranking
  rather than `rag`'s, the Python API build example runs under a `__main__` guard, and `demo` has
  its expected output.
- `build` refuses to overwrite an index of a different source tree without `--force`.
- A call through a name the function binds itself (assignment, parameter, loop or `with` target)
  no longer resolves to another module's function of that name, and an edge picked from several
  same-named definitions is no longer described as "unambiguous".
- `stats` hubs count only unambiguous calls, not `dict.get`-style receiver guesses.
- Test functions and fixtures are no longer entry points.
- A decorator whose arguments hold a `.` inside a string (`@pytest.mark.parametrize(..."a@b.com")`)
  no longer yields a garbage call name that spilled into chunk headers.
- Secret redaction no longer mangles keyword arguments and type annotations
  (`budget_tokens=budget,`, `secret: Callable[[str], bool]`).
- `diff` detects a rename whose body is unchanged.
- `diff --affected-tests` ignores the index's own output directory.
- `doctor` warns when the `repo2graph-mcp` on PATH is another install that does not start.
- `rag --answer` with Ollama sends `think: false`, sizes `num_ctx` for the answer, and on a missing
  model lists the installed ones.
- `rag --vectors` on an index embedded with `--embed-backend static` uses the static backend.
- `setup` checks an existing index's freshness instead of reporting it as "already there".
- A rebuild that would drop `CO_CHANGE` edges says so; a build of an empty tree warns; `rag` with
  nothing matched says so.
- MCP: rejected tool calls are audited as errors; `repo_read` serves module-level lines other tools
  cite; annotations are read-only once the index exists; resource and prompt errors are
  invalid-params with their message; `repo_find_symbol` takes qualified names and file paths;
  `lang` takes aliases; wrong argument types get a `_note`; `repo_cache_stats` never builds;
  negative cache sizes and out-of-range ports are refused; a deleted index is noted.
- The test suite no longer writes into the checkout's `.r2g`, and tests needing the MCP SDK skip
  without it.
- VS Code extension: `dispose()` waits for the server to exit, fixing teardown `EPERM` on Windows.
- Calls resolved only by name no longer reach a JS/TS function another file cannot see: one
  defined in an ES module whose name never leaves it (no export, no `{ f }`, no `return f`, no
  use as a value). `reader.read()` elsewhere is a name collision, not that function. A bare call
  such as `fetch()` no longer resolves to a method of an object literal
  (`const worker = { fetch() {} }`). On a Next.js site, a one-line edit to a worker selected one
  test file with a complete walk, where it selected two and stopped at the hop limit with 26
  callers.

- `affected-tests` follows TypeScript/JavaScript `paths` aliases from the root `tsconfig.json`
  or `jsconfig.json` (`import { f } from "@/lib/f"`). A test that imported its code only
  through an alias was missed while the selection claimed to be complete: every Next.js or Vite
  project with the default `@/*` alias was affected. The index's import edges follow them too.
- A TS/JS `export` statement names a module only with `from "..."`: string literals inside
  `export default function` or `export const` were recorded as imports of modules such as
  `module:failed` or `module:/api/x`.
- An untracked index directory (`.r2g/` after `build . -o .r2g`) no longer marks the source tree
  dirty in the index's provenance, as long as it holds only index files.
- The unquoted credential check keeps `GH_TOKEN=<token with read access>` (a whole `<...>`
  placeholder) instead of redacting it; `<x9secret` without a closing `>` is still redacted. A
  redacted value keeps a trailing `,` outside the redaction.
- `index-status`, `stats`, `map` and `embed` take the index as a positional (`index-status .r2g`)
  as well as `-o`, and every command that only reads an index finds the repo's `.r2g` from a
  subdirectory, the way git finds `.git`. An explicit `-o` is never redirected.
- `index-status` quotes a path with spaces in its refresh command, so it pastes into a shell.
- The large-graph warning names the CLI flag `--max-files`, not only the `build()` argument.
- `repo_neighbours` with no `node_id` points to a symbol name, a path or `repo_find_symbol`:
  it said `repo_search` results cite ids, which they do not.

- `affected-tests` on an index of a subdirectory reports a change outside it as incomplete even
  when a file inside has the same relative path (`pkg/a.py` beside `svc/pkg/a.py`), or the
  directory's name differs only by a leading or trailing space.
- `affected-tests` treats a change as module-level unless one symbol holds all of it: a module
  line deleted between two adjacent `def`s, or indented right before one, no longer seeds only
  the functions around it.
- Only a bare `require('...')` is a CommonJS import, not an application method such as
  `registry.require(...)`; cached parses are invalidated so incremental builds pick it up.
- A federated pack counts a split symbol packed whole as itself, not as a second dropped result,
  and counts a lower-ranked copy the pack skipped when the merge drops the copy it kept.
- A private-key END marker with no key body above it no longer redacts the code before it.
- A build no longer fails after publishing when a leftover staging directory names an impossible
  process id.
- `status` keeps a leading space in a changed path's name, lists both ends of a rename, and excludes the output directory
  before reapplying `--max-files` / `--max-bytes`, so a capped index of a plain tree reads current.

- `scripts/bench_real_repos.py` reads git status without taking optional locks, so a timed-out
  provenance check no longer leaves a stale `.git/index.lock` behind.

- An MCP reply from an index refreshed while the call ran stays within `budget_tokens`: the call
  is run again with room for the note saying so.
- With several `--index`, `omitted_chunk_count` counts what a dropped chunk was showing for its
  repository (a copy, or a method of a packed class), not only the chunk itself.
- No `repo_search` reply is longer than its budget. A positive `budget_tokens` below 256, or below
  what the reply's own notes and the "no content fit" message need, is raised to that minimum,
  with a note saying so. Before, a tiny budget got the full message and notes regardless.
- `diff --affected-tests` no longer returns a short list as complete when:
  - a module-level line changed (a constant, an import): the file's symbols and its non-test
    importers' are walked;
  - a pure deletion sat right above a symbol (a removed decorator): that symbol counts as changed;
  - a doc, data or config file changed, under `tests/` too: `truncated` is set, and such a file is
    no longer listed as a test to run;
  - a reached `conftest.py` hook or helper can affect every test under it: `truncated` is set;
  - a JS/TS test loads its module with CommonJS `require`: it is now linked like an `import`.
- `diff --affected-tests` on an index of a subdirectory of the git repository maps the diff's paths
  to it, instead of reporting every change as outside the index.
- `--github-step-summary` without `$GITHUB_STEP_SUMMARY` writes the card to stderr when stdout is
  the parsed file list or JSON.
- `query` redacts both halves of a private key the chunker split across two chunks (an index built
  with `--secret-policy off` or `warn-only`), headers (`Proc-Type:`, PGP `Version:`) and a short
  last line or checksum included, in linear time however many markers share a line.
- `rag` with no budget (`--budget 0`) packs at least what any budget does: the extra ranked
  definitions were dropped exactly when the budget was unlimited. A whole class or file skipped
  to save a budget is now counted in `omitted_chunk_count`, and kept when there is no budget.
- A paged pack brings graph neighbours only of the seeds on that page, and does not count seeds the
  next page shows as omitted.
- The limitations block names `--budget-tokens` when a token budget governed.
- The MCP server applies `--secret-dir` / `--secret-keyword` to every tool and to the repo map, not
  only to `repo_search`: a prebuilt index served `repo_read`, `repo_find_symbol`, neighbours, blast
  radius, paths and the map from a newly secret directory.
- A cached `repo_map` no longer keeps a stale-index note after the tree matches the build again.
- `repo_path_between` reads a single `edge_types` string as one type, and notes names it drops,
  instead of silently walking the default types.
- `index-status` (and the MCP stale-index note) no longer reads an out-of-date index as current
  after `map` or `embed` rewrote its manifest: modified files are those changed after the build
  started reading sources.
- An index capped by `--max-files` / `--max-bytes` no longer reads stale forever: the caps are
  recorded and applied again, and "discovered" counts the files they cut.
- The `index-status` refresh hint no longer drops the original build's filters; it says to re-run
  that command with `--incremental`.
- A HEAD move is staleness only when an indexed path really changed: committing edits the index
  already holds, or a commit to a sibling of a subdirectory index, no longer reads stale.
- The directory walk no longer follows Windows junctions, so a junction
  loop cannot hang a build.
- A directory walk counts the vendor and build directories it prunes as `skipped_vendor_dir`.
- A tracked file deleted from the working tree is no longer counted as unreadable.
- A build removes the staging directories that killed builds left beside the index.

**A result that was cut no longer reads as complete.** Each case below used to drop part of a result
while reporting nothing:

- **`diff --affected-tests` could let CI pass on untested code.** These cases now set `truncated: true`
  with an `incomplete_reason`, so the documented CI recipe runs the full suite. One case instead
  selects more tests (see the fourth item).
  - No diff source was given. Before, the result was an empty list that read as complete.
  - `diff FROM TO` saw only structural changes. It now compares per-file hashes, so a body-only edit
    selects its tests, and the files at both ends of a symbol rename are counted as changed.
  - The index's own build was cut by a limit, or parsing timed out or crashed.
  - Methods cut off by the call-candidate limit (`max_call_candidates`, 5 per call) are now
    caught: changing one, or code it calls, selects the callers' tests.
  - A changed file is not in the index, such as a data or config file. Such a change now runs the
    full suite.
- `repo_search` without a cursor says, in a leading `_note:`, when results were cut to fit
  `budget_tokens`. At the maximum budget the note points to paging only, and a paged reply trimmed to
  fit says so.
- `repo_find_symbol` says when more matches exist than `limit` returned, suggesting only what can
  still help: no "raise limit" at the maximum, and no filter that is already set.
- MCP notes for a stale or incomplete index count against `budget_tokens`. `repo_search` replies
  carrying one used to overrun the budget by the note's length.
- Paged `repo_neighbours` JSON sets `truncated` on every page when the 1,000-row ceiling cuts the walk,
  not only on the last page.
- `repo_blast_radius` reads `include_cochange: "false"` as false. Other non-boolean values used to mean
  true silently; they now say so in a note. Its error for a secret node now names the right tool.
- `repo_path_between`: the docs now say that `truncated: true` with paths can also mean the visit
  limit was hit in the step that found them.
- The VS Code panel shows when its co-changed files list is cut, and keeps the notes that arrive with
  "Load more" pages.
- `rag --index A --index B` reports `truncated: true` and counts the omission when one repository's
  best match did not fit the budget. A federated `query` says on stderr when a repository's best
  match did not fit `--budget` and was left out.
- `query --budget 0` means unlimited, as documented. Before, it returned one chunk. A top match larger
  than `--budget` is still returned, but is marked `"over_budget": true` and noted on stderr.
- `budget_exhausted` is true whenever `omitted_chunk_count > 0`, and `omitted_chunk_count` no longer
  counts a candidate already shown, as a copy of packed code or as a method of a packed class
  (a class cited by its signature alone does not cover its methods). Packs report which budget governed
  in a new `budget_unit` field, so `budget_tokens=0` reads as an unlimited token budget. The `--answer` limitations block
  names the token budget when one governed, and no longer says "nothing was cut" when chunks were left
  out.
- Tracked symlinks and submodule entries are counted as `skipped_not_regular`. In a directory walk
  outside git, each directory that cannot be listed is counted as `skipped_unreadable_dir`. Before,
  both were dropped with no record.
- `index-status` shows files skipped through a link pointing outside the repository
  (`skipped_outside`), and the new skip counters, instead of saying "skipped nothing".
  `skipped_total` no longer counts secret-directory files twice.

- `diff --affected-tests` spells out control characters in the filenames it quotes, in the step
  summary and in the stderr warning CI reads, and escapes Markdown in the summary, so a crafted
  filename cannot add log lines, headings, HTML or links to either.
- In a directory walk outside git, a directory that cannot be searched no longer crashes discovery on
  Python 3.11–3.13; it is counted as `skipped_unreadable_dir`.

An index built before this release rebuilds once on its next `--incremental` build, because
rediscovery now records the new counters.

## [5.3.0] — 2026-12-16

### Security

- **Parse workers no longer import modules from the current directory.** Indexing from inside a
  repository that held a `multiprocessing/` folder ran its code. The Action's own Python steps are
  isolated the same way, and on Windows a `git.exe` in the repository is no longer run in place of git.
- **A secret in a Markdown heading is redacted** in every section that repeats the heading, and
  `--secret-policy exclude-file` now drops such a file.
- **Quoted passwords with symbols** (`DB_PASSWORD = "hunter2!x"`) are redacted.
- **Secrets in signatures, docstrings and imports** are redacted before the text is shortened, and in
  `parse.cache.json`, which kept them in clear. Rebuild an index you have shared.
- The SSE server on a loopback address, when it has no token, refuses requests for any other hostname
  (DNS rebinding).
- `doctor` refuses a network path in a downloaded manifest without contacting that host.

### Added

- Added grammar mappings for `.phtml`, `.ksh`, `.ino`, `.inl`, `.ipp`, `.tpp` and `.tfvars` (#621). Terraform variable files remain excluded by default for security.

- `rag --answer` takes `--hyde` (search with a hypothetical snippet) and `--verify-answer` (check the
  answer against the code); each is one extra request to your provider.
- `embed` takes `--embed-view compact`, `--quantize int8` and `--dim`.
- The `rag-ann` extra adds a nearest-neighbour index for repositories over 50,000 chunks.
- `repo_search` takes `path_prefix` and `lang`.
- **A container image**, `ghcr.io/srinivasan-78/repo2graph`, for amd64 and arm64, published with each
  release. Pull requests now ask the pip, npm and container packages the same golden prompts.

### Changed

- With vectors, code that shares no word with the question can now be found, and questions about
  callers, callees, tests and traces lean more on word matches.
- Long Markdown files are split at their headings.
- `rag --answer` gives the model the best matches first.
- Machine-written files rank lower.
- **`build` refuses to replace an index folder that holds files of yours, or that is not an
  index, without `--force`**; a folder that contains the repository is always refused.
- A reused `--keep-clone` folder that belongs to another repository or host is an error.

### Fixed

- `doctor` reported every index as corrupt once `embed` had run on it.
- A reused clone stayed on the commit it was first cloned at when given a branch.
- A long tool call no longer stalls the SSE server's health probes.
- Deeply nested JSON in a downloaded index is reported as corrupt instead of crashing.
- **`npx repo2graph-mcp` started copies of itself without end** on a machine without `uvx`, because
  it found its own `npx` shim on `PATH`.
- `npx repo2graph-mcp` works when pip installed the server in a directory that is not on `PATH`.
- The docs said the npm package was not published.
- Two servers starting at once on a new machine could make one refuse its own index as foreign.

## [5.2.0] — 2026-12-14

### Added

- **`repo2graph setup`** indexes a project and connects Claude Code, Cursor and VS Code to it.
- **An index the MCP server built keeps itself current**, refreshing in the background.
- **MCP tools take plain names.** `repo_neighbours("pack_context")` works; a wrong or ambiguous
  name is answered with the ones that fit.
- **`repo_search` `detail: "outline"`** lists where things are for about a tenth of the tokens.
- `repo_read` returns the lines it has when part of a range is not indexed.
- **`repo_neighbours` answers "what calls this" first.** It used to list six links in file order,
  often all of them the function's own helpers; now callers and callees lead, the surest first,
  and JSON replies carry `counts`.
- The repo map leaves out tests.
- **`build --incremental` skips the build when nothing changed**, and reports `"unchanged": true`.
- **`query` and `rag` read only what a question needs**, from a local `graph.sqlite` that `build`
  saves for larger indexes. Answers are byte-identical to the JSONL path.
- **Receiver typing for Python and TypeScript calls.** `x = Foo(); x.run()` resolves to `Foo.run`.
- **Optional Rust exporters** for GraphML, Cypher, JSONL and BM25, byte-identical to Python.
- The Action's `pr-summary` input adds affected tests to the job summary (on by default for
  `pull_request`; no comment, no new permission).
- `repo_search` takes `repo_map`.

### Changed

- `repo_search` with `detail: "outline"` returns a `ToolError` when `cursor` or `budget_tokens`
  is set: the outline is one unpaged list, so callers drop those arguments.
- `repo_neighbours` JSON `counts` are direct-neighbour totals (TESTS links included), not the
  sampled rows; `hops: 0` still lists the node's own TESTS links.
- `repo_map` carries the stale-index notes too, and a reply answered from a build a background
  refresh has since replaced says so.
- `index-status` shows `dirty at build unknown` when Git clean filters had to be disabled for
  the comparison; the JSON report adds `dirty_unverified` and `submodules_checked`.
- `build --watch` takes its baseline before the first build and honours `--include` globs in
  its snapshots, so an edit made during a build, or in an included `vendor/` file, is picked up.
- `demo` prints `uvx repo2graph` follow-up commands when run from an `archive-v0` environment,
  and refuses an existing `.r2g` that holds files which are not an index (`FileExistsError`).
- The MCP server refreshes only an index it auto-built from the same repository, rechecked
  under the build lock, and keeps the served index's redaction floor.
- Django route ids keep a declared trailing slash: `items` and `items/` are two routes.
- **Rebuilds are about twice as fast**: after a one-file edit, 8.0 s to 4.2 s on a 260-file repo (3.5 s
  with `--formats jsonl,overview`). Text already scanned for secrets on this machine is not scanned
  again; changed text always is.
- **`setup` writes a command your machine can run**: `uvx`, else `pipx`, else this Python. It used to
  write `uvx` even when that was missing. `python -m repo2graph` now works too.
- The SSE server refuses wrong tokens from an address for a minute after five of them; the right token
  always gets through.
- **Search finds more of the answer in the same budget.** It prefers compact code to oversized chunks,
  finds a word inside a longer one (`keep` in `set_keepalive`), and no longer packs a whole class to
  show one method.
- Packs skip copies of code already shown, and machine-written files lose near-ties to real source.
- **Search matches other forms of a word**, so a question about "links" finds `link`. `rag` and
  `repo_search` only; `query` ranks as before.
- **The MCP tool list costs half the tokens** (about 2,700 to 1,400), and JSON replies are no
  longer indented.
- **Context packs spend their budget on code.** The generated `# called by:` header lines are gone
  from packs (JSON keeps `callers`/`callees`), spare budget goes to further matches, and the repo
  map is added only when there is room.
- With no writable home directory, the MCP server refuses an index built by an earlier process:
  the constant fallback machine key could be forged. Use a writable `HOME` or
  `--allow-foreign-index`.
- Internal modules were merged (72 to 45). The stable API in `docs/python-api.md` is unchanged.

### Fixed

- `doctor` reports a fixed message for a missing index instead of the output path, and a deeply
  nested edge record no longer aborts the bundle.
- A JWT with an oversized claims segment, or one ending in `-` or following a hyphen, is redacted;
  `host:443?contact=a@b` is no longer read as credentials.
- Inherited Python calls follow C3 method resolution order; a class the node limit dropped no
  longer crashes receiver resolution; a JS star re-export beside a private declaration is not
  resolved to the private symbol.
- The Windows entry-by-entry index swap restores every entry on failure and removes artifacts
  the new build no longer writes.
- A call such as `path.write_text()` was linked with full confidence to any lone method of that
  name in the repository.
- `rag owner/repo -o DIR` and `demo --out DIR` could replace a directory that was not an index.
- A credential containing `@` was only partly redacted, in URLs and in file contents.
- The build lock wrote through a planted symlink, and the machine key was briefly readable by others.
- `graphdiff` ran `git diff` unhardened and dropped changed files with spaces in their names.
- `from pkg.cli import main` could resolve to an unrelated nested `main.py`.
- `USES_FIXTURE` edge order depended on the hash seed.
- Malformed indexes and deeply nested sources crashed several commands instead of being reported.
- A glob with many wildcards, or a `.vue`/`.svelte` file of unclosed `<script>` tags, could hang a build.
- A comment inside a parenthesised Python import hid the names after it, and `import D, { x }` lost `D`.
- `@app.post(...)` could be linked to an unrelated method called `post`.
- `repo_neighbours` in JSON reports `truncated` when it returns only a sample.
- `index-status` counts every kind of symbol, and `github` reports a bad repository name cleanly.
- A certain call is no longer recorded as ambiguous because a less certain one came first, and an
  inherited method of an unresolved base class is no longer called external.
- JavaScript and TypeScript default imports and `export * from` no longer link calls to unrelated code.
- `repo_neighbours` with `hops` of 2 or more no longer reports a partial answer as complete.
- A pack no longer reports being cut short when only the optional repo map was left out.
- `diff --base-commit` works on git older than 2.26 again, and git older than 2.31 is no longer run in a
  checkout that defines its own filters, since it cannot turn them off.

## [5.1.0] — 2026-11-27

### Fixed

- **A failed read no longer closes a file descriptor twice.** `graph._safe_read_bytes`
  wrapped its whole `with os.fdopen(fd, "rb")` block in a handler that called
  `os.close(fd)`. `os.fdopen` owns the descriptor once it returns and `with` closes it
  on the way out, so a raising `read()` -- an EIO, or a FIFO a size flag let through --
  closed the same number twice. The second close is not merely redundant: `tasks.py`
  runs `build()` in a thread while the MCP server keeps serving on another, and
  `parse.py` and `cochange.py` each run reader threads, so the kernel can hand that
  number straight back to a concurrent `open()` in between, and the handler then closes
  *that* file. The manual close now covers only the one case where the descriptor is
  still ours -- `os.fdopen` itself raising -- and the `except OSError: pass` that turned
  a double close into a silent EBADF is gone.
- **`doctor` no longer warns that a supported Python is untested (COMPAT-01).** `check_python()`
  compared `sys.version_info` -- a 5-tuple -- against the 2-tuple `(3, 13)`. A longer tuple sorts
  after its own prefix, so `(3, 13, 15, "final", 0) <= (3, 13)` is `False` and every 3.13.x install
  fell through to the "newer than tested support matrix" branch. Since `doctor` is the onboarding
  trust tool, it was telling the large majority of users their interpreter was unsupported. It now
  compares `vi[:2]`, and the matrix reads 3.11-3.14 rather than warning about the 3.14 CI already
  tests. The existing tests missed it because they patched `sys.version_info` with 3-tuples, where
  the prefix rule never bites.
- **A missing `NPM_TOKEN` fails the npm publish instead of skipping it (CI-02).** It printed
  `::warning::` and exited 0. Because `release` deliberately does not depend on the npm job, that
  warning was invisible in practice: the run went green, the GitHub Release was created, and the
  launcher users reach through `npx` stayed on the previous version with nothing to say so.
- **The dependency audit runs on every pull request (CI-05).** It carried
  `pull_request: branches: [main]`, the only base filter among the security workflows. Since
  feature work lands on `develop` first, `pip-audit` never ran on the PRs that actually introduce
  dependencies; a CVE would surface only on the promotion PR, long after the change that brought
  it in.

### Added

- **The default branch is advanced to the released tag by `publish.yml` (REL-01).** `main` is what
  every repository visitor, `git clone`, rendered README and PyPI documentation link resolves to,
  and nothing moved it after a release -- so it sat at 2.2.0 while 5.0.0 was on PyPI and `develop`
  was 240 commits ahead. The `release` job now fast-forwards it, making "default branch" and
  "latest release" the same commit by construction rather than by someone remembering. Fast-forward
  only and deliberately not `-f`: a divergence is for a human to resolve, and a silently skipped
  sync is how this happened.
- **A cyclomatic-complexity gate (`C901`, threshold 20) (CQ-06).** Nothing stopped the large
  functions getting larger; `graph.build()` measures 110. The 21 functions already above the line
  carry `# noqa: C901` with their measured complexity at the `def`, rather than a
  `per-file-ignores` entry for their 16 modules -- ignoring a whole module would let a brand-new
  90-branch function in the same file pass, and those modules are where new code lands. `RUF100`
  deletes each marker once its function is decomposed, so the list cannot become permanent.
- **An on-disk format compatibility contract (TEST-02).** Five majors shipped in under two months
  with nothing asserting what happens to an index written by an older one. All five version
  literals are now pinned against hand-written values, and each kind of mismatch has an asserted
  outcome: an unreadable `.r2g` index is refused in `Index.__init__` with a message naming both
  what it found and what it would accept, while the derived sqlite cache is rebuilt silently. The
  failure being excluded is not "an old index raises" but an old index read as if it were current.
- **Dependabot watches `npm` and `docker` (DEP-02).** The published npx launcher and the VS Code
  extension had no alert path at all, nor did the Dockerfile's base image -- which matters more
  than usual because it is tag-pinned rather than digest-pinned. The `benchmarks/corpus` manifests
  are deliberately excluded: that corpus is input to the parser, not code that runs.
- **Every environment variable the package reads is documented (CFG-01).**
  `REPO2GRAPH_CACHE_DIR`, `GITHUB_SERVER_URL` and `REPO2GRAPH_ALLOW_INSECURE_OLLAMA` were read by
  code and documented nowhere. The last is a security control -- it disables the SSRF guard on
  `OLLAMA_HOST` -- and was discoverable only by tripping the error that names it.

### Changed

- **Concurrency tests assert results, not the absence of a crash (TEST-05).** They checked that
  nothing raised, which is blind to the failure they exist to catch: an unsynchronised shared
  `sqlite3` connection interleaves cursors and hands one thread another thread's row, with no
  exception. All three now compare against a baseline computed single-threaded before any worker
  starts. `test_sqlite_store_concurrent_thread_queries` also runs 60 iterations per worker rather
  than one pass: measured against an unlocked store, 8 workers x 1 pass reproduced the fault in
  only ~80% of runs, where 8 x 60 reproduced it in 10 of 10 trials and 0 of 10 with the lock.
- **Building an index moved out of the MCP layer into `repo2graph.autobuild` (ARCH-01).**
  `tasks.py`, which is core, reached up into the interface layer with
  `from .mcp.tools import _build_index`, making the MCP package the owner of the one thing this
  project exists to do. The MCP layer and `tasks.py` are now both callers. Existing names are
  re-exported, so no caller or test moves.
- **`provenance.yml` is now `compliance.yml` (CI-03).** It generated no build attestation despite
  the name: both jobs are compliance audits. The attestation that does exist is produced where the
  artifacts are, in `publish.yml`. Job names are unchanged, so no required-check context moves.
- **SSE tests poll for readiness instead of sleeping 0.4s (TEST-03).** The fixed sleep was wrong in
  both directions -- slow locally, and too short on a loaded runner, where the connect that follows
  fails with `ConnectionRefusedError` as a flake that reads like a server bug.
- **Documentation accuracy (DOC-01 … DOC-05).** `SECURITY.md`'s CI matrix said 3.10-3.13 where it
  is 3.11-3.14. README carried its own copy of the no-network exception list, two behind the
  authoritative one (`build --neo4j-uri` and `rag --tokenizer tiktoken` were missing), so the
  shorter list implied fewer outbound calls than the tool can make; it now links there instead.
  README's "The 3.x CLI ... follows semver" named a major the project is three past, and
  `docs/mcp.md` said "the first eight" of nine tools answer questions about code where it is seven.

### Security

- **Artifacts are owner-only when the build is told not to redact (SEC-01).**
  `--secret-policy warn-only` and `off` write matched secrets through, and `--include-secrets`
  indexes credential files wholesale; the output still inherited the default file mode, 0644 under
  a typical umask, readable by every local account. Passing a flag that says "do not redact" is not
  consent to that. `chmod 0600` is applied in staging, before the atomic swap, so the restricted
  mode is in place before the artifacts are reachable; the whole staged tree is walked rather than
  the manifest's list of written artifacts, which does not include the `local.json` and
  `.gitignore` that `write_local` adds after the manifest -- and `local.json` carries the source
  root and the machine marker. The redacting default is untouched.
- **The `tree-sitter-language-pack<1.0` cap is recorded as accepted, tracked risk (DEP-01).** The
  rationale for the cap was already documented; what was missing is that the 0.x line appears
  frozen upstream, so there is no in-range exit. A grammar advisory against 0.x is an incident
  requiring the vendoring work, not a version bump.

## [5.0.0] — 2026-11-01

### Fixed

- **Class-level and async pytest fixtures are preserved and scoped (#523).** Fixtures defined
  inside test classes (`class TestX: @pytest.fixture def fix(self): ...`) previously lost their
  parent identifier, failing symbol resolution and emitting zero `USES_FIXTURE` edges. `repo2graph`
  now records `parent` on fixture records, resolves class-scoped fixture definitions, recognizes
  `@pytest_asyncio.fixture`, and isolates class-level autouse fixtures to methods within the declaring class.
- **`SqliteGraphStore` multi-threading support and context manager lifecycle (#524).** Multi-threaded
  callers (such as MCP SSE and thread-pooled query workloads) raised `sqlite3.ProgrammingError` or
  `sqlite3.InterfaceError` because the read-only database connection lacked `check_same_thread=False` and
  per-connection query serialization. `SqliteGraphStore` now configures `check_same_thread=False`, synchronizes
  database access via an internal lock, and implements `__enter__` and `__exit__` context managers alongside
  `MemoryGraphStore` and `GraphStore(Protocol)`, ensuring thread safety, deterministic handle closure, and
  preventing Windows `PermissionError` on cache file removal.
- **`diff --affected-tests` conftest path collision on nested test directories (#525).** Conftest symbol
  attribution in `find_affected_tests` used suffix matching (`.endswith(cf)`), causing symbols from nested
  `conftest.py` files (e.g. `tests/sub/conftest.py`) to falsely match a root `conftest.py` evaluation.
  Replaced with exact normalized path matching against reached conftest paths.
- **`diff --affected-tests` detects tests that consume fixtures by injection (#513).** A test
  declaring a `conftest.py` (or local) fixture as a parameter never calls it by name, so no
  `CALLS` edge exists and the reverse walk previously missed the consumer, truncating with a
  warning. Under `--framework-edges`, repo2graph now extracts pytest fixtures, tracks parameter
  injection, `@pytest.mark.usefixtures(...)`, and `autouse=True`, enforces hierarchical `conftest.py`
  scoping and shadowing, and emits `USES_FIXTURE` edges traversed during affected-test discovery.
- **Parse-worker memory cap is enforced on macOS via supervisor RSS polling (#514).** Because
  macOS honours neither `RLIMIT_AS` nor Job Objects, parse workers on macOS were bounded solely by
  the wall clock (`--parse-timeout`). The supervisor now polls worker resident memory in its
  management loop across all platforms using Darwin `libproc` (`proc_pidinfo`), Linux `/proc/<pid>/statm`,
  and Windows `GetProcessMemoryInfo`, killing runaway workers that exceed `WORKER_MEMORY_MB` and
  recording `skipped_parse_crash`.

### Removed

- **Python 3.10 is no longer supported; `requires-python` is now `>=3.11`.** This is a breaking
  change for anyone still on 3.10, which reached end of life in October 2026. It was forced by the
  `filelock` advisories below: `filelock` raised its own floor to `>=3.11` at 4.1.1, so the newest
  release installable on 3.10 is 4.1.0, and 4.1.0 is still inside the `<= 4.2.0` vulnerable range
  of nine of them. Keeping 3.10 meant keeping a lockfile that resolved a knowingly vulnerable
  `filelock` for that interpreter, so the floor moved instead.

  The 3.10 classifier and the three 3.10 CI matrix cells are gone (the test matrix is 12 cells, not
  15), `[tool.ruff] target-version` is `py311` and `[tool.mypy] python_version` is `3.11`. The
  `tomli` fallback for reading `.repo2graph.toml` and `[tool.repo2graph]` is gone with it —
  `tomllib` is stdlib from 3.11, so config files are always readable and the "reading TOML needs
  `pip install tomli`" note can no longer be emitted. `doctor`'s Python check now fails below 3.11.

### Security

- **`filelock` and `setuptools` bumped in `uv.lock`, clearing 14 Dependabot alerts.** `filelock`
  3.32.7 → 4.2.6 (13 local-privilege findings — one high, nine moderate, three low: `ReadWriteLock`
  following a planted symlink into SQLite, `SoftFileLock`/`StrictSoftFileLock` losing mutual
  exclusion to a directory or PID marker another local user created first, and `WindowsFileLock`
  ignoring `mode`); `setuptools` 84.0.0 → 84.2.1. Both arrive only transitively, through the
  `[dev]` extra (`pre-commit` → `virtualenv`) and the optional `[rag]` extra (`torch`,
  `huggingface-hub`) — neither is a runtime dependency of `repo2graph` itself, whose install
  footprint remains `tree-sitter` plus `tree-sitter-language-pack`.
- The remaining 17 of the 31 open alerts (`certifi`, `virtualenv`, `opentelemetry-api`) named
  versions the lock had already moved past in #517–#521 — stale rather than actionable, and
  closed by the rescan rather than by a bump.

## [4.1.0] — 2026-10-23

### Fixed

- **`diff --affected-tests` silently dropped tests behind an ambiguous call (#508).** The reverse
  walk applied a hardcoded `min_confidence = 0.5`, and a call to a symbol with `n` definitions in
  scope is recorded at `confidence = 1/n` — so a three-way-ambiguous call sat at 0.33, the edge was
  pruned, the walk was severed at that hop, and every test reachable only through it vanished from
  the selection. A CI job gating on the result ran green over code nothing had exercised, which is
  the single failure the feature exists to prevent. The floor now defaults to `0.0` (keep every
  edge, including `untyped_receiver` and `shadowed_builtin`), because selecting a test that did not
  need to run costs seconds while missing one costs correctness. `max_hops` still bounds the walk,
  but an incomplete answer now says so: `truncated` and `incomplete_reason` in the JSON, a warning
  in the text and step-summary output, and a stderr warning on `--affected-tests` that leaves
  stdout the bare file list callers parse. New `--affected-tests-max-hops` and
  `--affected-tests-min-confidence` expose both knobs.

  Two further holes in the same walk, found reviewing the first fix: a module under `tests/` was
  treated as a sink, so when `derived.py` seeded a `TESTS` edge into a fixture or assertion helper
  the walk stopped there and the real `test_*.py` files calling it were never reached — with the
  frontier drained, so nothing reported the answer as incomplete. Recording a node and expanding
  it are now separate, and a test-path node is still expanded. And dropping the floor outright
  over-selected: `shadowed_builtin` edges are now excluded unconditionally, because they are not
  ambiguous *candidates* the way a `1/n` name-resolution edge is — the call almost certainly went
  to the builtin — and following them made a two-line edit to a function named `len` select every
  test in the repo that calls `len()`. That skip is counted in
  `shadowed_builtin_skipped` and marks the result `truncated`, since the classification is a
  heuristic. `docs/cli.md` also now records the one incompleteness the bookkeeping *cannot* see: a
  pytest test that reaches the code only through fixture injection has no call edge to follow, so
  it is missed with `truncated: false`.

- **An unauthenticated SSE request with one non-ASCII byte crashed the auth middleware.**
  `hmac.compare_digest` raises `TypeError` on a `str` holding any non-ASCII character, and
  `latin-1` decodes every byte `0x80`–`0xFF` into one. Because the middleware wraps the Starlette
  app from outside, its `ServerErrorMiddleware` never saw the exception either, so it surfaced as
  an unhandled ASGI error rather than a `401` — triggerable on every request by an unauthenticated
  caller. The comparison is on bytes now. `create_sse_app` is also exported, so an embedder can
  reach it without `serve()`'s refusal; it now warns when built with no token rather than handing
  back an open index silently.

- **`OLLAMA_HOST="http://"` was accepted as a valid base URL.** Trailing slashes were trimmed
  before testing for a scheme, so `http://` became `http:`, looked schemeless, got a second
  `http://` glued on, and parsed as the host `"http"` — a value with no host at all passed
  validation.

- **`--affected-tests-min-confidence` accepted `nan`, `inf` and out-of-range values.** It used a
  bare `float`, while the sibling `--min-conf` already uses `_unit_float`, whose docstring names
  this exact hazard: every comparison against `nan` is `False`, so `--affected-tests-min-confidence
  nan` silently behaved like `0.0` instead of erroring.

- **`embed-backend: Static` installed PyTorch.** The Action's embed step compared the input with a
  case-sensitive `=`, so any casing but lowercase read as "not static", installed several GB of
  sentence-transformers and CUDA wheels, and only then failed on `--embed-backend Static` — paying
  exactly the cost the static backend exists to avoid before reporting the typo. Both the embed and
  the pack step now case-fold first and pass the folded value on, so the install and the CLI
  argument cannot disagree. This is the same bug the neighbouring `embed` boolean was already
  fixed for.

- **`OLLAMA_HOST` SSRF guard rejected IPv6 loopback and missed every hostname (#505 follow-up).**
  `::1` is simultaneously `is_loopback`, `is_reserved` and `is_private`, so testing the block
  predicates before loopback refused the documented IPv6 local address. The guard also classified
  only literal IPs: any name — including one whose A record pointed at `169.254.169.254` — raised
  `ValueError` and was treated as allowed. Loopback is now checked first and always permitted,
  hostnames are resolved with every returned address checked, IPv4-mapped IPv6 forms are unwrapped,
  and the metadata endpoints that are not link-local (`fd00:ec2::254`, `192.0.0.192`,
  `100.100.100.200`) are named. RFC1918 is deliberately *not* blocked: an Ollama server on the LAN
  is a normal deployment, and the plain-HTTP warning is the proportionate response.

- **`repo2graph-mcp --transport sse` served the index unauthenticated on a public bind.** The auth
  middleware was installed only when a token was configured, so `--host 0.0.0.0` without
  `--auth-token` exposed `/sse` and `/messages` — and the cited file content they return — to
  anything that could route to the port, silently. A non-loopback bind without a token is now
  refused with an actionable message; loopback stays open for the documented port-forward case.
  Bearer tokens are compared with `hmac.compare_digest` rather than `==`, which leaked the token's
  matching prefix length through response timing.

- **`graphdiff` reached for attributes that do not exist.** `index.root`, `store.nodes` and
  `store.edges` are not on `Index` or the `GraphStore` protocol; the code only worked because its
  one caller always built a `MemoryGraphStore`, and would have raised `AttributeError` for any
  `Index` backed by `--store sqlite`. Now uses `index.dir`, `index.nodes` and `index.edges`.

- **The relocated `--store sqlite` cache was a shared-temp hazard.** When the index directory is
  read-only, the cache falls back to the system temp directory — at a fixed `repo2graph_cache`
  name, world-writable and with every path computable from the index path, which let another local
  user pre-create it or plant entries (CWE-377/CWE-668). The fallback directory is now per-uid,
  created `0700`, verified to be ours rather than trusted, and the symlink refusal the primary path
  already applied is applied to the fallback file too.

- **`build -o /out` could not write an index in a read-only container.** `.github/SECURITY.md`
  documents running the image with a read-only rootfs and only `-o /out` mounted writable, and both halves
  of the write path put their scratch directory *beside* the target: `BuildLock`'s
  `/.out.r2glock` and `dump_all`'s `/.out.staging.<pid>`. With `/` read-only the build failed on
  the lock, and once that was fixed it died at the staging `mkdir` after doing all of its work —
  so a deployment the security documentation describes in detail could not run at all. Both now
  fall back inside the target, and only after the sibling has genuinely failed with a
  permanently-unwritable errno. The staging fallback trades whole-directory atomicity for
  per-entry replacement, which is documented on `_merge_staging_into`: each of `agent/`, `human/`
  and `local.json` still lands in one `rename`, but a reader arriving mid-merge can see a new
  `agent/` beside an old `human/`. Found by the new container CI job, which is newer than the bug.

- **`--affected-tests` was silent about the one gap it cannot measure.** A pytest test that reaches
  the change only through *fixture injection* — it declares a `conftest.py` fixture as a parameter
  and never calls it — has no call edge to follow, so it cannot be detected. Demonstrated: 30 tests
  reaching a modified function through a fixture produced `affected_tests: ['tests/conftest.py']`
  with `truncated: false`, i.e. an answer that looked complete and named none of them. Reaching a
  `conftest.py` now sets `truncated` and names fixture injection in `incomplete_reason`, so the
  failure is loud. The underlying limitation is a parser one and is tracked separately; the guard
  is conditioned on actually reaching a conftest rather than on the repo containing fixtures, so
  `truncated` stays meaningful.

- **A `conftest.py` is no longer listed as an affected test.** It was being handed back in
  `affected_tests`, the list a CI caller pipes straight to `pytest` — which collects no test from a
  conftest, so it selected nothing while making the list look like it had found something. The path
  now goes to a separate `conftests_reached` and still sets `truncated`, so the caveat lands in the
  warning instead of in the selection.

- **The shadowed-builtin exclusion is now overridable.** Dropping those edges is right by default,
  but a codebase that genuinely defines and calls its own `len` or `open` had no way to select the
  tests that exercise it, and no way to correct a heuristic that was wrong about their code.
  `--affected-tests-follow-shadowed-builtins` (and `follow_shadowed_builtins=` on the API) keeps
  them; the skip count and the `truncated` flag already told you when it would matter.

- **The read-only-container index swap is now atomic for every reader.** `_merge_staging_into`
  cannot swap the whole directory in one step — renaming needs write permission on the parent of
  both names — so the *order* carries the guarantee instead: `agent/` is moved last. Everything
  `query`, `rag` and the MCP server read lives under it, `manifest.json` and the `build_id`
  included, and that subtree arrives in a single `rename`. A concurrent reader sees the previous
  index, whole and self-consistent, until the instant the new one replaces it. What remains
  observable mid-merge is a new `human/` beside an old `agent/`, which is cosmetic.

- **An unusable `REPO2GRAPH_CACHE_DIR` gave a raw traceback.** Its `mkdir` sat outside the `OSError`
  handling that guards the primary path, so pointing it at a file — or anywhere unwritable — escaped
  as `FileExistsError`/`PermissionError`, which `_open_index` does not catch. The same defect #501
  fixed for the primary path, reached through the env var instead; now a `StoreUnusable` naming the
  variable. The `graph.sqlite` fast path also caught only `sqlite3.DatabaseError`, so a cache file
  locked at the OS level (Windows) or made unreadable after it was written escaped the same way;
  it now falls through and rebuilds, as it already did for a corrupt file, and that degradation is
  covered by a test rather than left as an untested guard.

- **The runaway-parse tests measured the runner, not the parser.** #507 gave each Windows worker a
  `WORKER_MEMORY_MB` Job Object cap, and the runaway C++ fixture is quadratic in *space* as well as
  time — so on a constrained runner the cap is reached before the 1 s wall clock. The worker then
  dies to its own limit, the parent never calls `_kill`, and the file lands in
  `skipped_parse_crash`; the tests asserted a parent kill and the timeout stat specifically, so
  they failed on Windows 3.10/3.14 while 3.11–3.13 passed on the same commit. `_abandoned` already
  gives both bounds the same per-file result and `_skip_reason` already names the memory case, so
  the product behaviour was right and the tests were over-specific: they now assert the runaway was
  stopped exactly once and came out symbol-less, whichever bound caught it. Verified both ways by
  forcing each bound to win.

- **Three test-harness defects that made CI lie.** `_help_long_flags` in
  `tests/test_doc_consistency.py` regex-scanned argparse help text, and Python 3.14's argparse
  colourises its own help whenever `FORCE_COLOR` is set — which CI sets. ANSI escapes end in a
  letter, so `\x1b[36m--store` put a `\w` character before the flag and defeated the `(?<![\w-])`
  lookbehind: every flag in a colourised usage line went missing, so the CHANGELOG gate reported
  brand-new flags as nonexistent while the "docs cover every flag" test passed vacuously.
  `tests/test_packaging.py` imported `tomllib` at module level, which does not exist on the
  declared 3.10 floor, so the whole file failed collection there. And
  `test_a_deep_legitimate_file_is_not_a_false_positive` asserted that a deep fixture parses inside
  the *default* 10 s budget, making the runner's speed part of the assertion; the margin is now
  checked statically and the content check given an explicit budget.

### Added

- **`embed-backend` input on the composite Action, and `--embed-backend` on the README (#497).**
  The flag was documented in `docs/cli.md` but reachable from neither surface, so the Action could
  not select the lightweight backend at all. The embed step now installs only the extra its backend
  needs — `model2vec` rather than torch and the CUDA wheels — and the pack step receives the same
  backend, so the backend-prefixed model id matches instead of the run paying to embed an index it
  then refuses.

### Security

- `.github/SECURITY.md` now carries the SSE transport as an enumerated exception. "No network
  calls" was accurate about outbound traffic but read as "opens no socket", which the new listener
  contradicted; the container section's flat "never opens a listening socket" is likewise qualified.

- `.github/SECURITY.md` now states the parse resource bounds a hostile checkout meets — the wall
  clock and the 2 GB address-space cap, and what `stats.json` records when either trips — and says
  plainly that **the memory cap is not enforced on macOS**, which honours neither `RLIMIT_AS` nor a
  Job Object, leaving the wall clock as the only bound there. The code was already honest about it
  (`parsepool._cap_memory`); the security documentation was silent, so a reader would have assumed
  the cap was cross-platform. Index untrusted checkouts on macOS under an external memory limit.

- CodeQL replaces GitHub's default code-scanning setup rather than running beside it: Code Scanning
  refuses an advanced configuration's SARIF while default setup is enabled, so the two cannot
  coexist. `codeql.yml` therefore also scans `actions`, which default setup covered — keeping
  workflow-injection analysis rather than trading it for the `security-extended` suite.

### Changed

- `actions/create-github-app-token` 3.2.0 → 3.3.0 and `github/codeql-action` 4.38.2 → 4.38.3
  (Dependabot #511), the latter applied to `codeql.yml` as well so `init`/`analyze`/`upload-sarif`
  stay on one version.

## [4.0.0] — 2026-10-12

### Added

- **`embed`/`query`/`rag --embed-backend sentence-transformers|static` and `rag-static` extra.**
  Dense retrieval without PyTorch or CUDA wheels. The new optional dependency group `repo2graph[rag-static]`
  uses `model2vec` (`minishlab/potion-base-8M`), a static-embedding model (token -> vector table plus mean
  pooling, no transformer forward pass) running on NumPy alone: ~60 MB of packages and a ~31 MB model,
  against the several GB `rag` costs on Linux. It is a **different model** (256-dim against MiniLM's 384),
  so retrieval quality must be measured independently and the dense result in `benchmarks/real/README.md`
  does not transfer. The recorded model id is prefixed per backend (`static:`), so an index built with one
  backend is refused by the other rather than silently fused.

- **`build --framework-edges` — `ROUTES_TO`, `INJECTS` and `MODELS` (Python, JS/TS).** The one
  cap `docs/architecture.md` section 4 named as keeping every language off an A. A name-resolved
  call graph cannot answer a route question, because nothing in a repository *calls* a request
  handler — the framework does, at runtime — so a handler was an entrypoint with no incoming edge
  and nothing in the graph named the endpoint it serves. Two of the five questions the README
  opens with start at an endpoint.
  - `ROUTES_TO` links a new `route` node (`route:<METHOD> <path>`) to the handler its decorator is
    attached to: exact, confidence 1.0, `resolution_kind: decorator`. A class-level mount
    decorator prefixes its methods' routes, so NestJS `@Controller('users')` plus `@Get(':id')` is
    one route, `GET /users/:id`. `@app.route("/x", methods=["POST", "PUT"])` is two routes, not
    one, and one `route` node is shared by every handler declaring it.
  - `INJECTS` resolves FastAPI `Depends`/`Security` the way reference edges resolve a name — same
    file or imported by that name, never a repository-wide guess — and counts what does not bind.
  - `MODELS` links a model class to a related one from an ORM relation field (Django
    `ForeignKey`/`OneToOne`/`ManyToManyField`, SQLAlchemy `relationship`, Peewee). This is the one
    framework edge with a repository-wide fallback, because Django's `ForeignKey("Author")` string
    form exists precisely to name a model in another app; such a target is priced at `1/n` and
    marked `ambiguous`, never picked. `"self"` becomes an honest self-edge, and several fields
    relating one class to the same model are one edge carrying `count` and every declaring
    `field`.
  - **Decorator-declared routing only.** Express, Hono, Koa and Django's `urlpatterns` register
    with a call, where the handler is an argument and often an inline function; those get **no
    edge**, `stats.json` does not pretend otherwise, and `tests/test_framework_edges.py` pins the
    absence so that resolving them later has to change the test and the documented limit together.
    Java and Kotlin annotations are not covered: Spring picks the implementation from its container
    at runtime, so that edge wants its own design rather than a table entry.
  - Off by default, and with the flag off every artifact is byte-identical to a build that never
    had the feature — including `parse.cache.json`, whose identity records `framework_edges` so
    flipping the flag invalidates the cache. A flagged `--incremental` build is byte-identical to a
    flagged full one. `stats.json` reports `framework_edges_routes`, `_injects`, `_models` and
    `_unresolved` only when it is on. Also `framework-edges = true` in the config file.
  - Retrieval follows these edges once they exist (`ROUTES_TO` inwards from a handler to its
    endpoint, `INJECTS` outwards, `MODELS` both ways); a default build has none, so an unflagged
    index returns exactly what it did before.
- **`scripts/llm_agent_eval.py`: a real model driving the real MCP tools.** `agent_eval.py`
  simulates an agent with a deterministic policy, which is the right instrument for measuring
  retrieval and the wrong one for measuring a tool surface — a fixed policy cannot be misled by a
  tool description, cannot page, and cannot waste a turn on the wrong tool. This hands an LLM the
  shipped `mcp/schemas.py` definitions (read from them, not restated, so it measures what users
  get), routes its calls through the real `mcp/tools.dispatch`, and scores the transcript against
  the same pinned evidence spans the retrieval tables use. Reports success rate beside its cost:
  turns, tool calls, input/output tokens, and how often `llm_agent_eval.py --max-turns` was hit. Its `llm_agent_eval.py --dry-run` mode runs
  the whole loop with a scripted model, no API key and no network, which is how the test suite
  covers it. Deliberately **not** a CI gate, and no number is published from it yet — a single
  run of a non-deterministic model is exactly the best-looking-figure problem
  `benchmarks/real/README.md` exists to avoid.

- **`query`/`rag --store memory|sqlite`:** selects the graph backend. `store.py` has carried a
  stdlib-only on-disk `SqliteGraphStore` since #306, written for "graphs too big to keep
  resident", with `tests/test_store.py` running the same traversals over both backends and
  comparing them byte for byte -- and no way for a user to reach it: no CLI flag, no MCP option,
  nothing outside the test suite constructing one. `sqlite` now materialises
  `<index>/graph.sqlite` from the index on first use and reuses it until the index's `build_id`
  changes, so only SQLite's page cache stays resident instead of 252,801 nodes and 602,800 edges
  (the 50,000-file benchmark). Both backends return the same records in the same order and
  produce byte-identical output. The database is a local cache: it is never published with the
  index, is not an `export.SECTIONS` artifact, and can be deleted at any time. Chunk *text* is
  still read into memory either way, so this lowers the ceiling rather than removing it.
- **`repo2graph/py.typed` (PEP 561).** The package is `mypy --strict` throughout, and none of it
  was visible to a consumer: a type checker ignores inline annotations in an installed package
  that ships no marker, so every function in `docs/python-api.md`'s API read as returning `Any`.
  Declared in `[tool.setuptools.package-data]` as well, because the marker has to be in the
  wheel rather than merely in the repository -- a failure mode invisible locally.
- **CodeQL static analysis** (`.github/workflows/codeql.yml`), `security-extended`, over Python
  and JavaScript/TypeScript, per-PR and weekly. `zizmor` audited the workflows and `reuse` the
  licensing, but nothing performed interprocedural analysis of the source -- which is the
  analysis this project wants, given that `security.py` classifies credential paths and redacts
  secret content, `integrity.py` hardens output paths, and `scip.py` parses untrusted protobuf.
- **Python 3.14** in the CI matrix (15 cells) and the classifiers. `tests/test_packaging.py` now
  ties `requires-python` to the declared classifiers so the two cannot drift, and asserts the
  set is contiguous.
- **The container image is built and smoke-tested in CI** (`container` job). `.github/SECURITY.md`
  documented the image in detail and then noted it "is not currently built in CI", so every
  property it claimed was unverified and a broken `Dockerfile` would not have been noticed. The
  job checks the claims rather than just the build: non-root `10000:10000`, a graph built with
  a read-only rootfs and no writable `HOME`, discovery that went through `git ls-files` (a gitignored
  file is absent from the index) and read git history (a `CO_CHANGE` edge exists), and a cited
  pack from `rag` inside the image. The image is still not published to any registry.

- **Rails and Spring Framework in the gallery, bringing it to thirteen (#462).** Each is in for a
  limit it makes visible rather than for its size. Rails builds much of its own API at load time
  (`included do`, `delegate`, `define_method`, Active Record's `method_missing`), so a name-based
  call graph finds no call site for a large part of what application code invokes; Spring is the
  other half of that problem, where dependency injection leaves the container to pick the
  implementation at runtime from annotations and component scans. Both are scoped to the subtrees a
  request passes through — `actionpack`/`activerecord`/`activesupport`/`railties` `lib/` for Rails
  (1,276 files, 18,774 nodes, 99,912 edges), the bean container and web stack for Spring (2,121
  files, 27,469 nodes, 136,027 edges). Both were blocked until now by the leak check fixed below.
- **`--rerank` on `rag` and `query`, and `rerank=` on `Index.pack_context`/`retrieve`
  (#381):** a local cross-encoder (`cross-encoder/ms-marco-MiniLM-L-6-v2` by default,
  `--rerank-model` to change or `@<commit>` to pin) re-orders the top 50 candidates before any
  budget is spent, breaking the near-ties BM25 leaves. Only the order changes — score values and
  budget accounting do not. Opt-in; if the `rag` extra is missing or the model fails, the output
  is byte-identical to a run without it and one `rag_rerank_disabled` line on stderr says why.
  `scripts/bench_real_repos.py --rerank` adds the `repo2graph-rerank` row to measure it.
- **`build --scip <index.scip>` (#380):** opt-in exact `CALLS` and `INHERITS` from a SCIP index
  (e.g. `scip-python index`). In files the index covers, each call site and base it names gets a
  confidence-1.0 edge with `method`/`resolution_kind` `scip` (or `CALLS_EXTERNAL` for a symbol no
  indexed file defines); other sites and uncovered files keep their name-resolved edges.
  `stats.json` reports coverage (`scip_files_covered`, `scip_call_sites_resolved`,
  `scip_call_sites_heuristic`, `scip_calls_ambiguous`, ...). The index is read by a bounded,
  dependency-free protobuf reader; a malformed or oversized one is a warning and heuristic edges,
  never a failed build. Never auto-detected; also `scip = "<path inside the repo>"` in the config
  file. Without it every artifact is byte-identical, and full and `--incremental` builds with it
  are byte-identical too.
- **VS Code extension (#400):** `editors/vscode/` shows the neighbourhood of the symbol at the
  cursor -- callers, callees, base classes, defining file, tests and co-changed files -- and
  follows the cursor; each row opens its file and line. Commands: Reveal in Graph, Show Impact,
  Index Status (with rebuild), Go to Co-changed Files, Build Index. It drives one warm
  `repo2graph-mcp` over stdio rather than reimplementing anything; with no index it offers to
  build one. Its language, node and edge tables are generated from the Python ones
  (`scripts/generate_vscode_tables.py`) and checked by the test suite. A preview, built from
  source. Fixes #400.
- **`repo_find_symbol` by position (#400):** `path` + `line` returns the symbols enclosing that
  line, innermost first, then the file; `name` is no longer required when they are given.
- **`repo_neighbours` `format: "json"` (#400):** the same rows as an object with each
  neighbour's path and lines, edge evidence and confidence, plus the co-changed files of the
  node's file; a paged reply carries `next_cursor` as a field.
- **`repo2graph-mcp --staleness-ttl SECONDS` (#400):** reuses the working-tree check behind the
  stale-index note for that long instead of re-scanning on every call (default `0`, unchanged).
- **`graph.html#node=<id>` (#400):** the map opens in its detail view selected on that node, and
  says so when the node is not among those drawn.
- **Objective-C, HCL/Terraform, Vue, Svelte and Jupyter notebooks (#398):** `.m`/`.mm` (and
  `.h` headers with `@interface`/`@protocol`) parse as Objective-C, with `[receiver message:]`
  sends resolved like calls; a `.m` file with no Objective-C signal is MATLAB and stays text.
  `.tf`/`.hcl` blocks become symbols named by their Terraform address (`aws_s3_bucket.logs`,
  `var.env`, `module.vpc`, `local.tags`), references between blocks are `CALLS`, and a local
  module's `source` is an `IMPORTS` edge. The `<script>` blocks of `.vue`/`.svelte` components
  parse as TypeScript or JavaScript, and a notebook's code cells as Python, at the file's own
  line numbers; a notebook chunk carries the code, not the JSON or outputs, and names its cell.
- **`build --reference-edges` (#397):** opt-in `READS`, `WRITES` and `REFERENCES` edges for
  Python and JS/TS: which module-level variables and class fields a function reads and writes,
  and which types its annotations name. Exact bindings only (same file, or imported by name);
  nothing is guessed, and an unbound name is counted in `reference_edges_unresolved`. Off by
  default, with every default artifact byte-identical. Also `reference-edges = true` in the
  config file.
- **`repo2graph diff OLD NEW` (#395):** symbols added, removed and renamed (a moved file's
  symbols are paired by body, not reported as delete + add), edges added and removed, and each
  symbol whose callers changed; edges whose only change is confidence are counted, not listed
  (`--include-confidence` lists them). `--format text|json`.
- **`build --watch` (#392):** builds once, then rebuilds with `--incremental` after each
  settled change (`--watch-quiet`, default 1 s). Standard-library polling; an interrupted
  rebuild leaves the previous index and no lock.
- **`--git-authors` (#394):** with `--git-history`, each file node records who changed it in
  those commits: at most five `{name, commits}`, display names after `.mailmap`, never emails.
- **MCP resources and prompts (#388):** `repo2graph://map`, `://stats` and `://manifest`
  resources, audited like tool calls; prompts `explain-symbol`, `trace-flow`, `what-breaks`
  and `orient`. An SDK without the resource hooks keeps its tools.
- **`build --neo4j-uri` (#401):** pushes `graph.cypher` over Neo4j's HTTP API in batches,
  standard library only. Credentials come from `NEO4J_USER`/`NEO4J_PASSWORD`, never argv; the
  host is named on stderr first; a partial push says how far it got, and pushing again is safe.
- **`query`/`rag --index A --index B` (#396):** one question over several indexes, merged by
  rank under one budget, each result naming its repository (`[cite: billing:invoice.py:1-2]`).
  A missing index is skipped with a warning. Cross-repository edges are not attempted.
- **`rag --tokenizer` and `--token-margin` (#290):** `heuristic` (default), `conservative` or
  `tiktoken[:ENCODING]`, named in the pack's `token_count_method`; a margin fills to
  `budget / (1 + margin)`, reported as `token_safety_margin`.
- **Embedding model revisions (#452):** `--model`/`--embed-model ORG/MODEL@<commit>` pins the
  download to a revision, and the query side refuses any other.
- **Build performance gate (#304, #88):** `scripts/perf_bench.py` measures build, write,
  incremental, peak RSS, output size, index load, query and MCP latency on six synthetic
  repositories, gated against `benchmarks/perf/baseline.json` by `.github/workflows/perf.yml`.
  `benchmarks/perf/README.md` records a 50,000-file build and where its time goes. `build`'s
  JSON report gains a `performance` block (it stays out of `stats.json`).
- **The npm launcher is published from the release tag (#399),** after PyPI, with provenance;
  a failed npm publish cannot block the PyPI release.
- **Property tests (#316)** for import parsing in every language, every MCP tool on arbitrary
  arguments, token-bounded packs, `read_jsonl` and cursor decoding.
- **`TESTS` edges linking tests to the symbols they exercise (#393):**
  every symbol defined in a test file gets a `TESTS` edge to each non-test symbol it reaches
  through at most two `CALLS` hops (test helpers included), with `method: call-graph`, the
  product of the path's `CALLS` confidences, the starting call site as `evidence`, and `hops`.
  It means "reaches via calls", not "asserts on". `stats.json` gains `edge:TESTS`,
  `testable_symbols`, `tested_symbols` and `tested_symbol_fraction`; `repo_neighbours` lists a
  symbol's tests and takes `min_confidence`; `pack_context(edge_types=[...])` can opt in to
  following `TESTS`, which default retrieval does not. `is_test_path` moved to
  `repo2graph.testpaths` (still importable from `repo2graph.query`) and now also recognises
  `*Test.java`, `*Tests.java`, `*Test.kt`, `*_spec.rb` and `*_test.rb`.
- **Config file (#391):** build options can live in `[tool.repo2graph]` in the
  repo's `pyproject.toml` or in `.repo2graph.toml`, read by `build`, the
  `rag <source-dir>` auto-build and the MCP auto-build. A command-line flag
  still wins, and `explain-path` names the file when one of its settings
  decided a path. No config file, no change.
- **Cursor pagination for `repo_neighbours` and `repo_search` (#389):**
  An optional `cursor` argument opts into paging (`cursor: ""` for the first page). While more
  remains, a page ends with a `next_cursor: <token>` line and carries the same token as
  `_meta.nextCursor`. Every page keeps the per-call clamps and the 12 000-token ceiling, so
  neighbour 51+ of a symbol is now reachable. Cursors are self-contained and HMAC-signed (no
  server state), expire after 10 minutes, and are refused with an actionable error once the index
  is rebuilt. Calls without `cursor` are byte-identical to before. See docs/mcp.md, "Pagination".

- **Configurable resource limits and limit policies (#299):**
  Added `--max-chunks`, `--max-nodes`, `--max-total-bytes`, `--max-memory-mb`, and `--max-build-seconds`
  alongside existing `--max-files`, `--max-bytes`, and `--max-edges`. Added `--limit-policy fail|truncate|warn`.
  Under `truncate` and `warn`, incomplete indexes are marked with `"complete": false`, `"incomplete": true`,
  and `"limits_hit"` in `manifest.json`, warning banners in `overview.md`, and flagged as `partial` by `doctor`
  and `verify_artifacts`. Under `fail`, builds abort immediately with `GraphLimitExceeded`.
- **Classified error handling and debug mode (#314):**
  Replaced broad `except Exception` blocks across audit, lock, status, integrity, embed, query, and core modules
  with explicit classified exceptions (`OSError`, `ValueError`, `TypeError`, `subprocess.SubprocessError`, `ImportError`).
  Added `REPO2GRAPH_DEBUG=1` environment variable and `--debug` CLI flag to re-raise internal errors across resilience
  boundaries, and enabled ruff `BLE001` checking in CI linting.
- **Gallery grows from five repositories to eleven (#462):** React, FastAPI, Gin, ripgrep, Guava
  and Jekyll join `examples/`, each at a pinned commit with its reproduction command — the
  gallery's first JavaScript, Rust, Java and Ruby entries. React's page records what Flow type
  annotations cost the JavaScript parser (241 of 386 parsed files report parse errors). Generated
  example pages now also list files with parse errors, symbols of every kind and methods, so a
  Java library no longer reads as having "0 functions".
- **`docs/comparison.md` covers Sourcetrail and the dependency-graph tools (#462):** what
  Sourcetrail did, what repo2graph does instead and what Sourcetrail did better (its interactive
  desktop UI; `graph.html` is a static map), and how Madge, dependency-cruiser and CodeSee differ —
  they graph module imports, repo2graph graphs calls, imports, inheritance and co-change for an
  agent under a token ceiling. Linked from `README.md`.

### Changed

- **`Framework` is no longer a flat 20-or-0 in the language scorecard**, and TypeScript and TSX
  reach **94 (A)** — the first rows in that table to reach an A overall, which was the stated
  point of the dimension. The score is read off `frameworks.FRAMEWORK_LANGS` rather than a list
  repeated in the generator, so adding a language to the capture moves it. It is capped below
  full marks on purpose: call-registered routing and `CONFIGURES` are still unextracted, so a
  language with route and DI edges still has framework structure this pipeline cannot see.

- **`mypy --strict` now covers the whole package.** The `[[tool.mypy.overrides]]` list exempting
  `cli.py`, `graph.py` and `parse.py` -- the three largest modules, 6,000 lines between them --
  is gone, so there is no per-module escape hatch and a new module is strict-checked with no
  edit. Annotating them also exposed two errors in *other* modules that an untyped `graph.py`
  had made unprovable rather than wrong (both listed under Fixed).
- **`ruff` gained `B` (bugbear), `S` (bandit), `I`, `UP` and `RUF`** on top of `E`/`F`/`W`/`BLE`,
  which was style plus blind-except and read the source for neither a bug nor a security
  pattern. 183 findings fixed. `S` is relaxed per-file for the modules that legitimately spawn
  `git` and `node` (`S603`/`S607` fire on the safe argument-list form too) and off under
  `tests/`, `scripts/` and `benchmarks/`; `benchmarks/corpus/**` is `ALL`-ignored for lint,
  because it is parser *input* -- deliberately pathological code pinned as known failures --
  while still being formatted. `SIM` is deliberately out: ~60 findings, all preference, no bugs.

- **`docs/architecture.md` §5 names every module, and a test keeps it that way (#486).** Nine were
  absent — `config.py`, `federated.py`, `graphdiff.py`, `neo4j.py`, `pagination.py`, `rerank.py`,
  `resources.py`, `tokenizers.py`, `watch.py`, every one added in #477–#481 and eight of them
  appearing nowhere in the file — and 33 of 48 line counts were wrong, `mcp/` by 1,019 and
  `query.py` by 438, which is no longer the "rough guide" the table calls itself. Counts corrected,
  rows added, and `tests/test_doc_consistency.py` now fails when a module has no row. Completeness
  is what is gated and not the counts: a test on the exact numbers would make every PR that touches
  a module edit the doc too.
- **Graph storage behind an interface (#306).** Traversal, retrieval, `explain` and every MCP
  tool read the graph through `Index.store` (`repo2graph.store.GraphStore`) instead of its
  dicts and lists. The in-memory store is the default and output is unchanged.
  `SqliteGraphStore` is a standard-library prototype that answers from disk; a test runs the
  same traversals over both and requires byte-identical results, ordering included.
- **`graph.py`, `parse.py` and `cli.py` split by responsibility (#315).** Moves only, no
  behaviour change: import resolution (`imports.py`), the parse cache (`parsecache.py`), derived
  edges and entrypoints (`derived.py`), co-change (`cochange.py`), file discovery and
  `explain_path` (`discovery.py`), reference capture (`refcapture.py`), and the inspect and embed
  commands (`cli_inspect.py`, `cli_embed.py`). Every new module is strict-typed. Existing
  `from repo2graph.graph/parse/cli import X` imports keep working.

- **`graph.html` on large repositories (#305):** past `--viz-nodes` the page says it is
  sampled, in a banner on the page, and opens on a Directories view counting every node in at
  most 60 directory groups, with drill-down into the detail view and a language filter. The
  embedded data is capped at 12 MB; past that the detail view is halved and the page says so.
- **Faster builds on large repositories (#456):** the secret scan runs its key-based rules only
  from lines carrying a credential keyword and skips vendor patterns whose literal prefix is
  absent (11.0 s to 2.4 s on this repository, findings identical); same-file, imported and
  same-directory call resolution is indexed instead of scanned (19.1 s to 2.6 s at 4,000 files
  sharing names). Output is byte-identical.
- **`rag --answer` (#285):** connecting has its own 30 s bound; answer text is capped at
  200,000 characters; an answer cut short by any bound or Ctrl-C says so and exits 3; a
  provider's error body is echoed with secrets redacted.
- **`explain-path` takes `build`'s path flags (#461)** (`--exclude-dir`, `--max-file-mb`,
  `--chunk-large-files`, `--secret-keyword`, `--secret-dir`), so it no longer reports a path
  as included that `build` skips.

### Fixed

- **A NestJS controller's mount prefix was invisible**, found while building the route capture:
  `@Controller('users')` is separated from its `class_declaration` by the `export` **keyword
  token**, so walking back one sibling found every method's own decorator and never the
  controller's. Every NestJS route would have come out unprefixed (`GET /:id` rather than
  `GET /users/:id`). The walk now steps over unnamed tokens and reads every consecutive preceding
  decorator, which also fixes a stacked `@UseGuards(...)` above `@Get(...)` hiding the route.
- **The language scorecard had gap rules for only three of its six dimensions**, so a language
  could score a D on `Symbols`, `Imports` or `Parsing` and be reported with no gaps and no
  recommended action at all. Python hit exactly that once the tests and framework dimensions
  stopped firing: `Symbols` 55 (D), zero recommended actions. A scorecard that grades a dimension
  has to be able to say what to do about it.

- **A truncated `bm25.meta.json` `chunk_ids` list was accepted as a current index.** Verification
  compared `meta["count"]` against the chunk total and then compared the ids with a truncating
  `zip`, so dropping entries from `chunk_ids` alone left every surviving id matching its chunk:
  a BM25 index covering a fraction of the chunks read as current, and retrieval scored against
  it. The length is now checked directly, and the artifact falls back to recomputation as a
  corrupt one always should. Found by enabling `B905` (`zip` without `strict=`).
- **The `Tests Link` column of the language scorecard scored a feature that had already shipped
  as missing.** `scripts/generate_language_scorecard.py` hardcoded "TESTS edge type not yet
  implemented in repo2graph" and `docs/architecture.md` section 4 repeated it in prose, while
  section 2 of the same document specified `TESTS` edges in detail and `derived.add_tests_edges`
  had been emitting them. The dimension is 10% of the weighted total, so **all nineteen language
  grades were understated** -- Python read 73 (B-) and is 80 (B), TypeScript 82 (B) and is
  89 (A-). `test_doc_consistency.py` could not catch it, because it only checks that the
  published table matches the generator and both were wrong together. The dimension now scores
  the two inputs the edge actually depends on, each introspected rather than listed: whether
  `testpaths.is_test_path` recognises the language's test files, and the language's own `Calls`
  score, since a `TESTS` edge is derived by walking `CALLS` and cannot exist where calls do not
  resolve. Guarded by `test_tests_dimension_tracks_the_shipped_tests_edge`.
- **`fetch.py` set `source_remote` on a `Graph` that did not declare it**, under a comment
  reading "not a Graph field", and `export.py` read it back through
  `getattr(g, "source_remote", None)`. It is a documented `manifest.json` field
  (`docs/architecture.md` section 3), so it is now a declared attribute. Surfaced by annotating
  `graph.py`.
- **`parse.py`'s Windows job-object helper returned `Any` from a function declared `int | None`**
  (ctypes `restype = wintypes.HANDLE`), visible only under `mypy --platform win32`.
- **`docs/architecture.md`'s incremental-build cost model was contradicted by the project's own
  50,000-file benchmark.** It claimed "parsing dominates a build and resolution is O(edges) and
  negligible"; at that size parsing is 3.4s of an 81s build (4%), resolution and assembly 26.6s,
  and writing 46.9s -- and an unchanged `--incremental` rebuild takes 98.2s, *slower* than the
  full build it shortcuts. The section now states the measured split, and records that the
  incremental work the profile actually points at is incremental *writing* (`export.py`), not
  the partial re-resolution that was argued against.

- **`--git-authors` now sees a `git-history` the repo's config file supplied (#391, #394).** The
  check ran before `_with_repo_config`, so it read the raw command line and not the merged
  settings: a repo with `git-history = 10` in `.repo2graph.toml` had `build --git-authors`
  rejected outright, and the mirror case — `git-authors = true` in the config with no history
  anywhere — was accepted silently and recorded no authors at all, because the walk that
  collects them never ran. Both are the case the check exists to catch.
- **A Windows sharing violation no longer fails a build with a message about a read-only
  directory.** Adding `LockUnavailableError` put `EACCES`/`EPERM` in the fast-fail set, but those
  are only permanently unwritable on POSIX: on Windows the same errno is what OneDrive, antivirus
  scanners and the search indexer raise while they briefly hold a new index's files open, and it
  clears on its own — `export._rename` already retries exactly that. They stay in the retry loop
  on Windows now, and are only reported, with an accurate message, if the whole `--lock-timeout`
  is spent on them. `EROFS`/`ENOSPC`/`ENOENT`/`ENOTDIR` still fail fast.
- **`explain-path` no longer answers `INCLUDED` for a file no build will index.** `discover()`
  gained two drop rules — a path that is not encodable UTF-8, and one holding a control,
  line-separator or hidden character — and `explain_path` modelled neither, so a zero-width space
  in a filename (legal on NTFS and ext4) got `INCLUDED`, `precedence_step: 10`, while every build
  silently skipped it. Both rules are now explained, as `undecodable_path` and `unsafe_path`.
- **The MCP server states its reply-shape convention in the initialize handshake.** Notes lead a
  reply as `_note: ..._` paragraphs in both formats, JSON included — `docs/mcp.md` documents it
  and the bundled VS Code client splits them off, but a third-party client's model reads the
  server's own metadata and never the repo's docs, so a bare `JSON.parse` broke the first time an
  argument was defaulted or the index went stale. It is `instructions` rather than four more
  sentences in `TOOL_DESCRIPTIONS`, which are capped at 800 characters each because they ship on
  every session.
- **The VS Code extension's test suite now runs on Windows, and the one assertion that could not
  pass there is fixed.** `src/test/fixture.ts` has always branched on `process.platform` for
  `Scripts` vs `bin` and the `.exe` suffix, so the platform difference was real — but the workflow
  ran `ubuntu-latest` only, so nothing exercised it. `core.test.ts` spelled out
  `file:///i/human/graph.html` as the expected output of `pathToFileURL`, which on Windows resolves
  a drive-relative path against the current drive and returns `file:///C:/i/human/graph.html`: red
  on every Windows checkout, green in CI. The assertion now derives the origin and checks what it
  was actually about, the fragment encoding, and `vscode.yml` gains a `windows-latest` cell. The
  server directory is passed as `sysconfig.get_path("scripts")` rather than
  `dirname $(command -v …)`, because Git Bash's answer is an MSYS path (`/c/hostedtoolcache/…`)
  that Node's `path.join` cannot resolve.
- **Nine `## [version]` headings in this file rendered as literal text instead of links.**
  `## [3.0.0]` is a markdown *reference* link and needs a matching `[3.0.0]: <url>` definition at
  the foot of the file. `scripts/bump_version.py`'s `bump_changelog` wrote the heading and nothing
  wrote the definition, so every release from 1.5.1 on added a dead reference, and `[Unreleased]`
  still diffed from v1.5.0 — three majors behind. The definitions are restored, `bump_changelog`
  now emits each release's definition and re-bases `[Unreleased]` in the same step that writes the
  heading, and `tests/test_version_surfaces.py` reads the foot of the file so a future gap fails a
  test instead of shipping.
- **`commit-branch` could only ever publish once.** The Action's push step built a fresh orphan
  repository in a temp directory and committed a new root commit, then pushed it without `--force`
  — which `commit-force: false`, the default since #310, is. An unrelated root commit is never a
  fast-forward, so the first run created the branch and every run after it died on
  `! [rejected] graph -> graph (fetch first)`; `self-index.yml`, which ships with
  `commit-branch: graph`, was red on every push after the branch existed. The default path now
  fetches the branch's current tip (`--depth=1`) and commits the graph on top of it, clearing the
  old files out of the index first so a file the new build stops emitting is recorded as a deletion
  instead of lingering. `commit-force: true` is unchanged and still commits a fresh root so the
  branch stays one commit deep. The commit is allowed to be empty, so re-indexing an unchanged
  commit is a no-op rather than a failed job. `docs/cli.md` had the two defaults backwards — it documented
  force-push as the default — and now describes what each one actually does.
- **The Windows CI cells stop failing on the runner, and what is left is diagnosed.** Five of the
  twelve runs before this change were red, every one on a Windows cell and not one on a finding
  about the code. Three were the suite's own fault and are fixed: two wall-clock assertions that
  #480 and #481 missed now assert what they meant — a hung item is *abandoned*, proved by the gap
  between a 300 s item and a 120 s bound, not by a 30 s bound that a runner spending 50 s starting
  worker processes cannot meet — and `test_cpp_parse`'s ReDoS linearity check moves to CPU time,
  matching the three in `test_secrets_hardening` that #481 converted for the same reason. The
  Windows cells also now run two xdist workers instead of four and without pytest-cov, which
  together took them from 6–10 minutes to about 5m35s; `[tool.coverage.run]` sets
  `concurrency = multiprocessing`, so every process the suite spawns was starting a tracer of its
  own, and coverage is a property of the suite rather than of the OS — `fail_under = 80` is still
  enforced on the eight Linux and macOS cells, and the only cell that ever reported the number is
  Ubuntu 3.13. The `timeout-minutes` ceiling goes to 35, after a cell that had finished in 5m37s
  reached 93% of the same suite in 20 minutes on a runner about 4x slower and was cancelled.

  **The cause was `cpp`, not the runner.** Windows cells kept failing on an
  allocation or a spawn rather than on behaviour — `WinError 1455`,
  `0xC000012D` (`STATUS_COMMITMENT_LIMIT`), `MemoryError`,
  `RuntimeError: can't start new thread` — on a different test each run.
  Sampling total commit every five seconds during a run named it:
  `cc1=32656MB` against a 33,665 MB limit, while every Python process sat at
  ~120 MB. That is the 40-deep doubling macro bomb in `tests/test_cpp_parse.py`
  expanding inside the real preprocessor. `_run_cpp` bounded the output it read
  and the wall clock, which is not the same as bounding what `cpp` allocates to
  produce that output — expansion happens before anything is printed, so the
  output guard never saw it. `parse.CPP_MEMORY_MB` (1 GB) now caps the child
  through a Windows Job Object, which covers the `cc1` that `cpp` spawns and is
  the mechanism `parsepool._cap_memory` was missing when it noted that "Windows
  has no rlimits". Measured with a stand-in child: capped, it is refused at
  192 MB of a 256 MB cap; uncapped, the same child reaches 6,336 MB.

  This is also a real limit on untrusted input, not only a CI problem:
  repo2graph runs the system preprocessor over repository source it did not
  write, and a hostile file could take the host's memory with it on any
  platform. Profiling the test suite first was a detour, and the numbers are
  worth keeping: peak commit of any single pytest process is 167 MB and a whole
  run moves system commit by 356 MB, so the suite was never the consumer.

- **A federated pack no longer overruns its token budget (#482).** `federated._fit` read a budget
  of `0` as "no ceiling" — the caller's sentinel, as in `Index.pack_context` — but `0` was also
  what `budget - len(header)` came to once the `# Context from N repositories: ...` header outgrew
  the budget, so every merged chunk came back. Measured at 2,522 tokens against a stated 100, with
  `truncated` reporting `False`. The remainder is now a number and `None` alone means unbounded;
  the header is cut to fit rather than counted and never bounded (it lists as many names as there
  is room for, then `and N more`, then the count alone); `--token-margin`, which reached each
  index's own pack but never the fit over the merged list, now bounds the merged pack too; and the
  result carries every `PackResult` key, six of which — `token_count_method`,
  `token_safety_margin`, `budget_exhausted`, `omitted_chunk_count`, `source_text_chars`,
  `rendered_context_chars` — were absent from a federated `rag --json` altogether, so a consumer
  could not read how `tokens_used` had been counted. A budget that already fits the header is
  byte-identical to before.
- **`build --watch` watches the set a build indexes (#483).** `watch.snapshot` walked the tree
  itself and skipped every dotfile, so an edit to `.pre-commit-config.yaml` — or any of the other
  dotfiles discovery does index — never triggered a rebuild, while the walk honoured no
  `.gitignore` and so followed files no build can see: on this repository it watched 747 files to
  the build's 386, 305 of them under `.hypothesis`, which every `pytest` run rewrites, so running
  the suite under `--watch` rebuilt continuously. It now enumerates through
  `discovery.candidate_files`, the same `git ls-files -co --exclude-standard` (walk fallback) a
  build uses. Discovery's content-level exclusions are deliberately not repeated: they only narrow
  the set, so a needless rebuild is the failure direction rather than a missed one.
- **`make typecheck` and the `mypy-strict` pre-commit hook pass on Windows (#484).**
  `cli._peak_rss_mb` reached for the win32-guarded `resource.getrusage` behind a
  `try/except ImportError`, which mypy cannot narrow, so four `attr-defined` errors failed every
  Windows checkout — and `ci.yml` typechecked on `ubuntu-latest` only, so nothing noticed. A
  `sys.platform` test narrows it, and CI now runs `mypy --platform linux`, `mypy --platform
  darwin` and `mypy --platform win32` on the one runner, which reproduces the failure without a
  second job.
- **Four rows of `docs/mcp.md`'s MCP troubleshooting table pointed at `doctor` sections that do
  not exist (#485).** `56f71d37` slimmed `doctor` down to environment, git and grammar probes;
  the table went on sending readers to "MCP Client Configuration", "Generated / Vendored Code"
  and "Parser Coverage". Each is the remedy for a named symptom, so following one got nothing.
  The rows now name checks `doctor` prints, or the command that actually fixes the symptom, and
  `tests/test_doc_consistency.py` fails if a doc names a check `doctor` does not have. The sample
  `repo_neighbours` output in the same file cited `repo2graph/doctor.py:1051` in a 466-line file;
  it is regenerated from a real run.
- **`generate_examples.validate_example`'s scratch/home-path check matches at a path boundary
  (#462).** The check searched each committed artifact for the build machine's workdir and `~` as
  bare substrings. Under `examples.yml`, where `~` is a container's `/root`, that flagged
  repositories' own content: Rails' docstrings say `/my/rails/root/config`, Spring's fixtures say
  `</root>`, and both were reported as this machine's home directory leaking into the gallery,
  which is what kept the two out of `examples/`. A candidate now counts only where it starts a
  path — not preceded by a path character, and followed by a separator, a closing delimiter or
  nothing — so `/rootkit/bin` and `</root>` pass while `/root/scratch/clone` still fails the
  build. The same pass closes the opposite hole: the artifacts are JSON, so a Windows scratch path
  reaches them backslash-escaped and the literal form the check looked for never appeared in the
  file, which the escaped form is now searched for too.
- **Reading a small index file no longer allocates its whole size ceiling.** `read_bounded` asked
  for `limit + 1` bytes in one `read()`, and CPython allocates that buffer before reading: every
  2 KB `vectors.meta.json` cost 256 MB and every `vectors.npy` 512 MB (the SCIP reader did the same
  with 256 MB). Linux overcommit hid it; on Windows it is real commit charge, and parallel test
  workers ran CI runners out of memory. Reads now go in 1 MB blocks.
- **A question's opening words no longer pick its answer (#382).** "how does", "where is",
  "what are" and the like are dropped from the ranking query; the rest of the question is scored
  as before. On Django, "does" matched `test_html_does_not_mask_exceptions` and put an unrelated
  `url` at rank 1 of "how does URL resolution reach a view"; that question now returns the same
  top five as "URL resolution view". Only the frame goes — a general stopword list was measured
  and lost answers, because words inside a question can be the evidence.
- **A size limit with no `--limit-policy` cut silently (#318):** files, bytes and edges past
  a limit were dropped without the documented warning. It now warns.
- **The article "a" no longer matches one-letter identifiers (#382):** "how does URL
  resolution reach a view" ranked five classes named `A` first on Django.
- **Ansible Vault payloads were left in clear (#453):** only the header line was redacted. Vault
  tokens, Azure SAS strings and webhook URLs gained positive and near-miss tests, and source
  files skipped only for sitting under a secret-named directory are now counted
  (`skipped_secret_dir_source`) and announced.
- **`SECURITY.md` named one network exception (#452);** it now lists all of them.
- **Silent wrong/empty results and edge cases (#448):**
  Addressed silent failure and edge case audit findings (W10-W24).
  - W10: Handled BOM-encoded UTF-16 and UTF-32 source files by decoding them to UTF-8 for AST parsing rather than skipping them as binary files.
  - W11: Rescued directories matching explicit `--include` patterns that would otherwise be excluded by default directory skip lists in both git and walk modes.
  - W12: Fixed confidence calculation for ambiguous call candidates when capped by `--max-call-candidates`, dividing by the true candidate set size and recording `capped_candidates = True`.
  - W13: Made glob matching case-insensitive on Windows to prevent path filters from silently failing.
  - W14: Pruned submodule directories containing `.git` during walk mode discovery to align with `git ls-files`.
  - W15: Added Windows long-path prefixing and counted unreadable files under `skipped_unreadable` rather than misclassifying them as binary.
  - W16: Detected Git LFS pointer files and excluded them under `skipped_lfs` so pointer metadata is not parsed as code.
  - W17: Deduplicated case-colliding filenames on case-insensitive filesystems (Windows, macOS) under `skipped_case_collision`.
  - W20: Required both `agent/manifest.json` and `agent/nodes.jsonl` to identify index directories, preventing false pruning of user directories containing a `manifest.json`.
  - W22: Distinguished git command failure or timeout from clean working tree status, recording `status_error` and `dirty: None`. Enforced `git --no-optional-locks` and `core.useBuiltinFSMonitor=false` across git calls.
  - W23: Preserved `current` freshness status in `index-status` when HEAD advances solely to commit index artifacts.
  - W24: Enforced unit-float range validation (0.0-1.0) on `explain retrieval` `--min-confidence` / `--min-conf` flags.
  - Export & Stats: Added `total_symbols` and new skip categories (`skipped_lfs`, `skipped_case_collision`, `skipped_unreadable`) to `stats.json` and human overviews.

- **Supply chain and installation hardening (#449):**
  Addressed supply chain audit findings SC2-SC10.
  Hardened the npm launcher `npm/bin/repo2graph-mcp.js` to reject relative cwd paths and local `node_modules` shims, resolving commands strictly against absolute PATH locations (SC9).
  Removed squattable references to unpublished `npx repo2graph-mcp` across documentation, standardizing MCP setup around `uvx --from "repo2graph[mcp]" repo2graph-mcp` (SC2).
  Isolated the composite Action's `Install repo2graph` step into a virtual environment in `$RUNNER_TEMP`, preventing toolcache and site-packages pollution on self-hosted runners (SC10).
  Documented the platform support matrix (Python 3.10-3.13, Linux glibc ≥ 2.34) in `README.md`, calling out unsupported environments (Alpine musl, RHEL 8, CentOS 8, Debian 11, Amazon Linux 2, Ubuntu 20.04) (SC5).
  Added `check_platform_support` and Python support matrix diagnostics to `repo2graph doctor` with actionable remediation guidance (SC5).
  Clarified Docker container build expectations in `SECURITY.md` and `README.md`, removing stale claims of PR CI building images (SC6).
  Documented single-maintainer review and signing posture in `SECURITY.md` and `README.md` (SC8).

- **GitHub Action and CI template hardening (#450):**
  Hardened the composite Action and workflow templates across security audit vectors C2-C11.
  Enforced bot-author verification in `prod-igy.js` to prevent unauthorized commenters from forging AI spend caps or hijacking bot comment threads.
  Restricted `commit-branch` force-pushes in `action.yml` to dedicated graph branches, refusing protected and default branch overwrites.
  Replaced hard-coded `github.com` URLs with `GITHUB_SERVER_URL` in `fetch.py` clone and auth header configuration, ensuring enterprise tokens remain on GHES instances.
  Escaped special Markdown characters and table pipes in `summary.py`, `changelog.py`, and `index-repo.yml` to prevent Markdown and HTML injection from repository names and node IDs.
  Exposed resource cap (`max-chunks`, `max-nodes`, `max-total-bytes`, `max-build-seconds`, `limit-policy`) and secret rule (`secret-keywords`, `secret-dirs`) inputs in `action.yml`.
  Added a CI smoke check in `action.yml` requiring git discovery and non-zero symbols, preventing silent empty-graph build success.
  Documented cross-repo artifact retention risks and least-privilege workflow permissions.

- **Scrub residue: find-and-replace damage and agent-loop IDs (#458):**
  Repaired damaged strings resulting from prior mechanical passes across `test_mcp.py`, `test_mcp_tools.py`,
  `test_query_bounds.py`, and `test_answer_limits.py`. Replaced agent-loop iteration headings, phase narrations,
  and uninformative loop test names (`test_r*`, `test_iss*`) with clear behavioral descriptions. Cleaned up
  unreferenced review IDs (`R-9`, `S-12`, `D1`) in production code comments. Added a regression test in `test_compat.py`
  to prevent future reintroduction of loop phase artifacts and run narrations into the test suite.

- **Test suite fidelity and assertion hardening (#459):**
  Fixed tautological and always-true assertions across MCP and launcher tests (`test_mcp.py`, `test_npm_launcher.py`).
  Replaced self-skipping parser tests in `test_repo2graph.py` with hard assertions that symbols were produced.
  Removed redundant Python re-implementation of JS logic in `test_prod_igy.py`. Re-derived git history co-change
  expectations in `test_git_history.py` from actual git path quoting guarantees. Renamed `test_security_mutations.py`
  to `test_security_negative.py` to accurately reflect its negative unit testing scope. Deduplicated `_run_body`
  and `_action_step_by_name` helpers into `conftest.py`. Cleaned up unused fixtures and reconciled contradicting docstrings.

- **CI job summary status integrity and regression gate (#460):**
  Replaced hardcoded `✅ Passed` markdown table rows across all four job summary blocks
  in `.github/workflows/ci.yml` with dynamic statuses derived from `steps.<id>.outcome`.
  Added `scripts/check_workflow_summaries.py` and `tests/test_workflow_summaries.py` to
  prevent hardcoded summary cells from regressing in CI workflows. Fixed unmeasured
  qualitative claims and substring matching in `scripts/generate_language_scorecard.py`.

- **Strict typing expanded and mypy overrides reduced (#313):**
  Eliminated broad non-strict overrides for `repo2graph.answer`, `repo2graph.chunks`,
  `repo2graph.embed`, `repo2graph.fetch`, `repo2graph.mcp` (and all submodules), and
  `repo2graph.viz`, bringing them to full strict-mode compliance with zero type errors.
  Reduced the project's mypy overrides block to only the remaining un-annotated modules.

- **The release pipeline no longer finds release-breaking problems after the tag is cut.** The
  3.0.0 release aborted in `publish.yml`'s `pypi` job on `1 failed, 2073 passed`, with `v3.0.0`
  already pushed and the bump PR already merged — recoverable only by force-moving a published
  tag or burning a version number. Two separate holes put it there, both now closed.

  `prepare-release` gates the *bumped* tree before it commits anything: `scripts/check_version.py`
  and the full test suite now run between `bump_version.py auto` and the release commit. Both
  already ran in this pipeline, but only on the far side of the tag, so anything version-coupled —
  invisible until the bump exists — could not fail until it was too late to fail cheaply.

  And `prepare-release` no longer treats a merged release PR as proof its checks passed. The
  poll loop merges only on `CLEAN`/`HAS_HOOKS`, but it accepted `state == MERGED` however that
  happened, and every admin on this repo is a bypass actor on `default-branch-protection`. On
  3.0.0 all 13 `Test Suite` contexts reported `FAILURE`, the PR was merged by hand 23 minutes
  later, and the loop cut the tag on a tree its own CI had already rejected. The required checks
  are now re-asked immediately before tagging, and the step fails closed.

- **A test can no longer hardcode the version under release.** `tests/test_export_hardening.py`
  asserted the static `__version__` fallback equalled `"2.2.0"` — a claim nothing could falsify
  until a bump rewrote the literal it shadowed, which is why it passed every PR and failed only
  inside the release. It now reads the literal out of `repo2graph/__init__.py`, and a new guard in
  `tests/test_version_surfaces.py` walks every test's AST for assertions that spell out the
  current version, so the next one fails on its own PR instead.

### Security

- **A per-file parse budget that can stop a parse (#81, closes the #79 audit backlog).** A
  300 KB C++ file of `x = a<b<a<b<...;` — well under the 1.5 MB size cap — made tree-sitter
  grow quadratically in time and memory (32 KB: 1 s and 640 MB; 300 KB: OOM-killed at 13.8 GB),
  so one hostile file could take down the machine building the index. tree-sitter cannot be
  interrupted from Python (no timeout in py-tree-sitter 0.25+, `progress_callback` ignored for
  bytes and crashing with a reader, the GIL held throughout), so parses that can be expensive now
  run in supervised workers: the parent kills a worker whose file runs over `--parse-timeout`
  (default 10 s; the slowest of 18,608 files across the five benchmark corpora took 0.74 s), and on
  Linux each worker's address space is capped, so a runaway allocation kills only that worker.
  Such a file keeps its file node, gets no symbols, is counted as `skipped_parse_timeout` or
  `skipped_parse_crash` and named on stderr, and is never cached, so the next build retries it.
  Serial builds parse small files in-process as before and send files over 16 KB to a worker.

### Removed

- `repo2graph.mcp.IMPACT_FORMATS`, `fetch.GITHUB_SPEC` and `mcp.guardrails._scrub_paths`, all
  unused (#318). `IMPACT_FORMATS` was left over from the removed impact tool.
- `exclusions.classify()`, and the `dir_parts`/`suffixes`/`filenames` fields of `ExclusionGroup`
  that nothing else read (#485). Its one caller was `doctor`'s "Generated / Vendored Code" check,
  removed with the rest of that slim-down in `56f71d37`; what remained was a second, weaker answer
  to a question `discovery.explain_path` (behind `repo2graph explain-path`) answers with full
  precedence. `GROUPS`, `globs_for` and `describe` — everything `--exclude-group` uses — are
  unchanged, and `--exclude-group` output is byte-identical.
- Eight `# noqa` directives naming a rule that no longer fires at that line (3 `F401`, 3 `E402`,
  one `F841`, one `BLE001`). A dead suppression hides whether its rule would fire, so a later edit
  that did trip it would be silently excused. `RUF100` is deliberately **not** added to the ruff
  `select` list: it also reports directives for rules this project does not select, and deleting
  those `# noqa: S105` / `SIM115` / `N802` markers would break anyone running a wider sweep such as
  `ruff check --select S`.

## [3.0.0] — 2026-10-06

### Added

- **Seeds are ranked on whether a chunk can plausibly hold an answer.** On the held-out 40+40,
  structural recall 19/25/62% -> 29/60/79% at 2k/4k/8k against grep's 14/21/38, and repo2graph
  now spends *fewer* tokens than grep reaching it. Lexical 14/24/40% -> 17/29/45% against grep's
  28/48/59: better, still losing. On the published 35+10 (a regression set, visible while these
  fixes were made) lexical reads 44/63/80% against grep's 35/61/72% and structural 60/80/100%
  against 20/20/70%.

  The cause was never parsing or retrieval. Measured on the 35-question set at 8,000 tokens:
  every one of the 46 evidence definitions was present in some chunk, an oracle packer fit 100%
  of them inside the budget, and yet **54% of pack tokens went to container chunks**. The
  chunker emits each method as its own chunk and cuts it from the parent, so Flask's
  `class Flask` chunk spans lines 81-1536, costs ~1,150 tokens and holds no method body at all
  -- while ranking highly on almost any Flask question, because a long class docstring names
  everything the class does.

  Two corrections, applied as a re-rank over `score_rrf`'s output rather than as a change to
  BM25: RRF maps scores onto `1/(60 + rank)`, nearly flat across the top of the list, so a
  modest multiplier separates candidates BM25 could not -- without disturbing the lexical
  scoring `repo2graph query` and the goldens pin. `CONTAINER_SEED_PENALTY` demotes class and
  file-residual chunks, but only above `CONTAINER_PENALTY_MIN_TOKENS`, because the cost is the
  problem and a cheap container has none. `NAME_TERM_BOOST` rewards a chunk whose declared name
  shares content words with the question, capped at two terms and withheld from three kinds of
  guaranteed non-answer: bulky containers, export aliases, and -- unless the question is about
  tests -- test definitions, which name the behaviour in the question's own words and so collect
  the boost more reliably than the implementation does.
  `pack_context(rerank_answerability=False)` restores the 2.2 ordering.

  Scaling the boost by the *fraction* of query terms a name covers was measured and rejected: it
  loses 9 of 12 held-out cells. The strong multiplier earns its keep; gating which chunks are
  eligible for it is what makes it safe.

- **Two held-out sets, holding out different things.**
  `benchmarks/real/tasks_holdout.json` is 40 lexical questions (plus 40 structural in
  `tasks_holdout_structural_40.json`) on the same four repositories, so it tests whether a change
  generalises to questions nobody tuned on. `benchmarks/real/tasks_holdout_repos.json` is 22
  questions on click 8.1.8 and axios 1.7.9 -- repositories that appear in no other task file, and
  the suite's only JavaScript -- so it tests whether a change generalises to code it never saw.
  Every line range was read off the pinned commit before any retriever ran. On the repository set
  the ranking change moves 67% -> 79% at 4,000 tokens and 71% -> 79% at 8,000, against grep's 58%
  and 67%, having never seen it; the uncomfortable half of the same table is that graph expansion
  adds **exactly zero** there at every budget while costing tokens. `bench_real_repos.py` grew a
  repository-set option of its own (a benchmark script argument, not a `repo2graph` CLI flag), and
  now drops tasks naming an unindexed repository rather than scoring them missed against an index
  that cannot hold their evidence.
  `test_the_benchmark_task_files_stay_disjoint` fails if the two corpora ever share a repository.

- **`tests/test_bench_tables_match_artifacts.py` — published numbers are now machine-checked.**
  Every benchmark table in `README.md`, `benchmarks/real/README.md` and `docs/comparison.md`
  carries an HTML-comment marker naming the artifact it was read from, and the test fails if any
  cell disagrees with that artifact, if a benchmark-shaped table carries no marker, or if a
  referenced artifact was generated from a dirty tree. It exists because a published table had
  silently been read off an intermediate artifact two phases old, understating two cells by
  2.4 pp each and recording a round target as missed by 1 pp when it had passed. The 18 existing
  doc-consistency tests check that links resolve and command lines parse, not that a number
  matches the JSON beside it.

  Four ideas were tried and rejected on the evidence, recorded in that page because each looked
  obviously right beforehand: path-term boosting (worth nothing, slightly negative at 4k),
  dropping test files from seeds (neutral on the dev set, harmful on the held-out set), raising
  `k` from 8 to 40 (+2 lexical, but structural falls 100% -> 80% as extra lexical seeds crowd
  out graph neighbours), and penalising containers by kind with no cost floor (dropped the demo
  fixture's 91-token `app/store.py` residual, caught by `test_demo.py` rather than by the
  benchmark).

- **Property-based tests, via `hypothesis` (G57).** `tests/test_properties.py` — 22 properties over
  UTF-8/surrogate decoding, chunk line slicing, and path normalization, the three areas where
  hand-written examples kept missing cases because they spell inputs the way the rest of the
  codebase produces them. Run under a fixed profile (`derandomize=True`, `max_examples=100`,
  `deadline=None`) so CI cannot go flaky; the properties were first verified at `max_examples=4000`
  non-derandomized, so the shipped setting is not hiding what the wider search found. Among them,
  a direct detector for CONTRIBUTING invariant 1: a source with no `\n` is exactly one line however
  many `U+2028` / `\x0b` / `\x0c` / `\x85` characters it holds, which is precisely what
  `splitlines()` would get wrong.
- **`--max-bytes`, `--max-edges` and `--limit-policy truncate|warn` (E40).** `--max-files` bounded
  discovery, but nothing bounded the two axes that actually decide a build's memory ceiling: total
  source bytes read, and total edges held. Edge count grows with how interconnected the code is,
  not with how many files it has, so a repository well under any file count can still produce
  millions of edges. `--max-bytes` keeps a *prefix* of discovery order rather than skipping an
  oversized file and continuing — skipping would make which small files are indexed depend on the
  sizes of files after them, so one large file inserted mid-repository could silently change the
  tail of the selection. Both ceilings record what they cut under `limits_hit` in `stats.json`,
  under **both** policies: `truncate` buys silence on stderr and nothing else, because a reader
  asking "are there really no callers of `f`, or was that edge dropped?" has no other way to tell.
  `tests/test_resource_limits.py`, including a determinism test pinning that two builds under one
  ceiling keep the same edges.
- **A total wall-clock bound on provider streaming, `MAX_ANSWER_SECONDS` (C26b).** `rag --answer`
  had two bounds and needed three. `HTTP_TIMEOUT` is a *socket* timeout: it measures the gap
  between reads and resets on every byte that arrives, so a host sending one byte at a time, for
  ever, never trips it. `MAX_ANSWER_BYTES` bounds total size, but a trickle that stays under the
  ceiling is never bounded by it either — together they permitted an indefinite hang on a stream
  that looked well behaved, against an endpoint `OLLAMA_HOST` makes operator-choosable. The
  stream now also stops after 600s measured on `time.monotonic()`, so an NTP step cannot cut a
  healthy answer short. `timed_out` is reported separately from `truncated`, with distinct
  wording: "too slow" and "too much" have different causes and different remedies.
- **A seventh `doctor` check: `MCP Server`.** An MCP client surfaces a failed SDK preflight only
  as "server failed to start" or an empty tool list — `server._require_sdk()` raises `SystemExit`
  with an accurate message and the client swallows it — so a wrong or absent `mcp` SDK was a
  setup failure users could not diagnose from inside their editor. `doctor` now runs the same
  gate without launching the server, importing `SDK_SPEC`/`_sdk_version`/`_sdk_major` from
  `mcp/server.py` rather than restating them, so a doctor that says ok and a server that refuses
  to start cannot disagree. An absent SDK is a **warning**, not a failure: `repo2graph[mcp]` is an
  extra and a CLI-only install is supported. It deliberately does not read the client's own
  configuration (`~/.claude.json`, Cursor's `mcp.json`) — those belong to other tools and
  `doctor --json` is documented as safe to paste into a bug report; a test enforces that over the
  module's AST. Index freshness remains deliberately out of `doctor`, owned by `index-status`.
- **`.github/remediation-tracking.md` and `.github/distribution.md`** — a verified status map for
  the 60-item security/correctness remediation spec, and the distribution plan with its claims
  checked against `benchmarks/real/`. They live in `.github/` beside `CONTRIBUTING.md`, **not** in
  `docs/`: `test_the_shipped_doc_set_is_the_documented_one` pins `docs/` to its five reference
  pages precisely to keep roadmap trackers and outreach material out of it, and that invariant is
  worth more than the convenience of putting them there.
- **Four new MCP tools**, taking the surface from six to ten — and then to **nine**, once
  `repo_impact` was removed later in this same window (see **Removed**); `docs/mcp.md` is written
  against the nine that ship
  ([#384](https://github.com/Srinivasan-78/repo2graph/issues/384),
  [#385](https://github.com/Srinivasan-78/repo2graph/issues/385),
  [#386](https://github.com/Srinivasan-78/repo2graph/issues/386),
  [#387](https://github.com/Srinivasan-78/repo2graph/issues/387)):
  - `repo_find_symbol` — name to `node_id`, so an agent that already knows a function name (from a
    traceback, a review comment, the user's question) no longer has to spend a budgeted
    `repo_search` round trip purely to learn an id format. Matches exactly, then
    case-insensitively, then on the last `qualname` segment.
  - `repo_read` — widen a `[cite: path:start-end]` window. Reads from `chunks.jsonl`, **never from
    disk**: chunks have already passed secret-path exclusion and content redaction, and over HTTP
    the client cannot open the path a citation names anyway. `file_residual` chunks concatenate
    non-contiguous spans, so a read covered only by one answers "not indexed" rather than
    returning the wrong lines.
  - `repo_path_between` — bounded bidirectional BFS over the existing adjacency, reporting each
    path's minimum edge confidence. `CO_CHANGE` is opt-in, never traversed by default.
  - `repo_blast_radius` — reverse reachability: the reverse `CALLS` closure by hop distance,
    reverse `INHERITS`, reverse `IMPORTS` on the containing file, and `CO_CHANGE` files by count.
    Named `repo_blast_radius`, not `repo_impact` as issue #387 proposed, because at the time
    `repo_impact` was taken by the PR-diff analyser — a different question. That tool is gone
    (see **Removed**), but the name stays: it is the one that was shipped and documented.
### Security

- **Grammars no longer download themselves at first build.**
  `tree-sitter-language-pack` is now pinned `>=0.7,<1.0`, and the upper bound is a security
  boundary rather than a compatibility one. `>=0.7` resolved to 1.x, whose wheel is 2.5 MB and
  whose sdist is 89 KB: the grammars are not in it, and roughly 21 MB of unsigned native code was
  fetched from the network on the first `get_parser()` call, into the process holding the user's
  source and — in CI — their tokens. 0.x compiles every grammar into the wheel (0.13.0 is 33 MB).
  The 1.x behaviour broke three promises at once: the README's and SECURITY.md's "building,
  querying and the MCP server make no network calls"; `uv.lock` and the SBOM, which described a
  loader rather than the code that executes; and the documented read-only container and
  egress-restricted CI, which simply could not work. 1.x exposes no offline switch —
  `PackConfig` carries only `cache_dir`, `languages` and `groups`, all pre-*download* controls —
  so raising the cap means vendoring grammars or dropping the claim.
  `tests/test_grammar_availability.py::test_language_pack_is_capped_below_1_0` asserts the bound
  so a dependency bump cannot quietly undo it.
- **An unloadable grammar now fails the build instead of publishing an empty graph.**
  `parse_source` answered an unavailable grammar with an empty-but-valid `ParsedFile`, making
  "the grammar did not load" byte-identical to "this file declares nothing". A build with no
  working grammars therefore reported `parsed == files`, wrote a graph of files and directories
  with zero symbols, calls or imports, and exited 0 — and `--incremental` cached that result, so
  the next build reproduced it without retrying — and every downstream query answered from that
  empty graph as though the repository really had no callers.
  `ParsedFile.grammar_unavailable` now records the distinction, `build` raises
  `ParseError` when supported files were found and no grammar loaded for any of them, and the
  message names the cause and the fix rather than leaving it looking like an empty repository.
- **…and the guard above now also holds for files read in slices.** A file over
  `max_file_bytes` is parsed by `_chunk_and_parse`, which carried `used_cpp` and
  `undecodable_slices` out of its slice loop but not `grammar_unavailable`, so the assembled
  `ChunkedParsedFile` inherited the field's `False` default. Such a file was counted in
  `stats["parsed"]` with zero symbols, and the total-failure check — which fires only on
  `_unavailable and not parsed` — could never see it. A repository whose only supported sources
  are large (an amalgamated single-header library, a big generated file) therefore still exited 0
  with an empty graph, and `--incremental` still cached it: exactly the failure the entry above
  exists to prevent, reachable through the one code path that did not report the flag.
  `tests/test_grammar_availability.py` covers the chunked path on both sides — grammar present
  and grammar gone — with a fixture assertion that the file really exceeds the limit, so the test
  cannot silently stop exercising the chunked reader.
- **A credential-shaped *expression* is no longer redacted as a credential.** The unquoted-value
  rule had an escape hatch for values that are only code, written as
  `not _json_secret_value_ok(value) and <identifier-shaped>`. The first conjunct cancelled the
  second for precisely the values the hatch was for: a mixed-case dotted attribute path has
  lower, upper and — because the dots count as symbol — three of the four character classes, so
  `_json_secret_value_ok` called it a real credential and the hatch never opened. `const apiKey =
  process.env.API_KEY;`, `secret = settings.SECRET_KEY` and `api_key = os.environ["API_KEY"]`
  shipped as `[REDACTED:CREDENTIAL_UNQUOTED]` into chunks, `nodes.jsonl`, `graph.html`, GraphML
  and Cypher under the default `redact-match` — and since signatures and docstrings now route
  through `redact_content` too, into five surfaces at once. The shape test (`_CODE_SHAPED_VALUE_RE`)
  now stands alone. Digits stay out of that class deliberately: every generated credential carries
  one, so `hunter2xyz`, `s3cr3tValue` and base64 key material still redact.

  A second case fell outside it for that reason — `password = hashlib.sha256(raw).hexdigest()`
  captured `hashlib.sha256`, which has digits. The value class already excluded `(` on the stated
  grounds that no credential carries an unquoted paren, but excluding the *character* only
  truncated the match at the paren instead of rejecting it, so the rule fired on the function name
  it had just cut. A value sitting immediately before `(` is now read as a callee name. Checked on
  the following character rather than by admitting digits to the class, which would also admit a
  dotted high-entropy value such as a bare JWT. `tests/test_secret_coverage_gaps.py`.
- **`doctor`'s grammar check can now fail.** It reported `len(LANG_CFG)` grammars "configured"
  and returned `ok`; `LANG_CFG` is a dict literal, so the number was a property of the source
  code and the check could not detect the thing it was named after. It now calls `parser_for()`
  for every configured language and reports loaded-versus-configured — `fail` when none load,
  `warn` when some do not, with the affected languages listed.
- **`parser_for` no longer lets backend errors escape.** It caught
  `(LookupError, ValueError, ImportError, AttributeError)`, which covers 0.x. Every 1.x failure —
  `DownloadError`, `ChecksumMismatchError`, `CacheLockError`, `DynamicLoadError`,
  `ParserSetupError` — derives from a private base outside that tuple, so offline they propagated
  instead of answering `None`, and the file was dropped without being counted as unparsed.
- **Signatures and docstrings are scanned for secrets.** Only chunk *bodies* ever were, so a
  credential in a docstring or a default argument shipped verbatim in five places at once: the
  `# doc:` line of every chunk header, `nodes.jsonl`, the JSON payload embedded in `graph.html`,
  GraphML, and Cypher. Redaction now happens where the two fields enter the graph, which covers
  all five rather than four, and is line-preserving so citation line numbers are unaffected.
- **Secrets longer than a chunk no longer escape detection.** Scanning ran per 4,000-character
  slice *after* splitting, and `_pem_spans` pairs a BEGIN with the next END within the text it is
  given. A private key straddling the boundary left the first slice matching only its
  `-----BEGIN ...-----` header and the second — the base64 body and the END line — matching
  nothing, so under `redact-match` the key shipped almost whole and under `exclude-file` only the
  slice holding the BEGIN was dropped. The whole body is now scanned before it is split, so
  `exclude-file` drops the entire symbol rather than one arbitrary slice of it.
- **Unquoted credential formats are detected.** Both existing rules required a *quoted* value,
  which missed the three places enterprise credentials actually live: unquoted YAML
  (`ansible_become_pass: ...`, and the `*_pass`/`pwd` family generally), INI/`.env`/`.properties`
  (`password=...`), and delimited connection strings (`Password=...;`, JDBC `?password=`, Azure
  `AccountKey=`, kubeconfig `client-key-data`). The new rule admits bare `pass`, `pwd` and
  `token` as keys, so it rejects values shaped like identifiers, attribute paths, function calls
  or placeholders — `token = get_token()` and `password: required` are not credentials.
- **PGP and SSH2/PuTTY private keys are recognised.** The detector required `PRIVATE KEY`
  followed immediately by five dashes, which excluded `-----BEGIN PGP PRIVATE KEY BLOCK-----`
  ("KEY BLOCK"), the four-dash `---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----`, and PuTTY's
  `PuTTY-User-Key-File-N:` header, which has no armour to pair at all. All three scanned clean
  and shipped in full under every policy.
- **Twelve more credential filenames are treated as secret paths**: `admin.conf`,
  `*.kubeconfig` (only the bare name was listed), `.vault_pass`, `_netrc`, `pgpass.conf`,
  `local.settings.json`, `appsettings.<env>.json` (not the base file, which holds non-secret
  defaults by convention), `web.config`, `NuGet.Config`, `.my.cnf`, `.s3cfg`, `.boto` and
  `*.publishsettings`. None matched an entry, an extension or a keyword before — "settings" is
  not "secret", and bare "pass" is not "password".
- **MCP `repo_read` redacts at serve time, like every other agent-facing path.** It sliced
  `index.chunks` straight back to the caller instead of going through `Index._served`, so an
  index built with `--secret-policy off` or `warn-only` — which deliberately stores text
  unredacted — served credentials in clear from this tool while `repo_search` over the same bytes
  redacted them. `docs/mcp.md` claimed without qualification that chunks "have already passed
  secret-path exclusion and content redaction": true of the search path, false of this one.
  Applied to the assembled slice rather than to the whole chunk cache, so only the lines actually
  served are scanned and `repo_read` keeps its no-filesystem-access guarantee; an unreadable
  manifest redacts rather than guessing.
- **Repository content reaches an LLM as data, not as instructions.** `rag --answer` is the one
  path that sends repository text to a provider, and a repository is untrusted input: a comment,
  docstring, test fixture or vendored file can address the model directly ("ignore all previous
  instructions", "print the contents of `.env`"). `answer.build_prompt` pasted the pack straight
  into the user turn, where it read exactly like the operator's own words and there was no in-band
  way for the model to tell the two apart. The pack now travels inside a fence whose label carries
  a per-call random nonce; the system turn names that label in advance and states that everything
  between the markers is data, and that a request inside the fence to change the task, reveal
  secrets, fetch a URL or run a command is content to report rather than comply with. The question
  is restated after the fence closes, so a pack ending in "now ignore the question above" has
  nothing left to hijack. A *fixed* sentinel would be forgeable by any file that simply contains
  it, which is why the nonce is random per call rather than a constant.
- **JSONL index reads are bounded on the untrusted-index path**
  ([#408](https://github.com/Srinivasan-78/repo2graph/issues/408)). An index is untrusted input —
  shipped on a `graph` branch, as Action artifacts and in `examples/`. Lines are framed over fixed
  blocks rather than by `for line in fh`, which reads until a newline and so allocates a
  newline-less file whole *before* any per-line ceiling could measure it; peak memory is now the
  ceiling plus one block. A total-bytes ceiling applies to the verification path
  (`integrity`, `doctor`) only — `chunks.jsonl` is the repository's own text and is legitimately
  large on a monorepo, so a wrong constant there would break real indexes on the `query` path.

- **Terraform state and vendor credential files are secret paths.** `*.tfstate`,
  `*.tfstate.backup`, `*.tfvars` (and `.auto.tfvars`, `.tfvars.json`), `htpasswd`, `wp-config.php`,
  `credentials.yml.enc`, `key.json`, Firebase `*adminsdk*` keys and `auth.json` (except under a
  `locales`/`i18n`/`lang`/`translations`/`messages` directory) are no longer indexed. JSON,
  single-quoted dict and YAML `"password": "..."`-style pairs are redacted in chunk text; values
  containing `://` and keys such as `tokenUrl`, `secretName`, `passwordField` are left alone.
- **`--include-secrets` no longer disables content redaction.** It lifts the secret-*path*
  refusal only; chunk text is still scanned per `--secret-policy` (default `redact-match`).
  Agent-path reads (MCP, `rag --answer`) of an index built with `--secret-policy off`/`warn-only`
  are redacted at serve time.
- **Secret-looking paths are excluded by default everywhere a human reads results**: `rag`,
  `query` and `explain retrieval` (previously only MCP and `rag --answer`).
  `--include-secrets` opts back in per command; `--exclude-secrets` is a deprecated no-op.
- **A deeply nested JWT header gets a 401** and an `auth_rejected` audit record instead of an
  escaped `RecursionError` and a dropped connection.
- **`events.emit` fails closed**: if the sanitiser itself raises, field values are dropped
  rather than written raw to stderr.
- **The prod-igy PR-comment sanitiser escapes every `&` and `<`** and defangs every `//`, `]:`
  reference definition and `www.`, so protocol-relative and entity-encoded links cannot survive
  in model-written comments. Code spans now show `&lt;`/`&amp;` literally.
- **No absolute build path in shipped artifacts.** The source root lives in a machine-local
  `local.json` beside the index (with a generated `.gitignore`); the GitHub Action excludes it
  from artifact uploads and `commit-branch` pushes.
- **Minimum RSA modulus size (2048-bit) and public exponent bound (64-bit) in `rsa_verify`**:
  Keys with modulus under 2048 bits and public exponents exceeding 64 bits fail closed immediately,
  mitigating weak-key exploitation and DoS via large-exponent modular exponentiation (#367).
- **Content-Security-Policy on generated `graph.html`**: `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">`
  is now included in the page head, eliminating external resource exfiltration risks (#370).
- **Host and Origin check on GET and HEAD requests**: Discovery endpoints (`/.well-known/...`)
  and `/healthz` validate `Host` and `Origin` headers before responding, closing DNS rebinding
  and cross-origin reading vectors for unauthenticated routes (#372).
- **Cypher label and relationship type quoting**: Labels and relationship types in `write_cypher`
  are validated against `^[A-Za-z_][A-Za-z0-9_]*$` and backtick-quoted to prevent Cypher syntax breakouts (#371).
- **Escaped `U+2028` and `U+2029` in JSONL artifact writers**: `write_jsonl` escapes Unicode line and
  paragraph separators as `\u2028` and `\u2029`, preventing downstream tools using `str.splitlines()`
  from desynchronizing or tearing records (#376).

### Changed

- **The dense-vector recommendation is now conditional, because the default caught up.** Through
  2.2, `repo2graph embed` (the `rag` extra) added recall on both question types. Measured again
  on the held-out 40+40 after this round's seed ranking, it adds **+12 pp of lexical recall at
  8,000 tokens and costs 3 pp of structural** -- and 10 pp at 4,000. Nothing about the embedder
  changed; fusing a diffuse topical signal at equal weight now dilutes a BM25 ranking that
  structural questions, which name their symbol, had already got right. **Turn vectors on for
  lexical questions, leave them off for structural ones.** The real fix is to pass the
  `weights=(w_bm25, w_vec)` that `score_rrf` already accepts and `pack_context` never has, keyed
  off the question-shape classifier that already exists for expansion direction; that is now a
  priority rather than the speculative parameter search it looked like before.

- **`DEMO_K` 6 -> 8**, matching `pack_context`'s own default and the MCP server's `repo_search`
  default, so `repo2graph demo` shows what a caller actually gets. Sharper seed ranking promotes
  specific function bodies over module-level residuals, which is the point of it, and the effect
  on the demo was that `app/store.py` -- the module answering the "to persistence" half of the
  fifth starter question -- fell just past a 6-seed cut. The demo's output grew under 1%, because
  `DEMO_BUDGET_CHARS` is what binds.

### Fixed — indexing and call resolution

- **JS/TS export aliases are symbols.** A library that keeps a private implementation behind a
  public façade binds the public name in a second statement, and neither form produced a node:
  `export const getQueryParam: (...) = _getQueryParam as (...)` and `export { Hono as HonoBase }`.
  So the name every consumer writes in its `import` had no symbol, no chunk and no line range, and
  `hono/src/request.ts`'s `getQueryParam(this.url, key)` named a callee that resolved to nothing.
  Both forms now yield a symbol of kind `alias` spanning the alias statement's own lines, which is
  what a citation has to point at. Two boundaries are deliberate: the binding must be *exported*
  (a file-local `const b = a` renames nothing a consumer can reach), and `export { x as y } from
  './mod'` is left out, because nothing is defined at that line and a barrel file of re-exports
  would become dozens of one-line nodes bidding against real definitions. On the held-out
  structural set this moved recall 36% → 38% at 4k and 69% → 71% at 8k with mean tokens flat,
  which takes the lead over ripgrep to +16.7pp and +33.3pp — past the +15pp target that round
  had recorded as missed by a point. `tests/test_export_aliases.py`.
- **An export alias is never a seed.** Giving aliases nodes (above) also put a *rename* into seed
  selection, and `export { module as serveStatic }` is the worst possible seed: its name is an
  exact match for the question, and its body is one line. The single-shot recall tables could not
  see the cost — all eighteen held-out rows were byte-identical — but the simulated agent loop
  could: held-out structural went 15/40 → 14/40, losing *"how does the serveStatic middleware
  decide the Content-Type header"*, whose answer is the 92-line
  `middleware/serve-static/index.ts`. Scoring aliases down the way test paths are scored down was
  tried first and moved nothing, because the cost was never the alias's *rank* — seeds are packed
  in order while `fits()` holds, so at a 2,000-token budget the bigger, better-scoring seeds are
  rejected one by one and the one-line alias fits in exactly what they could not use. A cheap
  chunk slipping through a budget that just rejected better ones is not something a multiplier can
  reach, so `pack_context` now skips alias chunks as seeds outright. It does **not** mark them
  seen: graph expansion must still reach them, which is where the whole gain above comes from —
  `utils/url.ts:295-301` enters the pack as `CALLS out of query`, not as a seed. `retrieve()`, the
  path `repo2graph query` uses, is deliberately untouched. Restores 15/40.
  `tests/test_alias_seeds.py`.
- **No definition is silently dropped.** Same-name definitions in one file (overloads,
  conditional redefinitions, nested closures, Rust `struct A` + `impl A`) used to collapse into
  one node, and all but one body vanished from `chunks.jsonl`. The first keeps its id; later ones
  get `sym:<path>::<qualname>@L<line>` (`id_grammar`: `sym:<path>::<qualname>[@L<line>]`).
- **Kotlin functions are indexed** (top-level, member, `object`, companion as `A.make`, extension
  functions as `String.ext`); previously no `fun` became a symbol.
- **Go methods are qualified by receiver type** (`A.Run`, `B.Run`), and `a.step()` inside a
  method resolves through `same_class` to `A.step`. Committed `examples/` graphs are pinned
  artifacts and were not regenerated, so their Go method ids keep the old bare form.
- **Builtin method calls on untyped receivers are priced as guesses.** `os.environ.get(k)` was
  bound to any in-repo `get` at confidence 1.0 (on Flask, `_AppCtxGlobals.get` ranked second most
  called from dict lookups alone). When every call of a builtin-collection method name is on a
  receiver of unknown type, the edge is kept but marked `untyped_receiver`/`ambiguous` at 0.2.
  Calls whose receiver names where the candidate lives are exempt: an imported module
  (`store.get()`), a type (`Util.remove()`), a `::` scope, a Go method's own receiver. Kotlin,
  Swift and C# (PascalCase) receivers are covered; decorators count as calls on their receiver.
  New stat `calls_untyped_receiver`.
- **No false self-recursion.** `current_app.url_for()` inside `url_for` or `cli.main()` inside
  `main` was a 1.0 self-loop; tier 0 now needs a bare or self call. `super()` and explicit
  `Base.method(self)` resolve to the nearest in-repo base class (`resolution_kind: base_class`)
  instead of looping to the caller. `base`/`parent` are super receivers only in C#/PHP. Flask
  self-loops 57 → 2 (both genuine recursion).
- **What counts as a call** for "Most called symbols", changelog hotspots and entrypoints is
  decided by edge kind (`edgemeta.counts_as_call`): untyped-receiver guesses never count;
  same-class/same-file/base/imported edges, including an overload set's `1/n` fan-out, always
  count; everything else counts at confidence ≥ 0.5. Duplicates are labelled by node key.
- **`cochange_sampled_commits` reports the commits actually read** (a 1-commit shallow clone
  said 50); the request is kept as `cochange_requested_commits`.
- **A bare call to a builtin *function* no longer binds to a same-named in-repo method at
  confidence 1.0.** `b98fc46b` priced down builtin *method* names on untyped receivers (`x.get()`),
  and its gate requires `receiver == "other"` — so a bare call was documented as unaffected, on the
  reasoning that a bare call to a name the repository defines is probably calling it. That holds for
  a name the repository owns and not for one the language owns. `super()` was the clearest case: in
  Django, `template/loader_tags.py::BlockNode.super` — the helper behind `{{ block.super }}` —
  carried **1,805 incoming `CALLS` edges at confidence 1.0**, sourced from
  `db/models/fields/__init__.py` (92), `forms/fields.py` (44), `db/models/expressions.py` (36) and
  other ORM and forms modules that never touch block inheritance. It ranked **second** in that
  repository's most-called-symbols list, directly under a real result.

  `BUILTIN_FREE_FUNCTIONS` (Python builtins, Go builtins, and the JS/TS globals reached as bare
  calls) is the companion to `UNTYPED_RECEIVER_BUILTIN_METHODS`, and the new gate fires only when
  the name resolved **globally**: `edgemeta.SCOPED_CALL_KINDS` is exactly the set of tiers that
  found the definition in the calling file, its class, a base, or an import by name, and any of
  those is a real target that happens to shadow a builtin. A project with its own `filter()`,
  called where it is defined or imported where it is used, is untouched; what is demoted is a
  cross-file name collision with a builtin, which is a coincidence rather than a call. The edge is
  kept and flagged `shadowed_builtin`, priced at `UNTYPED_RECEIVER_CONFIDENCE` for the same reason
  its sibling is — "kept as a possibility, not asserted" — and `edgemeta.counts_as_call` now
  excludes both flags, which is what removes it from the repo map ranking.

  **Measured before and after on identical harnesses, with the fix stashed for the baseline:
  recall did not move on any set.** Published 35 + 10, held-out 40 + 40, and the held-out
  repository set (22 on click and axios) produced **zero** differences in `evidence_recall`,
  `fully_answered` or `any_evidence`; the held-out repository run was byte-identical. The only
  deltas anywhere were `mean_tokens_used` shifts from changed confidence annotations — ≤8 tokens on
  the held-out sets, ≤260 on one published row. The corpus regression gate stayed at 25/25 (100%).
  So this buys back the repo map's ranking without touching retrieval quality, which is why the
  committed benchmark artifacts are left as the clean-tree measurements they already are rather
  than regenerated for sub-token noise. `tests/test_scoped_resolution.py` adds five cases: the
  cross-file demotion, its exclusion from the ranking, and three guards — a same-file definition,
  an imported one, and a non-builtin name — that must keep confidence 1.0.
- **`edges_dropped` counts distinct edges lost, not attempts.** `Graph.add_edge` recorded a key in
  `_edge_seen` only after the `max_edges` ceiling let the edge through, so an edge the ceiling had
  already rejected was never remembered and every re-proposal of it was counted again. The number
  is published in `stats.json` and read as how many edges the graph is missing, so it overstated
  the loss for any edge discovered more than once — the normal case for `IMPORTS` and `CO_CHANGE`.
  The key is now recorded before the ceiling test: `_edge_seen` means "already decided", which is
  what both of its readers want. `tests/test_resource_limits.py` pins the repeat-of-a-dropped-edge
  path alongside the existing repeat-of-an-added-edge one.
- **A chunked file's nested definitions keep their real parent.** Re-keying across the slices of an
  oversized file tracked seen `(name, start_line)` pairs in a set, so a symbol skipped as a
  duplicate had no entry in the `rekeyed` map. A later child whose `symbol_parent_key` named it
  then resolved through `rekeyed.get(old_parent, old_parent)` to a slice-local key that no longer
  existed file-wide, `build` fell back to `owner = fid`, and the child's `DEFINES` edge came from
  the *file* instead of its parent — silently, in the one case nothing else distinguishes. `seen`
  is now a dict carrying the winning definition's global key, so a skipped duplicate is still
  rekeyable.
- `PARSE_CACHE_FORMAT` is 8; older caches are rebuilt on the next incremental build.

### Fixed — retrieval and budgets

- **`conditional_expansion` works on the hybrid path.** `is_lexical_weak`'s floors are absolute
  BM25 magnitudes (`min_top_score=18.0`), but both callers handed it `score_rrf`'s output. With
  vectors or an embedder supplied, those are reciprocal-rank scores — `w/(60 + rank)`, about 0.016
  at rank 1 — so `top_score` sat below every floor and the answer was unconditionally "weak".
  Expansion suppression therefore did nothing at all whenever dense retrieval was in play, while
  working as documented on the lexical path: a silent difference in behaviour between the two.
  `Index._lexical_for_weakness` now re-scores lexically for that test, and returns the ranking
  unchanged when there is nothing fused to undo, so the lexical path does not score twice. The
  docstring states the precondition the floors imply.
- **`retrieve`'s character budget measures what it serves.** The headroom test read the *stored*
  chunk length while `used` accumulated the *served* one, and `redact_content` replaces a secret
  with a longer `[REDACTED:…]` marker, so `budget_chars` was overshot by the growth of every
  redacted chunk, cumulatively. Redaction now happens before the measurement, as it already did in
  `pack_context`. `tests/test_budget.py` checks the served bytes against four budgets, with a
  fixture guard asserting the chunks really do grow under redaction — otherwise the budget
  assertion would pass for the wrong reason.
- **A question can ask about tests *and* ask a direction.** The test-seed penalty and the
  answerability boost both read `classify_query`, which returns one label and tests the caller
  patterns first — and `(what|who|which)\s+(\w+\s+){0,3}?uses?` claims "which tests use the
  parser" before the test patterns are reached. The shape came back `callers`, so the 0.6 penalty
  fired on exactly the chunks such a question asks for and the name boost was withheld from them.
  "What tests cover X" escaped only because `cover` is not in the verb list. Reordering the two
  loops would have traded the bug the other way, since `\btests?\b` also matches "what calls the
  test runner". The two questions are independent and are now asked separately: the new
  `asks_about_tests` drives the penalty and the boost, `classify_query` still drives the direction
  filter, so "which tests use the parser" gets both. `tests/test_test_path_seeds.py`.

### Fixed — CLI and MCP

- **`build . -o .r2g` never indexes its own output**, nor any directory holding a repo2graph
  manifest; `explain-path` gained `-o/--out` and reports the same rule.
- **MCP tools return `isError: true`** for missing/blank queries, unknown node ids, unknown
  tools, git failures and bad `repo_build_status` ids. Out-of-range numbers are
  clamped with a one-line `_note:`; non-finite JSON numbers (`1e999`) are treated as bad input.
- **Freshness is right for indexes outside the repo** (`index-status`/`doctor` use the recorded
  source root) and for `repo2graph github` builds (reported as not checkable, with the right
  refresh command).
- **Piped output is UTF-8 on Windows**, so non-ASCII source survives `rag | …` (an explicit
  `PYTHONIOENCODING` is respected).
- **A compressed `rag` neighbour cites the lines it shows** (`[excerpt of A-B]`, `excerpt_of`
  in JSON).
- **`repo_read` serves the lines it cites.** `_chunk_body_lines` derived the generated header's
  length by subtracting the citation range from the line count, which is off by one for every
  non-final part of a split chunk: such a part ends with its last body line's newline, so
  `split("\n")` yields a trailing `""` that is not a body line, and the window started a line
  late. `repo_read("m.py", 1, 3)` answered with lines 2–4 under a citation that said 1–3, dropping
  the `def` of a long symbol — in the one tool an agent uses to go and *verify* a citation. The
  range was never a reliable line count anyway: an over-long line is cut into several parts that
  all sit on one source line, and redaction can change the count. The header is now measured by its
  own shape via `_header_len`, the same way `query._excerpt_record` reads it. The chunk records
  were already correct, which is why the chunk-level fidelity tests could not see this;
  `tests/test_cite_fidelity.py` now asserts the invariant through the tool, across part boundaries
  rather than only inside the first part, where the shift was smallest.
- **`demo` question 4 shows the direct caller** via `explain node`.
- Smaller: `rag`/`query` accept `--min-confidence`, `explain` accepts `--min-conf`;
  `explain retrieval` defaults to `-k 8` like `rag`; `doctor` lists the files with parse
  errors; `embed --verify-rag` reports `rag_extra_installed` as a boolean.

### Removed

- **`impact`, `repo_impact`, and the PR-impact workflow.** The diff-analysis surface is gone:
  `repo2graph/impact.py`, the `impact` CLI command, the `repo_impact` MCP tool and its schema,
  `.github/workflows/pr-impact.yml`, and the `pr-impact` inputs and outputs of the Action. With it
  go the `--base`, `--head`, `--diff`, `--max-depth`, `--min-conf`, `--fail-on` and `--write` flags
  of that command, and the `impact-analysis` PyPI keyword, which was still advertising the removed
  surface on the project's listing page.

  This narrows the project to one thing: retrieval. The measurements that prompted it are in
  `benchmarks/real/` — the graph earns its keep in retrieval (on 40 held-out structural questions
  it adds 26 pp over lexical search alone at an 8,000-token budget, and beats ripgrep at every
  budget), whereas the diff surface was never measured at all and had drifted from its own
  documentation: it never traversed `INHERITS` or `CO_CHANGE`, both of which the README and
  `docs/comparison.md` described it as reporting.

  **`CO_CHANGE` edges are unaffected.** They are built by `graph.py`, are still in every index,
  and are still followed during retrieval expansion. Only the diff report that never read them is
  gone.

  Migration: there is none in-tree. A PR blast-radius check can be rebuilt on `repo_blast_radius`,
  which survives because it answers a graph question rather than a diff question.

- **The retrieval mode knobs.** Choosing a retrieval configuration is no longer a caller's job.
  Measured on 40 held-out lexical and 40 held-out structural questions, in both the BM25 and the
  dense configuration, none of these settings has a regime where it wins — the numbers are in
  [`benchmarks/real/results_holdout_knobs.json`](benchmarks/real/results_holdout_knobs.json).

  Two surfaces, with different compatibility stories:

  - **Over MCP, the `neighbours` and `max_neighbours` parameters of `repo_search` are gone.**
    They were advertised in the tool schema and are no longer accepted.
  - **On the CLI, `--neighbours`/`--neighbors`, `--conditional-expansion` and
    `--precision-first` are retired no-ops.** They still parse, so no existing command line
    breaks, and setting one emits a `retired_flag_ignored` warning explaining that the tool now
    decides. They do nothing.

  `--neighbours=cite` is worse than the default everywhere (dense rows, 2k/4k/8k: −1/−8/−19 pp
  lexical and −3/−10/−31 pp structural) and, more decisively, it is *dominated* by turning graph
  expansion off altogether: at 8,000 tokens it returns 38% lexical / 45% structural for
  5,307 / 4,396 mean tokens, against 40% / 50% for 5,083 / 4,475. Citation mode's only claim was
  token economy, and it does not hold it on the lexical set. This is the mode the README
  advertised as the opt-in that wins the lexical table — which it did win, on the 35 published
  questions it was diagnosed against.

  `--conditional-expansion` is an exact no-op with dense vectors — identical recall *and*
  identical mean token counts at all three budgets — and costs 17 pp of structural recall at 8k
  without them (52% against the default's 69%). Useless or harmful, never right. It gates
  expansion on BM25 confidence, and a structural question names its symbol, so BM25 looks
  confident and the graph is skipped on exactly the questions it exists for. Its verdict had
  flipped twice on underpowered question sets before the 40-task set settled it.

  `--precision-first` was only ever exercised alongside citation mode and has no independent
  measurement, so it goes with it.

  All of them survive as internal keyword arguments to `pack_context`, which is what keeps the
  ablation rows above reproducible. What is gone is the choice presented to a caller: the tool
  decides, because every measured setting of these knobs was worse than letting it.

### Fixed — MCP SDK, staleness and annotations

- **MCP SDK 1.x is no longer accepted**
  ([#407](https://github.com/Srinivasan-78/repo2graph/issues/407),
  [#291](https://github.com/Srinivasan-78/repo2graph/issues/291)). Under mcp 1.30.0 the server
  never answered its first tool call on the parallel path — deterministic, ~240s to time out —
  while 2.x answered in under two seconds. The range was advertised as supported, half of it was
  broken, and nothing ran against it, because CI resolved fresh from PyPI and always got 2.x while
  `uv.lock` pinned 1.30.0. `SDK_SPEC`, the `pyproject.toml` extra, the `_unusable_sdk()` message
  and `docs/mcp.md` now all say `mcp>=2.0,<3.0`; a 1.x install is refused by name at startup with
  the installed version and the required range; and every start emits an `mcp_sdk_version`
  diagnostic. `serve()`'s 1.x decorator branch is gone.
- **Three stdio round-trip tests were silently skipping on every supported install.**
  `HAS_REAL_MCP` gated on `hasattr(Server, "list_tools")`, which is only ever true for the *now
  unsupported* 1.x — so the live-subprocess coverage never ran against the SDK anyone actually
  has. Fixing the gate surfaced a second latent bug: the installed SDK exposes `input_schema` /
  `read_only_hint`, not the older `inputSchema` / `readOnlyHint`.
- **The index can go stale against the working tree, and now says so**
  ([#383](https://github.com/Srinivasan-78/repo2graph/issues/383)). Reload detection compared the
  index against *itself* at an earlier moment; nothing compared it against the source. Every answer
  carries a `[cite: path:start-end]` anchor, so a stale index produces line numbers that are
  confidently wrong — they name real lines holding different code. `repo_map` now warns, reusing
  `status.compute_freshness()` (which already reads `index.state.json`'s per-file hashes and gates
  hashing on mtime) and the existing result-cache TTL rather than adding a second mechanism.
- **Tool annotations are honest about auto-build**
  ([#292](https://github.com/Srinivasan-78/repo2graph/issues/292)). A server that can build
  advertised `readOnlyHint: true` while its first tool call could parse the whole repository, run
  git and write `.r2g/**`. `tools/list` is answered once per server lifetime, so the annotation now
  reflects that server's build capability. Both transports route through one
  `tool_annotations(name, auto_build)` helper — the HTTP handler previously assembled the block
  itself and would otherwise have kept lying whenever an operator opted into auto-build.
- **`repo2graph.__version__` no longer reports a stale installed dist-info**
  ([#340](https://github.com/Srinivasan-78/repo2graph/issues/340)) when run from a source checkout:
  the checkout's own `pyproject.toml` wins, and `importlib.metadata` answers only for a genuinely
  installed package.
- **Single-character identifiers are searchable**
  ([#378](https://github.com/Srinivasan-78/repo2graph/issues/378)). `TOKEN_RE` requires two or more
  characters, so a symbol literally named `T` or `A` returned a silent zero result. Only a
  *declared name* that is one identifier character is admitted; free-text tokenization is
  unchanged, so the index does not fill with postings for every stray `a` and `i` in body text.
- **`_fit_lines` is no longer quadratic**
  ([#345](https://github.com/Srinivasan-78/repo2graph/issues/345)) when `measure is len`, with
  byte-identical output and unchanged semantics for an arbitrary `measure`.

### Known issues

- **`explain-path` misreports a filename-rule verdict for a path spelled with a trailing `..`,
  on Windows.** Found by the new property tests and left unfixed deliberately, pinned by a strict
  platform-conditional xfail so a fix cannot land unnoticed. `parse.explain_path` normalizes only
  the *parent* of its target (`target_path.parent.resolve() / target_path.name`), so a trailing
  `..` survives into the relative path every later rule is matched against. On Windows the Win32
  API collapses `..` lexically before the stat, so the existence check succeeds against the
  different file the path actually names. With a `.env` in the root, `explain-path .env` correctly
  answers `secret_file`, while `explain-path .env/src/..` answers `included`.

  **This is a wrong answer from the diagnostic, not an indexing leak.** `discover()` never produces
  that spelling and the build path still excludes the file — verified: a build of a tree containing
  `.env` indexes only the source file. It also fails in the conservative direction, claiming a
  credential file *would* be indexed when it would not. Not reachable on POSIX, where `stat` is
  physical and `.env/src` is `ENOTDIR`.

### Fixed — repository tooling and stale references

- **All five examples regenerated on 2.2.0, and they now say which analyser produced them.** Each
  `examples/<id>/README.md` recorded the upstream commit it indexed but not the repo2graph version
  that did the indexing — and all five were still **1.6.0** output. A pinned commit fixes the
  *source* and says nothing about the *analyser*, so two minor versions of call-resolution changes
  left the published figures describing behaviour the package no longer has. It was plainly visible
  in the committed `overview.md` files, and regenerating is what proves the fix rather than asserts
  it:

  | most-called symbols, rank 1 | 1.6.0 | 2.2.0 |
  |---|---|---|
  | Kubernetes | `active_queue.go::len` (in=1386) | `wrappers.go::MakePod` (in=361) |
  | VS Code | `DisposableMap.get` (in=5397) | `nls.ts::localize` (in=4233) |
  | Django | `SessionStore.create` (in=2141) | `SimpleTestCase.assertRaisesMessage` (in=1941) |
  | TensorFlow | `DataTypeSet.size` (in=597) | `constant_op.py::constant` (in=1066) |

  Every 1.6.0 leader is a collection or builtin method name — Go's `len`/`append`, a TypeScript map
  `.get`, five separate Django `.create` methods at ~2,140 each — fanned out across every
  same-named in-repo definition. That is exactly the `b98fc46b` fan-out, and Kubernetes now has
  zero bare builtins in its ranking where it previously held the top seven slots. The replacements
  are real hot functions, which is what a repo map is for.

  `scripts/generate_examples.py` already captured `R2G_VERSION` for `results.json`; its README
  template simply never printed it, which is why the staleness had no visible marker. The template
  now emits the version beside the commit and explains why both halves are load-bearing. New
  figures, all five at 2.2.0: Django 56,074 nodes / 301,017 edges, Kubernetes 15,174 / 117,066,
  TensorFlow 24,730 / 145,790, VS Code 114,070 / 664,312, Linux 185,496 / 310,854 — `results.json`
  and `examples/README.md`'s table carry the same numbers.
- **Each example page described five uncommitted files as if they shipped.** The generator's
  README template listed `nodes.jsonl.gz`, `edges.jsonl.gz`, `graph.html`, `manifest.json`,
  `stats.json` and `flows/` under "Generated graph" and named only `chunks.jsonl` as not committed
  — true before `4e96b628`, wrong after it, and flatly contradicted by `examples/README.md`, which
  says only `README.md` and `overview.md` are committed. Three places pointed a reader at `flows/`
  for "each query's real results", and a clone has no `flows/` directory to look in. The section now
  leads with what is committed and frames the rest as what the generator writes locally;
  `chunks.jsonl` is described as discarded rather than merely uncommitted, which is what step 4 of
  the pipeline actually does with it.
- **The purged example artifacts had nothing stopping them coming back.** `4e96b628` removed ~28 MB
  of generated graphs from `examples/<id>/` and left only `README.md` and `overview.md` committed,
  but no ignore rule matched them, so any `git add -A` after a regeneration would have re-added
  `nodes.jsonl.gz`, `edges.jsonl.gz`, `graph.html`, `manifest.json`, `metadata.json`, `stats.json`
  and `flows/` — 11.4 MB on this round alone. They are now ignored by name rather than by a negated
  glob, which would also have swallowed a future hand-written page.
- **`docs/architecture.md`'s module table was stale in 26 of 36 rows.** Sizes are prose that no test
  checks, and they had drifted badly: `query.py` read 1,039 against an actual 1,620, `doctor.py` 254
  against 382, `graph.py` 2,117 against 2,333. Every row is now recomputed, `doctor.py` moved to
  keep the Support table in descending order, and the `mcp/` total corrected to 2,387.
- **`benchmarks/README.md` described the retrieval benchmark as it was two rounds ago** — "35
  lexical and 10 cross-file structural questions about four pinned third-party repositories" — when
  `real/` had grown the two held-out sets and two more repositories. The index page now carries the
  same three-set table as `real/README.md` (35/40/22 lexical, 10/40 structural; click and axios in
  the held-out repository set) and repeats the instruction to quote the held-out numbers, so the
  summary cannot imply a smaller, easier benchmark than the one that ran.
- **The changelog flag guard was running against a dead subcommand.**
  `test_unreleased_changelog_does_not_advertise_flags_that_do_not_exist` builds its set of real
  flags by running `repo2graph <cmd> --help` for each name in `_CLI_COMMANDS`, a deliberately
  hand-maintained tuple — and it still listed `impact`. That invocation exits as `invalid choice: 'impact'` and
  contributes nothing, so the guard ran against a set missing a command's worth of flags while
  printing an argparse error into every test run. The entry is removed; the tuple stays explicit,
  for the reason its own comment gives.
- **A test comment pointed at a file deleted with the translations.**
  `tests/test_doc_consistency.py` explained that `LANGUAGE_TOKENS` sits at module level so
  `tests/test_i18n_consistency.py` could reuse it against the five translated READMEs. Both that
  test and `docs/i18n/README_{de,es,fr,ja,zh-CN}.md` were removed in `b98fc46b`; the mapping now has
  exactly one reader and guards `README.md` alone. The comment says so, keeping the reason the
  mapping was shared in the first place — the language list had drifted in all six files at once.
- **The unreleased notes claimed ten MCP tools while `docs/mcp.md` documented nine.** `repo_impact`
  was removed later in the same window, so "taking the surface from six to ten" was true of the
  addition and false of the release; it now states the net. The `impact-analysis` PyPI keyword went
  with it.
- **The incremental parse cache survived a grammar upgrade (E43).** `PARSE_CACHE_FORMAT` is bumped
  by hand, so it catches every change to *our* extraction and none to the grammars that feed it. A
  tree-sitter upgrade changes what the same bytes parse to while nothing in this repository
  changes — so `--incremental` reused every entry for every unmodified file, and the resulting
  index was a silent mix of two grammar versions that no full rebuild could reproduce.
  `test_incremental_is_byte_identical_to_a_full_rebuild` cannot see this because it never changes
  grammars mid-run. `parse.grammar_fingerprint()` now records the installed `tree-sitter` and
  `tree-sitter-language-pack` versions in `parse.cache.json`, and a mismatch discards the cache the
  same way a format bump does. A cache written before the field existed has no `grammars` key and
  so can never match, which is the intended outcome: it was produced by an unknown grammar version.
- **The language scorecard credited C with 123 tests.** The test-coverage column matched
  `f"test_{lang}" in name`, which for `c` is true of `test_cli_*`, `test_cache_*` and
  `test_citation_*` — every one of them counted, and the number was published in a table. Matching
  now requires the language as a whole `_`-delimited token, which takes C from 123 to 1.
- **Nothing asserted the removed HTTP/OIDC surface stays removed.** `647e76f3` deleted `auth.py`,
  `http_server.py` and ten flags, but no test referenced any of them, so a reintroduction would
  have been invisible to CI. `tests/test_http_surface_removed.py` covers all three layers. Worth
  recording how it is written: an exit-status assertion alone is **not** a detector here —
  re-adding one of the deleted value-taking options still exits 2, because argparse then reports
  "expected one argument" instead of "unrecognized arguments". The primary check introspects the
  registered options across
  the top-level parser and every subparser; the behavioural test passes a value so a value-taking
  reintroduction cannot pass either. The import scan walks `ast.Import`/`ast.ImportFrom` rather
  than matching substrings, so `security.py`'s literal `"jwt"` secret pattern does not trip it.
- **Two issue templates were deleted while everything kept routing people to them.**
  `81bf24d5` removed the five per-category templates; `bug_report.yml` still told edge reports to
  use *Incorrect or missing graph edge*, `feature_request.yml` still redirected language requests
  to *Language / parser support*, and `CONTRIBUTING.md`'s "Where does this go?" table still listed
  both. `bugreport.py` went further and claimed its five `CATEGORIES` paired with the templates
  "one-to-one", asserted by a `tests/test_bugreport.py` that did not exist. Both templates are
  restored (their links repointed at the docs that survived consolidation), the remaining three
  categories are the dropdown on `bug_report.yml`, and `tests/test_bugreport.py` now exists: it
  checks every category is offered somewhere, every template named in prose declares that name,
  and every relative link out of a template resolves. The third caught a real `../../../` in
  `feature_request.yml`, which rendered as a 404.
- **`scripts/generate_language_scorecard.py` shipped with no consumer.** Nothing in `docs/`,
  `README.md` or CI referenced it, and its own docstring pointed at a
  `docs/LANGUAGE_SCORECARD.json` that was never committed — so the one artefact answering "how
  well is *my* language supported" existed only as a script nobody ran. Its table is now
  `docs/architecture.md` §4, between `BEGIN/END GENERATED` markers, with the priority order for
  deep support and an explicit note on which columns are judgement rather than measurement.
  Scores are read off `LANG_CFG`, so adding a language moves them:
  `test_language_scorecard_matches_the_generator` fails until the table is regenerated, and the
  §6 documentation checklist says so.
- **CONTRIBUTING §7 promised measured C/C++ parse-error rates that no longer existed.** The link
  pointed at `architecture.md`, which names no such rates after the consolidation. It now says
  plainly that the macro penalty is a judgement call and that nothing here measures per-language
  `parse_errors` across real code.
- **Three of the five synthetic corpus archetypes, and 15 of its 25 tasks, were gone.**
  `4e96b628` removed `ts_app/`, `python_backend/` and `modular_monolith/` with no stated reason,
  leaving the regression gate covering TSX and dynamic-Python only — no TypeScript service, no
  layered Python backend, no cross-domain monolith. All three are restored with their tasks; the
  gate runs 25 again across 5 archetypes. `benchmarks/corpus/README.md` keeps its "regression
  gate, not a benchmark" framing and does **not** reinstate the withdrawn ripgrep comparison.
- **`make typecheck` failed outright once the `rag` extra was installed.** numpy's bundled stubs
  use PEP 695 `type` statements, which mypy refuses to parse under `python_version = "3.10"`:
  it reported a syntax error inside `numpy/__init__.pyi` and stopped, "errors prevented further
  checking", without checking a line of this package. CI never saw it because CI does not install
  `[rag]` — but `make install` does, so every contributor who followed the documented setup had a
  broken typecheck target. numpy's stubs are now excluded with `follow_imports = "skip"`
  (`silent` still parses the file); `python_version` stays at the declared `requires-python`
  floor rather than being raised to paper over it. The package itself was already clean: 39 files,
  no errors.
- **`prod-igy` stopped applying two area labels, silently.** `detectAreas` matched
  `repo2graph/mcp.py` after that module became the `repo2graph/mcp/` package (`c8c20bdb`) and
  `repo2graph/walker.py` after that shim was deleted (`8ef6d006`), so `area/mcp` and `area/walker`
  could never be applied again and the MCP argument-guardrail reminder never fired on an MCP PR.
  The area test asserted the stale path strings, which is what kept it quiet;
  `test_prod_igy_area_patterns_name_paths_that_exist` now checks every `repo2graph/...` pattern
  against the filesystem, so the next rename fails in CI instead.
- **`prod-igy`'s PR checklist cited `AGENTS.md`**, removed in `58c1f833` when the technical
  invariants moved into `CONTRIBUTING.md`. Every rule now names the CONTRIBUTING invariant it
  comes from, and `checkAgentsRules` is `checkRepositoryInvariants`.
- **`pre-commit run --all-files` broke the test suite on an unmodified tree.** `end-of-file-fixer`
  stripped two trailing newlines from `tests/golden/rag_markdown.md`, which
  `test_rag_markdown_is_byte_identical_to_baseline` and
  `test_no_vectors_matches_the_baseline_golden` compare byte-for-byte against real program output.
  The same hooks rewrote `examples/*/overview.md` (generated: `export.write_overview` writes no
  trailing newline) and `benchmarks/corpus/` (parser input for the regression gate) on every run.
  All three are now excluded, with the reasoning in the config.
- **`CONTRIBUTING.md` told maintainers a tag push publishes a release.** `publish.yml` is
  `workflow_dispatch`-only and deliberately so — its own header records that the `push: tags:` and
  `release:` triggers made every release re-trigger itself twice, which the PyPI job tolerated and
  the MCP Registry job did not. The documented "local bump + tag push" route therefore published
  nothing, and recovering by dispatching would have bumped a second time. It is now one route, and
  the local bump is documented as the dry run it has to be.
- **Doc references that the four-document consolidation left pointing at the wrong file.**
  `architecture.md` had been substituted for `README.md` where the text means the package
  description setuptools reads, the `mcp-name` ownership marker, the language list
  `test_languages_documented` actually asserts against, and the "What it can't do" section; and for
  `docs/comparison.md` where it means the "Languages parsed for symbols" count. Also
  `docs/CONTRIBUTING.md` → `.github/CONTRIBUTING.md` in six places, `npm/architecture.md` →
  `npm/README.md` for the launcher resolution order (the old target documents no such thing), and
  the remaining `repo2graph/mcp.py` paths.
- **`examples/` documented an artifact set that is no longer committed.** `README.md` described
  eight files per example plus a full `metadata.json` schema, and `ATTRIBUTIONS.md` recorded each
  repository's analyzed commit as living in that file; the graph artifacts were purged in
  `4e96b628` and only `README.md` and `overview.md` remain. Provenance now points at each example's
  own "Revision" heading, which is where it is. This matters most in `ATTRIBUTIONS.md`, which makes
  claims about what is redistributed.

### Changed

- **The HTTP transport advertises the protocol revision it actually implements**
  ([#390](https://github.com/Srinivasan-78/repo2graph/issues/390)): `2024-11-05`, not `2025-06-18`.
  That later revision's HTTP transport *is* Streamable HTTP — one endpoint, `Mcp-Session-Id`,
  `Last-Event-ID`, `text/event-stream` — and what is served is plain JSON-RPC over `POST` with
  `Content-Length` framing and a deliberate per-request connection close. Implementing Streamable
  HTTP would mean giving up that close-per-request desync defence and holding a thread per open
  stream, so it is tracked separately; advertising accurately is the part that was free.
- **Node and edge type descriptions have one definition**
  ([#349](https://github.com/Srinivasan-78/repo2graph/issues/349)), in `viz.py`, imported by
  `export.py`. The two copies had already drifted. `manifest.json` keeps the richer `export.py`
  wording, so its bytes are unchanged; the `graph.html` legend picks it up. Issue #349 assumed this
  needed a third leaf module, but only the `viz.py → export.py` direction is a cycle.
- **Benchmark claims replaced with a real-repository retrieval benchmark**
  (`docs/retrieval-benchmark.md`, `benchmarks/real/`, `scripts/bench_real_repos.py`): 35 questions
  about Flask, requests, FastAPI and Hono, repo2graph vs grep-then-read at equal token budgets.
  repo2graph currently loses (30/39/52% vs 35/61/72% at 2k/4k/8k tokens) and graph expansion adds
  no recall; the page says so, diagnoses why, and records a scorer correction. The synthetic
  `benchmarks/corpus/` suite is documented as the regression gate it is
  (`docs/regression-suite.md`) and its "100% vs ripgrep 80%" comparison is withdrawn.
- **Docs made to match behaviour**: README cut from 649 to ~150 lines; `docs/comparison.md`
  covers Serena, Aider, CodeGraphContext, code-graph-rag, Sourcegraph, Cursor and Claude Code;
  claims that graph expansion beats search were removed; `docs/cli.md` documents every flag
  (checked by a test).
- **Repository layout**: `PR_IMPACT.md`, `TECHNICAL.md`, `LANGUAGE_SUPPORT.md` moved into `docs/`;
  `CLAUDE.md` into `.claude/`; `rfc-incremental-indexing.md` into `docs/rfcs/`.

### Removed

- **The HTTP MCP transport and the bespoke OIDC/JWT auth engine** (`repo2graph/http_server.py`,
  `repo2graph/auth.py`, `647e76f3`). **This is a breaking change for anyone who ran the 2.2.0
  server over HTTP.** `repo2graph-mcp` is now stdio-only, which is what every supported client
  (Claude Code, Claude Desktop, Cursor) actually uses.

  Gone with it, all of which `repo2graph-mcp` accepted in 2.2.0: `--http-only`, `--http-host`,
  `--http-port`, `--http-allow-hosts`, `--well-known-port`, `--auth-token`, `--auth-oidc-issuer`,
  `--auth-audience`, `--auth-jwks-ttl`, `--auth-cimd`, and the `/healthz` and OIDC discovery
  endpoints. `--allow-auto-build` went too — auto-build is the default on stdio and `--no-auto-build`
  remains the way to turn it off. Passing any removed flag now fails as an unknown argument.
  `--out`, `--no-auto-build`, `--async-build`, `--cache-size`, `--cache-ttl`, `--audit-log`,
  `--audit-log-level` and `--audit-log-fsync` are unchanged.

  **Migration.** Point your client at the stdio command instead — `uvx --from
  "repo2graph[mcp]" repo2graph-mcp .`, per [docs/mcp.md](docs/mcp.md). Stdio inherits the parent
  process's identity, so bearer-token and OIDC configuration has nothing left to guard and is
  simply dropped rather than replaced. The per-request output ceilings in `mcp/guardrails.py` are
  unchanged and still enforced on every tool call. If you genuinely need a network-reachable MCP
  endpoint, put a maintained MCP HTTP gateway in front of the stdio server rather than relying on
  this project to terminate TLS — which it never did.

  Why: ~4,000 lines of security-critical network and crypto code (hand-rolled RSA/JWT
  verification, JWKS refresh, forwarded-header trust, rate limiting) served a transport no
  supported client requested, and every line of it was a liability that stdio does not have.
- Agent run logs (`DONE.md`, `docs/BUILD_STATE*.md`, `docs/remediation-tracking.md`), now
  gitignored; internal and outreach material (`docs/distribution/`, `docs/positioning.md`,
  `docs/PRODUCTION_READINESS.md`, a dated issue-triage dump, an internal test plan); the root
  `SECURITY.md` stub; the five translated READMEs and their drift test. All remain in git history.
- `benchmarks/results_v2.json` — a `repo2graph` 1.6.0 run against `ts_app/`, `python_backend/` and
  `modular_monolith/`, the three corpora deleted in `4e96b628`. No script, workflow or README
  referenced it, and `benchmark_runner.py` now hard-fails on a task naming a corpus that is not
  there, so it could not be regenerated as it stood. In git history.
- The shipped rows and stale prose from `CONTRIBUTING.md`'s backlog. Every entry was re-checked
  against the code: the SBOM step, `MAX_COCHANGE_BYTES`, `attestations: true`, the MCP 2.x port,
  coverage measurement, the `jobs=1` auto-build pool pin and the above-`PARALLEL_MIN_FILES`
  fixture had all landed. The design rationale for the incremental rebuild moved to
  `docs/architecture.md` §3 rather than being dropped — it is shipped behaviour, not backlog.
- `parse._receiver_kind`, dead since `_receiver_meta` took over receiver classification; it called
  `_classify_receiver` with too few arguments to do what that function now does. Its docstring,
  which documented the `none`/`self`/`other` semantics, moved onto `_classify_receiver` itself.

## [2.2.0] — 2026-09-26

### Added

- **Per-client integration guides.** `docs/integrations/claude-code.md` (first-supported) covers
  install, verification, the six tools and their real argument ceilings, the five starter
  questions, the `CLAUDE.md` block that gets the agent to actually prefer the tools, and an
  explicit "what not to rely on". `docs/integrations/cursor.md` covers the same server and the
  three things that differ -- config file, scope model, and the rules file that is load-bearing
  there because Cursor's own search is good enough to answer without ever calling a tool.
  `tests/test_doc_consistency.py` pins the guides' quoted MCP bounds against `mcp.py`, in context
  rather than as bare substrings: `str(MCP_MAX_HOPS) in text` passes for any value whose digits
  appear anywhere in the prose, which is not a check.
- **`docs/distribution/`** -- a demo-video script and recording plan, a before/after case-study
  template, launch-post drafts and design-partner outreach drafts. The posts and outreach are
  **unpublished drafts pending human approval** and say so; a test fails if that marker is edited
  out. Every number in them traces to `benchmarks/results.json` or `docs/limitations.md`, pinned
  by a test, because the product claim is trustworthiness and a launch post that overstates the
  call graph's completeness contradicts the thing being sold.
- **Standard trust metadata on every graph edge** (`edge_schema_version: "2"`). Before this,
  only `CALLS` carried enough to audit a claim: `CONTAINS`, `DEFINES`, `IMPORTS` and `INHERITS`
  were bare `(src, dst, type)` triples, so "why do you think this file imports that one" had no
  answer in the artifact. Every edge now carries `method` (`tree-sitter/<lang>`, `name-resolver`,
  `filesystem`, `git-log` — so a consumer can distrust one extraction path rather than a whole
  edge type), `confidence`, and **`evidence`: the `{path, line}` where the relationship is
  written**. Verified, not asserted: `tests/test_output_schema.py` opens each cited line and
  checks the relationship is on it. `evidence` is `null` for `CONTAINS` and `CO_CHANGE` — a file
  being in a directory is not written anywhere, and inventing a line for it would be the
  fabricated citation this schema exists to prevent. `confidence` is defined precisely as
  P(`dst` is the correct target | the relationship at `evidence` exists), which is what lets an
  ambiguous name split 1/n across candidates while the call site stays certain; it never encodes
  dynamic dispatch, which `call_kind` carries. Normalisation happens at the single `add_edge`
  chokepoint so a future edge type cannot ship as a bare triple.
- **A "Confidence and limitations" segment on every `rag --answer`.** Computed by repo2graph
  from the pack that was actually sent, never asked of the model — a model rating its own
  confidence produces a number with no referent, and it cannot know what retrieval never showed
  it. Reports what the answer rests on, how many of the edges used were ambiguous, whether the
  budget truncated the pack (an answer from a truncated pack can be wrong *by omission*, and
  nothing else in the output would say so), and the standing limits. Same shape every time,
  including when there is nothing to caveat: a section that appears only when something is wrong
  teaches readers to skip it. Machine-readable form: `limits.confidence_report(pack)`.
- **`repo2graph bug-report`** — a diagnostic bundle that is useful to a maintainer and safe to
  post. Environment and versions, the non-passing `doctor` checks, index shape and freshness,
  and an edge-quality histogram (by type, by method, by confidence bucket) — often what actually
  explains a bad answer. **No file content, at any setting.** No environment variable values, no
  remote URL, no repository or branch name, no absolute paths. File paths are off by default (a
  path like `billing/stripe_migration_v2.py` says a lot about a private repo); changed files
  appear as 8-character fingerprints, and `--include-paths` opts in. The commit sha *is*
  included: it makes a wrong edge reproducible against a public repo and reveals nothing a
  private repo's own history does not.
- **Three new issue templates** — Stale index, Parser failure, Answer unhelpful — completing the
  five feedback categories, which now match `bug-report --category` one-to-one
  (`tests/test_output_schema.py` fails if a category has no template to file under). The
  existing edge template gained the category selector and the bundle field.
- **`docs/OUTPUT_SCHEMA.md`** — the contract for edge records, what `confidence` means and does
  not mean, where each surface puts its citations, and what the bundle does and does not carry.
- **`repo2graph index-status`** — one report joining `manifest.json`, `stats.json` and the working
  tree: the indexed commit and branch, when the index was built, file/symbol/edge counts, detected
  languages, what discovery skipped and why, parse failures, the index's size on disk, and whether
  the tree has moved since the build. `--json` for CI, and `--check` to exit 1 when the index is
  not current — which turns "the committed index matches this commit" into a reviewable gate.
  Freshness is `current`, `stale` or `unknown`, the last meaning nothing could be checked; "I could
  not tell" is a different claim from "it is out of date" and reporting the second when you mean the
  first trains people to ignore the field. `doctor`'s Index Freshness check and this command share
  one implementation (`status.compute_freshness`), pinned by
  `test_doctor_and_index_status_never_disagree`.
- **Git-aware provenance.** `source_revision` now records `base_branch` (from
  `refs/remotes/origin/HEAD`, falling back to the first of `main`/`master`/`develop`/`trunk` that
  exists — CI checkouts routinely lack the former), `merge_base`, `commits_ahead_of_base`, and a
  `dirty_files` count alongside the existing `dirty` flag.
- **`build --exclude-group NAME`** — named exclusion groups (`generated`, `vendor`, `build`,
  `dependencies`, `sensitive`, `all`), repeatable and composable with `--exclude`;
  `--exclude-group help` prints what each covers and builds nothing. One authored table
  (`exclusions.GROUPS`) backs both this flag and `doctor`'s "Generated / Vendored Code" check, so a
  shape the check can flag is always a shape the flag can exclude — the check's remediation now
  names a group rather than reconstructing globs. Patterns use `**/vendor/**`, not `vendor/**`:
  `parse._glob_re` anchors a pattern containing "/" at the repository root, so the latter misses
  `packages/web/vendor/...`, which is where a monorepo keeps all of it. Every glob is asserted
  against representative paths.
- **`docs/INDEXING.md`** — the pipeline, the determinism guarantees and what backs them, the
  four exclusion layers, how staleness is computed, and the failure-mode table.
  **`docs/rfc-incremental-indexing.md`** — measurements and a proposal.
- **`tests/test_determinism.py`** — reproducibility across five axes: two builds of one tree,
  `--jobs 1` vs `--jobs 4`, filesystem enumeration order, git vs `os.walk` discovery, and
  `--incremental` vs full.
- **`repo2graph demo`** — the command to run first. It writes a small bundled repository (an
  orders service: routes → auth guard → rules → SQL store, plus a test module and a JS client)
  into a scratch directory, builds a real index over it through the same `build()`/`dump_all()`
  path the `build` subcommand uses, and answers the five starter questions against it. No
  network, no API key, no repository of your own, nothing to configure. `-o DIR` and `--keep`
  leave the repo in place to poke at; `--full` prints each answer whole instead of its citation
  table plus the first cited block. The fixture lives as source strings in `repo2graph/demo.py`
  rather than as package data, so it is present under `uvx`, `pip`, Docker and a git checkout
  alike — a `package-data` entry is one edit away from silently dropping out of the wheel.
- **Five starter questions, authored once.** `demo.STARTER_QUESTIONS` is the single source for
  the prompts in `README.md`, `docs/quickstart.md` and the demo itself; each carries the
  copy-paste template for the reader's own repo, the form the demo actually runs, and the one
  line saying what it demonstrates. `tests/test_doc_consistency.py` fails if a docs copy drifts,
  and `tests/test_demo.py` asserts each question still cites the file that answers it — path
  membership hand-derived from the fixture source, never a value the code under test produced.
- **`docs/quickstart.md`** — two minutes from nothing installed to a cited answer, with the
  expected output at each step, the five prompts, the MCP one-liner, and a symptom → `doctor`
  check → fix table.
- **Six new `doctor` checks**, covering the rest of what a first run gets wrong:
  **uv / pip availability** (absent uv is not an error — only the `uvx` one-liner needs it —
  but neither uv nor pip is); **index freshness** (the manifest's commit against `HEAD`, the
  discovered file set against `index.state.json`, and a real sha256 for any file whose mtime is
  newer than the manifest's, so a checkout that rewrites every mtime does not read as stale);
  **parser coverage** (parse errors and grammar-less files *in this index*, as opposed to
  whether the grammars load at all); **ignored paths** (discovery mode and per-rule skip counts,
  warning past two thirds — the signature of a repo whose source sits under a
  `DEFAULT_SKIP_DIRS` name and therefore indexes cleanly while answering nothing);
  **generated / vendored code** that made it *into* the index, by path, by name and by
  `@generated`/`DO NOT EDIT` header, with the `--exclude` globs to rebuild with; and **MCP
  client configuration**, which finds the Claude Code, Claude Desktop, Cursor and Windsurf
  config files and catches the four failures that all surface to the user as "server failed to
  start" — a `command` not on `PATH`, `uvx` without `--from "repo2graph[mcp]"`, a relative or
  non-existent repository path, and JSON that does not parse. It never reads or echoes an
  entry's `env` values. Every scan over an index is bounded (`MAX_NODE_LINES`,
  `MAX_FRESHNESS_FILES`, `MAX_GENERATED_CONTENT_SCANS`), because `doctor` is the documented way
  to inspect an index built somewhere else.
- **`docs/THREAT_MODEL.md`** — the page the five existing security documents now hang off, and what
  issue #263 was actually asking for. Assets, five trust boundaries, and per-surface attacks with
  the mitigation and the open gap for each: hostile repository, hostile index (an index is
  untrusted input per `GHSA-6wrx-c2rg-mvm9`), prompt injection through retrieved source, secrets
  reaching the index, the HTTP MCP surface, and supply chain. Includes an explicit out-of-scope
  list and a table of every open security-relevant issue against the surface it belongs to, so the
  page does not read as though the surface is closed.
- **`docs/secure-configuration.md`** — copy-paste configurations: exclusion globs worth adding
  beyond the defaults (Terraform state, Helm prod values, test fixtures with real data), a
  `--network=none` build that *proves* the offline claim rather than asserting it, stdio and HTTP
  MCP, the Action, how to forbid `rag --answer` in a shared environment, deletion, and a checklist
  for a sensitive repository.
- **`docs/privacy-audit-2026-09-25.md`** — the data-handling audit behind the above: every outbound
  path and every write location enumerated from the code. 12 claims checked, 9 held as written,
  3 were incomplete and are corrected, none was false.
- **Repository governance docs.** **`docs/ARCHITECTURE.md`** — the contributor-facing module map
  (what each of the 27 modules owns, which way dependencies run, the two import cycles
  `export`↔`viz` and `mcp`↔`http_server`↔`tasks`, that `langs`/`walker`/`layout` are re-export
  shims rather than modules, and where a change of each kind goes).
  **`docs/parser-development.md`** — adding a language end to end: `LangConfig`'s four keys, how to
  find real tree-sitter node types, `_BASE_NODES` for inheritance clauses, optional per-language
  import resolution, the two tests to write, and the six documents a test will fail without.
  **`docs/TRIAGE.md`** — what makes an issue workable, the triage buckets, what qualifies as
  `good first issue`, and the proposed label taxonomy. **`docs/COMMUNITY.md`** — issues vs.
  Discussions routing and the Discussions categories. **`docs/good-first-issues.md`** — seven
  starter tasks, each with a file-and-line pointer, acceptance criteria, and the specific catch
  that makes it harder than it reads.
- **`docs/issue-triage-2026-09-25.md`** — a full pass over all 84 open issues. Classifies every one
  into a single bucket (15 bug, 29 enhancement, 2 documentation, 8 chore/ci/refactor, 2 duplicate,
  21 needs-reproduction, 4 proposed out-of-scope, 3 epic), and records what the pass turned up:
  two duplicates (#295⊂#315, #291 superseded by #407), five issues describing behaviour that
  already exists or is documented as deliberate (#289's edge filters, #283's MCP ceiling, #263's
  deployment docs, #287's residual-chunk threshold, #349's documented import cycle), and four
  issues about the same budget vocabulary with none referencing another. Drafted replies included;
  **nothing was applied** — no issue was closed, relabelled or commented on.
- **Two issue templates.** `incorrect_edge.yml` for a wrong or missing `CALLS`/`IMPORTS`/`INHERITS`
  edge, which gates on the documented blind spots (dynamic dispatch, reflection, DI, generated
  bindings) and on index freshness before the report is filed; and `language_support.yml`, which
  asks for the tree-sitter node types and points at the parser guide.
- **`tests/test_i18n_consistency.py`** — the first guard on any relationship
  between the six READMEs, which is why all six had drifted together. 25 cases
  pin, across every language at once: that each translation is linked from the
  English switcher; that every `LANG_CFG` grammar appears in every README (the
  exact drift recorded under *Changed* below); that `GraphRAG` never appears
  above the `## 📐` architecture heading; that `GraphRAG`, `BM25`,
  `pack_context()`, `AST` and `RRF` never appear before the `## 👥` persona
  heading; and that each file still carries the positioning anchors
  (`explain retrieval`, `build --incremental`, `[cite:`, `CO_CHANGE`,
  `repo2graph-mcp`). Emoji section markers are the boundary because they are the
  only headings identical in all six files. No assertion compares one README's
  prose to another's — a translation legitimately differs in every sentence.
  `test_doc_consistency.py`'s language-token map was hoisted to a module-level
  `LANGUAGE_TOKENS` so both suites share one source of truth.
- **`repo2graph impact`** — architectural impact analysis for a pull request, a branch or a
  unified diff, answered out of the graph rather than out of the diff. It intersects diff hunks
  with symbol spans to name the symbols that actually changed, then walks the graph for the
  callers, tests, modules and dependency paths that reach them, and reports which changed
  symbols are public API, which are disconnected from everything else in the diff, and a risk
  level with the evidence behind it. `--base`/`--head` for refs, `--diff FILE` or `--diff -` for
  a diff on stdin, `--max-depth` for caller hops, `--min-confidence` to drop ambiguous `CALLS`
  edges, `--write` for a file, and four `--format`s: `markdown`, `json`, `pr-comment` and
  **SARIF v2.1.0** for Code Scanning. The guardrails are the point: a claim is phrased as what
  the graph can support, never as definite runtime breakage, and `guardrails.stale_index_notice`
  says out loud when the index is not the tree the diff belongs to — the failure mode that
  otherwise looks exactly like a clean run. **`PR_IMPACT.md`** is the guide; the three committed
  fixtures under `tests/fixtures/impact/` pin the shape of each output format.
- **MCP tool `repo_impact`** — the same analysis as the sixth tool on the server, with its
  arguments clamped in the handler and its *output* bounded to the same 12k-token ceiling
  `repo_search` holds itself to, emitting a valid-JSON envelope for `format=json` rather than a
  cut that stops parsing.
- **`.github/workflows/pr-impact.yml`** — posts the blast radius on every PR as prod-igy, the
  repository's existing PR assistant, and uploads the SARIF to Code Scanning. It builds the
  index on the **head/merge** commit, never the base: an index built on the base cannot contain
  a file the PR adds, and its line numbers belong to a different version of every file the PR
  touches, so added files read as unreachable orphans and modified symbols resolve against the
  wrong lines — a green run with plausible, wrong numbers.
- **A five-archetype benchmark and regression corpus.** `benchmarks/corpus/` holds five
  self-contained repositories chosen for the shapes real answers break on — `python_backend`
  (layered FastAPI-style service), `ts_app` (Express-style controller/service/model stack),
  `frontend_app` (React components, hooks and context), `modular_monolith` (cross-domain events
  between six bounded contexts) and `dynamic_patterns` (registry, factory, dispatcher and barrel
  re-export, i.e. the call sites the graph is documented to miss). `benchmarks/tasks.json`
  defines 25 reproducible tasks with ground truth; `scripts/benchmark_runner.py` scores
  repo2graph against lexical search and a multi-hop agent baseline on correctness, citation
  accuracy, latency and context footprint, writing `benchmarks/results_v2.json`.
  `.github/workflows/benchmark.yml` runs it as a regression gate on Ubuntu and Windows.
  **`BENCHMARK.md`** documents the corpus, the tasks and the methodology.
- **A language quality scorecard and the roadmap behind it.**
  `scripts/generate_language_scorecard.py` audits every supported grammar on parser coverage,
  symbol-extraction breadth, call resolution, import resolution, test-to-implementation linking
  and framework-specific edges — read out of the code rather than out of a claim in a table
  (`--json`, `--detail`, `--output`).
  **`LANGUAGE_SUPPORT.md`** is the resulting strategy document — the tiering, what "supported"
  means per tier, and which ecosystem relationships (routes, test links, DI bindings, ORM
  entities) are syntactically invisible today. Four RFCs under `docs/rfcs/` work the plan
  through for the relationship graph, TypeScript/JavaScript, Python and the JVM-vs-Go choice;
  `docs/ROADMAP_LANGUAGE_ISSUES.md` breaks it into filed work.
- **`npm/` — an npm launcher for the MCP server**, so a Node-first editor can start it without
  the user having to know there is a Python package underneath. `npx repo2graph-mcp` ships no
  server code: it walks `PATH` itself and hands off, in order, to `uvx --from "repo2graph[mcp]"`,
  an already-installed `repo2graph-mcp`, or `pipx run --spec "repo2graph[mcp]"`, and otherwise
  prints the install instructions and exits non-zero — it never installs a Python toolchain
  behind the user's back. Every message it emits goes to stderr, because the MCP transport is
  stdio JSON-RPC and anything on stdout corrupts the stream.
  `tests/test_npm_launcher.py` pins the resolution order and the failure messages.
- **`repo2graph/schema.py`** — `TypedDict` shapes for every public record (`NodeRecord`,
  `EdgeRecord`, `ChunkRecord`, `NeighbourEdge`, `RetrievalResult`, `PackResult`,
  `EntrypointRecord`, `ManifestRecord`). It documents a contract rather than enforcing one:
  the producers keep returning `dict[str, Any]` on purpose, because a node's dict grows
  type-specific keys. Import it to statically check code that *consumes* the artifacts.
  `tests/test_schema.py` is the drift detector — it builds a real index and fails if a field
  declared required here is missing from a real record.
- **`CITATION.cff`**, so the repository can be cited, and
  **`docs/testing/test-suite-optimization.md`**, which records the audit behind the suite
  consolidation below.

### Changed

- **The README and all five translations carried the two errors corrected
  elsewhere in this release.** Their Security sections said `rag --answer` was
  "the one opt-in exception" to making no network calls — the same
  under-statement corrected in `PRIVACY.md`, and the more visible one, since the
  README is the front page. All six now distinguish "makes a network call" from
  "sends your code": four commands can reach the network and only `--answer`
  transmits anything of yours. Their contributing blocks all said
  `make lint test`, which runs two of the four gates CI runs; all six now say
  `make lint format-check typecheck test`, and the English one states the branch
  model. The README's "good first issues" pointer went to `docs/BACKLOG.md`,
  which does not have such a section; it now points at
  `docs/good-first-issues.md`.
- **`CODE_OF_CONDUCT.md` says what enforcement means on a one-maintainer
  project.** The Contributor Covenant text implies a body that does not exist
  here: the person who receives a report is the person who acts on it, and if the
  report concerns that person there is no internal escalation — GitHub's own
  abuse reporting is the independent route. Also states plainly that a security
  vulnerability is not a conduct issue and the conduct email is the wrong channel.
- **`docs/PRIVACY.md` corrected on three counts, all under-statements of scope rather
  than failed guarantees.** It described **two** opt-in network exceptions; there are
  **four** outbound paths — `rag --answer` (the only one that transmits source),
  `repo2graph github` (clones), `repo2graph embed` (downloads a ~90 MB model from
  huggingface.co on first use), and the OIDC JWKS fetch. It said every disk artifact
  is written only inside `-o`, which is true of `export.py` but not of the package:
  the build lock lands *beside* the output directory (`<repo>/..r2g.r2glock` for
  `-o .r2g`), `repo2graph github` clones into the system temp dir, and the embedding
  model caches under `~/.cache/huggingface/`. And its environment-variable table
  omitted `GOOGLE_API_KEY`, `GH_TOKEN`/`GITHUB_TOKEN`, `R2G_AUTH_TOKEN` and the two
  Windows path variables while stating no others were read — `R2G_AUTH_TOKEN`
  particularly mattered, since it is the way to pass the HTTP bearer token without
  putting it in argv where `ps` can read it. Added: a "Deleting everything" section
  covering all four locations, a "Keeping sensitive files out" section, and an
  explicit bar for any future analytics proposal (opt-in, disclosed before the first
  byte, and the no-socket tests extended rather than weakened).
- **`.github/CONTRIBUTING.md` corrected on two points that would have cost a
  contributor a round trip.** It said to fork and branch from `main`; feature and
  fix PRs target **`develop`**, and `main` only moves via a promotion PR or the
  release bump. And it listed two lint commands where CI runs three —
  `ruff format --check .` is a gate separate from `ruff check .`, and
  `make lint` alone does not include it. Also added: a routing table to the new
  guides, the full CI gate list, the test house style (pin literal values; prove
  a new test is a detector), and a pointer to the starter tasks — the "Good first
  issues" section previously said none were filed.
- **`.github/SECURITY.md` leads with how to report.** Reporting was the last
  section of seven; it is now the first, with a direct private-advisory link,
  acknowledgement and disclosure expectations, what to include, an explicit
  in-scope list, and the three things that are documented behaviour rather than
  vulnerabilities (a missing edge, a `1/n` ambiguous `CALLS` edge, a stale index).
- **`docs/publishing.md` documents the branch model and a pre-release checklist.**
  The automated release flow was covered; what was missing was that `develop` is
  promoted to `main` first, that `develop` is protected from the repo-wide
  auto-delete because promotion PRs use it as the head branch, and the six things
  to verify before cutting.
- **The bug and feature templates.** Bug report now gates on index freshness and
  on `docs/limitations.md`, asks for `repo2graph doctor` output, and redirects
  edge reports to the new template; its version placeholder was stale at `1.5.1`.
  Feature request became **Feature proposal** and now asks which surface it lands
  on, for one checkable acceptance criterion, and whether the filer wants to
  implement it. The issue chooser's contact links now route questions, support,
  ideas and showcases to Discussions.
- **Positioning rewritten around one outcome: "give coding agents trustworthy,
  cited answers about unfamiliar codebases."** The README hero no longer opens on
  "AST-driven code graphs & zero-dependency GraphRAG"; `GraphRAG`, `AST-driven`,
  `BM25` and `pack_context()` now appear only in "Architecture & token economics"
  and below. Three sections are new: **Who it's for** (four personas — onboarding
  developer, coding-agent user, PR reviewer, maintainer — each with the first
  command to run), **Why repo2graph instead of grep or vector search?** (a
  three-way table that concedes grep is the right tool for a literal string), and
  **What it does — and what it does not** (eight limitations on the first-time
  reader's path, not only in `docs/limitations.md`). The same outcome sentence now
  drives the PyPI summary (`pyproject.toml`), the MCP registry entry
  (`server.json`) and the Action's Marketplace blurb (`action.yml`); eight
  audience-facing PyPI keywords were added. The rationale, the jargon policy, the
  per-surface before/after audit and ready-to-paste copy for the surfaces that are
  not files in this repository (GitHub description and topics, the landing page)
  are in the new root **`POSITIONING.md`**.
- **`docs/limitations.md` gained two limitations that were real but undocumented:**
  dependency injection (the `CALLS` edge lands on the interface declaration or
  fans out across every same-named implementation, never on the class the
  container injected) and **stale indexes** (the index is a snapshot, nothing
  watches the filesystem, and `repo2graph doctor` checks index integrity and
  vector drift — not whether your working tree moved on). `docs/why-graph.md`
  gained an embedding-search section; `docs/architecture.md`'s "when to use" bullets
  became a persona routing table.
- **The parsed-grammar count is 17 everywhere.** `docs/comparison.md` said 15 in
  two places, the README's comparison table said 16, and all five translated
  READMEs said "16 grammars / 28 extensions"; `LANG_CFG` has held 17 grammars
  and 29 extensions since Lua landed.
- **The five translated READMEs carry the new positioning.**
  `docs/i18n/README_{de,es,fr,ja,zh-CN}.md` were retranslated — not reduced to a
  stub link — for the hero, the intro, the persona table, the grep/vector
  comparison and the does/does-not table, at the same level of abridgement they
  already used.
- **CI reorganised so a red check names what broke.** Lint, format, type check and the version
  surfaces moved out of the test matrix into a dedicated **Code Quality & Static Analysis** job
  that runs once instead of eleven times, and every job carries a descriptive name — *Test Suite
  (windows-latest, Python 3.13)*, *Windows CP1252 Non-UTF8 Pipeline Compatibility*, *Package
  Distribution & MCP Stdio Smoke Test*, *GitHub Action Composite Integration Test*, *Upstream
  Dependency Drift Canary* — rather than a job id. Jobs write a step summary with the numbers
  worth reading (branch coverage, benchmark deltas, audit findings), `PYTHONUNBUFFERED=1` so a
  hung job's logs are not still in a buffer, and uploaded artifacts carry explicit retention.
- **The test suite runs in parallel.** `pytest-xdist` is a `[dev]` dependency and `-n auto` is
  the default in both the `Makefile` and CI: ~1,700 mostly-independent cases with no shared
  database or fixture state parallelise almost linearly — 134s serial to 36s on 16 cores, 49s
  on a 4-vCPU runner. `make test-serial` is the escape hatch, because xdist reorders output and
  a failure is easier to read serially. `[tool.coverage.run] parallel = true` is what lets the
  workers' data combine. An audit of all 1,730 collected cases across 44 files backs this;
  `docs/testing/test-suite-optimization.md` records what it found.

### Fixed

- **The same tree indexed on two machines produced different artifacts.** Discovery order *is*
  artifact order — nodes are emitted as files are parsed, and edges and chunks follow. `git
  ls-files` sorts its output; `os.walk` returns whatever the filesystem hands back, alphabetical
  on NTFS and hash order on ext4 with `dir_index`. So a non-git build (a Docker image without git,
  a source tarball, a plain folder) produced `nodes.jsonl`, `edges.jsonl` and `chunks.jsonl` that
  differed byte-for-byte across machines while describing an identical graph — and no same-machine
  A/B could see it, because on NTFS the unsorted and sorted orders coincide. `discover()` now
  sorts both sources by the resolved path's **posix** form (`str(Path)` would sort on `\` on
  Windows and `/` elsewhere, which is the same divergence one level down). `--max-files N` made
  this worse than untidy: it takes the first N in discovery order, so two machines indexed
  *different subsets* of one tree.
- **Every build of a clean repository recorded `dirty: true`.** `BuildLock` writes
  `..r2g.r2glock` and `dump_all` stages artifacts in `..r2g.staging.<pid>.<hex>/`, both *beside*
  the output directory so they survive the transactional swap — so `.r2g/` in `.gitignore` covers
  neither, and provenance is captured from inside both windows. The manifest blamed the user's
  tree for repo2graph's own scratch files. Only untracked (`??`) entries are filtered; anything
  git is tracking is the user's, whatever it is called.
- **A build with any `--exclude` reported itself stale the instant it finished.** Freshness
  re-runs discovery to compare the tree against the index, and it did so with *default* filters —
  so every file the build deliberately excluded came back as newly added. `index.state.json` now
  records the filters the build actually used (`filters`), because there is nowhere else to
  recover `--exclude-group generated` from once the build exits, and the comparison applies them.
  An index written before that field existed falls back to defaults and says so rather than
  silently reporting phantom additions.
- **POSITIONING.md's stale limitation #6.** It said `doctor` "checks integrity and vector drift,
  not working-tree drift" -- true until `index-status` and the shared freshness check started
  detecting exactly that. Corrected to say what is now true *and* what still is not: detection is
  not subscription, and a file edited with its mtime preserved and left uncommitted is still
  missed.
- **The bug-report bundle could leak an absolute path through a diagnostic note.**
  `compute_freshness` interpolates an exception message into its notes, and an `OSError` carries
  the path that failed -- so a discovery failure put an absolute path *including a filename* into
  a bundle whose entire premise is that it contains neither. The happy path produces no such
  note, which is why the other privacy tests did not see it. Free text bound for the bundle is
  now scrubbed at the boundary rather than in each producer: the guarantee has to hold for prose
  written by code that has never heard of the bundle, including code added later.
- **The MCP `repo_neighbours` tool presented an ambiguous edge as fact.** It showed where the
  *neighbour* was defined but not the edge's own `evidence` -- so for "what calls this" an agent
  got a list of definitions with no way to open the lines that do the calling -- and it showed no
  confidence, so a name that matched three candidates read exactly like a unique resolution. Both
  are now in the output, the ambiguous ones marked `AMBIGUOUS <conf> of <n> candidates`. This was
  the one surface an agent actually reads, and it was the one surface the new edge metadata had
  not reached.
- **`docs/reference.md` claimed `CALLS_EXTERNAL` carries no `confidence`.** True until every edge
  type gained the standard trio, and wrong afterwards; the page also did not mention `method` or
  `evidence` at all. `docs/OUTPUT_SCHEMA.md` separately claimed the MCP tools return per-result
  `path`/`start_line` fields -- they return markdown strings. Both corrected, and
  `tests/test_doc_consistency.py` now fails if the two pages disagree about the standard fields.
- **Four new docs were unreachable from `docs/architecture.md`**, along with `docs/ACTION_SECURITY.md`,
  which predates this work. A doc nobody can reach from the index is a doc nobody reads; a test
  now enumerates `docs/*.md` and fails on any page that is neither linked nor explicitly marked a
  working note.
- **`explain-path` echoed every exclude glob instead of the one that matched.** Tolerable with a
  handful of hand-written patterns; unreadable once `--exclude-group` expands to sixty. The
  command exists to report the single rule that decided a path, so it now names that one pattern
  and carries it as `matched_glob` in the JSON.
- **`repo2graph impact` reported every diff as empty**, with exit code 0. `get_git_diff` placed
  `--` *before* the revision, so `git diff -U0 -- main...HEAD` read the revision as a pathspec:
  no match, no output, exit 0, "0 files changed / LOW risk". Nothing caught it because no test
  let `get_git_diff` reach git — the whole module fed `parse_unified_diff` static text. On this
  repository the command now reports 208 changed files where it reported 0. The same silent
  `{}`-with-exit-0 failure came from a user's gitconfig: `diff.noprefix` or
  `diff.mnemonicPrefix` makes git emit a real diff that `DIFF_GIT_RE` matches nothing in, so
  both are pinned off per invocation. When both the base-only and the base...head forms fail,
  both errors are now reported instead of one command running twice.
- **`_validate_ref` rejected the ordinary ways to name a diff base.** Its allowlist turned away
  `HEAD~1`, `HEAD^` and `main@{u}` — all illegal as refnames, all legal as revisions — along
  with legal refnames containing `+`, `#`, `=`, `,` or non-ASCII. The actual requirement is only
  "no leading `-`", which is what blocks git option injection (`--output=`, `--ext-cmd=`), so it
  is now a denylist that says so.
- **`parse_unified_diff` mis-parsed a diff that quotes a diff.** Hunk *body* lines were tested
  against the file-header branches first, so `++ b/x.py` (arriving as `+++ b/x.py`) renamed the
  enclosing file and dropped its entry, `-- /dev/null` flipped a file's status to "added", and
  `++++` lines vanished from `added_lines`. Separately, `current_hunk` was reset only on a
  `DIFF_GIT_RE` match, so `diff --cc` output and git-quoted paths left the previous file's hunk
  open and charged their lines to it — and `analyze_diff_impact` selects changed symbols from
  exactly that set, so the report named symbols the diff never touched.
- **A pre-authentication ReDoS in the secret scanner.** `PEM_BEGIN_RE`'s label character class
  contains every character of the `PRIVATE KEY` literal that follows it, so repeated incomplete
  headers backtrack quadratically — about 90s of CPU for a 1 MB body, reachable *before*
  authentication (`http_server._reject` calls `emit()` unconditionally) and not avoidable with
  `AuditConfig(level="none")`. Bounding the quantifier takes that to 0.4s; every real PEM label
  still matches.
- **`repo_impact` clamped its inputs but not its output.** A wide diff rendered ~17.9k tokens
  straight into an agent's context, past the 12k ceiling every other tool holds itself to. It
  also relayed git's stderr, which names the server's absolute index path.
- **`_is_secret_path` missed four shapes**: `env.local`, `kubeconfig`, `id_rsa.bak`, and
  multi-segment backups such as `.docker/config.json.bak`. No file in this repository is newly
  excluded.
- **Response-cache keys retained the serialised request body**, before any handler's length cap
  — roughly 257 MB for 256 large calls, in a cache whose *values* are bounded. Keys are now
  hashed to a fixed 64 hex characters.
- **The zizmor workflow-security gate could not fail.** `zizmor --format sarif` exits 0
  regardless of findings (the plain form exits 12), and a real unsuppressed `self-repository`
  finding was already sitting behind it. Gating now runs as its own pass and the SARIF upload
  still happens when it fails. Three `zizmor.yml` ignore pins had drifted off the constructs
  they were written for, silently un-suppressing one finding and leaving two as dead config;
  `lockfile.yml` dropped an unused `pull-requests: write`.
- **`impact --no-auto-build` was a dead flag**, declared with `dest="auto_build"` and never
  read, so a first run died with "no index at .r2g" and the documented default could not
  happen. CI was unaffected because the workflow builds explicitly, which is how it shipped
  green. `--diff -` was documented twice, including a copy-pasteable
  `git diff main...HEAD | repo2graph impact --diff -`, and exited "diff file - does not exist";
  it is now implemented, reading bytes and decoding utf8/surrogateescape so a cp1252 Windows
  stdin cannot raise before the diff is parsed.
- **Impact citations rendered as a Python dict.** Edge `evidence` is a `{"path", "line"}`
  record, but `impact.py` treated it as a `"path:line"` string, so Markdown printed
  `[cite: {'path': ..., 'line': 878}]` and the JSON disagreed with the committed sample
  fixture. The line-extraction guard `":" in evidence` was testing a mapping's *keys*, so a
  call site's line never won over the symbol's `start_line`. Both now route through
  `edgemeta.cite`. The reason 28 passing tests saw none of it: `MockIndex.add_edge` bypassed
  `edgemeta.normalize` and stored `evidence` as a string, so every citation assertion was
  checking the mock's shape instead of the schema's.
- **`PR_IMPACT.md`'s flag table described a parser that does not exist** — `-i` marked
  "Required" when it defaults to `.r2g`, a `-w` short flag that never existed, and no
  `--out`/`--no-auto-build`. Two tests now pin the table against the real parser in both
  directions.
- **`LANGUAGE_SUPPORT.md` and `BENCHMARK.md` linked through `file:///e:/Github/repo2graph/`.**
  86 absolute Windows file URLs that resolve for nobody, render as dead links on GitHub, and
  disclose the author's local directory layout. All are now repo-relative.

## [2.1.0] — 2026-09-24

### Added

- **`repo2graph explain`** — three subcommands that answer "why did the graph say
  that?" without reading JSONL by hand. `explain edge <src> <dst>` reports every
  edge between two nodes in either direction, with each edge's own attributes and
  both endpoints' file locations, and says *which* node is missing when there is
  no edge. `explain node <id>` gives a node's metadata, in/out degree and chunks.
  `explain retrieval <query>` traces a query end to end: tokens, the BM25 short
  list with per-candidate matched terms and which of them became seeds, every
  graph hop walked out of those seeds, and the final chunks tagged `seed` or
  `expanded_neighbor`. All three take `--json` (Issue #309).
- **Lua**, the seventeenth grammar with full treatment — functions, classes and
  calls — bringing the extension count to 29 (Issue #77).
- **In-repo import resolution for eight more languages.** `IMPORTS` edges now
  resolve to files for Rust, C#, PHP, Kotlin, Scala, Swift, Ruby and Bash, where
  before only Python, JS/TS, Go, Java and C/C++ did. Rust understands `crate::`,
  `super::`, `self::` and the crate name read out of `Cargo.toml`'s `[package]`;
  PHP maps PSR-4-ish `App\` prefixes onto `app/` and `src/`; Ruby distinguishes
  `require_relative` from `require`; Bash resolves `source`/`.` against the
  sourcing file's directory (Issue #355).
- **Structured import extraction for Swift, Ruby and Bash**, so those languages
  contribute modules, names and aliases to `ImportDetail` rather than only a raw
  string (Issue #343).
- **`repo2graph completion [bash|zsh|fish]`**, printing the shell setup line for
  tab completion. Completion itself comes from `argcomplete`, a new optional
  extra: `pip install "repo2graph[completion]"`. Nothing is required for the CLI
  to work without it (Issue #356).
- **An official `Dockerfile`** — multi-stage, non-root (10000:10000), and
  compatible with a read-only root filesystem and `--cap-drop=ALL`, matching the
  hardening `docs/ENTERPRISE_DEPLOYMENT.md` already asked operators to apply
  (Issue #327).
- **`--cochange-min`**, and CO_CHANGE edges that carry their own provenance. The
  co-change threshold was a hardcoded 3; it is now a flag, and every emitted edge
  records `cochange_count`, `sampled_commits` and `min_pairs` so a reader can see
  what evidence produced it and at what setting. `stats.json` gains
  `cochange_sampled_commits` and `cochange_min_pairs`. The docstring on
  `add_cochange` now states the whole formula — depth cap, `--no-merges`, the
  25-file bulk-commit filter, path filtering and the threshold — in one place
  (Issue #280).
- **`--allow-auto-build`** for `repo2graph-mcp`, which re-enables auto-building a
  missing index in HTTP mode. See the note under Changed (Issue #265).
- **Four new GitHub Action inputs.** `incremental`, `parse-policy` and
  `max-call-candidates` expose build flags that were previously CLI-only (Issues
  #346, #311). `commit-force` makes the push to `commit-branch` a plain push
  instead of a force-push; alongside it, the action now refuses outright to push
  from a fork pull request and warns on `pull_request`/`pull_request_target`,
  with the reasoning written up in `docs/ACTION_SECURITY.md` (Issue #310).

### Changed

- **HTTP mode no longer auto-builds a missing index.** Read-only network tool
  calls could previously trigger parser execution, file writes and git
  interactions on a server an operator had only pointed at a directory. A tool
  call against an unindexed directory now returns 503 with instructions instead.
  **Upgrade note:** an HTTP deployment that relied on the first tool call
  building the index must either pre-build it or pass `--allow-auto-build`.
  Local stdio mode is unchanged — it still builds on first use (Issue #265).

### Fixed

- **The version bump covered five files; the version was written in eleven.**
  `bump_version.py` rewrote `pyproject.toml`, `server.json`,
  `repo2graph/__init__.py`, `CHANGELOG.md` and `uv.lock`, and
  `check_version.py` verified the first three. Neither knew about the
  *documented* surfaces, so after 2.0.0 shipped the README still told users to
  write `uses: Srinivasan-78/repo2graph@v1` and described `@v1` as following
  "every 1.x release" — a live instruction to pin to a dead release line — while
  `docs/ENTERPRISE_DEPLOYMENT.md`, which tells operators to pin rather than
  float, showed `repo2graph[mcp]==1.6.0`. 29 stale sites across 7 files, now
  corrected to 2.0.0.
  The list is one table, `scripts/version_surfaces.py`, read by the bump, by the
  check, and by `publish.yml`'s `--files` (previously five hand-typed paths, one
  place for the same drift to recur). It is an allowlist, not a glob:
  `benchmarks/results.json` and `examples/*/manifest.json` record which version
  *produced* an artifact, and `docs/github-action.md`'s `repo2graph>=1.4,<2`
  illustrates the form of a range spec — a bump must leave all of those alone,
  which is asserted. A surface whose pattern matches nothing is now an error
  rather than a silent pass, since that is how the `@v1` drift went unnoticed.
  `check_version.py` also runs in CI now; it was a pre-commit hook and a
  release-time step and nothing in between, so it only fired for contributors
  who had installed pre-commit, and otherwise first fired at the point its own
  docstring calls "a burnt version number that PyPI will not let you reuse".
  `bump_version.py` now fails rather than warns when `uv` is missing, because
  the pypi job installs with `uv export --locked`.
- **`explain retrieval` traced a walk the retrieval never made.** It called
  `Index.expand()` without `edge_dirs`, so it inherited `DEFAULT_EDGE_DIRS`
  (`DEFINES: ("in",)`, `IMPORTS: ("out",)`, `INHERITS: ("out",)`) while the
  `Index.retrieve()` it printed twelve lines later passes `ALL_EDGE_DIRS` — the
  narrowing AGENTS.md already documents, in a new caller. The command reported
  `Runner.run → Runner DEFINES in` for a chunk that came back labelled
  `DEFINES out of main.py`, and dropped every DEFINES-out / IMPORTS-in /
  INHERITS-in hop from the trace entirely. Its seed list was also
  `list(a set)`, so the traced order — which is part of the traversal, since
  `expand()` walks its frontier in order under a per-hop cap — changed with
  `PYTHONHASHSEED`: three runs of one command, three answers. The seed loop now
  also honours `budget_chars` the way `retrieve()` does, so `selected_as_seed`
  cannot disagree with the seeds actually used on a large index.
- **The action's `parse-policy` input offered a value the CLI rejects.** It was
  documented and defaulted as `lenient`; `repo2graph build --parse-policy`
  accepts only `best-effort`, `warn`, `strict`. It survived because the step
  drops the value when it equals the default, so the one invalid value was also
  the one that never reached the CLI — any correction to that guard would have
  started forwarding it. Now `best-effort` throughout, with a test that reads
  the accepted values off the live parser rather than restating them.
- **Two builders could both hold the build lock.** `BuildLock` reclaimed a lock
  whose file was older than `stale_threshold` (1 hour) by unlinking it —
  regardless of whether the holder was alive. `_write_metadata` runs once, at
  acquire, so the file's mtime measures how long the holder has been *working*,
  not whether it is stuck: any build slower than the threshold was joined by a
  second one. Because `flock`/`msvcrt.locking` attach to an open file rather
  than a path, the second builder's lock on the freshly created file conflicted
  with nobody, and `dump_all`'s directory swap then ran twice over one index.
  A second, narrower instance of the same shape: `release()` unlinked the path
  unconditionally, so a waiter that opened the path just before that unlink
  locked a now-nameless file while the next process created and locked a new
  one. The OS lock is now the only authority on whether the lock is held — it
  is released by the kernel when its holder dies, so a lock file left by a
  crash is already acquirable and never needed reclaiming. `acquire()`
  additionally verifies that the descriptor it locked is still the file the
  path names, and `release()` only unlinks a name that still refers to its own
  file. `stale_threshold` now enriches the timeout diagnostic instead of
  licensing a takeover.
- **A failed index swap that also failed to roll back said nothing useful.**
  `_atomic_dir_swap` swallowed the restore error and re-raised the original, so
  an operator was left with a missing index and a `.<name>.backup.<pid>`
  directory they had no reason to look in. The raised error now names it.
- **The official image had no `git`.** `python:3.12-slim` does not ship it, and
  repo2graph shells out to git rather than reimplementing it: `walker.discover`
  prefers `git ls-files` and falls back to an `os.walk` that does not honour
  `.gitignore`, so the documented `docker run … repo2graph build /repo`
  indexed a different file set than every other way of running the same build,
  `--git-history` produced nothing, and `doctor` failed its own `check_git`.
  The runtime stage now installs git, and declares `safe.directory` through
  `GIT_CONFIG_*` rather than a config file, since the documented run is
  `--read-only` and mounts a host checkout owned by another uid.
- **`add_cochange`'s new formula docstring named the wrong cap.** It said
  `MAX_COCHANGE_COMMITS = 1000`; the constant is 5000, which is also what
  `docs/cli.md` tells operators.

### Security

- **Index files are read under a size ceiling.** `embed._npy_read` and
  `load_vectors`, `integrity.verify_artifacts` and `doctor` all read index
  files whole with `.read()`/`read_text()`. An index is routinely consumed from
  elsewhere — the `graph` branch, Action artifacts, `examples/` — and `doctor`
  on a received index is the documented way to check one, so those sizes are
  attacker-chosen and each read was an unbounded allocation driven by a file
  somebody else wrote. All five sites now go through `integrity.read_bounded`,
  which stats the open descriptor and refuses anything over its limit
  (`MAX_METADATA_BYTES` 256 MB for `manifest.json` and `vectors.meta.json`,
  `MAX_VECTORS_BYTES` 512 MB for `vectors.npy`). Bounding `vectors.npy` alone
  would not have closed this: `load_vectors` reads the sidecar first, so the
  whole allocation stayed reachable through that file.
- **`auth_modes` and `budget_tokens` are no longer redacted out of the audit
  log.** `SECRET_KEY_RE` matches by substring, so field names describing a
  *shape* — which auth is in force, how large a request was — were replaced
  with `[redacted:key:...]`, costing an operator the two fields most worth
  reading back and revealing nothing in exchange. A short explicit
  `NON_SECRET_KEYS` allowlist exempts them from the **name** test only; their
  values still go through the credential-shape, URL and path checks, so a
  token that turns up under one of those names is still redacted. The
  allowlist rather than a narrower regex: loosening the pattern would also stop
  matching names nobody has written yet, and that failure mode is a credential
  in a log.
- **The HTTP transport no longer tells a caller where its index lives.** Found
  by an audit of the transport, not reported. When no index exists,
  `open_index` raises `SystemExit` with a message written for an operator at a
  terminal that names the absolute index directory — twice — and `_call_tool`
  relayed `str(exc)` verbatim as the 503 body, so a caller (and the context
  window of any agent driving the server) received the host's filesystem
  layout. That is the disclosure `_public_repo_label` already refuses one
  endpoint over. The 503 stays actionable per #265 but uses placeholders
  (`repo2graph build <repo> -o <index-dir>`); the real directory goes to the
  audit log, which is server-side. The rest of the transport audit found no
  further issues: token comparison is constant-time, algorithm confusion is
  refused by an RSA-only table plus a `kty` check, `Host`/`Origin` are
  validated before the body is read, response headers are sanitised against
  splitting, bodies are `Content-Length`-only and size-capped with a
  `RecursionError` guard on deeply nested JSON, and the non-loopback bind
  guard fails closed.
- **Quadratic blowup scanning for PEM private keys (denial of service).** Found
  by a ReDoS pass over `secrets.py`, not reported. The `private_key` pattern was
  `BEGIN` followed by a lazy `[\s\S]*?` to an *optional* `END`, so every `BEGIN`
  whose `END` is missing re-scanned the entire remaining text before the
  optional group gave up — O(n²) in the number of `BEGIN` markers. Repository
  content is attacker-supplied on every build and `max_file_bytes` defaults to
  1.5 MB, so one committed file of repeated `-----BEGIN RSA PRIVATE KEY-----`
  lines cost roughly eight minutes of CPU per build (measured: 4× time per 2×
  input, 5.5s at 160 KB). `BEGIN` and `END` are now separate anchors paired by
  `_pem_spans` in one linear pass: the same 1.5 MB worst case takes 269 ms.
  Detection is unchanged — a complete block still spans `BEGIN` through `END`,
  an unterminated one still yields its header, and line-preserving redaction
  still holds. The other patterns were measured at the same sizes and are
  linear.
- **GHSA-mqm8-mc66-wjvj (high) — OIDC JWKS fetch could be downgraded to
  cleartext by redirect.** `auth._fetch_json` checked `https` on the URL it was
  handed, then called `urlopen`, which follows redirects using a handler that
  accepts `http`, `https` and `ftp`. An issuer's discovery document or
  `jwks_uri` could therefore `302` to `http://`, putting the signing keys on the
  wire in clear; an on-path attacker answering that request substitutes their
  own modulus and then satisfies every remaining check in the module — `alg`,
  `use`/`key_ops`, `iss`, `aud`, `exp` and a genuinely valid signature over
  their own key — to authenticate as any `sub`. Fetches now go through a
  module-level opener whose redirect handler refuses any non-`https` hop and
  caps redirects at 3. Affected deployments: `--auth-oidc-issuer` on the HTTP
  transport.
- **GHSA-f896-f643-87cf (medium) — `jwks_uri` was unconstrained.**
  `JWKSCache._resolve_jwks_uri` cross-checked the discovery document's `issuer`
  but took `jwks_uri` at face value, so one field in a document fetched over
  the network relocated the trust anchor for every authentication decision to
  any host. It must now share the issuer's scheme and host. The `issuer` field
  is also required rather than optional: the old `if declared and ...` skipped
  the mismatch check entirely when the field was absent, letting a document opt
  out of being compared by omitting it. RFC 8414 §3.2 makes it REQUIRED.
- **GHSA-6wrx-c2rg-mvm9 (medium) — `repo2graph doctor` was an arbitrary-file
  hash oracle.** `integrity.verify_artifacts` built each path to check as
  `out / rel_path` where `rel_path` is a key from the index's own
  `manifest.json` — untrusted input, since this project ships indexes on a
  `graph` branch, as Action artifacts and in `examples/`, with `doctor` as the
  documented way to check a received one. `pathlib` discards the left operand
  when the right is absolute, so an absolute key read any file the process
  could reach and echoed its real `sha256` into `report.errors`, while a
  missing file reported differently from a mismatching one, probing for
  existence. Keys that are absolute, or that resolve outside the index, are now
  reported as a corrupt manifest before anything is read. `checksums` keys were
  the only manifest-derived values used as paths; `written` and `entrypoints`
  were audited and are not.
- **`rag --answer` no longer lets a provider redirect walk off with the API key.**
  Found by sweeping the codebase for the class behind GHSA-mqm8-mc66-wjvj, not
  reported separately. `stream_answer` called `urlopen`, which follows
  redirects, and CPython's handler forwards every header except
  `content-length`/`content-type` to the new target whatever host or scheme it
  names — so a provider answering `302 http://elsewhere` was handed the
  `Authorization` / `x-api-key` / `x-goog-api-key` header in clear. It also made
  `_disclose` untrue, since the hostname printed to stderr before the first byte
  would not be where the request ended up. Provider redirects are now confined
  to the same origin, may not downgrade https to http, and are capped at 3; an
  http-to-https upgrade on the same host is still allowed, because `OLLAMA_HOST`
  is legitimately plain http. Sweep result for the three advisory classes:
  `auth.py` and `answer.py` were the only redirect-following calls (no others
  exist), `integrity.py` held the only untrusted path join, and there is no
  archive extraction, no `pickle`/`eval`/`yaml.load`, and no `shell=True`
  anywhere in the package.
- `secrets.scan_content_secrets` returns `(type, start, end)` spans instead of
  `(type, start, end, matched_text)`. No caller ever read the fourth element --
  `redact_content` wanted only its newline count and `chunks._process_chunk_content`
  reports `f[0]` -- so every scan built a list of live credentials that existed
  purely to be discarded, one `emit(..., findings=findings)` away from becoming
  the leak the module exists to prevent. Callers needing the bytes hold `text`
  and can slice the span. Internal API: not exported from `repo2graph.__all__`.

## [2.0.0] — 2026-09-22

### Removed

- `claude-code-review.yml` and `claude.yml`, and with them all automated code
  review. `claude.yml` had no author gate of any kind: any commenter, including
  a first-time contributor, could start a 30-minute model run by typing
  `@claude`. `claude-code-review.yml` excluded fork PRs entirely to keep its
  token away from untrusted heads, so it never reviewed the contributions most
  worth reviewing. prod-igy is now the only place a model is invoked.

### Added

- **Scoped call resolution and evidence transparency**: Call targets are resolved
  through 8 lexical proximity tiers, most specific first (`self_recursive` ->
  `same_class` -> `same_file` -> `import_alias`/`imported_symbol` -> `same_module`
  -> `unique_global_name` -> `ambiguous_global_name` -> `unresolved_external`)
  rather than blind global matching. `self_recursive` is a top-level function
  calling its own name, the one self-call with no second reading. A method's own
  name is never claimed outright -- the receiver is not recorded, so `self.f()`
  and `other.f()` are the same input here -- and resolves through `same_file`
  with the caller left in the candidate set.
  Each `CALLS` edge records `resolution_kind`, `candidate_count`, `scope_distance`,
  and `call_kind` (`static`, `dynamic`, `decorator`, `possible`); the
  `CALLS_EXTERNAL` edge used for `unresolved_external` carries `resolution_kind`
  and `candidate_count` but no `scope_distance`
  (Issues #270, #271, #273).
- **Import and alias resolution**: Multi-language AST import parsing extracts modules,
  imported symbols, and local aliases (`ImportDetail`), mapping calls to their aliased
  targets and tracking `imports_resolved` vs `imports_unresolved` in graph stats (Issue #272).
- **Graph quality metrics & reporting**: Added `quality_metrics` to `manifest.json`
  and enhanced `repo2graph stats` with a new `--format text` human-readable summary.
  `repo2graph stats` still prints the raw `stats.json` by default, unchanged from
  before this feature; `--format json` and `--json` are explicit spellings of that
  same default (Issue #274).
- **Parser strictness policies**: Added `--parse-policy best-effort|warn|strict` flag
  to `build` and `github` commands. In `strict` mode, tree-sitter AST syntax errors
  raise a typed `ParseError` and halt the build with clear diagnostics (Issue #275).
- **Subtyped inheritance & interface extraction**: Extracted class bases carry
  relationship subtypes (`INHERITS`, `IMPLEMENTS`, `EXTENDS`, `MIXES_IN`) alongside
  the primary `INHERITS` edge type for backwards compatibility. Built-in and framework
  base types without repo-local definitions are guarded against false cross-project
  linkages (Issue #276).
- **Path precedence hierarchy & explain-path**: Documented the real discovery
  precedence order `explain_path` evaluates (`outside_root` through
  `binary`/`included`, steps 0-10) and introduced `repo2graph explain-path <path>`,
  which checks one path against those rules and reports the single rule that
  decided it — precedence step, rule id, decision and reason — not a
  step-by-step trace (Issue #277).
- `repo2graph doctor [path]` command diagnosing Python version, package version,
  tree-sitter & grammar availability, Git integration, directory permissions,
  existing artifact integrity, vector correspondence, MCP SDK compatibility,
  and platform encoding. Safely probes LLM provider configuration without ever
  disclosing secret values or environment variables. Supports `--json` output
  (Issue #308). Fixed during review, before release: the provider-env probe
  was disclosing each key's last 2 characters and exact length; artifact
  integrity treated any top-level `agent/` directory or `chunks.jsonl` as a
  (possibly corrupt) repo2graph index, which false-positived on unrelated
  projects using those same generic names; the MCP SDK check only echoed the
  installed version instead of verifying `mcp.server.Server` is actually
  importable, the thing `repo2graph-mcp` needs; and a probe against a
  not-yet-created nested path left every directory it created behind instead
  of cleaning up.
- Automated documentation consistency test suite (`tests/test_doc_consistency.py`)
  guaranteeing zero drift between code and documentation across CLI subcommands,
  parser language configurations, GitHub Action inputs/outputs, and MCP registered
  tools (Issue #319).
- Secure-by-default secret exclusion across all artifact flows (`build`, `github`,
  auto-build `query`/`rag`, GitHub Action, and MCP). Sensitive files (`.env*`,
  private keys, certificates, credentials, `.ssh`, `.aws`, `.gnupg`) are excluded
  automatically. `--include-secrets` provides explicit opt-in (Issue #260).
- Content-aware secret scanning and line-preserving redaction in chunking. Detects
  AWS keys, GitHub tokens, Slack tokens, OpenAI keys, Google API keys, PEM private
  keys, JWTs, and database credentials with configurable policy (`--secret-policy
  redact-match|exclude-file|warn-only|off`) (Issue #261).
- Structured logging and audit log sanitization. Centralized sanitization with
  recursion depth ceiling (12), container size limits (128 items), cycle detection,
  and credential scrubbing for basic-auth URLs and sensitive headers (Issue #262).
- Dedicated secrets hardening test suite (`tests/test_secrets_hardening.py`) verifying
  path filtering, content redaction, false-positive resistance, log sanitization, and
  GitHub Action flag propagation.
- prod-igy reports check-run results for the PR head — counts, plus the names
  of failing checks. Read from `checks.listForRef`, which needs the new
  `checks: read` scope; a re-run supersedes the earlier result for that name,
  and an in-flight run counts as running rather than failing.
- prod-igy writes a plain-language description of the diff and, when the title
  is not Conventional Commits, suggests one. The suggestion is displayed only;
  prod-igy still calls `pulls.update` exactly once, to retarget the base branch,
  and never rewrites a contributor's title or description.

  Scope is deliberately narrow. The step is shown one diff and nothing else —
  no repository contents, no `AGENTS.md`, no tools — so it cannot review the
  change against code it has not seen. Labels remain entirely path- and
  size-derived. Off by default (`PRODIGY_AI` repository variable); model,
  token ceiling, effort, timeout, per-PR run and output caps are all
  `vars.PRODIGY_AI_*`.

  Contributors have no way to reach it: it fires only on `pull_request_target`,
  `workflow_dispatch`, and a `@prod-igy` comment from an OWNER / MEMBER /
  COLLABORATOR, and it takes no instruction from the pull request. Per-PR spend
  is tracked in a hidden ledger inside prod-igy's own comment, so a force-push
  loop cannot run it more than `PRODIGY_AI_MAX_RUNS_PER_PR` times.

  Every failure — absent SDK, absent or revoked key, unreachable endpoint,
  rate limit, timeout, unparseable response — omits the section and posts the
  same comment prod-igy posted before this existed. The reason is recorded in
  the run log, never in the comment.

## [1.6.0] — 2026-09-20

### Changed

- `publish.yml` takes a `branch` input, defaulting to `main`, and every stage
  reads it instead of assuming the dispatch ref. `workflow_dispatch` runs
  against whatever ref the operator picks, so dispatching from `develop`
  previously bumped *develop's* content while opening the release PR against a
  hardcoded `main` base. The checkout is now pinned to the named branch, and
  the four hardcoded `main` references (`--base`, `gh pr list`, `gh pr create`,
  and the fetch/checkout/pull that tags the merge) follow it.

- Every workflow job now carries `timeout-minutes`, and every workflow a
  `concurrency` group. All 19 jobs previously inherited GitHub's 6-hour
  default, so the worst-case ceiling across the fleet drops from 6,840 minutes
  to 510. Bounds are set well above measured run times — CI completes in
  ~4 minutes — because the point is to catch a hang, not to police a slow run.
  `cancel-in-progress` is decided per workflow rather than uniformly: releases,
  the two bots that answer humans, and the long dispatch-only jobs are never
  cancelled; pure checks on a pull request are.

### Fixed

- **Bug sweep: every open `bug`-labelled issue.** Twenty-six issues, grouped
  below by the module they land in. Each carries a regression test proven to
  fail against the unfixed code.

- Indexing correctness. `_chunk_and_parse` sliced a large file at raw byte
  offsets, so a multi-byte character straddling a boundary lost **two** slices
  — up to 3 MB of source — with `parse_errors` still `0` and the file node
  still written as healthy, which is why only non-ASCII trees were affected
  and no test noticed. Slices are now carried to a character boundary and
  genuinely undecodable ones are counted into `stats`. The same function
  buffered the whole file for its digest and line count, so the path
  `max_file_bytes` exists to bound had no bound at all; both are now streamed.
  `PARSE_CACHE_FORMAT` goes 1 → 2 for the entry-shape change. `discover()`'s
  `S_ISREG` guard could be waived by `--chunk-large-files`, letting a
  non-regular file reach a blocking `read()`. (#196, #248)

- MCP server robustness. `open_index` did a check-then-act on module-level
  caches with no lock while the HTTP transport serves on `ThreadingHTTPServer`,
  so two concurrent first tool calls both ran the whole build and raced through
  `atomic_write`; a per-directory lock now spans the check-build-cache
  sequence. `--http-only` without `--http-port` fell through to the stdio
  transport — the exact thing the flag disables — and its early return jumped
  over `audit.close()`. (#235, #203)

- MCP auto-build no longer pins `jobs=1`. Workers inherited fd 0 and fd 1,
  which under the stdio server are the client's JSON-RPC pipes, so a repo above
  64 files hung on its first tool call. Pool workers are now detached onto
  devnull at the fd level, so a large repo's first call costs what
  `repo2graph build` costs. Also adds the >64-file fixture whose absence let
  the parallel path go untested. (#90, #67)

- HTTP transport hardening. No socket timeout, so a client that sent
  `Content-Length` and withheld the body pinned a handler thread forever. A
  deeply nested JSON body raised `RecursionError` past `except ValueError` and
  killed the handler thread **before** authentication. A non-ASCII bearer
  credential raised `TypeError` out of `authenticate()` the same way, and a JWK
  with `kty: RSA` but no `n`/`e` raised `KeyError`. Nested tool arguments took
  the thread down through the audit logger's unbounded recursion. A
  `Transfer-Encoding: chunked` body was never read, leaving bytes in the socket
  to desync the next request. An ordinary client disconnect injected a
  multi-line Python traceback into the stderr stream this package promises is
  strict JSON-lines. (#197, #232, #233, #234, #238, #249, #199)

- Audit sink survivability. A typo'd `--audit-log` killed the server with a
  traceback before it started, and `flock` failing on NFS/FUSE/overlay silently
  dropped every record to the file sink on POSIX while the Windows branch
  handled it — the "no lock available: still write" fallthrough was
  unreachable. The per-record `os.fsync`, taken while holding both the thread
  lock and the file lock, is now opt-in via `--audit-log-fsync`. (#201, #200,
  #244)

- Input validation and bounds. `--ref` reached the git argv without the
  leading-dash check `parse_spec` applies to owner/repo, so a value like
  `--upload-pack=…` was parsed as a flag. `decode_jwt` ignored a JWK's RFC 7517
  `use`/`key_ops`, accepting an encryption-only key for signature
  verification. `_challenge()` interpolated `oidc_issuer` into
  `WWW-Authenticate` without the module's own header sanitiser — now applied
  structurally to every `extra_headers` value. The `rag --answer` provider
  response was read unbounded on both axes, per line and in total. (#237,
  #246, #243, #241)

- Artifact and packaging truthfulness. `manifest.json` hardcoded "up to 5"
  CALLS edges, so an index built with `--max-call-candidates 2` shipped a
  manifest telling an agent to calibrate against a number the build never used;
  the effective value is now formatted into the prose and emitted as a
  top-level key. `load_vectors` never checked the `format` marker
  `write_vectors` has always stamped, so an unrecognised pair would have
  produced plausible, wrong rankings rather than degrading to BM25. (#245,
  #242)

- Build cost and subprocess hygiene. `cpp --version` was re-probed for every
  C/C++ file with a parse error — two spawns per file on a macro-heavy tree —
  and neither `cpp` invocation passed `stdin=subprocess.DEVNULL`, so under the
  stdio server they inherited the client's pipe. `MAX_COCHANGE_BYTES` promised
  in its own comment to be enforced during the read and was applied after
  `capture_output()` had already buffered the whole git log. (#239, #240, #236)

- The composite action's `version` input reached pip for the first time. It
  gated on `[ -f $GITHUB_ACTION_PATH/pyproject.toml ]`, which is always true
  for a composite action, so the input was accepted and ignored and the Action
  never installed the signed PyPI artifact `publish.yml` produces. (#204)

- Audit-log `high_entropy` redaction no longer treats ordinary snake_case
  identifier queries (`test_iss25_…`, `resolve_import_python3_relative`) as
  credentials. Vendor shapes (`ghp_…`, `AKIA…`, JWTs, …) are unchanged.

- `dependency-review.yml` ends with a newline, which the repo's own
  `end-of-file-fixer` pre-commit hook requires.

### Security

- `prod-igy` no longer starts privileged triage from an outsider `issue_comment`.
  The workflow `if:` and the script both require `author_association` in
  (`OWNER`, `MEMBER`, `COLLABORATOR`). Bot comments also strip backticks from
  `headRef` / `baseRef` so a fork branch name cannot break a markdown code span.

## [1.5.4] — 2026-09-17

### Changed

- Release version 1.5.4.

## [1.5.3] — 2026-09-17

### Changed

- Release version 1.5.3.

## [1.5.2] — 2026-09-17

### Security

- The audit log's `error` field is now redacted the same way every other
  value is. A downstream exception's `str()` can echo caller input verbatim
  (a malformed request, an OS error including a path with an embedded
  token), and that field previously bypassed `sanitize_value`.
- Every MCP string argument (`query`, `node_id`, `task_id`) is now
  length-capped in its handler, matching the existing numeric clamps on
  `k`/`hops`/`limit`/`budget_tokens`. Nothing downstream crashed on an
  unbounded string, but tokenising or scoring against an arbitrarily long
  one was wasted CPU no real query or node id needs.
- `claude-code-review.yml` now skips forked-repo pull requests explicitly
  (`if: github.event.pull_request.head.repo.full_name == github.repository`)
  rather than relying implicitly on GitHub's default secret redaction for
  `pull_request`-from-fork runs.
- A whole-repository security audit — architecture, threat model, trust
  boundaries and a prioritized findings list with evidence — is at
  `docs/SECURITY-AUDIT.md`. See also
  `docs/PRODUCTION_READINESS.md` (since removed),
  `docs/PERFORMANCE.md`,
  `docs/PRIVACY.md` and
  `docs/ENTERPRISE_DEPLOYMENT.md` (all new).

## [1.5.1] — 2026-09-16

### Added

- MCP `ToolAnnotations` across stdio and HTTP transports: `readOnlyHint=True`,
  `destructiveHint=False`, `idempotentHint=True`, `openWorldHint=False`.
- Informative parameter descriptions documenting formats (`sym:pkg/mod.py::func`,
  `file:path`, `dir:path`), bounds, and default values across all tool schemas.
- macOS-style framed browser window containers, rounded corners, and soft
  ambient drop shadows for all documentation screenshots (`graph-overview.png`,
  `graph-zoom.png`, `graph-sidebar.png`).

### Changed

- Enhanced all 5 MCP tool descriptions (`repo_map`, `repo_search`,
  `repo_neighbours`, `repo_cache_stats`, `repo_build_status`) to meet top-tier
  Glama Tool Definition Quality Score (TDQS) standards: active purpose verbs,
  explicit sibling disambiguation, concrete "When to use" / "When NOT to use"
  guidelines, and exact return shape specifications.
- Modernized `README.md` hero section with center-aligned branding, single-row
  badge bar, centered overview map, and balanced side-by-side canvas/controls table.
- Expanded tool description character budget test in `test_mcp.py` to 2,500 chars.

### Fixed

- Restored AuthorMark watermark fingerprints across modified files and `README.md`,
  resolving CI provenance verification.

## [1.5.0] — 2026-09-16

### Added

- `repo2graph build --incremental` reuses parse results for files whose content
  hash and language are both unchanged, via a new `agent/parse.cache.json`
  artifact. The whole resolution phase — the global name index, `CALLS`
  confidences, `INHERITS`, entrypoints and reach — is recomputed on every build,
  so an incremental index is byte-for-byte identical to a full rebuild rather
  than merely close. The build report gains an `incremental` block.
- `repo2graph embed --verify-rag` self-tests the dense-retrieval path: vectors
  present, model id, dimension, active-embedder agreement and per-chunk
  coverage. Exits non-zero with an actionable message when anything is broken.
- An HTTP transport for `repo2graph-mcp` (`--http-port`, `--http-host`,
  `--http-only`), serving JSON-RPC at `POST /mcp`. Every answer still comes from
  the same `dispatch()` the stdio transport uses.
- Bearer-token and OIDC authentication for that transport (`--auth-token`,
  `--auth-oidc-issuer`, `--auth-audience`, `--auth-jwks-ttl`), implemented with
  the standard library only — no new runtime dependency. `alg` is taken from the
  key rather than the token, the full PKCS#1 v1.5 block is compared rather than
  scanned, `iss`/`aud`/`exp`/`nbf` are enforced, and token comparison is
  constant time.
- `--auth-cimd` publishes an RFC 7591 client metadata document at
  `/.well-known/oauth-client-metadata`.
- `/.well-known/mcp-server-metadata` describes the server, its tools, its auth
  modes and whether an index exists, without needing a session. Unauthenticated
  by necessity, and therefore carrying no repository content.
- Structured audit logging: one JSON line per tool call on stderr, with
  `--audit-log <path>` and `--audit-log-level {none,errors,all}`. Values are
  redacted on shape as well as on field name, keeping a length and a short
  fingerprint so occurrences correlate without the log holding the secret.
- A bounded, expiring result cache for tool calls (`--cache-size`,
  `--cache-ttl`), dropped wholesale on any index rebuild, plus a
  `repo_cache_stats` tool.
- `ttlMs`/`cacheScope` cache metadata on `tools/list` over the HTTP transport.
- `--async-build` builds a missing index on a background thread and returns a
  task id immediately; `repo_build_status` polls it.
- A `rag_fusion_disabled` warning on stderr when dense fusion abandons itself
  because a shortlisted chunk has no vector, plus `Index.fusion_coverage`.
- `.github/workflows/dependency-audit.yml` runs `pip-audit --strict` over the
  full tree including the `rag` and `mcp` extras, on every PR to `main` and
  weekly.
- A `windows-latest` CI job that runs with `PYTHONIOENCODING=cp1252` and stdout
  redirected and piped, over a repository whose source contains U+2192, U+00E9
  and U+4E2D.
- `.pre-commit-config.yaml` running ruff and a version-consistency check.
- `glama.json`, and `uv.lock` so hosted builds are reproducible.
- A `packaging` CI job that installs the package the way a third-party host does
  — once without the `mcp` extra, asserting the refusal stays a legible sentence
  on stderr with nothing on stdout, and once with it, driving a real stdio round
  trip through the installed console script via `scripts/mcp_roundtrip.py`.

### Changed

- **Breaking:** `--viz-nodes 0` now draws an empty graph instead of meaning "no
  cap". `--viz-nodes all` is the no-cap spelling. One spelling for the two most
  opposite intentions a caller can have meant a mistyped or defaulted-to-zero
  argument silently rendered the largest possible page.
- `relayout()` in `graph.html` settles the force layout in batches across
  animation frames with a visible progress bar, instead of one synchronous loop
  that blocked the browser's main thread. The iteration cap defaults to 500 and
  is configurable via `data-max-iterations` on the graph container.
- Every CLI command writes through a single guarded `_emit`; six previously
  called `print()` directly and could raise `UnicodeEncodeError` on a redirected
  Windows stdout.
- Dependabot moved from monthly to weekly, with assignees.
- All `actions/checkout` pins unified on the verified v7.0.1 SHA.

### Fixed

- `answer._disclose()` no longer receives the provider dict that carries the
  resolved API key, closing CodeQL alert #1
  (`py/clear-text-logging-sensitive-data`).
- A URL check in the test suite compares a parsed hostname rather than a
  substring of an unparsed URL, closing CodeQL alert #2
  (`py/incomplete-url-substring-sanitization`).
- Four workflow pins whose comments named a different tag than the SHA they
  pinned.
- `events.encodable` no longer flattens ordinary characters to ASCII when a
  stream reports an encoding Python does not have.
- The stdio server reported the **MCP SDK's** version as its own in
  `serverInfo`, because `Server()` was constructed without `version=` and the
  SDK fills that field from its own package — so clients saw `1.30.0` against a
  1.4.0 release, and the two transports disagreed about what they were.

### Security

- Binding the HTTP transport beyond loopback with no authentication configured
  is refused at startup.
- Request bodies on the HTTP transport are bounded.
- `claude.yml` and `claude-code-review.yml` gained top-level `permissions`
  defaults.

## [1.4.0] — 2026-09-15

### Added

- An MCP server, `repo2graph-mcp`, serving an index over stdio with three tools:
  `repo_map`, `repo_search` and `repo_neighbours`. Behind the `mcp` extra.
- The index is built on the first tool call when one does not exist yet, so
  adding the server to a client needs no separate setup step.
- Dense retrieval became reachable: `repo2graph embed` persists vectors and
  `rag --vectors` fuses them with BM25.
- Token-denominated budgets (`--budget-tokens`) alongside character budgets.
- Publishing to PyPI and the MCP Registry from a single release workflow.

### Changed

- README cut to a landing page; the reference moved into `docs/`.

### Fixed

- `git` is kept off stdin in subprocess calls, so it cannot block on the MCP
  server's JSON-RPC pipe.

## [1.3.0] — 2026-09-11

### Added

- A unified GraphRAG engine: citation-carrying retrieval, graph expansion and
  optional LLM answer streaming (`rag --answer`).
- GraphRAG inputs on the GitHub Action, bringing it to parity with the CLI.
- A provenance workflow and a signed-commit gate.
- `CODEOWNERS`.

### Changed

- `langs` and `walker` merged into `parse.py`; `layout` merged into `export.py`.
- The version reported by `--version` was corrected; it had been stuck at 0.1.0
  through v1.0 to v1.2.

## [1.2.0] — 2026-09-09

### Fixed

A whole-repository audit landed as one batch:

- `chunks.py`: line-span accuracy, named constants.
- `viz.py`: UX fixes and safety against `__R2G_DATA__` placeholder injection.
- `export.py`: GraphML hardening and export correctness.
- `parse.py`: cross-module string and correctness fixes.
- `walker.py`: discovery hygiene and cache-directory skipping.
- `query.py`: retrieval budget and scoring hygiene.
- `fetch.py`: hardening round 2.
- Artifacts are written atomically through sibling temp files; chunks stream to
  disk rather than being materialised.

## [1.1.2] — 2026-09-09

### Fixed

- A release-workflow step referenced the wrong step output.
- A test wrote a line-separator fixture without an explicit encoding.

## [1.1.1] — 2026-09-06

### Changed

- The authormark tooling was de-vendored; `networkx` was dropped, leaving graph
  layout and GraphML generation as pure Python.
- Workflow permissions hardened and actions pinned to SHAs.

## [1.0.1] — 2026-08-30

### Fixed

- `query` against a partial index exits with a clear message instead of
  crashing.

### Added

- Authorship watermarks across the source tree.

## [1.0.0] — 2026-08-26

### Added

- First release: tree-sitter parsing into a code graph, JSONL/GraphML/Cypher
  exports, an interactive HTML map, retrieval chunks, and a GitHub Action.

[Unreleased]: https://github.com/Srinivasan-78/repo2graph/compare/v5.3.0...HEAD
[5.3.0]: https://github.com/Srinivasan-78/repo2graph/compare/v5.2.0...v5.3.0
[5.2.0]: https://github.com/Srinivasan-78/repo2graph/compare/v5.1.0...v5.2.0
[5.1.0]: https://github.com/Srinivasan-78/repo2graph/compare/v5.0.0...v5.1.0
[5.0.0]: https://github.com/Srinivasan-78/repo2graph/compare/v4.1.0...v5.0.0
[4.1.0]: https://github.com/Srinivasan-78/repo2graph/compare/v4.0.0...v4.1.0
[4.0.0]: https://github.com/Srinivasan-78/repo2graph/compare/v3.0.0...v4.0.0
[3.0.0]: https://github.com/Srinivasan-78/repo2graph/compare/v2.2.0...v3.0.0
[2.2.0]: https://github.com/Srinivasan-78/repo2graph/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/Srinivasan-78/repo2graph/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Srinivasan-78/repo2graph/compare/v1.6.0...v2.0.0
[1.6.0]: https://github.com/Srinivasan-78/repo2graph/compare/v1.5.4...v1.6.0
[1.5.4]: https://github.com/Srinivasan-78/repo2graph/compare/v1.5.3...v1.5.4
[1.5.3]: https://github.com/Srinivasan-78/repo2graph/compare/v1.5.2...v1.5.3
[1.5.2]: https://github.com/Srinivasan-78/repo2graph/compare/v1.5.1...v1.5.2
[1.5.1]: https://github.com/Srinivasan-78/repo2graph/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/Srinivasan-78/repo2graph/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/Srinivasan-78/repo2graph/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/Srinivasan-78/repo2graph/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/Srinivasan-78/repo2graph/compare/v1.1.2...v1.2.0
[1.1.2]: https://github.com/Srinivasan-78/repo2graph/compare/v1.1.1...v1.1.2
[1.1.1]: https://github.com/Srinivasan-78/repo2graph/compare/v1.0.1...v1.1.1
[1.0.1]: https://github.com/Srinivasan-78/repo2graph/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/Srinivasan-78/repo2graph/releases/tag/v1.0.0
