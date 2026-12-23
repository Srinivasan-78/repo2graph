import sys, json, random, shutil, io, contextlib
from pathlib import Path
import repo2graph
from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index
S = Path("SCRATCH/runner/share")
def run():
    tag = sys.argv[1]
    print(tag, repo2graph.__file__)
    for name in sys.argv[2:] or ["flask", "starlette", "click", "httpx", "express", "zod"]:
        repo = S / name
        if not repo.exists():
            shutil.copytree(f"/home/user/corpus/{name}", repo, symlinks=True)
        idx = S / f"{name}.before.idx"
        if not idx.exists():
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                main(["build", str(repo), "-o", str(idx)])
        index = Index(idx)
        ext = {"express": (".js",), "zod": (".ts",), "gin": (".go",), "cobra": (".go",), "jsoup": (".java",), "monolog": (".php",), "ripgrep": (".rs",)}.get(name, (".py",))
        syms = sorted((n["path"], n["start_line"]) for n in index.nodes.values()
                      if n.get("type") == "symbol" and str(n.get("path", "")).endswith(ext))
        picks = random.Random(7).sample(syms, 30)
        out = []
        import time
        t0 = time.process_time()
        for path, line in picks:
            r = find_affected_tests(index, modified_spans={path: [(line + 1, line + 1)]}, repo_path=repo)
            out.append([path, line, r["truncated"], r["incomplete_reason"], r["affected_tests"]])
        (S / f"{name}.{tag}.final.json").write_text(json.dumps(out))
        print(name, "cpu %.1f" % (time.process_time() - t0), "flagged", sum(o[2] for o in out), "/ 30", "selected", sum(len(o[4]) for o in out))

if __name__ == "__main__":
    run()
