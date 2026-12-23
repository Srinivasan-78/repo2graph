from h import *
B={"pkg/__init__.py":"from .termui import pager as pager\n","pkg/_impl.py":"def pager(): pass\n","pkg/termui.py":"def pager():\n    from ._impl import pager\n    return pager()\n"}
case("attr via package + submodule import",{**B,"t.py":"import pkg\nimport pkg._impl\ndef run():\n    pkg.pager()\n"},types=("CALLS","CALLS_EXTERNAL"))
