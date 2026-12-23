import io,json
import repo2graph.answer as A
pack={'query':'q','markdown':'x','chunks':[{'id':1}]}
class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self,*a): pass
class O:
    def __init__(s,b): s.b=b
    def open(s,req,timeout=None): return R(s.b)
def sse(*d): return b''.join(b'data: '+json.dumps(x).encode()+b'\n\n' for x in d)
cases={
 'anthropic max_tokens':('anthropic',sse({"type":"content_block_delta","delta":{"text":"partial"}},{"type":"message_delta","delta":{"stop_reason":"max_tokens"}},{"type":"message_stop"})),
 'anthropic mid-stream error':('anthropic',sse({"type":"content_block_delta","delta":{"text":"partial"}},{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}})),
 'openai length':('openai',sse({"choices":[{"delta":{"content":"partial"}}]},{"choices":[{"delta":{},"finish_reason":"length"}]})+b'data: [DONE]\n'),
 'openai EOF no DONE':('openai',sse({"choices":[{"delta":{"content":"partial"}}]})),
}
for k,(p,b) in cases.items():
    A._OPENER=O(b)
    r=A.stream_answer(pack,env={p.upper()+'_API_KEY':'k'+'x'*20},provider=p,out=io.StringIO())
    print(k,'->',repr(str(r)),'complete=',r.complete)
import os
os.environ['REPO2GRAPH_ALLOW_INSECURE_OLLAMA']=''
print(A._ollama_base('http://bob:hunter'+'2pw@10.0.0.5:11434'))
