import sys, threading, json, os, atexit
ROOT=os.environ["TROOT"]; rec={}
def prof(f, ev, arg):
    if ev!="call": return
    b=f.f_back
    if b is None: return
    c=f.f_code; bc=b.f_code
    if not bc.co_filename.startswith(ROOT): return
    if not c.co_filename.startswith(ROOT): return
    k=(bc.co_filename[len(ROOT):], bc.co_firstlineno, b.f_lineno)
    rec.setdefault(k,set()).add((c.co_name, c.co_filename[len(ROOT):], c.co_firstlineno))
def dump():
    json.dump([[list(k),[list(x) for x in v]] for k,v in rec.items()], open(os.environ["TOUT"],"w"))
sys.setprofile(prof); threading.setprofile(prof); atexit.register(dump)
import pytest; sys.exit(pytest.main(sys.argv[1:]))
