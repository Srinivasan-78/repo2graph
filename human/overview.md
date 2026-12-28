# Repo overview: repo2graph

## At a glance

| Metric | Value |
| --- | --- |
| Files indexed | 538 |
| Functions | 6262 |
| Methods | 1021 |
| Classes | 282 |
| Total edges | 83823 |
| Languages | python=352, md=54, json=46, typescript=27, yml=25, tsx=8, yaml=3, txt=3, toml=3, cff=1, html=1 |
| Built at | 58b96fc |

## Top 10 most-connected files (by in-degree)

| Rank | File | In-degree | Dominant edge type |
| --- | --- | --- | --- |
| 1 | repo2graph/query.py | 130 | IMPORTS |
| 2 | repo2graph/cli.py | 115 | IMPORTS |
| 3 | repo2graph/graph.py | 114 | IMPORTS |
| 4 | repo2graph/parse.py | 90 | IMPORTS |
| 5 | repo2graph/export.py | 88 | IMPORTS |
| 6 | repo2graph/security.py | 76 | IMPORTS |
| 7 | repo2graph/graphdiff.py | 58 | IMPORTS |
| 8 | repo2graph/integrity.py | 55 | IMPORTS |
| 9 | tests/conftest.py | 52 | IMPORTS |
| 10 | repo2graph/status.py | 44 | IMPORTS |

## CO_CHANGE hotspots

These files are frequently edited together — treat as implicit dependencies even if no CALLS edge exists.

| File A | File B | Co-change count |
| --- | --- | --- |
| CHANGELOG.md | repo2graph/graph.py | 63 |
| CHANGELOG.md | docs/architecture.md | 57 |
| CHANGELOG.md | repo2graph/graphdiff.py | 49 |
| CHANGELOG.md | repo2graph/parse.py | 46 |
| repo2graph/graph.py | repo2graph/parse.py | 43 |

## Edge type breakdown

| Edge type | Count | % of total |
| --- | --- | --- |
| TESTS | 34895 | 41.6% |
| CALLS_EXTERNAL | 20125 | 24.0% |
| CALLS | 16830 | 20.1% |
| DEFINES | 7596 | 9.1% |
| IMPORTS | 3025 | 3.6% |
| CO_CHANGE | 710 | 0.8% |
| CONTAINS | 621 | 0.7% |
| INHERITS | 21 | 0.0% |

## What was skipped

- binary files: 6
- dotfiles: 2
- .gitignore entries: 4

## How to explore

```
open .r2g/human/graph.html        # interactive picture
repo2graph query -o .r2g "your question here"   # ask a question
repo2graph stats -o .r2g          # full stats
```
