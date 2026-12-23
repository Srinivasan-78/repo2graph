from h import *
def js(name, main, ext="js", mod="export function flush(){}\n"):
    case(name,{f"src/logger.{ext}":mod, f"src/u.{ext}":main})
js("param","export function run(logger){ logger.flush(); }\n")
js("destr param","export function run({logger}){ logger.flush(); }\n")
js("destr rename","export function run({a: logger}){ logger.flush(); }\n")
js("default param","export function run(logger = get()){ logger.flush(); }\n")
js("rest","export function run(...logger){ logger.flush(); }\n")
js("catch","export function run(){ try{}catch(logger){ logger.flush(); } }\n")
js("for of","export function run(xs){ for (const logger of xs) logger.flush(); }\n")
js("const","export function run(){ const logger = get(); logger.flush(); }\n")
js("const destr","export function run(){ const {logger} = get(); logger.flush(); }\n")
js("const array destr","export function run(){ const [a, logger] = get(); logger.flush(); }\n")
js("multi decl","export function run(){ let a = 1, logger = get(); logger.flush(); }\n")
js("arrow cb","export function run(xs){ xs.map(logger => logger.flush()); }\n")
js("arrow cb paren","export function run(xs){ xs.map((a, logger) => logger.flush()); }\n")
js("outer closure param","export function make(logger){ return function run(){ logger.flush(); } }\n")
js("outer closure arrow","export const make = (logger) => () => { logger.flush(); };\n")
js("module const","const logger = get();\nexport function run(){ logger.flush(); }\n")
js("module let destr","const {logger} = get();\nexport function run(){ logger.flush(); }\n")
js("class method param","export class C { run(logger){ logger.flush(); } }\n")
js("this field","export class C { run(){ this.logger.flush(); } }\n")
js("ts param","export function run(logger: Logger){ logger.flush(); }\n","ts")
js("import ns + param","import * as logger from './logger';\nexport function run(logger){ logger.flush(); }\n")
js("import ns + destr","import * as logger from './logger';\nexport function run({logger}){ logger.flush(); }\n")
js("require external","const logger = require('pino')();\nexport function run(){ logger.flush(); }\n")
js("import external","import logger from 'pino';\nexport function run(){ logger.flush(); }\n")
js("external new","import {Pino} from 'pino';\nconst logger = new Pino();\nexport function run(){ logger.flush(); }\n")
def py(name, main, mod="def load_all(): pass\n"):
    case(name,{"pkg/__init__.py":"","pkg/config.py":mod,"u.py":main})
H="from pkg import config\n"
for n,b in {
 "param":"def run(config):\n    config.load_all()\n",
 "local":"def run():\n    config = get()\n    config.load_all()\n",
 "kwonly":"def run(*, config=None):\n    config.load_all()\n",
 "starargs":"def run(*config):\n    config.load_all()\n",
 "tuple":"def run():\n    a, config = get()\n    config.load_all()\n",
 "except":"def run():\n    try:\n        pass\n    except E as config:\n        config.load_all()\n",
 "walrus":"def run():\n    if (config := get()):\n        config.load_all()\n",
 "with":"def run():\n    with get() as config:\n        config.load_all()\n",
 "match":"def run(x):\n    match x:\n        case {'a': config}:\n            config.load_all()\n",
 "lambda":"def run(xs):\n    return map(lambda config: config.load_all(), xs)\n",
 "outer closure":"def mk(config):\n    def run():\n        config.load_all()\n    return run\n",
 "multiline params":"def run(\n    a,\n    config,\n):\n    config.load_all()\n",
 "module rebinding":"config = get()\ndef run():\n    config.load_all()\n",
 "class attr self":"class C:\n    def run(self):\n        self.config.load_all()\n",
}.items(): py(n,H+b)
py("global stmt keeps module",H+"def run():\n    global config\n    config.load_all()\n")
py("in comment not shadow",H+"def run():\n    # config = 1\n    config.load_all()\n")
py("kwarg not shadow",H+"def run():\n    f(\n        config=1,\n    )\n    config.load_all()\n")
py("string not shadow",H+'def run():\n    s = """\nconfig = 3\n"""\n    config.load_all()\n')
js("kwarg-like object not shadow","import * as logger from './logger';\nexport function run(){ f({logger: 1}); logger.flush(); }\n")
js("shadow in nested fn only","import * as logger from './logger';\nexport function run(){ [1].map(logger => 1); logger.flush(); }\n")
js("shadow in sibling block","import * as logger from './logger';\nexport function run(){ { const logger = 1; } logger.flush(); }\n")
