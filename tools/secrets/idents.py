import os, re, subprocess, pickle
REPOS="gin viper cobra flask starlette click httpx framework monolog jsoup leveldb serde ripgrep zod express Dapper MediatR okio moshi Alamofire swift-argument-parser".split()
rx=re.compile(r"(?<![A-Za-z0-9_])[a-z]{2,}(?:[A-Z][a-z]+)+V?\d{1,2}(?![A-Za-z0-9_])")
ids=set()
for r in REPOS:
    root="/home/user/corpus/"+r
    for f in subprocess.run(["git","-C",root,"ls-files","-z"],capture_output=True).stdout.decode().split("\0"):
        p=os.path.join(root,f)
        if not f or os.path.islink(p) or not os.path.isfile(p): continue
        b=open(p,"rb").read()
        if b"\0" in b: continue
        ids|=set(rx.findall(b.decode("utf-8","ignore")))
pickle.dump(sorted(ids),open("idents.pkl","wb")); print(len(ids))
# also identifiers with no digit restriction, for the context forms
