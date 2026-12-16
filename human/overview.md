# Repo overview: repo2graph

## At a glance

| Metric | Value |
| --- | --- |
| Files indexed | 426 |
| Functions | 4795 |
| Classes | 273 |
| Total edges | 55794 |
| Languages | python=239, md=49, json=47, yml=25, typescript=25, tsx=8, toml=4, rust=4, yaml=3, txt=3, lock=2 |
| Built at | 83efa88 |

## Top 10 most-connected files (by in-degree)

| Rank | File | In-degree | Dominant edge type |
| --- | --- | --- | --- |
| 1 | repo2graph/query.py | 105 | IMPORTS |
| 2 | repo2graph/export.py | 89 | IMPORTS |
| 3 | repo2graph/graph.py | 87 | IMPORTS |
| 4 | repo2graph/cli.py | 78 | IMPORTS |
| 5 | repo2graph/parse.py | 72 | IMPORTS |
| 6 | repo2graph/chunks.py | 44 | IMPORTS |
| 7 | repo2graph/integrity.py | 41 | IMPORTS |
| 8 | repo2graph/security.py | 38 | IMPORTS |
| 9 | repo2graph/mcp/server.py | 34 | CO_CHANGE |
| 10 | repo2graph/status.py | 30 | IMPORTS |

## CO_CHANGE hotspots

These files are frequently edited together — treat as implicit dependencies even if no CALLS edge exists.

| File A | File B | Co-change count |
| --- | --- | --- |
| CHANGELOG.md | README.md | 30 |
| repo2graph/export.py | repo2graph/graph.py | 27 |
| README.md | docs/cli.md | 26 |
| pyproject.toml | uv.lock | 26 |
| repo2graph/graph.py | tests/test_repo2graph.py | 25 |

## Edge type breakdown

| Edge type | Count | % of total |
| --- | --- | --- |
| TESTS | 22201 | 39.8% |
| CALLS_EXTERNAL | 12473 | 22.4% |
| CALLS | 12132 | 21.7% |
| DEFINES | 5189 | 9.3% |
| IMPORTS | 2402 | 4.3% |
| CO_CHANGE | 863 | 1.5% |
| CONTAINS | 512 | 0.9% |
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
