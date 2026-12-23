import sys, random, importlib.util, tempfile
from pathlib import Path
spec=importlib.util.spec_from_file_location("t","tests/test_incremental_fuzz.py"); t=importlib.util.module_from_spec(spec); spec.loader.exec_module(t)
orig=t._snapshot
def snap(o):
    return orig(o)
t._snapshot=snap
try: t.test_incremental_equals_clean(Path(tempfile.mkdtemp()),1)
except AssertionError:
    pass
d=Path(tempfile.mkdtemp())
