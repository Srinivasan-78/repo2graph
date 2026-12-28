"""Tests for `repo2graph index-status` and the shared freshness computation."""

import json
import os
import subprocess

import pytest

from repo2graph.cli import main
from repo2graph.integrity import get_source_provenance
from repo2graph.status import (
    compute_freshness,
    format_age,
    format_status,
    human_bytes,
    index_status,
)


@pytest.fixture
def built(tmp_path):
    """A small repository with an index built over it."""
    src = tmp_path / "proj"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "core.py").write_text(
        "TITLE = 'the core module, with module-level residue'\n\n\n"
        "def run(x):\n    return helper(x)\n\n\ndef helper(x):\n    return x + 1\n",
        encoding="utf-8",
    )
    (src / "pkg" / "util.py").write_text(
        "HELPERS = ['a', 'b']  # module-level residue so this file gets a chunk\n\n\n"
        "class Util:\n    def go(self):\n        return HELPERS\n",
        encoding="utf-8",
    )
    (src / "README.md").write_text("# proj\n\nA fixture repository.\n", encoding="utf-8")
    out = src / ".r2g"
    assert main(["build", str(src), "-o", str(out)]) == 0
    return src, out


def _git_init(src):
    """Make `src` a git checkout, with `.r2g/` ignored as a real repo would.

    Without the .gitignore, `git add -A` commits the index's own artifacts:
    `git ls-files` then returns them, the build indexes itself, and the tree
    reads as permanently dirty. That is a fixture artefact, not a behaviour
    worth asserting on -- README.md tells users to ignore `.r2g/`.
    """
    (src / ".gitignore").write_text(".r2g/\n", encoding="utf-8")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
        proc = subprocess.run(["git", "-C", str(src), *cmd], capture_output=True, env=env)
        if proc.returncode != 0:
            pytest.skip(f"git unavailable: {proc.stderr.decode('utf8', 'replace')[:120]}")
    return env


# --------------------------------------------------------------------------
# The report covers every field the feature promises
# --------------------------------------------------------------------------


def test_report_carries_every_promised_field(built):
    """docs/architecture.md promises nine things. This is that list."""
    _src, out = built
    report = index_status(out)

    # indexed commit / branch (absent here -- not a git tree -- but present as keys)
    assert "commit" in report["source"] and "branch" in report["source"]
    # last index time
    assert report["index"]["created_at"]
    assert report["index"]["age_seconds"] is not None
    # repository file / symbol / edge counts
    assert report["contents"]["files_discovered"] == 3
    assert report["contents"]["files_parsed"] == 2
    assert report["contents"]["symbols"] > 0
    assert report["contents"]["edges"] > 0
    assert report["contents"]["nodes"] > 0
    # detected languages
    assert report["contents"]["languages"].get("python") == 2
    # skipped paths
    assert "skipped" in report["discovery"] and "skipped_total" in report["discovery"]
    assert report["discovery"]["mode"] in ("git", "walk")
    # parse failures
    assert report["parsing"]["parse_errors"] == 0
    # index size
    assert report["index"]["size_bytes"] > 0
    assert report["index"]["size_human"].endswith(("B", "kB", "MB", "GB"))
    # freshness status
    assert report["freshness"]["status"] == "current"


def test_report_sections_are_the_documented_six(built):
    """The `--json` report is a public surface: `--json` prints it verbatim.

    Asserted against a real report rather than by scraping the source, so a
    section that is built but empty, or renamed in one place only, fails here.
    """
    _src, out = built
    assert set(index_status(out)) == {
        "index",
        "source",
        "contents",
        "discovery",
        "parsing",
        "freshness",
    }


def test_symbol_and_edge_breakdowns_match_the_totals(built):
    """The by-kind maps are a decomposition, not a second measurement."""
    _src, out = built
    report = index_status(out)
    kinds = report["contents"]["symbols_by_kind"]
    assert kinds, "no symbol breakdown"
    assert sum(kinds.values()) == report["contents"]["symbols"]
    assert sum(report["contents"]["edges_by_type"].values()) == report["contents"]["edges"]


def test_missing_index_is_an_instruction_not_a_traceback(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["index-status", "-o", str(tmp_path / "nothing")])
    message = str(exc.value)
    assert "no repo2graph index" in message
    assert "repo2graph build" in message


# --------------------------------------------------------------------------
# Freshness
# --------------------------------------------------------------------------


def test_freshness_is_current_on_a_fresh_build(built):
    src, out = built
    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "current"
    assert fresh.is_current
    assert not fresh.reasons
    assert fresh.files_checked == 3


def test_freshness_detects_a_modified_file(built):
    """mtime only chooses what to hash; the finding is a hash mismatch."""
    src, out = built
    manifest = out / "agent" / "manifest.json"
    target = src / "pkg" / "core.py"
    target.write_text("TITLE = 'the core module, now entirely different'\n", encoding="utf-8")
    cutoff = manifest.stat().st_mtime
    os.utime(target, (cutoff + 10, cutoff + 10))

    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "stale"
    assert fresh.modified == ["pkg/core.py"]
    assert "1 modified" in fresh.reasons


def test_freshness_ignores_a_touched_but_unchanged_file(built):
    """A fresh clone rewrites every mtime without changing a byte. Calling
    that stale would make the check useless on exactly the machine -- CI --
    that most needs it."""
    src, out = built
    cutoff = (out / "agent" / "manifest.json").stat().st_mtime
    for rel in ("pkg/core.py", "pkg/util.py", "README.md"):
        os.utime(src / rel, (cutoff + 10, cutoff + 10))

    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "current", fresh.reasons
    assert not fresh.modified


def test_freshness_detects_added_and_removed_files(built):
    src, out = built
    (src / "pkg" / "extra.py").write_text(
        "EXTRA = 'a module the index has never seen before'\n", encoding="utf-8"
    )
    (src / "README.md").unlink()

    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "stale"
    assert fresh.added == ["pkg/extra.py"]
    assert fresh.removed == ["README.md"]


def test_freshness_does_not_count_the_index_as_added_source(built):
    """`.r2g` is not in DEFAULT_SKIP_DIRS and did not exist when the build ran
    discovery, so on a non-git tree every artifact it just wrote came back as
    a newly "added" source file and a brand-new index read as stale."""
    src, out = built
    fresh = compute_freshness(src, out, out / "agent")
    assert not any(p.startswith(".r2g") for p in fresh.added), fresh.added


def test_a_filtered_build_is_not_instantly_stale(tmp_path):
    """Freshness must re-discover with the filters the *build* used.

    Comparing against default filters re-finds every file the build
    deliberately excluded, reports them all as newly added, and so any build
    with `--exclude` or `--exclude-group` reads as stale the instant it
    finishes -- which makes the whole freshness signal worthless for exactly
    the users who configured indexing most carefully.
    """
    src = tmp_path / "proj"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "core.py").write_text(
        "CORE = 'hand written module with plenty of residue'\n", encoding="utf-8"
    )
    (src / "pkg" / "schema_pb2.py").write_text(
        "DESCRIPTOR = 'protobuf stub regenerated on every build'\n", encoding="utf-8"
    )
    (src / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    (src / "notes.md").write_text("# notes\n\nSome prose.\n", encoding="utf-8")

    out = src / ".r2g"
    assert (
        main(
            [
                "build",
                str(src),
                "-o",
                str(out),
                "--exclude-group",
                "generated",
                "--exclude-group",
                "dependencies",
                "--exclude",
                "*.md",
            ]
        )
        == 0
    )

    report = index_status(out)
    assert report["freshness"]["status"] == "current", report["freshness"]
    assert report["freshness"]["added"] == [], (
        f"excluded files came back as newly added: {report['freshness']['added']}"
    )

    # And a genuine change is still caught, so the fix did not simply widen
    # the filter until nothing is ever reported.
    manifest = out / "agent" / "manifest.json"
    target = src / "pkg" / "core.py"
    target.write_text("CORE = 'edited, entirely different bytes now'\n", encoding="utf-8")
    cutoff = manifest.stat().st_mtime
    os.utime(target, (cutoff + 10, cutoff + 10))
    assert index_status(out)["freshness"]["modified"] == ["pkg/core.py"]


def test_state_file_records_the_discovery_filters(tmp_path):
    """The filters are persisted, not re-derived -- there is nowhere else to
    recover `--exclude-group generated` from after the build exits."""
    src = tmp_path / "proj"
    src.mkdir()
    (src / "core.py").write_text("CORE = 'a module with enough residue here'\n", encoding="utf-8")
    out = src / ".r2g"
    assert (
        main(
            [
                "build",
                str(src),
                "-o",
                str(out),
                "--exclude",
                "*.md",
                "--exclude-dir",
                "scratch",
                "--include-vendor",
            ]
        )
        == 0
    )

    state = json.loads((out / "agent" / "index.state.json").read_text(encoding="utf8"))
    filters = state["filters"]
    assert filters["exclude"] == ["*.md"]
    assert filters["extra_exclude_dirs"] == ["scratch"]
    assert filters["include_vendor"] is True
    assert filters["include_secrets"] is False


def test_freshness_falls_back_when_the_state_file_predates_filters(built):
    """An index built before filters were recorded must still be checkable,
    and must say that its comparison used defaults."""
    src, out = built
    state_file = out / "agent" / "index.state.json"
    state = json.loads(state_file.read_text(encoding="utf8"))
    del state["filters"]
    state_file.write_text(json.dumps(state), encoding="utf8")

    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "current"
    assert any("no discovery filters" in note for note in fresh.notes)


def test_freshness_without_state_file_is_unknown_not_stale(built):
    """An index built by an older version cannot be checked at file level.
    "I could not tell" is not the same claim as "it is out of date"."""
    src, out = built
    (out / "agent" / "index.state.json").unlink()

    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "unknown"
    assert any("index.state.json" in note for note in fresh.notes)


def test_freshness_respects_the_scan_bound(built, monkeypatch):
    """Past the bound the file-level check is skipped and says so, rather
    than re-hashing an attacker-chosen number of bytes."""
    import repo2graph.status as status_mod

    src, out = built
    monkeypatch.setattr(status_mod, "MAX_FRESHNESS_FILES", 1)
    fresh = compute_freshness(src, out, out / "agent")
    assert fresh.status == "unknown"
    assert any("scan bound" in note for note in fresh.notes)


def test_index_status_is_the_only_staleness_implementation(built):
    """Two implementations of "is this stale" drift until they contradict each
    other in front of a user. `index-status` owns the answer; `doctor` must not
    grow a second one, so this pins both halves: index-status still detects a
    stale tree, and doctor reports no freshness check at all.
    """
    from repo2graph import doctor

    src, out = built
    assert index_status(out)["freshness"]["status"] == "current"

    manifest = out / "agent" / "manifest.json"
    target = src / "pkg" / "util.py"
    target.write_text("HELPERS = ['changed entirely now, different bytes']\n", encoding="utf-8")
    cutoff = manifest.stat().st_mtime
    os.utime(target, (cutoff + 10, cutoff + 10))

    assert index_status(out)["freshness"]["status"] == "stale"

    # No freshness probe in doctor, under any name, and no re-export of the
    # status helpers that would let one reappear.
    assert not [n for n in dir(doctor) if "fresh" in n.lower() or "stale" in n.lower()]
    names = {c.name for c in doctor.run_doctor(src).checks}
    assert not [n for n in names if "fresh" in n.lower() or "stale" in n.lower()], names


# --------------------------------------------------------------------------
# Git-aware metadata
# --------------------------------------------------------------------------


def test_git_metadata_reaches_the_report(built):
    src, out = built
    env = _git_init(src)
    subprocess.run(
        ["git", "-C", str(src), "checkout", "-qb", "feature/x"], capture_output=True, env=env
    )
    (src / "pkg" / "new.py").write_text("NEW = 'a new module on the branch'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(src), "add", "-A"], capture_output=True, env=env)
    subprocess.run(
        ["git", "-C", str(src), "commit", "-qm", "feature"], capture_output=True, env=env
    )

    assert main(["build", str(src), "-o", str(out)]) == 0
    report = index_status(out)

    assert report["source"]["commit"]
    assert report["source"]["short_commit"]
    assert report["source"]["branch"] == "feature/x"
    # `git init` makes `master` by default on older gits and `main` on newer;
    # either is a valid base here, and the point is that one was detected.
    assert report["source"]["base_branch"] in ("main", "master")
    assert report["source"]["commits_ahead_of_base"] == 1
    assert report["source"]["dirty"] is False

    # git reads a bare `main` as the tag before the branch.
    base = report["source"]["base_branch"]
    subprocess.run(["git", "-C", str(src), "tag", base], capture_output=True, env=env, check=True)
    assert get_source_provenance(src)["commits_ahead_of_base"] == 1

    # And `origin/HEAD` shortens to `remotes/origin/main` beside a tag `origin/main`.
    remote = f"refs/remotes/origin/{base}"
    for args in (
        ["update-ref", remote, f"refs/heads/{base}"],
        ["symbolic-ref", "refs/remotes/origin/HEAD", remote],
        ["tag", f"origin/{base}", f"refs/heads/{base}"],
    ):
        subprocess.run(["git", "-C", str(src), *args], capture_output=True, env=env, check=True)
    source = get_source_provenance(src)
    assert (source["base_branch"], source["commits_ahead_of_base"]) == (base, 1)


def test_repo2graphs_own_scratch_files_do_not_mark_the_tree_dirty(built):
    """A clean checkout must not record `dirty: true` because of repo2graph.

    `BuildLock` writes `..r2g.r2glock` and `dump_all` stages artifacts in
    `..r2g.staging.<pid>.<hex>/`, both *beside* the output directory so they
    survive the transactional swap -- which means `.r2g/` in .gitignore
    covers neither. Provenance is captured from inside both windows, so every
    build of a pristine repository used to report a dirty tree and blame the
    user for repo2graph's own scratch files.
    """
    from repo2graph.integrity import _is_own_transient

    src, out = built
    _git_init(src)
    assert main(["build", str(src), "-o", str(out)]) == 0

    report = index_status(out)
    assert report["source"]["dirty"] is False, (
        "a clean checkout was reported dirty; repo2graph's own transient files leaked in"
    )

    # The predicate itself, so a porcelain-format change is caught here and
    # not only through the end-to-end path above.
    assert _is_own_transient("?? ..r2g.r2glock")
    assert _is_own_transient("?? ..r2g.staging.4242.deadbeef/")
    assert _is_own_transient('?? "..r2g.staging.1.a b/"')
    # A tracked file is the user's whatever it is called, and an ordinary
    # untracked source file still counts as dirty.
    assert not _is_own_transient(" M ..r2g.r2glock")
    assert not _is_own_transient("?? pkg/new_module.py")
    assert not _is_own_transient("?? staging.py")


def test_dirty_working_tree_is_reported_with_a_count(built):
    src, out = built
    _git_init(src)
    (src / "pkg" / "core.py").write_text(
        "TITLE = 'edited but not committed at all'\n", encoding="utf-8"
    )
    assert main(["build", str(src), "-o", str(out)]) == 0

    report = index_status(out)
    assert report["source"]["dirty"] is True
    assert report["source"]["dirty_files"] >= 1


def test_commit_drift_is_detected(built):
    src, out = built
    env = _git_init(src)
    assert main(["build", str(src), "-o", str(out)]) == 0
    assert index_status(out)["freshness"]["status"] == "current"

    (src / "pkg" / "later.py").write_text(
        "LATER = 'committed after the index was built'\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(src), "add", "-A"], capture_output=True, env=env)
    subprocess.run(["git", "-C", str(src), "commit", "-qm", "later"], capture_output=True, env=env)

    fresh = index_status(out)["freshness"]
    assert fresh["status"] == "stale"
    assert fresh["commit_moved"] is True
    assert "HEAD moved since the build" in fresh["reasons"]


# --------------------------------------------------------------------------
# CLI surface
# --------------------------------------------------------------------------


def test_cli_text_output(built, capsys):
    _src, out = built
    assert main(["index-status", "-o", str(out)]) == 0
    text = capsys.readouterr().out
    assert "repo2graph index-status" in text
    assert "[CURRENT]" in text
    for section in ("Source", "Index", "Contents", "Discovery", "Parsing", "Freshness"):
        assert section in text


def test_cli_json_output_is_the_report_verbatim(built, capsys):
    """`index_status`'s docstring promises `--json` prints the report verbatim,
    so every key it returns is public API. That is the contract under test here:
    a full dict comparison, not a spot-check of a few keys, because a CLI that
    renamed or dropped one key on the way to stdout would break a consumer while
    still satisfying any subset assertion.

    `index.age_seconds` is the one legitimately volatile field -- whole seconds
    since the manifest was written -- so it is dropped from *both* sides rather
    than used as an excuse to weaken the comparison. Its presence is still
    asserted, so it cannot silently disappear.
    """
    _src, out = built
    assert main(["index-status", "-o", str(out), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    direct = index_status(out)

    assert "age_seconds" in data["index"] and "age_seconds" in direct["index"]
    data["index"].pop("age_seconds")
    direct["index"].pop("age_seconds")
    assert data == direct

    # The six documented sections, pinned literally so a rename fails here too.
    assert set(data) == {"index", "source", "contents", "discovery", "parsing", "freshness"}
    assert data["freshness"]["status"] == "current"
    assert data["contents"]["nodes"] > 0
    assert data["contents"]["edges"] > 0


def test_cli_check_flag_gates_on_freshness(built, capsys):
    """`--check` is the CI gate: a committed index that no longer matches the
    commit it claims is a reviewable failure, not a warning nobody reads."""
    src, out = built
    assert main(["index-status", "-o", str(out), "--check"]) == 0
    capsys.readouterr()

    manifest = out / "agent" / "manifest.json"
    target = src / "pkg" / "core.py"
    target.write_text("TITLE = 'changed after the index was written here'\n", encoding="utf-8")
    cutoff = manifest.stat().st_mtime
    os.utime(target, (cutoff + 10, cutoff + 10))

    assert main(["index-status", "-o", str(out), "--check"]) == 1
    text = capsys.readouterr().out
    assert "[STALE]" in text
    assert "--incremental" in text


def test_pointing_at_the_agent_dir_gives_the_same_answer(built):
    """`doctor` documents accepting either the -o directory or `agent/`, and a
    caller who already resolved the path must not get a different report.

    The source tree is the *index root's* parent -- one level up from `.r2g`,
    two from `.r2g/agent` -- so deriving it from whatever directory was handed
    in pointed the freshness check at `.r2g` and reported every source file as
    removed.
    """
    _src, out = built
    via_root = index_status(out)
    via_agent = index_status(out / "agent")

    assert via_root["freshness"]["status"] == "current"
    assert via_agent["freshness"]["status"] == "current"
    assert via_agent["source"]["path"] == via_root["source"]["path"]
    # `index.path` and `index.size_bytes` are the two fields that probe the
    # resolution line this test exists to defend --
    #   index_root = out.parent if (agent == out and out.name == "agent") else out
    # -- because `agent/` is a strict subset of `.r2g`. If that ever regressed to
    # a plain `index_root = out`, both would diverge immediately while the
    # `contents` counts (read from the same manifest either way) would not. They
    # are the strongest assertions here, so they stay.
    assert via_agent["index"]["path"] == via_root["index"]["path"]
    assert via_agent["index"]["size_bytes"] == via_root["index"]["size_bytes"]
    # Whole-dict, not a hand-picked trio: `symbols_by_kind`, `edges_by_type` and
    # `languages` must match too, and naming three keys would let a fourth drift.
    assert via_agent["contents"] == via_root["contents"]


def test_malformed_state_json_handled_gracefully(built):
    """Corrupted index.state.json reports stale gracefully without crashing."""
    src, out = built
    state_file = out / "agent" / "index.state.json"
    state_file.write_text("NOT VALID JSON {{{", encoding="utf-8")
    rep = index_status(out, repo=src)
    assert rep["freshness"]["status"] == "stale"
    assert any("unreadable" in r for r in rep["freshness"]["reasons"])


def test_cli_accepts_an_explicit_repo_path(built, capsys):
    """The index need not live inside the tree it describes."""
    src, out = built
    assert main(["index-status", "-o", str(out), "-r", str(src), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["source"]["path"] == str(src)
    assert data["freshness"]["status"] == "current"


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------


def test_human_bytes_uses_decimal_units():
    assert human_bytes(0) == "0 B"
    assert human_bytes(999) == "999 B"
    assert human_bytes(1000) == "1.0 kB"
    assert human_bytes(1_500_000) == "1.5 MB"
    assert human_bytes(2_500_000_000) == "2.5 GB"


def test_format_age():
    assert format_age(None) == "unknown"
    assert format_age(5) == "5s ago"
    assert format_age(600) == "10m ago"
    assert format_age(7200) == "2h ago"
    assert format_age(400_000) == "4d ago"


# --------------------------------------------------------------------------
# Machine-local source root, and remote (`repo2graph github`) builds
# --------------------------------------------------------------------------


def test_shipped_manifest_carries_no_absolute_source_root(tmp_path):
    """manifest.json ships (committed .r2g, Action artifacts): no build path in it.

    The absolute root lives in the index root's local.json, which a generated
    .gitignore keeps out of git, and index-status still finds it through there
    for an index built outside the tree it describes.
    """
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.py").write_text("X = 'module residue for a chunk here'\n", encoding="utf-8")
    out = tmp_path / "elsewhere" / "idx"
    assert main(["build", str(src), "-o", str(out)]) == 0

    manifest_text = (out / "agent" / "manifest.json").read_text(encoding="utf-8")
    assert "source_root" not in json.loads(manifest_text)
    assert str(src.resolve()) not in manifest_text
    assert json.dumps(str(src.resolve()))[1:-1] not in manifest_text

    local = json.loads((out / "local.json").read_text(encoding="utf-8"))
    assert local["source_root"] == str(src.resolve())
    assert "local.json" in (out / ".gitignore").read_text(encoding="utf-8").split("\n")

    report = index_status(out)
    assert report["source"]["path"] == str(src.resolve())
    assert report["freshness"]["status"] == "current"


def test_old_manifest_source_root_is_still_honoured(tmp_path):
    """An index from before local.json existed keeps working."""
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.py").write_text("X = 'module residue for a chunk here'\n", encoding="utf-8")
    out = tmp_path / "elsewhere" / "idx"
    assert main(["build", str(src), "-o", str(out)]) == 0
    (out / "local.json").unlink()
    mf = out / "agent" / "manifest.json"
    data = json.loads(mf.read_text(encoding="utf-8"))
    data["source_root"] = str(src.resolve())
    mf.write_text(json.dumps(data), encoding="utf-8")
    assert index_status(out)["source"]["path"] == str(src.resolve())


def test_github_build_is_reported_as_remote_not_stale(tmp_path, monkeypatch, capsys):
    """`repo2graph github owner/repo -o dir`: the temp clone is gone afterwards.

    Comparing against cwd read as `[STALE] N added` and suggested `build <cwd>`,
    which indexes the wrong tree. It must say freshness cannot be checked and
    suggest the github command instead.
    """
    import shutil

    from repo2graph import fetch

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "a.py").write_text("X = 'module residue for a chunk here'\n", encoding="utf-8")

    def fake_clone(spec, workdir, ref=None, depth=0, token=None):
        dst = workdir / "repo"
        shutil.copytree(fixture, dst)
        return dst

    monkeypatch.setattr(fetch, "clone", fake_clone)
    monkeypatch.setattr(fetch, "head_sha", lambda path: "abc123def456")
    out = tmp_path / "idx"
    fetch.index_github("owner/repo", out, formats="jsonl")
    monkeypatch.chdir(fixture)  # a tree that is *not* the indexed one

    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source_remote"] == "github:owner/repo@abc123def456"
    assert json.loads((out / "local.json").read_text(encoding="utf-8"))["source_root"] is None

    report = index_status(out)
    fresh = report["freshness"]
    assert fresh["status"] == "unknown"
    assert fresh["remote"] == "github:owner/repo@abc123def456"
    assert fresh["counts"]["added"] == 0
    assert any(f"repo2graph github owner/repo -o {out}" in n for n in fresh["notes"])

    assert main(["index-status", "-o", str(out)]) == 0
    text = capsys.readouterr().out
    assert "[STALE]" not in text and "repo2graph build" not in text
    assert "repo2graph github owner/repo" in text


def test_action_never_ships_local_json():
    """The Action's upload and branch push both drop the machine-local file."""
    from pathlib import Path

    action = (Path(__file__).resolve().parents[1] / "action.yml").read_text(encoding="utf-8")
    assert "!${{ inputs.out }}/local.json" in action
    assert 'rm -f "$tmp/local.json"' in action


def test_the_reported_path_lists_are_capped_but_the_counts_are_not():
    """`index-status --json` is a public surface, and a 4,000-entry list is not
    a report. The lists are capped at MAX_LISTED_PATHS; the counts beside them
    stay exact, which is what tells a reader the list was cut.
    """
    from repo2graph.status import MAX_LISTED_PATHS, Freshness

    assert MAX_LISTED_PATHS == 10

    fresh = Freshness(
        status="stale",
        added=[f"a{i}.py" for i in range(14)],
        removed=[f"r{i}.py" for i in range(11)],
        modified=[f"m{i}.py" for i in range(10)],
    )
    report = fresh.to_dict()

    assert len(report["added"]) == MAX_LISTED_PATHS
    assert report["added"][0] == "a0.py" and report["added"][-1] == "a9.py"
    assert len(report["removed"]) == MAX_LISTED_PATHS
    assert len(report["modified"]) == MAX_LISTED_PATHS  # exactly at the cap, uncut

    assert report["counts"] == {"added": 14, "removed": 11, "modified": 10}


def test_an_index_from_another_parse_cache_format_is_stale(built):
    _src, out = built
    cache = out / "agent" / "parse.cache.json"
    data = json.loads(cache.read_text(encoding="utf-8"))
    data["cache_format"] = 14
    cache.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")

    report = index_status(out)
    assert report["freshness"]["status"] == "stale"
    assert "parse cache format 14" in " ".join(report["freshness"]["reasons"])
    assert "--incremental" in format_status(report)


def test_a_missing_repo_path_is_an_error_not_a_stale_index(built, tmp_path, capsys):
    _src, out = built
    with pytest.raises(SystemExit) as exc:
        main(["index-status", str(out), "-r", str(tmp_path / "nowhere")])
    assert "does not exist or is not a directory" in str(exc.value.code)
