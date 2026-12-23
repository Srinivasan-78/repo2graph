import sys,re
sys.path.insert(0,"/home/user/wt/rev-sec")
from repo2graph.query import Index
from repo2graph.mcp.tools import dispatch, list_resources, read_resource
idx=Index("hout")
pat=re.compile(r"Qx\d\dwAbmK9vPq")
hits={}
def rec(n,s): 
    for h in pat.findall(s): hits.setdefault(n,set()).add(h[2:4])
rec("map",dispatch(idx,"repo_map",{}))
for q in ["password","DB_PASSWORD","api_key","env locals","DB_PASS","SECRET_KEY","api-key","ParameterValue","block"]:
    rec("search",dispatch(idx,"repo_search",{"query":q,"k":30,"budget_tokens":20000}))
    rec("find",dispatch(idx,"repo_find_symbol",{"name":q,"limit":50}))
for p in ["e.tf","g.csv","h.ini",".flaskenv","api-key.txt","Makefile","i.json","j.yaml","d.yaml"]:
    r=dispatch(idx,"repo_read",{"path":p}); rec("read:"+p,r)
s=dispatch(idx,"repo_find_symbol",{"name":"env","limit":50}); print(s[:500])
nid="sym:e.tf::env.DB_PASSWORD.Qx07wAbmK9vPq"
rec("neigh",dispatch(idx,"repo_neighbours",{"node_id":nid}))
rec("blast",dispatch(idx,"repo_blast_radius",{"node_id":nid}))
for r in list_resources("hout"):
    rec("res",read_resource(idx,r["uri"])[1])
print(hits)
