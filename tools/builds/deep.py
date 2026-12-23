import sys,io,contextlib,time,tempfile,shutil
from pathlib import Path
from gen import *
from repo2graph.cli import main
def run(name,text):
    d=Path(tempfile.mkdtemp()); (d/"r").mkdir(); (d/"r"/name).write_text(text)
    err=io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        t=time.process_time()
        try: rc=main(["build",str(d/"r"),"-o",str(d/"o"),"--jobs","1","--reference-edges","--framework-edges"])
        except BaseException as e: rc=repr(e)[:200]
        t=time.process_time()-t
    shutil.rmtree(d); return rc,t,err.getvalue()
if __name__=="__main__":
    for lang in LANGS:
        for label,(name,text) in {"nest":gen(lang,"nest",5000), }.items():
            rc,t,e=run(name,text)
            if rc!=0 or t>3 or "warn" in e: print(lang,label,rc,round(t,1),e[:200],flush=True)
        name=gen(lang,"funcs",2)[0]
        for label,text in {"parens":"x = "+"("*20000+"1"+")"*20000+"\n","chain":"x = a"+".b()"*5000+"\n","plus":"x = "+"a + "*20000+"a\n","strs":"x = '"+"a"*1_000_000+"'\n"}.items():
            if lang=="php": text="<?php\n$"+text
            rc,t,e=run(name,text)
            if rc!=0 or t>3 or "warn" in e: print(lang,label,rc,round(t,1),e[:200],flush=True)
        print(".",lang,flush=True)
