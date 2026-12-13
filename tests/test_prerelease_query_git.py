"""Pack truncation flags, and git hardening on versions older than the local one."""

import subprocess

import pytest

from repo2graph import fetch, integrity
from repo2graph.graphdiff import get_git_diff_spans
from repo2graph.integrity import get_source_provenance
from repo2graph.query import PAGED_SEED_WINDOW, Index

QUERY = "where is the tax rate applied"


@pytest.fixture
def roomy(mini_index):
    """An index whose repository map is far larger than its share of the budget."""
    idx = Index(mini_index)
    idx.map_prepend = lambda *a, **k: "# Map\n\n" + "- a line of the map\n" * 400
    return idx


def test_a_squeezed_optional_map_is_not_truncation(roomy):
    pack = roomy.pack_context(QUERY)
    assert pack["chunks"] and pack["omitted_chunk_count"] == 0
    assert pack["truncated"] is pack["budget_exhausted"] is False


def test_an_omitted_optional_map_is_not_truncation(roomy):
    body = roomy.pack_context(QUERY, budget_chars=0, repo_map=False, fill=False)["used_chars"]
    pack = roomy.pack_context(QUERY, budget_chars=body, fill=False)
    assert not pack["markdown"].startswith("# Map")
    assert pack["truncated"] is pack["budget_exhausted"] is False


def test_an_optional_map_on_the_first_page_is_not_truncation(roomy):
    pack = roomy.pack_context(QUERY, seed_offset=0, k=PAGED_SEED_WINDOW)
    assert pack["next_seed_offset"] is None
    assert pack["truncated"] is False


def test_page_zero_keeps_a_seed_the_optional_map_would_squeeze_out(roomy):
    """`repo_map=None` adds the map only from budget the seeds did not need,
    on the first page as well as unpaged."""
    # 422: the rendered `route_request` block costs 402 characters, so the seed
    # fits only without the map; a literal, so a rendering regression cannot
    # grow the budget along with itself.
    pack = roomy.pack_context(
        "route_request", seed_offset=0, k=1, budget_chars=422, expand_graph=False
    )
    assert {(c["node_id"], c["why"]) for c in pack["chunks"]} == {
        ("sym:pkg/gateway.py::route_request", "seed")
    }
    assert pack["omitted_chunk_count"] == 0
    assert not pack["markdown"].startswith("# Map")


@pytest.mark.parametrize("paging", [{}, {"seed_offset": 0}])
def test_a_requested_map_that_is_cut_is_truncation(roomy, paging):
    pack = roomy.pack_context(QUERY, repo_map=True, **paging)
    assert pack["truncated"] is pack["budget_exhausted"] is True


def test_cut_code_is_still_truncation(roomy):
    assert roomy.pack_context(QUERY, budget_chars=300)["truncated"] is True


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "m.py").write_text("A = 1\n", encoding="utf8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c")
    (root / "m.py").write_text("A = 2\n", encoding="utf8")
    return root


def _git(root, *args):
    subprocess.run(
        # gpgsign off: an ambient signing setup with no signer makes the fixture
        # commit fail before anything is asserted.
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def old_git(monkeypatch):
    """Pretend the local git is `version`; returns the argvs it is asked to run."""
    real = subprocess.run
    calls: list[list[str]] = []

    def use(version):
        monkeypatch.setattr(fetch, "_git_version_cache", version)

        def run(argv, *a, **kw):
            calls.append(argv)
            if version < (2, 26) and "--show-scope" in argv:
                return subprocess.CompletedProcess(argv, 129, b"", b"error: unknown option")
            if version < (2, 31) and kw.get("env"):
                kw["env"] = {k: v for k, v in kw["env"].items() if k != "GIT_CONFIG_COUNT"}
            return real(argv, *a, **kw)

        monkeypatch.setattr(integrity.subprocess, "run", run)
        return calls

    return use


@pytest.mark.parametrize("version", [(2, 25, 1), (2, 26, 0), (2, 30, 9), (2, 31, 0)])
def test_a_repo_without_filters_works_on_any_git(repo, old_git, version):
    old_git(version)
    provenance = get_source_provenance(repo)
    assert provenance["dirty"] is True and "status_error" not in provenance
    assert list(get_git_diff_spans("HEAD", repo)) == ["m.py"]


def _add_filter(repo, marker, how):
    body = f"\"touch '{marker.as_posix()}'; cat\""
    text = f'[filter "x"]\n\tclean = {body}\n'
    config = repo / ".git" / "config"
    if how == "config":
        extra = text
    elif how == "include":
        (repo / "planted.inc").write_text(text, encoding="utf8")
        extra = "[include]\n\tpath = ../planted.inc\n"
    else:
        # `core.repositoryformatversion` 0 honours this extension too.
        (repo / ".git" / "config.worktree").write_text(text, encoding="utf8")
        extra = "[extensions]\n\tworktreeConfig = true\n"
    with config.open("a", encoding="utf8") as f:
        f.write(extra)
    (repo / ".gitattributes").write_text("* filter=x\n", encoding="utf8")


@pytest.mark.parametrize("how", ["config", "include", "worktree"])
@pytest.mark.parametrize("version", [(2, 25, 1), (2, 30, 9)])
def test_old_git_never_runs_a_repos_filter(repo, tmp_path, old_git, version, how):
    marker = tmp_path / "ran"
    _add_filter(repo, marker, how)
    calls = old_git(version)
    assert get_source_provenance(repo)["status_error"] is True
    with pytest.raises(ValueError, match="git"):
        get_git_diff_spans("HEAD", repo)
    assert not any("status" in c or "diff" in c for c in calls)
    assert not marker.exists()


def test_an_unknown_git_version_fails_closed_with_filters(repo, tmp_path, monkeypatch):
    _add_filter(repo, tmp_path / "ran", "config")
    monkeypatch.setattr(fetch, "_git_version_cache", None)
    monkeypatch.setattr(fetch, "_probe_git_version", lambda: None)
    assert integrity._no_repo_filters(repo) is None


@pytest.mark.parametrize("how", ["config", "include", "worktree"])
def test_a_new_git_turns_the_filter_off(repo, tmp_path, old_git, how):
    _add_filter(repo, tmp_path / "ran", how)
    old_git((2, 31, 0))
    env = integrity._no_repo_filters(repo)
    assert env is not None
    assert env["GIT_CONFIG_KEY_0"] == "filter.x.clean" and env["GIT_CONFIG_VALUE_0"] == ""
    assert env["GIT_CONFIG_COUNT"] == "4"
