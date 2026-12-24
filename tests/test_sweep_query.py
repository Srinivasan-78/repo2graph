"""Budgets that cut results must say so, the way the docs say they will."""

from __future__ import annotations

import json

import pytest

from repo2graph.cli import main
from repo2graph.config import render
from repo2graph.explain import open_indexes, pack_context
from repo2graph.query import Index

# Thirty small definitions that all match one question: enough that the pack's
# optional filler runs out of budget after every seed has fit.
LEDGER = "".join(
    f"def ledger_total_{i}(x):\n    '''ledger total helper {i}'''\n"
    + "    y = x\n" * 10
    + "    return y\n\n"
    for i in range(30)
)


def _index(tmp_path, name, files):
    repo = tmp_path / name
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf8")
    out = repo / ".r2g"
    main(["build", str(repo), "-o", str(out), "--formats", "jsonl"])
    return out


@pytest.fixture
def ledger(tmp_path, capsys):
    out = _index(tmp_path, "ledger", {"m.py": LEDGER})
    capsys.readouterr()
    return out


@pytest.fixture
def big_and_small(tmp_path, capsys):
    big = "def charge_invoice(invoice):\n" + "    invoice.total = invoice.total * 100\n" * 100
    a = _index(tmp_path, "billing", {"invoice.py": big})
    b = _index(tmp_path, "orders", {"order.py": "def charge_order(order):\n    return 1\n"})
    capsys.readouterr()
    return a, b


def test_federated_pack_reports_a_seed_a_member_index_dropped(big_and_small):
    """Index A's best seed does not fit the budget. A alone says so; merged with
    B it used to report truncated False and omitted 0, the seed gone silently."""
    a, b = big_and_small
    alone = Index(a).pack_context("charge invoice", budget_chars=1500, fill=False)
    assert alone["truncated"] and not alone["chunks"]

    pack = pack_context(open_indexes([str(a), str(b)]), "charge invoice", budget_chars=1500)
    assert pack["chunks"], "B's seed fits and is packed"
    assert pack["truncated"] is True
    assert pack["budget_exhausted"] is True
    assert pack["omitted_chunk_count"] >= 1


def test_federated_pack_unbounded_cuts_nothing(big_and_small):
    pack = pack_context(open_indexes([str(d) for d in big_and_small]), "charge", budget_chars=0)
    assert not pack["truncated"] and not pack["budget_exhausted"]
    assert pack["omitted_chunk_count"] == 0


def test_query_budget_zero_means_unlimited(ledger, capsys):
    """docs/cli.md Conventions: 0 means unlimited for the budgets. It returned one chunk."""
    idx = Index(ledger)
    assert len(idx.retrieve("ledger total", budget_chars=0)) == len(
        idx.retrieve("ledger total", budget_chars=10**9)
    )
    assert len(idx.retrieve("ledger total", budget_chars=0)) > 1

    main(["query", "ledger total", "-o", str(ledger), "--budget", "0", "--format", "json"])
    assert len(json.loads(capsys.readouterr().out)) > 1


def test_query_marks_a_top_match_larger_than_the_budget(ledger, capsys):
    """The first chunk is always returned; a budget it overruns is no longer silent."""
    res = Index(ledger).retrieve("ledger total", budget_chars=50)
    assert len(res) == 1 and len(res[0]["text"]) > 50
    assert res[0]["over_budget"] is True

    main(["query", "ledger total", "-o", str(ledger), "--budget", "50", "--format", "json"])
    captured = capsys.readouterr()
    assert json.loads(captured.out)[0]["over_budget"] is True
    assert "over_budget" in captured.err

    main(["query", "ledger total", "-o", str(ledger), "--budget", "50"])
    assert "larger than --budget 50" in capsys.readouterr().err


def test_query_within_budget_carries_no_overrun_mark(ledger, capsys):
    res = Index(ledger).retrieve("ledger total", budget_chars=24000)
    assert res and not any("over_budget" in r for r in res)
    main(["query", "ledger total", "-o", str(ledger)])
    assert "over_budget" not in capsys.readouterr().err


def test_budget_exhausted_counts_rejected_filler(ledger):
    """Every seed fits (truncated False) but filler was cut: budget_exhausted
    mirrored truncated, contradicting "something was cut to fit"."""
    pack = Index(ledger).pack_context("ledger total", budget_chars=1800)
    assert pack["truncated"] is False
    assert pack["omitted_chunk_count"] > 0
    assert pack["budget_exhausted"] is True


def test_limitations_block_does_not_claim_nothing_was_cut_when_filler_was(ledger):
    pack = Index(ledger).pack_context("ledger total", budget_chars=1800)
    text = render(pack)
    assert "nothing was cut" not in text
    assert f"{pack['omitted_chunk_count']} lower-ranked candidate chunk(s) were left out" in text


def test_limitations_block_names_the_token_budget_that_governed(ledger):
    pack = Index(ledger).pack_context("ledger total", budget_tokens=60)
    assert pack["truncated"] and pack["budget_chars"]  # chars default still reported
    text = render(pack)
    assert f"of {pack['tokens_budget']} tokens" in text
    assert f"of {pack['budget_chars']} characters" not in text


def test_limitations_block_unchanged_when_nothing_was_cut():
    text = render(
        {
            "chunks": [{"path": "a.py", "why": "seed"}],
            "truncated": False,
            "omitted_chunk_count": 0,
            "used_chars": 100,
            "budget_chars": 24000,
        }
    )
    assert "(0% of 24000 characters), so nothing was cut for space" in text


def test_federated_query_says_when_a_top_match_is_too_big_to_fit(big_and_small, capsys):
    """The merged set holds the budget strictly (test_federated.py); a top
    match too big for it used to vanish with no word on stderr."""
    from repo2graph.explain import retrieve

    a, b = big_and_small
    alone = Index(a).retrieve("charge invoice", budget_chars=50)
    assert alone and alone[0].get("over_budget") is True
    capsys.readouterr()
    merged = retrieve(open_indexes([str(a), str(b)]), "charge invoice", 50)
    assert all(len(r.get("text") or "") <= 50 for r in merged)
    err = capsys.readouterr().err
    assert "from billing" in err and "did not fit --budget 50" in err


def test_federated_query_within_budget_says_nothing(big_and_small, capsys):
    """A budget every match fits: a false note would show here (0 would not:
    it means unlimited and drops nothing)."""
    from repo2graph.explain import retrieve

    capsys.readouterr()
    merged = retrieve(open_indexes([str(d) for d in big_and_small]), "charge invoice", 100_000)
    assert merged
    assert "left out" not in capsys.readouterr().err


def test_a_copy_suppressed_as_a_duplicate_is_not_counted_as_omitted(tmp_path, capsys):
    """Two identical callees: the second is skipped as a copy of the first. No
    budget brings it back, so it is not "left out for space"."""
    fn = (
        "def compute_sum(item):\n    total = 0\n"
        + ("".join(f"    total = total + item.amount * {i}\n" for i in range(6)))
        + "    return total\n"
    )
    out = _index(
        tmp_path,
        "dup",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": (
                "from pkg.one import compute_sum as first\n"
                "from pkg.two import compute_sum as second\n\n\n"
                "def ledger_entry(item):\n    return first(item) + second(item)\n"
            ),
            "pkg/one.py": fn,
            "pkg/two.py": fn,
        },
    )
    capsys.readouterr()
    pack = Index(out).pack_context("ledger entry", budget_chars=0, k=1)
    assert [c["path"] for c in pack["chunks"]].count("pkg/one.py") + [
        c["path"] for c in pack["chunks"]
    ].count("pkg/two.py") == 1, "one copy is shown, the other suppressed"
    assert pack["omitted_chunk_count"] == 0
    assert pack["budget_exhausted"] is False


def test_a_zero_token_budget_is_reported_as_unlimited_tokens(ledger):
    """`budget_tokens=0` is unlimited; the default 24000 characters did not govern."""
    from repo2graph.config import confidence_report

    pack = Index(ledger).pack_context("ledger total", budget_tokens=0)
    assert pack["budget_unit"] == "tokens"
    report = confidence_report(pack)
    assert report["budget_unit"] == "tokens"
    assert report["budget_limit"] == 0 and report["budget_used_pct"] is None


def test_a_method_inside_a_packed_class_is_not_counted_as_omitted(tmp_path, capsys):
    """The whole class is in the pack, so its method is shown, not "left out"."""
    out = _index(
        tmp_path,
        "cls",
        {
            "pkg/__init__.py": "",
            "pkg/svc.py": (
                "class Ledger:\n    def post_entry(self, item):\n        return item.amount + 1\n"
                "\n    def other(self):\n        return 2\n"
            ),
            "pkg/a.py": (
                "from pkg.svc import Ledger\n\n\n"
                "def ledger_entry(item):\n    book = Ledger()\n    return book.post_entry(item)\n"
            ),
        },
    )
    capsys.readouterr()
    pack = Index(out).pack_context("ledger_entry book item", budget_chars=0, k=1, hops=2)
    assert any(c["path"] == "pkg/svc.py" for c in pack["chunks"])
    assert pack["omitted_chunk_count"] == 0
    assert pack["budget_exhausted"] is False
    # Cited, the class shows only its signature: the method is not in the pack.
    cited = Index(out).pack_context(
        "ledger_entry book item", budget_chars=0, k=1, hops=2, neighbours="cite"
    )
    assert any(c.get("citation_only") for c in cited["chunks"])
    assert cited["omitted_chunk_count"] >= 1


def test_a_merge_that_drops_a_class_counts_the_method_it_stood_for(tmp_path, capsys):
    """Each repository counts its class's method as shown; dropping the class must count both."""
    from repo2graph import explain

    files = {
        "pkg/__init__.py": "",
        "pkg/svc.py": (
            "class Ledger:\n    def post_entry(self, item):\n        return item.amount + 1\n"
            "\n    def other(self):\n        return 2\n"
        ),
        "pkg/a.py": (
            "from pkg.svc import Ledger\n\n\n"
            "def ledger_entry(item):\n    book = Ledger()\n    return book.post_entry(item)\n"
        ),
    }
    one, two = Index(_index(tmp_path, "one", files)), Index(_index(tmp_path, "two", files))
    capsys.readouterr()
    # Each repository's pack (about 410 characters) fits alone; together they do not.
    pack = explain.pack_context(
        [("one", one), ("two", two)], "ledger_entry book item", budget_chars=600, k=1, hops=2
    )
    shown = {(r["repo"], r.get("name")) for r in pack["chunks"]}
    assert ("one", "Ledger") in shown and ("two", "Ledger") not in shown
    assert pack["omitted_chunk_count"] == 2  # the class and the method it showed
    assert not any(k.startswith("\x00") for r in pack["chunks"] for k in r)
