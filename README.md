<p align="center"><img src="https://raw.githubusercontent.com/Srinivasan-78/repo2graph/main/.github/banner.png" alt="repo2graph. A map of linked code, with an answer that cites the file and lines it came from." width="100%" /></p>

<h1 align="center">repo2graph</h1>
<p align="center"><b>Cited, token-bounded answers about a codebase, for coding agents and CI.</b></p>
<p align="center"><img src="https://raw.githubusercontent.com/Srinivasan-78/repo2graph/main/docs/images/demo.gif" alt="repo2graph building a map of a repository, then answering a question about it, in a terminal" width="800" /></p>
<!-- mcp-name: io.github.Srinivasan-78/repo2graph -->

**AI coding agents hallucinate about your codebase: they answer confidently about code they never read.**
Every answer cites file and line, and the benchmark against grep shows where grep wins.

- **Cited:** every block of source it returns is headed `[cite: path:start-end]`.
- **Bounded:** replies are sized by an estimate of characters / 4. Over MCP they are filled only to the budget / 1.2, a 20% margin under the ceiling (at most 12,000 tokens); the CLI takes `--token-margin`.
- **Follows the code:** who calls whom, who imports what, and which files keep changing together in git.
- **Where you already work:** the CLI, an MCP server for Claude Code and Cursor, or a GitHub Action.
- **Measured against grep:** [where repo2graph wins, and where grep does](#is-it-better-than-grep).
- **Local:** no model, no API key, no network calls by default ([details](.github/SECURITY.md#what-never-leaves-your-machine)).

## Try it

```bash
uvx repo2graph demo                                   # bundled example repo, five questions answered
uvx repo2graph build . -o .r2g                        # index your own code
uvx repo2graph rag "how does routing work" -o .r2g    # a cited, budget-bounded context pack
```

The index holds full source text. Add `/.r2g/` to `.gitignore` unless you mean to commit it; `repo2graph setup` ignores the index it builds automatically.

No `uvx`? It comes with [uv](https://docs.astral.sh/uv/getting-started/installation/). Or
`pip install "repo2graph[mcp]"` and leave `uvx` off these commands.

Give your coding agent the same thing. Run this once in your project: it indexes the code and
connects Claude Code, plus Cursor and VS Code if you use them there.

```bash
uvx repo2graph setup
```

Ask a repository a question and get back the source that answers it. Every block is headed
`[cite: path:start-end]`, and the whole reply fits under a token ceiling that the tool enforces.
One tree-sitter pass records who calls whom, who imports what, and which files keep changing
together in git. Retrieval starts from BM25 matches and follows those links.

Claude Desktop and other clients: [docs/mcp.md](docs/mcp.md). Step-by-step with expected
output: [`demo` in docs/cli.md](docs/cli.md#demo--the-first-command-to-run). What it produces on
fifteen well-known repositories — Django, FastAPI, React, Kubernetes, Linux and others, each at a
recorded commit with the command to rerun it: [examples/](examples/README.md).

In VS Code, the extension in [`editors/vscode/`](editors/vscode/README.md) (a preview, built from
source) shows the callers, callees, base classes and co-changed files of the symbol at the cursor,
through the same MCP server.

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-srinivasan-78-repo2graph-49fe75cd/badge.svg)](https://www.tensorblock.co/mcp/servers/github-srinivasan-78-repo2graph-49fe75cd)

[![PyPI](https://img.shields.io/pypi/v/repo2graph.svg?color=blue&label=PyPI)](https://pypi.org/project/repo2graph/)
[![CI](https://github.com/Srinivasan-78/repo2graph/actions/workflows/ci.yml/badge.svg)](https://github.com/Srinivasan-78/repo2graph/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## Is it better than grep?

**Yes, on average, for both kinds of question.** On 168 questions about twelve projects it was never
tuned on, held to the same token budget, this is how much of the code that answers the question
each one found:

Single-file questions:

<!-- bench-table: results_sealed3.json summary wide=evidence_recall methods=repo2graph,ripgrep -->

| Budget | repo2graph | grep, then read around hits |
|---:|---:|---:|
| 2,000 tokens | **56%** | 47% |
| 4,000 tokens | **65%** | 50% |
| 6,000 tokens | **66%** | 54% |
| 8,000 tokens | **67%** | 56% |

Cross-file questions:

<!-- bench-table: results_sealed3.json structural_summary wide=evidence_recall methods=repo2graph,ripgrep -->

| Budget | repo2graph | grep, then read around hits |
|---:|---:|---:|
| 2,000 tokens | **45%** | 21% |
| 4,000 tokens | **59%** | 32% |
| 6,000 tokens | **64%** | 35% |
| 8,000 tokens | **64%** | 39% |

The lead is statistically clear at every budget. The single-file lead depends on the questions: on
an earlier set of 60 ([`results_sealed2.json`](benchmarks/real/results_sealed2.json)), the previous
version was level with grep. Neither does well when a question shares no words with the code:
repo2graph found 14% of those answers at 8,000 tokens, grep 2%.

The questions were written by a model, from source, and frozen before either tool ran on them
([raw rows](benchmarks/real/results_sealed3.json)).

The rest of this section measures **5.1.0**, before that work, on an earlier question set
([method and diagnosis](benchmarks/real/README.md); raw rows in
[`results_holdout_final.json`](benchmarks/real/results_holdout_final.json)).

### 5.1.0: cross-file structural questions

grep structurally cannot traverse dependency edges, compute reverse call closures, or follow
cross-module delegation. On questions whose evidence provably spans a cross-file graph edge:

<!-- bench-table: results_holdout_final.json structural_summary wide=evidence_recall methods=repo2graph,repo2graph-bm25,ripgrep -->

| Budget | repo2graph | lexical search alone | grep, then read around hits |
|---:|---:|---:|---:|
| 2,000 tokens | **29%** | 24% | 14% |
| 4,000 tokens | **60%** | 48% | 21% |
| 8,000 tokens | **79%** | 55% | 38% |

**The graph is what does it**, and that is the comparison that matters: expansion adds +5/+12/+24 pp
over the same retriever with expansion switched off. Against grep the margin is +15/+39/+41 pp —
it widens with budget rather than closing, because grep has no edge to follow however much room
it is given. It also gets there for **fewer tokens than grep** at every budget, by 7, 7 and 398
mean tokens, because a cited definition is a smaller thing to return than a window around every
textual hit.

### 5.1.0: single-file lexical questions

<!-- bench-table: results_holdout_final.json summary wide=evidence_recall methods=repo2graph,ripgrep -->

| Budget | repo2graph | grep, then read around hits |
|---:|---:|---:|
| 2,000 tokens | 17% | **28%** |
| 4,000 tokens | 29% | **48%** |
| 8,000 tokens | 45% | **59%** |

On purely lexical questions where the evidence sits in a single file, 5.1.0 trailed grep by
−11/−19/−14 pp. The remaining cause looks
like vocabulary mismatch rather than ranking — a question that says "datetime" does not match
code that says "timestamp" — which is why the
[dense-vector path](benchmarks/real/README.md#the-dense-result) closes it to −2 pp at 8,000
tokens and more BM25 tuning has not. That path needs a downloaded model, so it is opt-in
(`pip install "repo2graph[rag]"`) and the zero-dependency default stays the default.
That extra pulls PyTorch, which on Linux brings the NVIDIA CUDA wheels (several GB); the model is
fetched from Hugging Face on first use and its own licence and training data are yours to review
before you adopt it. Once it is cached, set `HF_HUB_OFFLINE=1` so later runs make no request.

If that is too much to carry — on a CI runner, say — `pip install "repo2graph[rag-static]"` and
`--embed-backend static` get dense retrieval without torch: model2vec is a token→vector table
plus mean pooling, so inference is numpy, and it costs ~60 MB of packages and a ~31 MB model.
It is a *different* model (256-dim against 384), not a cheaper way to run the same one, so expect
it to retrieve differently — the figures above are the `rag` backend's. On the query side `--vectors`
uses the backend the index was embedded with; naming another with `--embed-backend` is refused,
not silently fused, since the recorded model id is prefixed per backend.

### Where repo2graph wins for agents: fewer turns

In simulated agent workflows (`search` → `read` → `answer`, via `scripts/agent_eval.py`). No
model is in the loop — the "agent" is a deterministic policy over real ripgrep and a real index.
These were measured with a citation-mode first search that 6.0 removed
([details](benchmarks/real/README.md#results-simulated-agent-loops)):

| Task set | Method | Success | Mean turns | Mean tokens | Precision per read |
|---|---|---:|---:|---:|---:|
| Structural (40) | repo2graph | **40%** | **1.9** | 2,590 | 12.0% |
| Structural (40) | ripgrep | 10% | 2.5 | **586** | **29.0%** |
| Lexical (40) | repo2graph | **20%** | **1.4** | 2,070 | 21.7% |
| Lexical (40) | ripgrep | 18% | 3.0 | **740** | **89.1%** |

Four times the structural success rate, and it reaches an answer in one or two turns where grep
needs three. The turn count is the number that moved most — structural went 3.1 to 1.9 — because
sharper seed ranking puts the answer in the *first* pack more often, and a turn saved is worth
more to an agent than a token saved. It is not cheap: 4.4× grep's tokens on the structural set and
2.8× on the lexical one, and **grep wins precision per read on both**. repo2graph buys recall and
turns with context; the budget-matched comparison is the single-shot tables above.

For completeness, the 35+10 question set this page used to report — visible since the first
version of these tables and therefore a regression set, not evidence — now reads 44/63/80%
lexical against grep's 35/61/72%, and 60/80/100% structural against grep's 20/20/70%. Those are
the better-looking numbers, which is exactly why the held-out set is the one quoted above.

What it does do that grep doesn't:

- **Relationships in one hop.** `repo_neighbours` returns a symbol's callers, callees, base
  classes and defining file, each with a line number. Every edge carries a `confidence`: a name
  that could mean several definitions is marked `ambiguous` and priced at `1/n`; a builtin-looking
  method on a receiver of unknown type (`x.get()`, `self.store.insert()`) is kept as a guess at `0.2/n`.
- **A bounded reply.** The pack is measured with a characters / 4 estimate and filled only to
  the budget / 1.2 over MCP, a 20% margin for tokenizers that count higher (12k tokens max), so an
  agent can't flood its own context through this tool.
- **Reverse closures from the graph.** `repo_blast_radius` walks what depends on a symbol,
  bounded by hop count and visit cap, with a citation per edge.

How it compares with Serena, Aider's repo map, CodeGraphContext, code-graph-rag, Sourcegraph,
Cursor's index and Claude Code's own search, and with the dependency-graph tools Madge,
dependency-cruiser and CodeSee, including when to use those instead:
**[docs/comparison.md](docs/comparison.md)**. Looking for a **Sourcetrail alternative**? It is not
a drop-in replacement — there is no interactive desktop UI — and
[the comparison says what it does instead](docs/comparison.md#repo2graph-as-a-sourcetrail-alternative).

## Five questions to start with

| Ask your repo | What the graph adds |
|---|---|
| `Where is authentication enforced?` | the guard itself, plus the routes that call it (`--framework-edges` names each endpoint) |
| `What calls <function>?` | CALLS edges into it, each with a confidence score |
| `What tests cover <module>?` | IMPORTS edges from the test module back to the code under test |
| `What would be affected by changing <api>?` | the definition, then its direct callers from the CALLS edges into it (explain node) |
| `Trace <a request> from route to persistence.` | the handler and its callees one hop at a time, each block cited to file and line |

## GitHub Action

```yaml
- uses: actions/checkout@v7
  with: { fetch-depth: 0 }   # full history, so CO_CHANGE edges are meaningful

- uses: Srinivasan-78/repo2graph@v5
  with:
    git-history: "500"
    commit-branch: graph     # optional: publish graph.html to a browsable branch
```

`@v5` follows every 5.x release; pin an exact tag (`@v5.3.0`) to upgrade by hand. The Action never
calls an LLM. Inputs and outputs: [docs/cli.md](docs/cli.md).

## Commands

| Command | Does |
|---|---|
| `repo2graph build <path> -o .r2g` | Parse a repo into a graph and chunks (`--incremental`, `--git-history N`, `--framework-edges`) |
| `repo2graph query "<q>" -o .r2g` | BM25 search plus one graph hop |
| `repo2graph rag "<q>" -o .r2g` | Budget-bounded, cited context pack (`--answer` sends it to an LLM: opt-in, the only path that sends code anywhere) |
| `repo2graph explain <edge\|node\|retrieval>` | Why an edge exists, or why a block was retrieved |
| `repo2graph github <owner/repo> -o <dir>` | Fetch, build and clean up without a local clone |
| `repo2graph demo` | Index a bundled example and answer the five questions above |
| `repo2graph map`, `repo2graph stats`, `repo2graph index-status`, `repo2graph embed` | Re-render `graph.html`, report counts and freshness, add optional dense vectors |
| `repo2graph diff` | What changed structurally between two builds: symbols added, removed and renamed, edges, and whose callers changed |
| `repo2graph doctor`, `repo2graph bug-report`, `repo2graph explain-path`, `repo2graph completion` | Diagnose setup, build a privacy-safe bug bundle, say why a path is (not) indexed, shell completion |
| `repo2graph-mcp <path>` | stdio MCP server: `repo_map`, `repo_search`, `repo_neighbours`, `repo_blast_radius`, and five more |

Full flags: [docs/cli.md](docs/cli.md). Python API: [docs/python-api.md](docs/python-api.md).
Build cost up to 50,000 files: [benchmarks/perf/README.md](benchmarks/perf/README.md).

## What it can't do

- **Resolve calls by type.** Calls are matched by name, scoped by class, file, imports and
  directory. `x.get()` on a receiver of unknown type is recorded as a low-confidence guess, not a
  fact. For exact references, use a language-server tool, or hand `build --scip index.scip` a
  [SCIP](https://github.com/sourcegraph/scip) index (from `scip-python`, `scip-typescript`, ...)
  to make the calls and bases it covers exact; see
  [docs/architecture.md](docs/architecture.md#exact-resolution-from-scip---scip-off-by-default).
- **See dynamic dispatch, reflection or computed imports.** A missing edge doesn't prove that no
  call exists.
- **Cross language boundaries** (Python calling C++ through bindings).
- **See a route that is registered by a call.** `build --framework-edges` links
  decorator-declared routes to their handlers (FastAPI, Flask, Starlette, Sanic, NestJS) and adds
  a node per endpoint, so `GET /users/{id}` is a thing you can ask about. Django's `urlpatterns` are
  read too (method `ANY`). Express and Hono register with a call instead — `app.get("/x", handler)` — where
  the handler is an argument and often an inline function, and those get no edge.

<a id="languages"></a>Symbols, calls and classes are extracted for Python, JS, TS, TSX, Go, Rust, Java, Ruby, C, C++,
C#, PHP, Kotlin, Swift, Scala, Bash, Lua, Objective-C and HCL (Terraform), plus the `<script>` blocks
of Vue and Svelte components and the code cells of Jupyter notebooks. Every other file is still
indexed as text. The
specific cases that defeat it — reflection dispatch, string-keyed registries, barrel re-exports —
are pinned as known failures in the
[synthetic regression suite](benchmarks/corpus/README.md#known-failure-cases-it-pins), and
per-language coverage is scored, unevenly, in
[docs/architecture.md §4](docs/architecture.md#4-language-support).

**Two of those nineteen are benchmarked on real repositories**: Python (Flask, requests,
FastAPI) and TypeScript (Hono). Treat the rest as parsed-and-unmeasured. That is not a formality —
the retrieval benchmark found two parse gaps in the *one* TypeScript repository as soon as it
looked, one of which was hiding
[Hono's entire public API](benchmarks/real/README.md#fixed-and-uncontroversially), and neither would have
been visible without a real repository to ask questions about.

## Status

The CLI, MCP tools and output schema follow semver. Default paths run locally, send no telemetry, always leave credential files (`.env`, key
stores) out of agent replies, and redact credentials found inside source as a best effort ([what never leaves your machine](.github/SECURITY.md#what-never-leaves-your-machine),
[how credential files are excluded](.github/SECURITY.md#how-credential-files-are-excluded),
[reporting a vulnerability](.github/SECURITY.md#reporting-a-vulnerability)). A non-root container
image is published as `ghcr.io/srinivasan-78/repo2graph`
([.github/SECURITY.md](.github/SECURITY.md#container-deployment)).

## Platform & Environment Requirements

| Environment | Status | Details |
|---|---|---|
| **Python** | 3.11 – 3.14 | Tested across Linux, macOS, and Windows in CI (12 cells). Python 3.15+ is untested. Python 3.10 was supported through 4.1.0 and dropped in the next release, after it reached end of life in October 2026. |
| **Linux (glibc)** | Supported (glibc ≥ 2.34) | Precompiled `tree-sitter-language-pack` grammar wheels require glibc ≥ 2.34 (Ubuntu 22.04+, Debian 12+, RHEL 9+, Amazon Linux 2023+). |
| **Legacy Linux** | Unsupported wheels | RHEL 8, CentOS 8, Amazon Linux 2, Debian 11, and Ubuntu 20.04 ship glibc < 2.34. Wheels fail to load; use a glibc 2.34+ container or compile grammars from source. |
| **Alpine / musl** | Unsupported wheels | Precompiled grammar wheels are not distributed for musl libc. Use a glibc container or build with a C toolchain. |
| **macOS / Windows** | Fully supported | Tested on macOS 12+ (Apple Silicon & Intel) and Windows 10/11 (UTF-8 & CP1252 codepages). |

Run `repo2graph doctor` to diagnose environment and platform support.

## Security & Maintenance Posture

- **Single maintainer:** repo2graph is developed and maintained by a single author ([@Srinivasan-78](https://github.com/Srinivasan-78)).
- **Automated gates:** Pull requests must pass automated CI checks (ruff, mypy, multi-OS test matrix, synthetic regression benchmarks).
- **Review policy:** Pull requests require 0 third-party review approvals to merge to `main`.
- **Commit signing:** Commit signing is not currently enforced on `main`.
- **Integrity:** Releases are published to PyPI with provenance attestations. `uv.lock` pins every dependency by hash for CI and contributors (`uv sync --frozen`); a plain `pip install repo2graph` resolves its own versions within the ranges in `pyproject.toml` and does not read it.

## Contributing

```bash
git clone https://github.com/Srinivasan-78/repo2graph && cd repo2graph
uv sync --frozen --extra dev --extra mcp     # the exact versions CI tests, from uv.lock
uv run make lint format-check typecheck test
```

No `make` (Windows): `uv run ruff check . && uv run ruff format --check . && uv run mypy repo2graph && uv run pytest -n auto`.

Branch from `develop`. Start with [.github/CONTRIBUTING.md](.github/CONTRIBUTING.md) and
[docs/architecture.md](docs/architecture.md). The most useful contribution right now is new
questions for the [retrieval benchmark](benchmarks/real/README.md), especially on repositories
you know well. All docs: [architecture](docs/architecture.md), [CLI](docs/cli.md),
[MCP](docs/mcp.md), [Python API](docs/python-api.md), [comparison](docs/comparison.md).

MIT licensed.
