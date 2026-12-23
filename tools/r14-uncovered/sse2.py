import subprocess,time,os,asyncio,json,sys,socket,http.client,urllib.parse
S='SCRATCH/r14-uncovered'
for k in list(os.environ):
    if 'proxy' in k.lower(): del os.environ[k]
from mcp import ClientSession
from mcp.client.sse import sse_client
def start(*a,port):
    p=subprocess.Popen(['repo2graph-mcp','/home/user/corpus/flask','-o',S+'/idx_flask','--no-auto-build','--transport','sse','--port',str(port),*a],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    for _ in range(100):
        if p.poll() is not None: return p
        try: socket.create_connection(('::1' if '::1' in a else '127.0.0.1',port),timeout=.2).close(); return p
        except OSError: time.sleep(.2)
    return p
def code(url,method='GET',headers={}):
    u=urllib.parse.urlsplit(url)
    try:
        c=http.client.HTTPConnection(u.hostname,u.port,timeout=5)
        c.putrequest(method,u.path+('?'+u.query if u.query else ''),skip_host=True)
        h=dict(headers); h.setdefault('Host',u.netloc)
        for k,v in h.items(): c.putheader(k,v)
        if method=='POST': c.putheader('Content-Length','2')
        c.endheaders(b'{}' if method=='POST' else None)
        r=c.getresponse(); return r.status
    except Exception as e: return type(e).__name__
async def calls(url,headers=None):
    async with sse_client(url,headers=headers,timeout=20) as (r,w):
        async with ClientSession(r,w) as s:
            await s.initialize()
            seq=[]
            qs=['url_for','blueprint','session','config','json','request context','route','app']
            for q in qs: seq.append((await s.call_tool('repo_search',{'query':q})).content[0].text)
            par=await asyncio.gather(*[s.call_tool('repo_search',{'query':q}) for q in qs*5])
            bad=sum(p.content[0].text!=seq[i%8] for i,p in enumerate(par))
            # cancellation
            t=asyncio.ensure_future(s.call_tool('repo_search',{'query':'template render'})); await asyncio.sleep(0); t.cancel()
            try: await t
            except BaseException as e: pass
            after=(await s.call_tool('repo_search',{'query':'url_for'})).content[0].text
            return len(par),bad,after==seq[0]
async def two(url): return await asyncio.gather(*[calls(url) for _ in range(4)])
p=start(port=18761)
u='http://127.0.0.1:18761'
for h in [{},{'Host':'evil.example:18761'},{'Origin':'http://evil.example'},{'Host':'localhost:18761'},{'Origin':'null'}]:
    print(h,'sse',code(u+'/sse',headers=h))
print('healthz',code(u+'/healthz'),'messages nosession',code(u+'/messages/?session_id='+'0'*32,'POST',{'Content-Type':'application/json'}), 'evil post',code(u+'/messages/?session_id='+'0'*32,'POST',{'Host':'evil','Content-Type':'application/json'}))
print('concurrent',asyncio.run(two(u+'/sse')))
p.terminate(); o=p.communicate()[0]; print('server tracebacks',o.count('Traceback')); open(S+'/sse.log','w').write(o)
p=start('--host','::1',port=18774); time.sleep(3); print(p.poll()); print(code('http://[::1]:18774/healthz')); p.terminate(); print(p.communicate()[0][-600:])
p=start(port=18775); q=start(port=18775); 
try: q.wait(30)
except Exception: pass
print('port busy rc',q.poll(),q.stdout.read()[-300:] if q.poll() is not None else ''); p.kill(); q.kill()
