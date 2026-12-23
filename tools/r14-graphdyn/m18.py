from h import *
for n,a in {"destructured":"const {debounce} = require('lodash');\n","member":"const debounce = require('lodash').debounce;\n","in function":"","call result":"const debounce = require('lodash/fp')(x);\n","builtin join":"const join = require('path').join;\n","builtin destr":"const {join, resolve} = require('path');\n","debug factory":"const debug = require('debug')('app');\n"}.items():
    nm = "join" if "join" in a else "debug" if "debug" in n else "debounce"
    body = a + (f"function run(){{ {nm}() }}\n" if a else "function run(){ const debounce = require('lodash/debounce'); debounce() }\n")
    case(n,{"z.js":f"export function {nm}(){{}}\n","a.js":body},types=("CALLS",))
