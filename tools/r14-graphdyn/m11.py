from h import *
B={"pkg/__init__.py":"from .termui import pager as pager\n","pkg/_impl.py":"def pager(): pass\nclass Editor: pass\n","pkg/termui.py":"def pager():\n    pass\n"}
case("attr via package + submodule import",{**B,"t.py":"import pkg\nimport pkg._impl\ndef run():\n    pkg.pager()\n"},types=("CALLS","CALLS_EXTERNAL"))
case("... from submodule",{**B,"t.py":"import pkg\nfrom pkg._impl import Editor\ndef run():\n    pkg.pager()\n"},types=("CALLS",))
case("no submodule import",{**B,"t.py":"import pkg\ndef run():\n    pkg.pager()\n"},types=("CALLS","CALLS_EXTERNAL"))
case("js",{"impl.js":"export function pager(){}\nexport class E{}\n","termui.js":"export function pager(){}\n","index.js":"export * from './termui'\n","t.js":"import * as pkg from './index'\nimport {E} from './impl'\nexport function run(){ pkg.pager() }\n"},types=("CALLS","CALLS_EXTERNAL"))
