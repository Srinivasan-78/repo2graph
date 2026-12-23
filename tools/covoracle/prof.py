"""Usage: <venv python> prof.py INDEX REPO PATH:LINE... : profile find_affected_tests."""
import cProfile, pstats, sys, time
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index
ix = Index(sys.argv[1]); repo = sys.argv[2]
pr = cProfile.Profile(); t = time.process_time(); pr.enable()
for a in sys.argv[3:]:
    p, l = a.rsplit(":", 1)
    r = find_affected_tests(ix, repo_path=repo, modified_spans={p: [(int(l), int(l))]})
    print(a, len(r["affected_tests"]), r["truncated"], r["blast_radius_nodes"])
pr.disable(); print(time.process_time() - t)
s = pstats.Stats(pr); s.sort_stats("tottime").print_stats(12); s.sort_stats("cumulative").print_stats(25)
