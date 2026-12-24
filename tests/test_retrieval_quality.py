"""What a context pack spends its budget on; insights over the whole graph."""

from __future__ import annotations

import pytest

from repo2graph.cli import main
from repo2graph.mcp import TOOL_SCHEMAS, dispatch
from repo2graph.query import _MACHINE_WRITTEN_RE, Index


def _index(tmp_path, files: dict[str, str], formats: str = "jsonl,overview") -> Index:
    repo = tmp_path / "repo"
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8", newline="\n")
    out = tmp_path / "idx"
    assert main(["build", str(repo), "-o", str(out), "--formats", formats]) == 0
    return Index(out)


@pytest.fixture
def orders(tmp_path):
    body = "\n".join(f"    total += price_of(order, {i})" for i in range(12))
    files = {
        f"m{n}.py": f"LIMIT_{n} = {n}\n\n\ndef settle_order_{n}(order):\n    total = 0\n{body}\n"
        f"    return total\n"
        for n in range(6)
    }
    return _index(tmp_path, files)


QUERY = "how is an order settled"


def _heading(idx: Index) -> str:
    return idx.overview.strip().split("\n")[0]


def test_the_map_only_spends_budget_the_code_did_not_need(orders):
    roomy = orders.pack_context(QUERY)
    assert roomy["markdown"].startswith(_heading(orders))
    tight = orders.pack_context(QUERY, budget_tokens=700)
    assert tight["markdown"].startswith("### [cite: ")
    assert tight["truncated"], "code that did not fit must be reported"
    reserved = orders.pack_context(QUERY, budget_tokens=700, repo_map=True)
    assert reserved["markdown"].startswith(_heading(orders))
    assert len(tight["chunks"]) > len(reserved["chunks"])
    assert max(tight["tokens_used"], reserved["tokens_used"]) <= 700
    assert _heading(orders) not in orders.pack_context(QUERY, repo_map=False)["markdown"]


def test_repo_search_takes_repo_map(orders):
    assert TOOL_SCHEMAS["repo_search"]["properties"]["repo_map"]["type"] == "boolean"

    def search(**args) -> str:
        return dispatch(orders, "repo_search", {"query": QUERY, "budget_tokens": 700, **args})

    assert _heading(orders) not in search()
    assert _heading(orders) in search(repo_map=True)
    # Anything but a real boolean leaves the answer as it was, with a note (#45).
    assert search() == search(repo_map=False)
    noted = search(repo_map="yes")
    assert noted == "_note: repo_map='yes' is not true or false; used the default._\n\n" + search()


def test_a_pack_holds_source_lines_not_generated_headers(orders):
    assert any(c["text"].startswith("# file: ") for c in orders.chunks)
    pack = orders.pack_context(QUERY)
    assert pack["seeds"]
    for c in pack["chunks"]:
        assert not c["text"].startswith("# file: ")
    # `retrieve` is a pinned surface and keeps them.
    assert orders.retrieve(QUERY)[0]["text"].startswith("# file: ")


def test_spare_budget_goes_to_further_definitions_unless_k_was_chosen(tmp_path):
    files = {
        f"m{n}.py": f"LIMIT_{n} = {n}\n\n\ndef settle_order_{n}(order):\n    return order\n"
        for n in range(20)
    }
    idx = _index(tmp_path, files)
    assert len(idx.pack_context(QUERY, hops=0)["seeds"]) > 8
    for k in (3, 12):
        assert len(idx.pack_context(QUERY, k=k, hops=0)["seeds"]) == k
    assert len(idx.pack_context(QUERY, hops=0, fill=False)["seeds"]) == 8
    # No budget holds at least what any budget does; a page is exactly k seeds.
    assert len(idx.pack_context(QUERY, hops=0, budget_chars=0)["seeds"]) > 8
    assert len(idx.pack_context(QUERY, hops=0, seed_offset=0)["seeds"]) == 8
    ids = [c["id"] for c in idx.pack_context(QUERY)["chunks"]]
    assert len(ids) == len(set(ids))


def test_a_symbol_split_by_size_is_packed_whole_with_a_true_citation(tmp_path):
    steps = [f"    ledger.append(('entry number {i}', order.total + {i}))" for i in range(150)]
    source = ["def settle_order(order, ledger):", *steps, "    return balance_books(ledger)"]
    idx = _index(tmp_path, {"billing.py": "\n".join(source) + "\n"})
    parts = [c for c in idx.chunks if c["node_id"] == "sym:billing.py::settle_order"]
    assert len(parts) > 1
    (seed,) = idx.pack_context("balance books", budget_chars=0)["seeds"][:1]
    assert (seed["start_line"], seed["end_line"]) == (1, len(source))
    assert seed["text"].split("\n") == source
    # Too big to fit whole: the matching part, under its own citation.
    (part,) = idx.pack_context("balance books", budget_chars=6000)["seeds"]
    s, e = part["start_line"], part["end_line"]
    assert s > 1 and part["text"].rstrip("\n").split("\n") == source[s - 1 : e]
    # The whole symbol stands for its own part, not for another candidate.
    credit: list[int] = []
    out = idx.pack_context("balance books", budget_chars=0, k=1, credit=credit)
    assert len(out["seeds"]) == 1 and credit[:1] == [0], credit


def test_a_file_the_parser_named_few_symbols_in_can_give_several_seeds(tmp_path):
    """`app['use'] = function` is not a symbol, so such a file is one node of many chunks."""
    body = "\n".join(
        f"app['handler{i}'] = function (req, res) {{\n  // serve the request number {i}\n"
        f"  res.send('response body {i}' + req.path)\n}}\n"
        for i in range(120)
    )
    idx = _index(tmp_path, {"app.js": body})
    assert len({c["node_id"] for c in idx.chunks}) == 1 and len(idx.chunks) > 2
    pack = idx.pack_context("how is a request served", budget_tokens=8000)
    assert len(pack["seeds"]) > 1
    assert len(idx.pack_context("how is a request served", k=3)["seeds"]) == 1


def test_a_question_finds_other_forms_of_its_words(tmp_path):
    files = {
        "headers.py": "def parse_link(header):\n    return header.split(';')\n",
        "other.py": "def unrelated(value):\n    return value\n",
    }
    idx = _index(tmp_path, files)
    pack = idx.pack_context("where are links parsed from headers")
    assert pack["seeds"][0]["path"] == "headers.py"


def test_the_words_asked_for_outrank_their_other_forms(tmp_path):
    files = {
        "a.py": "def link():\n    return 'link link link'\n",
        "b.py": "def links():\n    return 'links links links'\n",
    }
    idx = _index(tmp_path, files)
    ranked = idx.score_rrf("links", word_forms=True)
    assert idx.chunks[ranked[0][1]]["path"] == "b.py"


def test_the_same_code_is_shown_once(tmp_path):
    body = "def convert_currency(amount, rate):\n    total = amount * rate\n    return round(total, 2)\n"
    copies = {f"copy{i}.py": body for i in range(6)}
    pack = _index(tmp_path, copies).pack_context("convert currency amount rate", k=8)
    shown = [c for c in pack["chunks"] if c["why"] != "seed"]
    assert not [c for c in shown if "convert_currency" in c["text"]]


@pytest.mark.parametrize(
    "path, machine",
    [
        ("static/app.min.js", True),
        ("api/order_pb2.py", True),
        ("src/generated/client.ts", True),
        ("src/generator.py", False),
        ("src/distance.py", False),
        ("app/vendors.py", False),
    ],
)
def test_machine_written_files_are_recognised(path, machine):
    assert bool(_MACHINE_WRITTEN_RE.search(path)) is machine


def test_a_word_is_found_inside_a_longer_one(tmp_path):
    files = {f"f{i}.py": f"def other{i}():\n    return 'some filler text {i}'\n" for i in range(6)}
    files["net.py"] = "def set_keepalive(seconds):\n    return seconds\n"
    idx = _index(tmp_path, files)
    ranked = idx.score_rrf("keep connection", word_forms=True)
    assert idx.chunks[ranked[0][1]]["path"] == "net.py"
    assert not [i for _s, i in idx.score("keep connection") if idx.chunks[i]["path"] == "net.py"]


def test_a_big_class_is_not_packed_for_one_method(tmp_path):
    methods = "".join(
        f"    def step{i}(self):\n        return 'unrelated filler value {i}'\n\n"
        for i in range(60)
    )
    body = "class Machine:\n" + methods + "    def refund(self, order):\n        return order\n"
    pack = _index(tmp_path, {"m.py": body}).pack_context("refund order", budget_tokens=4000)
    assert "Machine.refund" in [c["qualname"] for c in pack["chunks"]]
    assert "Machine" not in [c["qualname"] for c in pack["chunks"] if c["why"] != "seed"]


def test_long_queries_limit_infix_matching_but_keep_exact_matches(tmp_path):
    idx = _index(tmp_path, {"net.py": "def set_keepalive(seconds):\n    return seconds\n"})
    longer_terms = " ".join(letter * 12 for letter in "abcdefghijkl")

    def matches(query):
        return {idx.chunks[i]["path"] for _score, i in idx.score_rrf(query, word_forms=True)}

    assert matches("keep") == {"net.py"}
    assert matches(longer_terms + " keep") == set()
    assert matches(longer_terms + " keepalive") == {"net.py"}


def test_a_filler_is_credited_with_the_copy_it_suppressed(tmp_path):
    copy = (
        "def ledger_round(amount, places):\n    scaled = amount * (10 ** places)\n"
        "    return int(scaled + 0.5) / (10 ** places)\n"
    )
    files = {
        "main.py": "def ledger_balance(ledger):\n    return sum(ledger)  # ledger balance\n",
        "a/fmt.py": copy,
        "b/fmt.py": copy,
    }
    idx = _index(tmp_path, files)
    credit: list[int] = []
    out = idx.pack_context("ledger balance", budget_chars=4000, k=1, fill=True, credit=credit)
    ids = [c["id"] for c in out["chunks"]]
    assert sum("fmt.py" in i for i in ids) == 1, ids
    # A merge that drops the packed copy must count the suppressed one too.
    assert credit[next(n for n, i in enumerate(ids) if "fmt.py" in i)] == 1, credit
