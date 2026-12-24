# Repo overview: repo2graph

## At a glance

| Metric | Value |
| --- | --- |
| Files indexed | 543 |
| Functions | 6372 |
| Methods | 1018 |
| Classes | 296 |
| Total edges | 85973 |
| Languages | python=357, md=53, json=47, typescript=27, yml=25, tsx=8, yaml=3, txt=3, toml=3, cff=1, html=1 |
| Built at | 4260946 |

## Top 10 most-connected files (by in-degree)

| Rank | File | In-degree | Dominant edge type |
| --- | --- | --- | --- |
| 1 | repo2graph/query.py | 133 | IMPORTS |
| 2 | repo2graph/graph.py | 117 | IMPORTS |
| 3 | repo2graph/cli.py | 113 | IMPORTS |
| 4 | repo2graph/parse.py | 98 | IMPORTS |
| 5 | repo2graph/export.py | 89 | IMPORTS |
| 6 | repo2graph/security.py | 78 | IMPORTS |
| 7 | repo2graph/graphdiff.py | 55 | IMPORTS |
| 8 | repo2graph/integrity.py | 54 | IMPORTS |
| 9 | tests/conftest.py | 52 | IMPORTS |
| 10 | repo2graph/chunks.py | 45 | IMPORTS |

## CO_CHANGE hotspots

These files are frequently edited together — treat as implicit dependencies even if no CALLS edge exists.

| File A | File B | Co-change count |
| --- | --- | --- |
| CHANGELOG.md | repo2graph/graph.py | 62 |
| CHANGELOG.md | docs/architecture.md | 48 |
| CHANGELOG.md | repo2graph/graphdiff.py | 45 |
| CHANGELOG.md | repo2graph/parse.py | 43 |
| repo2graph/graph.py | repo2graph/parse.py | 41 |

## Edge type breakdown

| Edge type | Count | % of total |
| --- | --- | --- |
| TESTS | 35521 | 41.3% |
| CALLS_EXTERNAL | 20368 | 23.7% |
| CALLS | 17977 | 20.9% |
| DEFINES | 7717 | 9.0% |
| IMPORTS | 3061 | 3.6% |
| CO_CHANGE | 676 | 0.8% |
| CONTAINS | 629 | 0.7% |
| INHERITS | 24 | 0.0% |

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
