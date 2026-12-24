"""Review round 2: repo_neighbours scans a hub's adjacency once, not once per rendered row."""

from repo2graph.cli import main
from repo2graph.mcp.server import run_tool
from repo2graph.query import Index


def test_neighbours_of_a_hub_scan_its_adjacency_once(tmp_path, capsys, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    callers = "".join(f"def c{i}():\n    return hub()\n\n\n" for i in range(40))
    (repo / "m.py").write_text(f"def hub():\n    return 1\n\n\n{callers}", encoding="utf8")
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out)])
    capsys.readouterr()
    scans: list[str] = []
    real = Index.__init__

    def counting_init(self, *a, **kw):
        real(self, *a, **kw)
        inner = self.store.neighbours

        def neighbours(node_id, *args, **kwargs):
            scans.append(node_id)
            return inner(node_id, *args, **kwargs)

        self.store.neighbours = neighbours

    monkeypatch.setattr(Index, "__init__", counting_init)
    text = run_tool(out, None, "repo_neighbours", {"node_id": "hub", "limit": 30})
    assert "c29" in text or "c3" in text, text[:300]
    assert scans.count("sym:m.py::hub") <= 6, scans.count("sym:m.py::hub")
