import sys, time, tempfile, shutil, io, contextlib, os
from pathlib import Path
from gen import *
from repo2graph.cli import main
def cpu(lang, shape, n, prof=None):
    name, text = gen(lang, shape, n)
    d=Path(tempfile.mkdtemp()); (d/"r").mkdir(); (d/"r"/name).write_text(text)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if prof: prof.enable()
        t=time.process_time(); main(["build",str(d/"r"),"-o",str(d/"o"),"--jobs","1","--parse-timeout","0"]); t=time.process_time()-t
        if prof: prof.disable()
    shutil.rmtree(d); return t
if __name__=="__main__":
    n=int(sys.argv[2])
    for lang in sys.argv[1].split(","):
        cpu(lang,"funcs",5)
        for shape in (sys.argv[3].split(",") if len(sys.argv)>3 else SHAPES):
            nn = n//4 if shape=="nest" else n
            a=cpu(lang,shape,nn); 
            if a>15: print(lang,shape,nn,f"{a:.2f} skipped 4n",flush=True); continue
            b=cpu(lang,shape,nn*4)
            print(f"{lang:11}{shape:8}{nn:6} {a:7.2f} {b:7.2f} x{b/max(a,.01):.1f}",flush=True)
