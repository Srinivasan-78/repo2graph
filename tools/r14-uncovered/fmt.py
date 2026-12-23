import sys,json,re,pathlib
sys.path.insert(0,'SCRATCH/r14-uncovered/deps')
import networkx as nx
o=pathlib.Path(sys.argv[1])
def jl(n): return [json.loads(l) for l in (o/'agent'/n).read_text().split('\n') if l]
N=jl('nodes.jsonl');E=jl('edges.jsonl')
try:
    G=nx.read_graphml(o/'human/graph.graphml',force_multigraph=True)
    print('graphml nodes',G.number_of_nodes(),len(N),'edges',G.number_of_edges(),len(E))
    ids={re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]','',n['id']) for n in N}
    print('ids equal',set(G.nodes)==ids)
    from collections import Counter
    a=Counter((u,v,d['type']) for u,v,d in G.edges(data=True)); b=Counter((e['src'],e['dst'],e['type']) for e in E)
    print('edge multiset equal',a==b)
except Exception as ex: print('GRAPHML FAIL',type(ex),ex)
s=(o/'agent/graph.cypher').read_text().split('\n')
m=[l for l in s if l.startswith('MERGE')];r=[l for l in s if l.startswith('MATCH')]
print('cypher',len(m),len(r), len([l for l in s if l and not l.startswith(('MERGE','MATCH','CREATE'))]))
