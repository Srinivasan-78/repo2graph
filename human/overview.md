# Repo overview: repo2graph

## At a glance

| Metric | Value |
| --- | --- |
| Files indexed | 423 |
| Functions | 4775 |
| Classes | 273 |
| Total edges | 55600 |
| Languages | python=238, md=49, json=46, typescript=25, yml=24, tsx=8, toml=4, rust=4, yaml=3, txt=3, lock=2 |
| Built at | c300006 |

## Top 10 most-connected files (by in-degree)

| Rank | File | In-degree | Dominant edge type |
| --- | --- | --- | --- |
| 1 | repo2graph/query.py | 105 | IMPORTS |
| 2 | repo2graph/export.py | 89 | IMPORTS |
| 3 | repo2graph/graph.py | 87 | IMPORTS |
| 4 | repo2graph/cli.py | 78 | IMPORTS |
| 5 | repo2graph/parse.py | 73 | IMPORTS |
| 6 | repo2graph/chunks.py | 44 | IMPORTS |
| 7 | repo2graph/integrity.py | 40 | IMPORTS |
| 8 | repo2graph/security.py | 38 | IMPORTS |
| 9 | repo2graph/mcp/server.py | 33 | CO_CHANGE |
| 10 | repo2graph/status.py | 30 | IMPORTS |

## CO_CHANGE hotspots

These files are frequently edited together — treat as implicit dependencies even if no CALLS edge exists.

| File A | File B | Co-change count |
| --- | --- | --- |
| CHANGELOG.md | README.md | 29 |
| repo2graph/export.py | repo2graph/graph.py | 28 |
| repo2graph/graph.py | tests/test_repo2graph.py | 26 |
| README.md | docs/cli.md | 26 |
| pyproject.toml | uv.lock | 26 |

## Edge type breakdown

| Edge type | Count | % of total |
| --- | --- | --- |
| TESTS | 22179 | 39.9% |
| CALLS_EXTERNAL | 12391 | 22.3% |
| CALLS | 12107 | 21.8% |
| DEFINES | 5169 | 9.3% |
| IMPORTS | 2383 | 4.3% |
| CO_CHANGE | 840 | 1.5% |
| CONTAINS | 509 | 0.9% |
| INHERITS | 22 | 0.0% |

## What was skipped

- binary files: 7
- dotfiles: 2
- .gitignore entries: 4

## How to explore

```
open .r2g/human/graph.html        # interactive picture
repo2graph query -o .r2g "your question here"   # ask a question
repo2graph stats -o .r2g          # full stats
```
