import time, sys, repo2graph
from repo2graph import runner_config as rc
from repo2graph.graphdiff import _source
for n in ["flask","starlette","click","httpx","express","zod","gin","viper","cobra","framework","monolog","jsoup","leveldb","serde","ripgrep","Dapper","MediatR","okio","moshi","Alamofire","swift-argument-parser"]:
    root=f"/home/user/corpus/{n}"
    files=rc._repo_files(root)
    spans=[f"x{e}" for e in (".js",".py",".php",".rb",".java",".ts")]
    best=9e9
    for _ in range(3):
        _source.cache_clear(); t=time.process_time()
        found,reasons=rc.custom_tests(spans, root)
        best=min(best,time.process_time()-t)
    print(n, round(best,3), len(found), reasons)
