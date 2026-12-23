import sys,time,pathlib
sys.path.insert(0,sys.argv[1])
from repo2graph import parse as P
for repo in ["flask","gin","zod"]:
    files=[f for f in pathlib.Path("/home/user/corpus",repo).rglob("*") if f.suffix in (".py",".go",".ts") and f.is_file()]
    a=time.process_time()
    for f in files:
        P.parse_source(f.read_bytes(), P.EXT_LANG[f.suffix], redact=True)
    print(repo,len(files),round(time.process_time()-a,1))
