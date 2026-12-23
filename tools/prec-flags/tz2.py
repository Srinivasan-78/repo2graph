import json,time,random,sys
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index
import importlib.util,repo2graph.graphdiff as gd
sp=importlib.util.spec_from_file_location('p','tail.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m);m.apply(gd,{})
find_affected_tests=gd.find_affected_tests
ix=Index("idx/zod")
rows=json.load(open("old/zod.json"))
units={u["id"]:u for u in json.load(open("../covoracle-js/units-zod.json"))}
for r in rows[:6]:
    u=units[r["id"]]
    for h in (4,):
        t=time.process_time()
        x=find_affected_tests(ix,repo_path="repos/zod",modified_spans={u["path"]:[(u["line"],u["line"])]},max_hops=h)
        print(r["id"],h,round(time.process_time()-t,2),len(x["affected_tests"]),x["blast_radius_nodes"],"max_hops limit" in x["incomplete_reason"],flush=True)
