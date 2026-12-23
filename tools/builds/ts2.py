import time
from tree_sitter_language_pack import get_parser
p=get_parser("hcl")
for n in (1000,4000):
    src=('locals {\n'+"".join(f"  v{i} = local.v{i-1 if i else 0}\n" for i in range(n))+"}\n").encode()
    t=p.parse(src)
    def find(nd):
        if nd.type=="body" and nd.named_child_count>1: return nd
        for c in nd.children:
            r=find(c)
            if r: return r
    kids=find(t.root_node).named_children
    for what in ("prev_sibling","parent"):
        s=time.process_time()
        for k in kids: getattr(k,what)
        print(n,what,len(kids),time.process_time()-s)
