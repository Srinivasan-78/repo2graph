from h import *
m="local M = {}\nfunction M.go() end\nreturn M\n"
case("no decoy",{"lib/m.lua":m,"a.lua":"local M = require('lib.m')\nlocal function run()\n  M.go()\nend\n"},types=("CALLS","CALLS_EXTERNAL","IMPORTS"))
case("method decoy",{"lib/m.lua":m,"z.lua":"local Z = {}\nfunction Z.go() end\n","a.lua":"local M = require('lib.m')\nlocal function run()\n  M.go()\nend\n"},types=("CALLS","CALLS_EXTERNAL"))
case("ext require, stdlib-named global",{"z.lua":"function split() end\n","a.lua":"local split = require('pl.utils').split\nlocal function run()\n  split('a')\nend\n"},types=("CALLS",))
case("local fn private",{"z.lua":"local function log() end\n","a.lua":"local log = ngx.log\nlocal function run()\n  log(1)\nend\n"},types=("CALLS",))
case("bash cross-script",{"deploy.sh":"log() { echo; }\n","test.sh":"run() { log hi; }\n"},types=("CALLS",))
