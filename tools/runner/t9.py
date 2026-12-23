import subprocess, tempfile, shutil, os, json
from pathlib import Path
env = dict(os.environ, GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@b", GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@b")
d = Path(tempfile.mkdtemp()) / "r"; d.mkdir()
(d / "a.py").write_text("def f(): pass\n")
sh = lambda *a: subprocess.run(a, cwd=d, env=env, capture_output=True, text=True)
sh("git", "init", "-q"); sh("git", "add", "-A"); sh("git", "commit", "-qm", "x")
(d / ".git/info/exclude").write_text("/.r2g/\n")
for _ in range(2):
    sh("python", "-m", "repo2graph", "build", ".", "-o", ".r2g")
    st = json.loads((d / ".r2g/agent/stats.json").read_text())
    print("skipped_dotfile", st.get("skipped_dotfile"), {k: v for k, v in st.items() if "skip" in k and v})
    if not (d.parent / "old").exists(): shutil.copytree(d / ".r2g", d.parent / "old")
r = sh("python", "-m", "repo2graph", "diff", "../old", ".r2g", "--affected-tests"); print(r.stdout[:500], r.stderr[:500])
