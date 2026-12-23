from h import *
case("attr via package",{"pkg/__init__.py":"from .termui import pager as pager\n","pkg/_impl.py":"def pager(): pass\n","pkg/termui.py":"def pager():\n    from ._impl import pager\n    return pager()\n","t.py":"import pkg\n\ndef run():\n    with pkg.pager() as p:\n        pass\n"},types=("CALLS","CALLS_EXTERNAL"))
case("attr module",{"pkg/__init__.py":"","pkg/_impl.py":"def pager(): pass\n","pkg/termui.py":"def pager():\n    from ._impl import pager\n    return pager()\n","t.py":"from pkg import termui\ndef run():\n    termui.pager()\n"},types=("CALLS",))
