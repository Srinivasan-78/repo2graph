import time
from tree_sitter_language_pack import get_parser
p=get_parser("java")
for n in (2000,8000):
    src=("class A {\n"+"".join(f"  int f{i}(){{return 1;}}\n" for i in range(n))+"}\n").encode()
    t=p.parse(src)
    body=t.root_node.children[0].child_by_field_name("body")
    kids=body.named_children
    for what in ("prev_sibling","parent"):
        s=time.process_time()
        for k in kids: getattr(k,what)
        print(n,what,time.process_time()-s)
