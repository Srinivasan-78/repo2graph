import sys
from h import *
S="export const proto = {\n  array() { return array(this) },\n}\nexport function array(x) { return x }\n"
M="import * as z from './barrel'\nexport function run(){ z.array(1) }\n"
B={"barrel.ts":"export * from './s'\n"}
case("A ns member -> object method", {"s.ts":S,"main.ts":M,**B}, types=("CALLS","CALLS_EXTERNAL"))
case("A2 named import", {"s.ts":S,"main.ts":"import {array} from './s'\nexport function run(){ array(1) }\n"}, types=("CALLS","CALLS_EXTERNAL"))
case("A3 direct ns", {"s.ts":S,"main.ts":"import * as z from './s'\nexport function run(){ z.array(1) }\n"}, types=("CALLS","CALLS_EXTERNAL"))
case("B bare in same-named object method", {"a.js":"export const api = {\n  save(x) { return save(x) },\n}\nfunction save(x){}\n"}, types=("CALLS",))
case("B2 cross file import", {"db.js":"export function save(x){}\n","a.js":"import {save} from './db'\nexport const api = {\n  save(x) { return save(x) },\n}\n"}, types=("CALLS",))
case("B3 member-assigned", {"a.js":"const inst = {}\ninst.refine = function (c) { return refine(c) }\nfunction refine(c){}\n"}, types=("CALLS",))
case("B4 arrow prop", {"db.js":"export function save(x){}\n","a.js":"import {save} from './db'\nexport const api = {\n  save: (x) => save(x),\n}\n"}, types=("CALLS",))
case("B5 other fn in object method file", {"db.js":"export function save(x){}\n","a.js":"import {save} from './db'\nexport const api = {\n  save(x) {},\n}\nexport function run(){ save(1) }\n"}, types=("CALLS",))
case("B6 no import, object method visible as bare", {"a.js":"export const api = {\n  save(x) {},\n}\nexport function run(){ save(1) }\n"}, types=("CALLS",))
case("B7 py n/a class method", {"a.py":"from db import save\nclass Api:\n    def save(self, x): return save(x)\n","db.py":"def save(x): pass\n"}, types=("CALLS",))
case("C this.field vs foreign member-assigned", {"app.js":"var app = module.exports = {}\napp.engine = function engine(ext, fn){}\n","view.js":"function View(o){ this.engine = o.engines[0] }\nView.prototype.render = function render(){ this.engine(this.path) }\nmodule.exports = View\n"}, types=("CALLS",))
case("C2 class field", {"app.js":"var app = module.exports = {}\napp.handler = function handler(){}\n","view.js":"export class View { handler\n  constructor(h){ this.handler = h }\n  render(){ this.handler() } }\n"}, types=("CALLS",))
