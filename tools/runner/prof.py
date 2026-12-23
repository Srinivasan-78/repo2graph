import cProfile, pstats, json, random, sys
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index
def main():
    for name, ext in (("jsoup", ".java"), ("zod", ".ts")):
        index = Index(f"share/{name}.before.idx")
        syms = sorted((n["path"], n["start_line"]) for n in index.nodes.values() if n.get("type")=="symbol" and str(n.get("path","")).endswith(ext))
        picks = random.Random(7).sample(syms, 8)
        pr = cProfile.Profile(); pr.enable()
        for p, l in picks:
            find_affected_tests(index, modified_spans={p: [(l+1, l+1)]}, repo_path=f"share/{name}")
        pr.disable()
        st = pstats.Stats(pr)
        print(name, round(st.total_tt, 2))
        for (f, ln, fn), (cc, nc, tt, ct, _) in st.stats.items():
            if "runner_" in f and ct > 0.03 or fn in ("find_affected_tests",):
                print("  ", fn, nc, round(ct, 2))
if __name__ == "__main__":
    main()
