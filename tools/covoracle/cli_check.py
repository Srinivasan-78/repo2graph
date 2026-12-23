"""Confirm score.py's in-process selection equals the CLI's.

Usage: <worktree venv python> cli_check.py REPO_DIR RESULT.json N
For N functions spread over RESULT.json: copy REPO_DIR, insert `_r2g_edit = 1` before the
first body statement, build, run `repo2graph diff --affected-tests --base-commit HEAD`,
and compare affected tests and the incomplete flag with the recorded in-process answer."""
import json, shutil, subprocess, sys, tempfile
from pathlib import Path

repo, rows, n = Path(sys.argv[1]).resolve(), json.load(open(sys.argv[2])), int(sys.argv[3])
rows = [r for r in rows if r["kind"] == "func" and r["tests"]]
rows = rows[:: max(1, len(rows) // n)][:n]
same = 0
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp) / "repo"
    shutil.copytree(repo, work)
    for r in rows:
        path = work / r["path"]
        old = path.read_text()
        lines = old.split("\n")
        i = r["line"] - 1
        lines.insert(i, " " * r["col"] + "_r2g_edit = 1")
        path.write_text("\n".join(lines))
        idx = Path(tmp) / "idx"
        cli = [sys.executable, "-m", "repo2graph"]
        subprocess.run([*cli, "build", str(work), "-o", str(idx), "--formats", "jsonl", "--force"], check=True,
                       capture_output=True)
        out = subprocess.run([*cli, "diff", "--affected-tests", "--base-commit", "HEAD", "-r", str(work), "-o",
                              str(idx), "--format", "json"], capture_output=True, text=True)
        path.write_text(old)
        got = json.loads(out.stdout)
        ok = sorted(got["affected_tests"]) == r["selected"] and got["truncated"] == r["truncated"]
        same += ok
        if not ok:
            print("DIFF", r["path"], r["qual"], "cli-only", sorted(set(got["affected_tests"]) - set(r["selected"])),
                  "inproc-only", sorted(set(r["selected"]) - set(got["affected_tests"])), got["truncated"], r["truncated"])
print(f"{same}/{len(rows)} identical")
