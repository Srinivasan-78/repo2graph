import socket,threading,subprocess,os,sys,time,json
S='SCRATCH/r14-uncovered'
mode=['ok']
srv=socket.socket(); srv.bind(('127.0.0.1',0)); srv.listen(10); port=srv.getsockname()[1]
def serve():
    while True:
        c,_=srv.accept()
        d=b''
        while b'\r\n\r\n' not in d: d+=c.recv(65536)
        h,b=d.split(b'\r\n\r\n',1); n=int([l for l in h.split(b'\r\n') if l.lower().startswith(b'content-length')][0].split(b':')[1]) if b'ontent-' in h else 0
        while len(b)<n: b+=c.recv(65536)
        m=mode[0]
        line=json.dumps({"message":{"content":"hi "}}).encode()+b'\n'
        H=b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
        chunk=b'%x\r\n%s\r\n'%(len(line),line)
        try:
            if m=='ok': c.sendall(H+b'Transfer-Encoding: chunked\r\n\r\n'+chunk+b'0\r\n\r\n')
            elif m=='cut-chunked': c.sendall(H+b'Transfer-Encoding: chunked\r\n\r\n'+chunk)
            elif m=='bad-status': c.sendall(b'garbage\r\n\r\n')
            elif m=='cut-length': c.sendall(H+b'Content-Length: 5000\r\n\r\n'+line)
            elif m=='close': pass
            elif m=='500': c.sendall(b'HTTP/1.1 500 X\r\nContent-Length: 4\r\n\r\nboom')
            elif m=='redirect': c.sendall(b'HTTP/1.1 302 X\r\nLocation: http://evil.invalid/\r\nContent-Length: 0\r\n\r\n')
            elif m=='nonutf': c.sendall(H+b'Content-Length: 4\r\n\r\n\xff\xfe\n\n')
            elif m=='surrogate': 
                b=b'{"message":{"content":"a\\ud800b"}}\n'; c.sendall(H+b'Content-Length: %d\r\n\r\n'%len(b)+b)
        finally: c.close()
threading.Thread(target=serve,daemon=True).start()
env={k:v for k,v in os.environ.items() if not k.endswith('_API_KEY') and 'proxy' not in k.lower()}
env['OLLAMA_HOST']=f'127.0.0.1:{port}'
for m in ['cut-chunked','cut-length']:
    mode[0]=m
    p=subprocess.run(['repo2graph','rag','-o',S+'/idx_flask','url_for','--answer','--model','x'],capture_output=True,text=True,env=env,timeout=60,errors='replace')
    print('==',m,'rc',p.returncode,'out',repr(p.stdout[:60]),'\n   err',p.stderr.strip().split('\n')[-2:],'TRACEBACK' if 'Traceback' in p.stderr else '')
