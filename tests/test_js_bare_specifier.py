"""A bare JS/TS specifier is a package, not a same-stem repo file (zustand `react` bug)."""

from repo2graph.imports import path_index, resolve_import


def test_bare_specifier_never_matches_a_same_stem_file():
    files = {"src/react.ts", "src/immer.ts", "src/store.ts"}
    ctx = path_index(files)
    for target in ("react", "immer", "react/jsx-runtime"):
        assert resolve_import(target, "src/store.ts", "typescript", files, ctx) is None
    assert resolve_import("react", "src/react.ts", "typescript", files, ctx) is None
    assert resolve_import("./immer", "src/store.ts", "typescript", files, ctx) == "src/immer.ts"


def test_tsconfig_paths_alias_still_resolves(tmp_path):
    from repo2graph.imports import repo_context

    (tmp_path / "tsconfig.json").write_text('{"compilerOptions":{"paths":{"@/*":["src/*"]}}}')
    files = {"src/lib/a.ts", "src/b.ts"}
    ctx = {**path_index(files), **repo_context(tmp_path, ("tsconfig.json",))}
    assert resolve_import("@/lib/a", "src/b.ts", "typescript", files, ctx) == "src/lib/a.ts"


def test_a_base_url_resolves_bare_paths_under_it(tmp_path):
    """CRA's `jsconfig.json` `{"compilerOptions": {"baseUrl": "src"}}`: `components/App` is a file."""
    from repo2graph.imports import repo_context

    (tmp_path / "jsconfig.json").write_text('{"compilerOptions": {"baseUrl": "src"}}')
    files = {"src/components/App.js", "src/index.js"}
    ctx = {**path_index(files), **repo_context(tmp_path, ("jsconfig.json",))}
    got = resolve_import("components/App", "src/index.js", "javascript", files, ctx)
    assert got == "src/components/App.js"
    assert resolve_import("react", "src/index.js", "javascript", files, ctx) is None
