#!/usr/bin/env python3
"""Language Quality Scorecard Generator for repo2graph.

Audits language parser coverage, symbol extraction breadth, call resolution,
import resolution, test-to-implementation linking, and framework-specific edge
capabilities across all supported tree-sitter languages.

The default Markdown table is the one embedded in `docs/architecture.md` between its
`BEGIN/END GENERATED: language-scorecard` markers. Scores are derived from `LANG_CFG`
and from trying the import code, so adding or extending a language moves them: regenerate and paste
the table back, or `test_doc_consistency.py::test_language_scorecard_matches_the_generator`
fails.

Usage:
    python scripts/generate_language_scorecard.py          # the table in docs/architecture.md
    python scripts/generate_language_scorecard.py --json
    python scripts/generate_language_scorecard.py --detail
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# Ensure repo2graph is on the Python path
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import repo2graph.derived as derived_mod  # noqa: E402
import repo2graph.edgemeta as testpaths  # noqa: E402
import repo2graph.imports as imports_mod  # noqa: E402
import repo2graph.parse as parse_mod  # noqa: E402
from repo2graph.bindings import FRAMEWORK_LANGS  # noqa: E402

# language -> (an import statement, the file it is written in, the file it names).
# Every `LANG_CFG` language needs one, or its import support cannot be scored.
IMPORT_PROBES: dict[str, tuple[str, str, str]] = {
    "bash": ("source ./lib.sh", "bin/main.sh", "bin/lib.sh"),
    "c": ('#include "util.h"', "src/main.c", "src/util.h"),
    "cpp": ('#include "util.hpp"', "src/main.cpp", "src/util.hpp"),
    "csharp": ("using App.Util;", "Program.cs", "App/Util.cs"),
    "go": ('import "example.com/m/util"', "main.go", "util/util.go"),
    "hcl": ('source = "./modules/util"', "main.tf", "modules/util/main.tf"),
    "java": ("import app.Util;", "app/Main.java", "app/Util.java"),
    "javascript": ('import { f } from "./util";', "src/main.js", "src/util.js"),
    "kotlin": ("import app.Util", "app/Main.kt", "app/Util.kt"),
    "lua": ('local util = require("util")', "main.lua", "util.lua"),
    "objc": ('#import "Util.h"', "src/main.m", "src/Util.h"),
    "php": ("use App\\Util;", "index.php", "app/Util.php"),
    "python": ("from app.util import f", "main.py", "app/util.py"),
    "ruby": ('require_relative "util"', "lib/main.rb", "lib/util.rb"),
    "rust": ("use crate::util;", "src/main.rs", "src/util.rs"),
    "scala": ("import app.Util", "app/Main.scala", "app/Util.scala"),
    "swift": ("import Util", "Sources/App/main.swift", "Sources/Util/Util.swift"),
    "tsx": ('import { f } from "./util";', "src/main.tsx", "src/util.tsx"),
    "typescript": ('import { f } from "./util";', "src/main.ts", "src/util.ts"),
}


def probe_imports(lang: str) -> tuple[bool, bool]:
    """(import details are structured, imports resolve to an in-repo file), by trying one."""
    if lang not in IMPORT_PROBES:
        return False, False
    statement, importer, wanted = IMPORT_PROBES[lang]
    # An unsupported language falls back to the whole statement as the "module".
    structured = any(
        d.module and d.module != statement for d in parse_mod.parse_import_details(statement, lang)
    )
    resolved = any(
        imports_mod.resolve_import(target, importer, lang, {importer, wanted}) == wanted
        for target in imports_mod.import_targets(statement, lang)
    )
    return structured, resolved


def _test_suffixes_for(lang: str) -> set[str]:
    """Which of `testpaths`' filename suffixes belong to `lang`.

    Read out of the suffix tables rather than listed here, so a suffix added
    to `edgemeta.py` moves this score without touching the generator. Each
    suffix ends in a real extension, so `EXT_LANG` settles which language it
    is; the cased JVM table (`FooTest.java`) is read the same way.
    """
    found: set[str] = set()
    tables = (
        testpaths._TEST_BASENAME_SUFFIXES,
        testpaths._TEST_BASENAME_SUFFIXES_CASED,
    )
    for table in tables:
        for suffix in table:
            ext = suffix[suffix.rindex(".") :].lower()
            if parse_mod.EXT_LANG.get(ext) == lang:
                found.add(suffix)
    # `test_*.py` / `test.py` / `conftest.py` are prefix-and-exact rules rather
    # than suffixes, and they are Python's.
    if lang == "python":
        found.add("test_*.py")
    return found


@dataclass
class DimensionScore:
    """Score and assessment for a single capability dimension."""

    score: int  # 0 to 100
    grade: str  # A, B, C, D, F
    notes: list[str] = field(default_factory=list)


@dataclass
class LanguageScorecard:
    """Full quality scorecard for a programming language in repo2graph."""

    language: str
    tier: str  # "Tier 1 (High Priority)", "Tier 2 (Enterprise/Cloud)", "Tier 3 (Standard)", "Tier 4 (Basic)"
    overall_score: int
    overall_grade: str
    parsing: DimensionScore
    symbols: DimensionScore
    calls: DimensionScore
    imports: DimensionScore
    tests: DimensionScore
    framework_edges: DimensionScore
    test_coverage_files: int
    test_coverage_funcs: int
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    priority_actions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Weights for the 6 scorecard dimensions
DIMENSION_WEIGHTS = {
    "parsing": 0.20,
    "symbols": 0.20,
    "calls": 0.20,
    "imports": 0.20,
    "tests": 0.10,
    "framework_edges": 0.10,
}


def score_to_grade(score: int | float) -> str:
    """Convert numeric score (0-100) to standard letter grade."""
    if score >= 93:
        return "A"
    if score >= 88:
        return "A-"
    if score >= 83:
        return "B+"
    if score >= 78:
        return "B"
    if score >= 70:
        return "B-"
    if score >= 65:
        return "C+"
    if score >= 60:
        return "C"
    if score >= 50:
        return "D"
    return "F"


def audit_test_coverage(tests_dir: Path) -> dict[str, dict[str, Any]]:
    """Scan tests/ directory for language-specific tests and mentions."""
    coverage: dict[str, dict[str, Any]] = {
        lang: {"files": set(), "test_funcs": []} for lang in parse_mod.LANG_CFG
    }

    if not tests_dir.is_dir():
        return {
            lang: {"files_count": 0, "funcs_count": 0, "funcs": []} for lang in parse_mod.LANG_CFG
        }

    for path in sorted(tests_dir.rglob("*.py")):
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        lines = content.split("\n")
        for line in lines:
            if line.startswith("def test_"):
                m = re.match(r"def (test_[a-zA-Z0-9_]+)\(", line)
                if not m:
                    continue
                func_name = m.group(1)
                func_lower = func_name.lower()
                for lang in parse_mod.LANG_CFG:
                    # Match the language as a whole `_`-delimited token, never as
                    # a bare prefix. `f"test_{lang}" in name` credited C with every
                    # test whose name merely began "test_c" -- test_cli_*,
                    # test_cache_*, test_citation_* -- and put 123 "C tests" in a
                    # published table. The leading-token form needs `test_c_`.
                    if (
                        f"_{lang}_" in func_lower
                        or func_lower.endswith(f"_{lang}")
                        or func_lower.startswith(f"test_{lang}_")
                    ):
                        coverage[lang]["files"].add(path.name)
                        coverage[lang]["test_funcs"].append(func_name)
                    elif lang == "javascript" and (
                        "_js_" in func_lower or "javascript" in func_lower
                    ):
                        coverage[lang]["files"].add(path.name)
                        coverage[lang]["test_funcs"].append(func_name)
                    elif lang == "typescript" and (
                        "_ts_" in func_lower or "typescript" in func_lower
                    ):
                        coverage[lang]["files"].add(path.name)
                        coverage[lang]["test_funcs"].append(func_name)

        # Content keyword scan for file-level association
        content_lower = content.lower()
        for lang in parse_mod.LANG_CFG:
            if f'"{lang}"' in content_lower or f"'{lang}'" in content_lower:
                coverage[lang]["files"].add(path.name)

    return {
        lang: {
            "files_count": len(coverage[lang]["files"]),
            "funcs_count": len(coverage[lang]["test_funcs"]),
            "funcs": coverage[lang]["test_funcs"],
        }
        for lang in parse_mod.LANG_CFG
    }


def evaluate_language(
    lang: str,
    cfg: dict[str, Any],
    test_info: dict[str, Any],
) -> LanguageScorecard:
    """Evaluate a single language across all 6 dimensions."""
    parser = parse_mod.parser_for(lang)
    has_parser = parser is not None

    # 1. Parsing Success & Stability (20%)
    parsing_score = 0
    parsing_notes = []
    if has_parser:
        parsing_score += 50
        parsing_notes.append("Tree-sitter grammar active and loaded")
    else:
        parsing_notes.append("Parser grammar unavailable")

    # Known grammar robustness and macro vulnerability assessment. These
    # ratings are qualitative judgments about each tree-sitter grammar's
    # known failure modes, not a measured error rate -- no numeric figure
    # here has been produced by actually running the corpora in
    # benchmarks/real/ and counting parse failures. Do not quote a precise
    # percentage until that measurement exists.
    if lang in ("c", "cpp"):
        parsing_score += 25  # Preprocessor fallback implemented
        parsing_notes.append(
            "Pre-processor cpp fallback enabled; macro expansion is a known source of ERROR nodes in large C/C++ repos (unmeasured here)"
        )
    elif lang in ("python", "javascript", "typescript", "tsx", "go"):
        parsing_score += 45  # Grammar considered mature/low-risk; not independently measured
        parsing_notes.append(
            "Clean AST grammar, low parse-failure risk in practice (not independently measured against benchmark repositories)"
        )
    elif lang in ("java", "csharp", "rust", "kotlin", "swift", "scala", "php", "ruby"):
        parsing_score += 40
        parsing_notes.append("Reliable AST parsing, minimal syntax desync")
    elif lang in ("bash", "lua", "objc", "hcl"):
        parsing_score += 35
        parsing_notes.append("Basic syntax parsing, limited dialect coverage")

    parsing_score = min(100, max(0, parsing_score))
    parsing_dim = DimensionScore(parsing_score, score_to_grade(parsing_score), parsing_notes)

    # 2. Symbol Extraction (20%)
    symbols_score = 0
    symbols_notes = []
    kind_map = cfg.get("kind_map", {})
    kinds = set(kind_map.values())

    if "function" in kinds:
        symbols_score += 25
    if "method" in kinds:
        symbols_score += 15
    if "class" in kinds or "struct" in kinds:
        symbols_score += 20
    if any(k in kinds for k in ("interface", "type", "trait", "protocol")):
        symbols_score += 15
    if "enum" in kinds:
        symbols_score += 5
    if "maybe_function" in kinds:
        symbols_score += 10
        symbols_notes.append("Extracts arrow/anonymous function expressions")
    if cfg.get("doc"):
        symbols_score += 10
        symbols_notes.append(f"Docstring extraction supported ({cfg.get('doc')} style)")

    symbols_notes.append(f"Symbol kinds extracted: {sorted(kinds)}")
    symbols_score = min(100, max(0, symbols_score))
    symbols_dim = DimensionScore(symbols_score, score_to_grade(symbols_score), symbols_notes)

    # 3. Call Resolution & Scope (20%)
    calls_score = 0
    calls_notes = []
    call_types = cfg.get("call_types", set())

    if call_types:
        calls_score += 40
        calls_notes.append(f"Call sites detected via: {sorted(call_types)}")

    # Dynamic callee recognition
    dynamic = parse_mod.DYNAMIC_CALLEES.get(lang, frozenset())
    if dynamic:
        calls_score += 15
        calls_notes.append(f"Dynamic callee detection: {sorted(dynamic)}")
    else:
        calls_notes.append("No language-specific dynamic callees configured")

    # Decorator / Annotation support
    if lang in ("python", "javascript", "typescript", "tsx", "java"):
        calls_score += 20
        calls_notes.append("Decorator / annotation syntax extracted as call edges")

    # Scoped resolution tier compatibility
    if lang in ("python", "javascript", "typescript", "tsx", "csharp", "php", "ruby"):
        calls_score += 25
        calls_notes.append("Full 5-tier scoped call resolution with receiver stripping")
    else:
        calls_score += 15
        calls_notes.append(
            "Basic name-based resolution without language-specific receiver refinement"
        )

    calls_score = min(100, max(0, calls_score))
    calls_dim = DimensionScore(calls_score, score_to_grade(calls_score), calls_notes)

    # 4. Import & Package Resolution (20%)
    imports_score = 0
    imports_notes = []
    import_types = cfg.get("import_types", set())

    if import_types or lang in ("ruby", "bash"):
        imports_score += 30
        imports_notes.append("Import AST statements extracted")

    has_pid, has_ri = probe_imports(lang)
    if has_pid:
        imports_score += 25
        imports_notes.append("Structured import details (modules, symbols, aliases, line numbers)")
    else:
        imports_notes.append("Lacks structured import details parsing")

    if has_ri:
        imports_score += 25
        imports_notes.append("Target path candidate heuristics in resolve_import")
    else:
        imports_notes.append("No specialized resolve_import logic")

    # Ecosystem package manifest awareness (go.mod, Cargo.toml, etc.)
    if lang == "go":
        imports_score += 20
        imports_notes.append("Parses go.mod for module root resolution")
    elif lang == "rust":
        imports_score += 20
        imports_notes.append("Parses Cargo.toml for crate root resolution")
    elif lang in (
        "python",
        "javascript",
        "typescript",
        "tsx",
        "csharp",
        "php",
        "kotlin",
        "scala",
        "swift",
    ):
        imports_score += 10
        imports_notes.append("Standard relative and package directory heuristics")

    imports_score = min(100, max(0, imports_score))
    imports_dim = DimensionScore(imports_score, score_to_grade(imports_score), imports_notes)

    # 5. Test-to-Implementation Linking (10%)
    #
    # `TESTS` edges ship (`derived.add_tests_edges`, documented in
    # docs/architecture.md section 2). They are *derived from `CALLS`*: a test
    # symbol's outgoing calls are walked up to `TESTS_MAX_HOPS` and each
    # non-test symbol reached gets an edge. So this dimension is the product of
    # two things that are both introspectable, and neither is a hardcoded list:
    #
    #   1. can `testpaths.is_test_path` recognise this language's test files?
    #   2. can `CALLS` be resolved for it at all -- no calls, no TESTS edges.
    #
    # Scoring it as "not implemented" cost every language 10% of its weighted
    # total for a feature that had already shipped.
    tests_score = 0
    tests_notes = []

    # Directory conventions are language-agnostic: `tests/`, `test/`,
    # `__tests__/`, `spec/`, `specs/` and any `test_*` parent component are
    # matched per path component, for every language.
    tests_score += 40
    tests_notes.append(
        "Directory conventions ("
        + ", ".join(f"{d}/" for d in sorted(testpaths._TEST_DIR_NAMES))
        + ") detected for every language"
    )

    # Filename suffixes are per-language, and which languages have one is a
    # fact about the suffix tables rather than an opinion -- map each suffix
    # back through EXT_LANG / the cased JVM table.
    suffixes = _test_suffixes_for(lang)
    if suffixes:
        tests_score += 30
        tests_notes.append(f"Filename conventions recognised: {sorted(suffixes)}")
    else:
        tests_notes.append(
            "No language-specific test filename suffix; only directory conventions apply"
        )

    # The edge itself is CALLS-derived, so cap this part by call capability:
    # a language whose calls do not resolve cannot produce a TESTS edge even
    # when its test files are identified perfectly.
    reachable = round(30 * calls_score / 100)
    tests_score += reachable
    tests_notes.append(
        f"TESTS edges walk CALLS up to {derived_mod.TESTS_MAX_HOPS} hops; "
        f"scaled by call resolution ({calls_score}/100) -> {reachable}/30"
    )

    tests_score = min(100, max(0, tests_score))
    tests_dim = DimensionScore(tests_score, score_to_grade(tests_score), tests_notes)

    # 6. Framework-Specific Edges (10%)
    #
    # `ROUTES_TO` / `INJECTS` / `MODELS` ship behind `build --framework-edges`
    # (`bindings.py`, documented in docs/architecture.md section 2), so the
    # languages in `FRAMEWORK_LANGS` are no longer scored as having nothing.
    # Read off that frozenset rather than a list repeated here, so adding a
    # language to the capture moves this score with it.
    #
    # It is capped below full marks on purpose, and the cap is the honest part:
    # only *decorator*-declared routing is read. Express/Hono/Koa and Django's
    # `urlpatterns` register routes with a call, and `CONFIGURES` does not
    # exist at all, so a language with route and DI edges still has real
    # framework structure this pipeline cannot see.
    framework_score = 0
    framework_notes = []
    if lang in FRAMEWORK_LANGS:
        framework_score += 50
        framework_notes.append(
            "ROUTES_TO from decorator-declared routes, INJECTS and MODELS (build --framework-edges)"
        )
        framework_notes.append(
            "Not covered: call-registered routes (Express/Hono, Django urlpatterns) and CONFIGURES"
        )
    else:
        framework_notes.append(
            "No framework capture: ROUTES_TO / INJECTS / MODELS are Python and JS/TS only"
        )

    if lang in ("python", "java", "javascript", "typescript", "tsx"):
        framework_score += 20
        framework_notes.append(
            "Framework annotations / decorators captured as calls (e.g. @app.get, @Autowired)"
        )

    framework_score = min(100, max(0, framework_score))
    framework_dim = DimensionScore(
        framework_score, score_to_grade(framework_score), framework_notes
    )

    # Weighted overall score
    overall = (
        parsing_score * DIMENSION_WEIGHTS["parsing"]
        + symbols_score * DIMENSION_WEIGHTS["symbols"]
        + calls_score * DIMENSION_WEIGHTS["calls"]
        + imports_score * DIMENSION_WEIGHTS["imports"]
        + tests_score * DIMENSION_WEIGHTS["tests"]
        + framework_score * DIMENSION_WEIGHTS["framework_edges"]
    )
    overall_score = round(overall)
    overall_grade = score_to_grade(overall_score)

    # Tier assignment
    if lang in ("typescript", "javascript", "tsx", "python"):
        tier = "Tier 1 (High Priority)"
    elif lang in ("java", "kotlin", "go"):
        tier = "Tier 2 (Enterprise & Cloud)"
    elif lang in ("rust", "csharp", "php", "cpp", "c", "ruby"):
        tier = "Tier 3 (Standard)"
    else:
        tier = "Tier 4 (Basic)"

    # Strengths, Gaps, Actions
    strengths = []
    gaps = []
    actions = []

    if parsing_score >= 80:
        strengths.append("High parser stability and low error rate")
    if symbols_score >= 80:
        strengths.append(f"Comprehensive symbol extraction ({len(kinds)} kinds)")
    if imports_score >= 80:
        strengths.append("Multi-tier import resolution and alias tracking")
    if calls_score >= 80:
        strengths.append("Robust call resolution with dynamic and decorator capture")

    # `TESTS` edges exist for every language; a low score here is a weak
    # *input* to them, so name whichever input is actually missing rather than
    # the edge type.
    if tests_score < 70:
        if not suffixes:
            gaps.append(
                "Test files found only by directory, with no filename convention recognised"
            )
            actions.append(f"Add {lang} test filename suffixes to `edgemeta.py`")
        if calls_score < 80:
            gaps.append("TESTS edges limited by call resolution, not by test discovery")
            actions.append(f"Improve {lang} call resolution; TESTS edges are derived from CALLS")
    # Only three of the six dimensions had a gap rule, so a language could
    # score a D on `Symbols`, `Parsing` or `Imports` and still be reported with
    # no gaps and no recommended action at all -- which is what happened to
    # Python (Symbols 55) once the tests and framework dimensions stopped
    # firing. A scorecard that grades a dimension has to be able to say what to
    # do about it, or the grade is decoration.
    if symbols_score < 70:
        gaps.append(f"Limited symbol extraction ({len(kinds)} kinds declared in LANG_CFG)")
        actions.append(f"Extend {lang}'s `kind_map` in `parse.LANG_CFG`")
    if imports_score < 70:
        gaps.append("Import statements resolve to few in-repo files")
        actions.append(f"Extend `imports.resolve_import` for {lang}'s module syntax")
    if parsing_score < 80:
        gaps.append("Grammar robustness is the weak point, not the extraction rules")
        actions.append(f"Characterise {lang} parse_errors against real repositories")
    if framework_score < 40:
        gaps.append("Framework routing, DI, and ORM relationships unextracted")
        actions.append(f"Add ecosystem extraction for major {lang} web and ORM frameworks")
    elif framework_score < 100:
        gaps.append("Call-registered routes and CONFIGURES are not extracted")
        actions.append(
            f"Resolve call-registered routes for {lang} (Express/Hono, Django urlpatterns)"
        )
    if test_info.get("funcs_count", 0) < 3:
        gaps.append(
            f"Sparse test coverage in repository ({test_info.get('funcs_count', 0)} dedicated unit tests)"
        )
        actions.append(f"Expand unit and integration fixtures in tests/ for {lang}")

    return LanguageScorecard(
        language=lang,
        tier=tier,
        overall_score=overall_score,
        overall_grade=overall_grade,
        parsing=parsing_dim,
        symbols=symbols_dim,
        calls=calls_dim,
        imports=imports_dim,
        tests=tests_dim,
        framework_edges=framework_dim,
        test_coverage_files=test_info.get("files_count", 0),
        test_coverage_funcs=test_info.get("funcs_count", 0),
        strengths=strengths,
        gaps=gaps,
        priority_actions=actions,
    )


def generate_all_scorecards(tests_dir: Path | None = None) -> list[LanguageScorecard]:
    """Generate scorecards for all 17 supported languages."""
    if tests_dir is None:
        tests_dir = ROOT / "tests"

    test_coverage = audit_test_coverage(tests_dir)
    scorecards = []

    for lang in sorted(parse_mod.LANG_CFG.keys()):
        cfg = parse_mod.LANG_CFG[lang]
        info = test_coverage.get(lang, {"files_count": 0, "funcs_count": 0, "funcs": []})
        card = evaluate_language(lang, cfg, info)
        scorecards.append(card)

    # Sort: Tier 1 first, then by overall score descending
    tier_order = {
        "Tier 1 (High Priority)": 0,
        "Tier 2 (Enterprise & Cloud)": 1,
        "Tier 3 (Standard)": 2,
        "Tier 4 (Basic)": 3,
    }
    scorecards.sort(key=lambda c: (tier_order.get(c.tier, 99), -c.overall_score, c.language))
    return scorecards


def format_markdown_table(scorecards: list[LanguageScorecard]) -> str:
    """Format scorecards into a GitHub Flavored Markdown table."""
    headers = [
        "Language",
        "Tier",
        "Overall",
        "Parsing",
        "Symbols",
        "Calls",
        "Imports",
        "Tests Link",
        "Framework",
        "Repo Tests",
    ]
    rows = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]

    for c in scorecards:
        row = [
            f"**{c.language}**",
            c.tier.split("(")[0].strip(),
            f"**{c.overall_score} ({c.overall_grade})**",
            f"{c.parsing.score} ({c.parsing.grade})",
            f"{c.symbols.score} ({c.symbols.grade})",
            f"{c.calls.score} ({c.calls.grade})",
            f"{c.imports.score} ({c.imports.grade})",
            f"{c.tests.score} ({c.tests.grade})",
            f"{c.framework_edges.score} ({c.framework_edges.grade})",
            f"{c.test_coverage_funcs} funcs",
        ]
        rows.append("| " + " | ".join(row) + " |")

    return "\n".join(rows)


def format_detail_markdown(scorecards: list[LanguageScorecard]) -> str:
    """Format detailed markdown scorecard breakdown."""
    out = ["# Language Quality Scorecards\n"]
    out.append(format_markdown_table(scorecards))
    out.append("\n## Detailed Language Assessments\n")

    for c in scorecards:
        out.append(f"### {c.language.capitalize()} ({c.tier})")
        out.append(
            f"**Overall Score:** {c.overall_score}/100 (`{c.overall_grade}`) | **Repository Unit Tests:** {c.test_coverage_funcs} functions across {c.test_coverage_files} files\n"
        )
        out.append("| Dimension | Score | Grade | Key Findings |")
        out.append("|---|---|---|---|")
        for dim_name in ("parsing", "symbols", "calls", "imports", "tests", "framework_edges"):
            dim: DimensionScore = getattr(c, dim_name)
            notes_str = "; ".join(dim.notes)
            out.append(
                f"| {dim_name.replace('_', ' ').title()} | {dim.score} | {dim.grade} | {notes_str} |"
            )

        if c.strengths:
            out.append("\n**Key Strengths:**")
            for s in c.strengths:
                out.append(f"- {s}")
        if c.gaps:
            out.append("\n**Identified Gaps:**")
            for g in c.gaps:
                out.append(f"- {g}")
        if c.priority_actions:
            out.append("\n**Roadmap Priority Actions:**")
            for a in c.priority_actions:
                out.append(f"1. {a}")
        out.append("\n---\n")

    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate Language Quality Scorecards for repo2graph."
    )
    parser.add_argument("--json", action="store_true", help="Output scorecards as raw JSON")
    parser.add_argument(
        "--detail", action="store_true", help="Include detailed breakdowns in Markdown"
    )
    parser.add_argument("--output", type=Path, default=None, help="Write output to specific file")
    args = parser.parse_args()

    scorecards = generate_all_scorecards()

    if args.json:
        data = [c.to_dict() for c in scorecards]
        output_str = json.dumps(data, indent=2)
    elif args.detail:
        output_str = format_detail_markdown(scorecards)
    else:
        output_str = format_markdown_table(scorecards)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output_str, encoding="utf-8")
        print(f"Scorecard written to {args.output}")
    else:
        print(output_str)

    return 0


if __name__ == "__main__":
    sys.exit(main())
