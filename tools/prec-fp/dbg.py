import sys, json
sys.path.insert(0,'exp')
from repo2graph import graphdiff as g
from repo2graph.query import Index
ix=Index('idx/starlette')
r=g.find_affected_tests(ix, repo_path='../affected/starlette', modified_spans={'starlette/requests.py':[(int(sys.argv[1]),)*2]})
w=g.LAST[0]
print(r['modified_symbols'], len(r['impacted_callers']), r['module_level_changes'])
for n in w.visited:
    if 'types.py' in n: print(n, w.nprov.get(n), n in w.expanded, w.tprov.get('tests/types.py'))
