import inspect, os, pickle, subprocess, sys, time
from repo2graph.security import redact_content
haspath = "path" in inspect.signature(redact_content).parameters
REPOS = "gin viper cobra flask starlette click httpx framework monolog jsoup leveldb serde ripgrep zod express Dapper MediatR okio moshi Alamofire swift-argument-parser".split()
res, n, slow = {}, 0, []
for r in REPOS:
    root = "/home/user/corpus/" + r
    files = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True).stdout.decode().split("\0")
    for f in filter(None, files):
        p = os.path.join(root, f)
        if os.path.islink(p) or not os.path.isfile(p): continue
        b = open(p, "rb").read()
        if b"\0" in b: continue
        try: t = b.decode("utf-8")
        except UnicodeDecodeError: continue
        n += 1
        a = time.process_time()
        out = redact_content(t, path=f)[0] if haspath else redact_content(t)[0]
        d = time.process_time() - a
        if d > 2: slow.append((r, f, len(t), round(d, 1)))
        if out != t: res[(r, f)] = out
pickle.dump((n, res), open(sys.argv[1], "wb"))
print(n, len(res), slow)
