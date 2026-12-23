import os,subprocess,threading,shutil,base64,http.server,functools,json,sys
S='SCRATCH/r14-uncovered'
base=S+'/ghsrv'; shutil.rmtree(base,ignore_errors=True); os.makedirs(base+'/o')
src=S+'/ghsrc'; shutil.rmtree(src,ignore_errors=True); os.makedirs(src)
g=lambda *a,cwd=src: subprocess.run(['git',*a],cwd=cwd,check=True,capture_output=True)
g('init','-q','-b','main'); g('config','user.email','a@b'); g('config','user.name','t')
open(src+'/a.py','w').write('def f():\n    pass\n')
os.symlink('/etc/passwd',src+'/link.py'); os.symlink('/etc',src+'/dirlink')
g('add','-A'); g('commit','-qm','1'); g('tag','v1'); g('branch','feat/x')
g('clone','-q','--bare',src,base+'/o/r.git',cwd=S); g('update-server-info',cwd=base+'/o/r.git')
seen=[]
class H(http.server.SimpleHTTPRequestHandler):
    def log_message(s,*a): pass
    def do_GET(s):
        seen.append(s.headers.get('Authorization'))
        if 'deny' in s.path: s.send_response(401); s.end_headers(); return
        if 'echo' in s.path:
            s.send_response(500); s.end_headers(); return
        super().do_GET()
srv=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(H,directory=base))
threading.Thread(target=srv.serve_forever,daemon=True).start()
tok='ghp_'+'Z'*36
b64=base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
env={k:v for k,v in os.environ.items() if 'proxy' not in k.lower() and not k.startswith('GIT_CONFIG')}
env['GITHUB_SERVER_URL']=f'http://127.0.0.1:{srv.server_port}'
def run(*a,**e):
    p=subprocess.run(['repo2graph','github',*a],capture_output=True,text=True,env=dict(env,**e),timeout=60,cwd=S)
    out=p.stdout+p.stderr
    leak=[n for n,v in (('tok',tok),('b64',b64)) if v in out]
    print('==',a,'rc',p.returncode,'leak' if leak else '',('TRACEBACK ' if 'Traceback' in p.stderr else ''),p.stderr.strip()[-300:])
    return p
shutil.rmtree(S+'/gho',ignore_errors=True)
p=run('o/r','-o',S+'/gho','--token',tok)
print('auth header seen:',('basic '+b64) in seen)
for root,_,files in os.walk(S+'/gho'):
    for f in files:
        d=open(os.path.join(root,f),'rb').read()
        for v in (tok,b64,'root:x:0:0'):
            if v.encode() in d: print('LEAK',f,v[:8])
run('o/r','-o',S+'/gho2','--ref','v1','--token',tok)
run('o/r','-o',S+'/gho3','--ref','feat/x','--depth','1')
run('o/r','-o',S+'/gho4','--ref','nope','--token',tok)
run('o/r','-o',S+'/gho4','--ref=--upload-pack=touch x')
run('o/r','-o',S+'/gho4','--depth','-1')
run('o/r','-o',S+'/gho4','--depth','x')
run('o/deny','-o',S+'/gho4','--token',tok)
run('o/missing','-o',S+'/gho4','--token',tok)
run('o/r;touch${IFS}pwn','-o',S+'/gho4')
run('../r','-o',S+'/gho4')
shutil.rmtree(S+'/keep',ignore_errors=True)
run('o/r','-o',S+'/gho5','--keep-clone',S+'/keep')
run('o/r','-o',S+'/gho5','--keep-clone',S+'/keep','--ref','v1')
run('o/r','-o',S+'/gho5','--keep-clone',S+'/ghsrv/o/r.git/HEAD')
run('o/r','-o',S+'/gho6','--git-history','10','--git-authors')
run('o/r','-o',S+'/gho7','--depth','1','--git-history','10','--git-authors')
