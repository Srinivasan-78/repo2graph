# Repo overview: repo2graph

## At a glance

| Metric | Value |
| --- | --- |
| Files indexed | 418 |
| Functions | 4704 |
| Classes | 273 |
| Total edges | 54190 |
| Languages | python=236, md=48, json=46, typescript=25, yml=24, tsx=8, toml=4, rust=4, yaml=3, txt=2, lock=2 |
| Built at | 3fd1c6b |

## Top 10 most-connected files (by in-degree)

| Rank | File | In-degree | Dominant edge type |
| --- | --- | --- | --- |
| 1 | repo2graph/query.py | 101 | IMPORTS |
| 2 | repo2graph/export.py | 87 | IMPORTS |
| 3 | repo2graph/graph.py | 87 | IMPORTS |
| 4 | repo2graph/cli.py | 78 | IMPORTS |
| 5 | repo2graph/parse.py | 74 | IMPORTS |
| 6 | repo2graph/chunks.py | 43 | IMPORTS |
| 7 | repo2graph/integrity.py | 39 | IMPORTS |
| 8 | repo2graph/security.py | 37 | IMPORTS |
| 9 | repo2graph/mcp/server.py | 30 | CO_CHANGE |
| 10 | repo2graph/status.py | 30 | IMPORTS |

## CO_CHANGE hotspots

These files are frequently edited together — treat as implicit dependencies even if no CALLS edge exists.

| File A | File B | Co-change count |
| --- | --- | --- |
| repo2graph/export.py | repo2graph/graph.py | 32 |
| repo2graph/graph.py | tests/test_repo2graph.py | 29 |
| repo2graph/export.py | tests/test_repo2graph.py | 28 |
| CHANGELOG.md | README.md | 28 |
| repo2graph/graph.py | repo2graph/parse.py | 27 |

## Edge type breakdown

| Edge type | Count | % of total |
| --- | --- | --- |
| TESTS | 21366 | 39.4% |
| CALLS_EXTERNAL | 12135 | 22.4% |
| CALLS | 11907 | 22.0% |
| DEFINES | 5098 | 9.4% |
| IMPORTS | 2331 | 4.3% |
| CO_CHANGE | 828 | 1.5% |
| CONTAINS | 503 | 0.9% |
| INHERITS | 22 | 0.0% |

## What was skipped

- binary files: 3
- dotfiles: 2
- .gitignore entries: 4

## How to explore

```
open .r2g/human/graph.html        # interactive picture
repo2graph query -o .r2g "your question here"   # ask a question
repo2graph stats -o .r2g          # full stats
```
