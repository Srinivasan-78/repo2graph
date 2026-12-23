from h import *
T=("CALLS",)
impl={"pkg/_impl.py":"def pager(): pass\n"}
case("P1 reexport through same-named wrapper with local import",{**impl,"pkg/__init__.py":"from .termui import pager as pager\n","pkg/termui.py":"def pager():\n    from ._impl import pager\n    return pager()\n","t.py":"import pkg\nfrom pkg import pager\ndef run():\n    pkg.pager()\ndef run2():\n    pager()\n"},types=T)
case("P2 direct import of wrapper",{**impl,"pkg/__init__.py":"","pkg/termui.py":"def pager():\n    from ._impl import pager\n    return pager()\n","t.py":"from pkg.termui import pager\nfrom pkg import termui\ndef run():\n    pager()\ndef run2():\n    termui.pager()\n"},types=T)
case("J1 js wrapper with require inside",{"impl.js":"exports.pager = function(){}\n","termui.js":"export function pager(){ const {pager} = require('./impl'); return pager() }\n","index.js":"export {pager} from './termui'\n","t.js":"import {pager} from './index'\nimport * as k from './index'\nexport function run(){ pager() }\nexport function run2(){ k.pager() }\n"},types=T)
case("R reexport of function with a nested same-name def",{"pkg/__init__.py":"from .m import go\n","pkg/m.py":"class K:\n    def go(self): pass\ndef go(): pass\n","t.py":"import pkg\nfrom pkg import go\ndef run():\n    go()\ndef run2():\n    pkg.go()\n"},types=T)
case("S js object method + export fn, barrel",{"s.ts":"export const proto = {\n  array() { return 1 },\n}\nexport function array(x) { return x }\n","i.ts":"export * from './s'\n","t.ts":"import {array} from './i'\nexport function run(){ array(1) }\n"},types=T)
case("S2 ts interface method sig + export fn (zod shape)",{"s.ts":"export interface T { optional(): void }\nexport function optional(x) { return x }\n","t.ts":"import {optional} from './s'\nexport function run(){ optional(1) }\n"},types=T)
case("S3 class method + module fn js",{"s.js":"export class K { get(){} }\nexport function get(){}\n","t.js":"import {get} from './s'\nexport function run(){ get() }\n"},types=T)
