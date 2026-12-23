import json, subprocess, sys, os
def run(repo, out, calls, list_tools=False):
    p = subprocess.Popen([sys.executable, "-m", "repo2graph.mcp", repo, "-o", out, "--no-auto-build"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd=repo)
    def send(m): p.stdin.write(json.dumps(m)+"\n"); p.stdin.flush()
    def recv(i):
        while True:
            line = p.stdout.readline()
            if not line: raise SystemExit("server died")
            m = json.loads(line)
            if m.get("id") == i: return m
    send({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"bench","version":"1"}}}); recv(1)
    send({"jsonrpc":"2.0","method":"notifications/initialized"})
    res=[]
    if list_tools:
        send({"jsonrpc":"2.0","id":2,"method":"tools/list"}); res.append(recv(2))
    for n,(name,args) in enumerate(calls):
        send({"jsonrpc":"2.0","id":10+n,"method":"tools/call","params":{"name":name,"arguments":args}}); res.append(recv(10+n))
    p.stdin.close()
    _,st,ru = os.wait4(p.pid,0)
    return ru.ru_utime+ru.ru_stime, res
if __name__=="__main__":
    print(json.dumps([(t["name"], list(t["inputSchema"].get("properties",{}))) for t in run(sys.argv[1], sys.argv[2], [], True)[1][0]["result"]["tools"]]))
