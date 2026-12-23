import json,sys,glob
p=glob.glob(f"idx/{sys.argv[1]}/**/edges.jsonl",recursive=True)[0]
E=[json.loads(l) for l in open(p)]
for e in E:
    if any(a in e['src'] or a in e['dst'] for a in sys.argv[2:]): print(e['type'],e['src'][-70:],'->',e['dst'][-70:],e.get('confidence'),e.get('target','') or '')
