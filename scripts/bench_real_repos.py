#!/usr/bin/env python3
"""Retrieval benchmark on pinned third-party repositories.

Asks each question in `benchmarks/real/tasks.json` of several retrievers held to
the same token budget, and scores the result against the definitions that
answer it. Rows (see benchmarks/real/README.md for what each isolates):

* ``repo2graph``          -- ``Index.pack_context`` with the MCP defaults (k=8, hops=1).
* ``repo2graph-bm25``     -- ``expand_graph=False``: what the graph adds.
* ``repo2graph-cite``, ``-cond``, ``-cond-cite``
                          -- the retired citation-mode and conditional-expansion knobs.
* ``repo2graph-vec``, ``-vec-bm25``, ``-vec-cite``, ``-vec-cond``
                          -- dense-vector fusion; requires ``--embed``.
* ``repo2graph-rerank``   -- top 50 re-ordered by a cross-encoder; requires ``--rerank``.
* ``ripgrep``             -- ``rg`` for the question's words, then +/-15 lines around
                             the best hits until the budget is spent.

A definition is *found* only when its first line and the next nine (or all of
it, if shorter) are in the returned text. No model reads the output. Tokens are
``len(text) // 4`` for every retriever.

Usage:
    python scripts/bench_real_repos.py [--cache DIR] [--budgets 2000,4000,8000]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from functools import partial
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from repo2graph.cli import main as cli_main  # noqa: E402
from repo2graph.query import Index, count_tokens  # noqa: E402

BENCH = ROOT / "benchmarks" / "real"
WINDOW = 15
HEAD_LINES = 10
STOPWORDS = frozenset(
    "a an and are as at be by does do for from get gets how in into is it its like "
    "of on or the their then to up what when where which who why with".split()
)
RG_TYPES = {
    "python": "py",
    "typescript": "ts",
    "javascript": "js",
    "go": "go",
    "java": "java",
    "php": "php",
}


def source_version(root: Path = ROOT) -> str:
    """The version of the checked-out source, never of an installed dist-info.

    An editable install's dist-info keeps the version it was installed at, so
    read pyproject.toml's `[project] version`, then the `__init__` fallback.
    """
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf8")
        section = re.search(r"(?ms)^\[project\]\s*$(.*?)(?=^\[|\Z)", text)
        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', section.group(1) if section else "")
        if m:
            return m.group(1)
    except OSError:
        pass
    try:
        init = (root / "repo2graph" / "__init__.py").read_text(encoding="utf8")
        m = re.search(r'(?m)^\s*__version__\s*=\s*"([^"]+)"', init)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "unknown"


def source_commit(root: Path = ROOT) -> dict:
    """The repo2graph commit the benchmark ran from, and whether it was dirty."""

    def _git(*args: str) -> str | None:
        try:
            res = subprocess.run(
                # --no-optional-locks: a timeout kill mid-refresh must not leave .git/index.lock
                ["git", "--no-optional-locks", "-C", str(root), *args],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        # bytes + surrogateescape, never text=True (CONTRIBUTING.md)
        return res.stdout.decode("utf8", "surrogateescape").strip()

    sha = _git("rev-parse", "HEAD")
    status = _git("status", "--porcelain", "--untracked-files=no")
    return {"commit": sha, "dirty": None if status is None else bool(status)}


def checkout(repo: dict, cache: Path) -> Path:
    dest = cache / repo["name"]
    if not dest.exists():
        subprocess.run(
            ["git", "clone", "-q", "--depth", "1", "--branch", repo["ref"], repo["url"], str(dest)],
            check=True,
        )
    sha = (
        subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, check=True
        )
        .stdout.decode()
        .strip()
    )
    if sha != repo["sha"]:
        raise SystemExit(
            f"{repo['name']}: {repo['ref']} is {sha}, tasks were written at {repo['sha']}"
        )
    return dest / repo["root"]


def build_index(root: Path, out: Path, *, embed: bool = False) -> Index:
    """Index `root` into `out` from scratch.

    Never reuses what is there: an index left by another repo2graph version
    would be measured as if this one had built it.
    """
    if out.exists():
        shutil.rmtree(out)
    with contextlib.redirect_stdout(io.StringIO()):
        if cli_main(["build", str(root), "-o", str(out)]) != 0:
            raise SystemExit(f"{out.stem}: repo2graph build failed")
        if embed and cli_main(["embed", "-o", str(out)]) != 0:
            raise SystemExit(f"{out.stem}: repo2graph embed failed")
    return Index(out)


def covered_lines_r2g(pack: dict, root: Path) -> dict[str, set[int]]:
    """Source lines whose text is actually in the pack, per path.

    A chunk's `start_line`/`end_line` describe the whole symbol, not the text
    returned: a split symbol's later parts, a file residual with its symbols cut
    out, and a neighbour compressed to its signature all return less than that
    range. So each returned line is aligned, in order, to the next source line
    in the symbol's range with the same text. Synthetic header lines
    (`# file:`, `# calls:`, ...) match nothing and earn nothing.
    """
    out: dict[str, set[int]] = defaultdict(set)
    sources: dict[str, list[str]] = {}
    for c in pack["chunks"]:
        path = c["path"]
        src = sources.get(path)
        if src is None:
            raw = (root / path).read_text(encoding="utf8", errors="replace")
            src = sources[path] = [ln.rstrip("\r") for ln in raw.split("\n")]
        start = max(1, c.get("start_line") or 1)
        end = min(len(src), c.get("end_line") or len(src))
        cursor = start
        for line in (c.get("text") or "").split("\n"):
            line = line.rstrip("\r")
            for n in range(cursor, end + 1):
                if src[n - 1] == line:
                    out[path].add(n)
                    cursor = n + 1
                    break
    return out


def terms_of(query: str) -> list[str]:
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_\-]*", query.lower())
    seen: list[str] = []
    for w in words:
        if len(w) >= 3 and w not in STOPWORDS and w not in seen:
            seen.append(w)
    return seen


def ranked_hits(rg: list[str], root: Path, query: str, language: str) -> list[tuple[str, int]]:
    """Every (path, line) `rg` hits for the question's words, best window first."""
    terms = terms_of(query)
    cmd = [*rg, "-n", "-i", "-F", "--no-heading", "-t", RG_TYPES[language]]
    for t in terms:
        cmd += ["-e", t]
    res = subprocess.run([*cmd, "."], cwd=root, capture_output=True)
    hits: dict[str, dict[int, str]] = defaultdict(dict)
    for raw in res.stdout.decode("utf8", "replace").split("\n"):
        m = re.match(r"^(.+?):(\d+):(.*)$", raw)
        if m:
            hits[m.group(1).replace("\\", "/").removeprefix("./")][int(m.group(2))] = m.group(
                3
            ).lower()

    # Score every hit line by the distinct query terms within its window.
    windows = []
    for path, lines in hits.items():
        for ln in lines:
            near = [lines[x] for x in lines if abs(x - ln) <= WINDOW]
            score = sum(1 for t in terms if any(t in s for s in near))
            windows.append((score, len(near), path, ln))
    windows.sort(key=lambda w: (-w[0], -w[1], w[2], w[3]))
    return [(path, ln) for _score, _n, path, ln in windows]


def ripgrep(
    rg: list[str], root: Path, query: str, language: str, budget: int
) -> tuple[str, dict[str, set[int]]]:
    text, taken = "", defaultdict(set)
    file_cache: dict[str, list[str]] = {}
    for path, ln in ranked_hits(rg, root, query, language):
        if ln in taken[path]:
            continue
        if path not in file_cache:
            raw = (root / path).read_text(encoding="utf8", errors="replace")
            file_cache[path] = raw.split("\n")
        src = file_cache[path]
        lo, hi = max(1, ln - WINDOW), min(len(src), ln + WINDOW)
        new = [x for x in range(lo, hi + 1) if x not in taken[path]]
        block = f"\n### {path}:{new[0]}-{new[-1]}\n" + "\n".join(src[x - 1] for x in new) + "\n"
        if count_tokens(text + block) > budget:
            continue
        text += block
        taken[path].update(new)
    return text, taken


def found(evidence: list[dict], lines: dict[str, set[int]]) -> list[bool]:
    out = []
    for ev in evidence:
        s, e = ev["lines"]
        need = range(s, min(e, s + HEAD_LINES - 1) + 1)
        out.append(all(x in lines.get(ev["path"], ()) for x in need))
    return out


METHODS = (
    "repo2graph",
    "repo2graph-cite",
    "repo2graph-bm25",
    "repo2graph-cond",
    "repo2graph-cond-cite",
    "repo2graph-vec",
    "repo2graph-vec-bm25",
    "repo2graph-vec-cite",
    "repo2graph-vec-cond",
    "repo2graph-rerank",
    "ripgrep",
)


def _chunk_rr10_and_recall10(
    evidence: list[dict], pack: dict[str, Any] | None, root: Path
) -> tuple[float, float]:
    """Compute Reciprocal Rank@10 and Evidence Recall@10 over packed chunks."""
    if not pack or not evidence:
        return 0.0, 0.0
    chunks = pack.get("chunks") or []
    top10 = chunks[:10]
    covered = [covered_lines_r2g({"chunks": [c]}, root) for c in top10]
    first_rank: int | None = None
    found_ev = 0
    for ev in evidence:
        ev_path = ev.get("path", "")
        s, e = ev.get("lines", [0, 0])
        lines = set(range(s, e + 1))
        matched = False
        for rank in range(1, len(top10) + 1):
            # By returned text: a file residual spans lines whose symbols were cut out.
            if covered[rank - 1].get(ev_path, set()) & lines:
                matched = True
                if first_rank is None or rank < first_rank:
                    first_rank = rank
                break
        if matched:
            found_ev += 1
    mrr = (1.0 / first_rank) if first_rank is not None else 0.0
    rec = found_ev / len(evidence)
    return mrr, rec


def summarize(rows: list[dict[str, Any]], budgets: list[int]) -> list[dict[str, Any]]:
    """Per (budget, method) aggregates. Methods with no rows (the dense and
    rerank rows without their flags) are skipped, not divided by zero."""
    out = []
    for budget in budgets:
        for method in METHODS:
            sel = [r for r in rows if r["budget"] == budget and r["method"] == method]
            if not sel:
                continue
            latencies = sorted(r["latency_ms"] for r in sel if "latency_ms" in r)
            p50 = round(latencies[len(latencies) // 2], 2) if latencies else 0.0
            p95 = (
                round(latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))], 2)
                if latencies
                else 0.0
            )
            entry: dict[str, Any] = {
                "budget": budget,
                "method": method,
                "evidence_recall": round(
                    sum(r["found"] for r in sel) / sum(r["evidence"] for r in sel), 3
                ),
                "tasks_fully_answered": sum(r["found"] == r["evidence"] for r in sel),
                "tasks_any_evidence": sum(r["found"] > 0 for r in sel),
                "tasks": len(sel),
                "mean_tokens_used": round(sum(r["tokens_used"] for r in sel) / len(sel)),
                "mrr_at_10": round(sum(r.get("rr10", 0.0) for r in sel) / len(sel), 4),
                "recall_at_10": round(sum(r.get("recall10", 0.0) for r in sel) / len(sel), 4),
            }
            if latencies:
                entry["p50_ms"] = p50
                entry["p95_ms"] = p95
            out.append(entry)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "r2g-bench-real")
    ap.add_argument("--budgets", default="2000,4000,8000")
    ap.add_argument("--out", type=Path, default=BENCH / "results.json")
    ap.add_argument(
        "--tasks",
        type=Path,
        default=BENCH / "tasks.json",
        help="lexical task file (default: benchmarks/real/tasks.json). Point this at a "
        "held-out set to judge a retrieval change without tuning against the published one.",
    )
    ap.add_argument(
        "--structural-tasks",
        type=Path,
        default=BENCH / "tasks_structural.json",
        help="structural task file (default: benchmarks/real/tasks_structural.json)",
    )
    ap.add_argument("--rg", default="rg", help="ripgrep command, shell-split (default: rg)")
    ap.add_argument(
        "--embed",
        action="store_true",
        help="also embed each index and measure the dense-fusion rows. Needs the `rag` extra; "
        "downloads nothing if the sentence-transformers model is already cached.",
    )
    ap.add_argument(
        "--rerank",
        action="store_true",
        help="also measure the default call with the cross-encoder reranker (#381): the "
        "repo2graph-rerank row. Needs the `rag` extra and the model (~90 MB) downloadable.",
    )
    ap.add_argument(
        "--repos",
        type=Path,
        default=BENCH / "repos.json",
        help="repository set (default: benchmarks/real/repos.json). A held-out *repository* set "
        "is a stronger test than held-out questions on the same repositories.",
    )
    args = ap.parse_args(argv)
    rg = shlex.split(args.rg)
    if shutil.which(rg[0]) is None:
        raise SystemExit("ripgrep (rg) is required for the baseline")
    budgets = [int(b) for b in args.budgets.split(",")]

    embedder = None
    if args.embed:
        from repo2graph.embed import default_embedder

        embedder = default_embedder()
    reranker = None
    if args.rerank:
        from repo2graph.embed import default_reranker

        reranker = default_reranker()  # fails loudly: a benchmark must not fall back

    repos = {r["name"]: r for r in json.loads(args.repos.read_text(encoding="utf8"))["repos"]}
    tasks = json.loads(args.tasks.read_text(encoding="utf8"))["tasks"]
    args.cache.mkdir(parents=True, exist_ok=True)

    indexes: dict[str, Index] = {}
    roots: dict[str, Path] = {}
    for name, repo in repos.items():
        roots[name] = checkout(repo, args.cache)
        indexes[name] = build_index(roots[name], args.cache / f"{name}.r2g", embed=args.embed)

    structural_tasks_path = args.structural_tasks
    structural_tasks = (
        json.loads(structural_tasks_path.read_text(encoding="utf8"))["tasks"]
        if structural_tasks_path.exists()
        else []
    )

    # A task set and a repository set are chosen independently, so a task can
    # name a repository this run did not index -- running the default structural
    # set against `--repos repos_holdout.json` is the obvious way in. Scoring it
    # anyway would mark every such question missed against an index that never
    # contained its evidence, which reads as a retrieval regression. Drop them
    # instead, and say so: a silently smaller denominator is the other way this
    # goes wrong.
    def for_indexed_repos(ts: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
        keep = [t for t in ts if t["repo"] in repos]
        if len(keep) != len(ts):
            dropped = sorted({t["repo"] for t in ts if t["repo"] not in repos})
            print(
                f"note: {len(ts) - len(keep)} of {len(ts)} {label} tasks skipped -- "
                f"not in {args.repos.name}: {', '.join(dropped)}",
                file=sys.stderr,
            )
        return keep

    tasks = for_indexed_repos(tasks, "lexical")
    structural_tasks = for_indexed_repos(structural_tasks, "structural")

    def score(task_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """One row per (task, budget, method); lexical and structural sets alike."""
        out_rows: list[dict[str, Any]] = []
        for t in task_list:
            repo, idx, root = repos[t["repo"]], indexes[t["repo"]], roots[t["repo"]]
            for budget in budgets:
                # Relevance order, because MRR is read off the pack; recall ignores order.
                pack = partial(idx.pack_context, order="relevance", include_timings=True)
                full = pack(t["query"], budget_tokens=budget, exclude_secrets=True)
                cite = pack(
                    t["query"],
                    budget_tokens=budget,
                    exclude_secrets=True,
                    k=10,
                    neighbours="cite",
                    max_neighbours=2,
                    precision_first=True,
                )
                bm25 = pack(
                    t["query"], budget_tokens=budget, exclude_secrets=True, expand_graph=False
                )
                cond = pack(
                    t["query"],
                    budget_tokens=budget,
                    exclude_secrets=True,
                    conditional_expansion=True,
                )
                cond_cite = pack(
                    t["query"],
                    budget_tokens=budget,
                    exclude_secrets=True,
                    k=10,
                    neighbours="cite",
                    max_neighbours=2,
                    precision_first=True,
                    conditional_expansion=True,
                )
                vec = vec_bm25 = vec_cite = vec_cond = None
                if embedder is not None:
                    vec = pack(
                        t["query"],
                        budget_tokens=budget,
                        exclude_secrets=True,
                        embedder=embedder,
                        vectors=idx.vectors,
                    )
                    vec_bm25 = pack(
                        t["query"],
                        budget_tokens=budget,
                        exclude_secrets=True,
                        embedder=embedder,
                        vectors=idx.vectors,
                        expand_graph=False,
                    )
                    # Both knobs were only ever measured without vectors, so neither
                    # verdict transferred to the dense configuration. Removing a
                    # public flag on evidence from one configuration would be a guess.
                    vec_cite = pack(
                        t["query"],
                        budget_tokens=budget,
                        exclude_secrets=True,
                        embedder=embedder,
                        vectors=idx.vectors,
                        k=10,
                        neighbours="cite",
                        max_neighbours=2,
                        precision_first=True,
                    )
                    vec_cond = pack(
                        t["query"],
                        budget_tokens=budget,
                        exclude_secrets=True,
                        embedder=embedder,
                        vectors=idx.vectors,
                        conditional_expansion=True,
                    )
                reranked = (
                    pack(t["query"], budget_tokens=budget, exclude_secrets=True, rerank=reranker)
                    if reranker is not None
                    else None
                )
                rg_text, rg_lines = ripgrep(rg, root, t["query"], repo["language"], budget)
                for method, lines, used, pack_obj in (
                    ("repo2graph", covered_lines_r2g(full, root), full["tokens_used"], full),
                    ("repo2graph-cite", covered_lines_r2g(cite, root), cite["tokens_used"], cite),
                    ("repo2graph-bm25", covered_lines_r2g(bm25, root), bm25["tokens_used"], bm25),
                    ("repo2graph-cond", covered_lines_r2g(cond, root), cond["tokens_used"], cond),
                    (
                        "repo2graph-cond-cite",
                        covered_lines_r2g(cond_cite, root),
                        cond_cite["tokens_used"],
                        cond_cite,
                    ),
                    *(
                        [
                            (
                                "repo2graph-vec",
                                covered_lines_r2g(vec, root),
                                vec["tokens_used"],
                                vec,
                            ),
                            (
                                "repo2graph-vec-bm25",
                                covered_lines_r2g(vec_bm25, root),
                                vec_bm25["tokens_used"],
                                vec_bm25,
                            ),
                            (
                                "repo2graph-vec-cite",
                                covered_lines_r2g(vec_cite, root),
                                vec_cite["tokens_used"],
                                vec_cite,
                            ),
                            (
                                "repo2graph-vec-cond",
                                covered_lines_r2g(vec_cond, root),
                                vec_cond["tokens_used"],
                                vec_cond,
                            ),
                        ]
                        if vec is not None and vec_bm25 is not None
                        else []
                    ),
                    *(
                        [
                            (
                                "repo2graph-rerank",
                                covered_lines_r2g(reranked, root),
                                reranked["tokens_used"],
                                reranked,
                            )
                        ]
                        if reranked is not None
                        else []
                    ),
                    ("ripgrep", rg_lines, count_tokens(rg_text), None),
                ):
                    hit = found(t["evidence"], lines)
                    rr10, rec10 = _chunk_rr10_and_recall10(t["evidence"], pack_obj, root)
                    row_entry: dict[str, Any] = {
                        "task": t["id"],
                        "repo": t["repo"],
                        "kind": t["kind"],
                        "budget": budget,
                        "method": method,
                        "tokens_used": used,
                        "found": sum(hit),
                        "evidence": len(hit),
                        "rr10": rr10,
                        "recall10": rec10,
                        "missed": [
                            ev["symbol"] for ev, h in zip(t["evidence"], hit, strict=False) if not h
                        ],
                    }
                    if pack_obj and isinstance(pack_obj.get("timings"), dict):
                        row_entry["latency_ms"] = pack_obj["timings"].get("total_ms", 0.0)
                    out_rows.append(row_entry)
        return out_rows

    rows = score(tasks)
    structural_rows = score(structural_tasks)

    summary = summarize(rows, budgets)
    structural_summary = summarize(structural_rows, budgets)

    provenance = source_commit()
    out_data = {
        "repo2graph_version": source_version(),
        "repo2graph_commit": provenance["commit"],
        "repo2graph_dirty": provenance["dirty"],
        "summary": summary,
        "rows": rows,
    }
    if structural_summary:
        out_data["structural_summary"] = structural_summary
        out_data["structural_rows"] = structural_rows

    args.out.write_text(
        json.dumps(out_data, indent=1) + "\n",
        encoding="utf8",
        newline="\n",
    )
    # Name the file that was actually read: a held-out run printing
    # "tasks.json, 35 tasks" is how a held-out number gets pasted into a table
    # as if it were the published one.
    print(f"=== Lexical Benchmark ({args.tasks.name}, {len(tasks)} tasks) ===")
    print("| budget | method | evidence recall | fully answered | any evidence | mean tokens |")
    print("|---:|---|---:|---:|---:|---:|")
    for s in summary:
        print(
            f"| {s['budget']:,} | {s['method']} | {s['evidence_recall']:.0%} | "
            f"{s['tasks_fully_answered']}/{s['tasks']} | {s['tasks_any_evidence']}/{s['tasks']} | "
            f"{s['mean_tokens_used']:,} |"
        )

    if structural_summary:
        print(
            f"\n=== Structural Benchmark ({structural_tasks_path.name}, "
            f"{len(structural_tasks)} tasks) ==="
        )
        print("| budget | method | evidence recall | fully answered | any evidence | mean tokens |")
        print("|---:|---|---:|---:|---:|---:|")
        for s in structural_summary:
            print(
                f"| {s['budget']:,} | {s['method']} | {s['evidence_recall']:.0%} | "
                f"{s['tasks_fully_answered']}/{s['tasks']} | {s['tasks_any_evidence']}/{s['tasks']} | "
                f"{s['mean_tokens_used']:,} |"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
