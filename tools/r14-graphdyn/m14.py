from h import *
T=("CALLS","CALLS_EXTERNAL","IMPORTS")
for q in ["require('lib.m')","require 'lib.m'",'require("lib.m")']:
    case("lua "+q,{"lib/m.lua":"local M = {}\nfunction M.go() end\nreturn M\n","z.lua":"local Z = {}\nfunction Z.go() end\nreturn Z\n","a.lua":f"local M = {q}\nlocal function run()\n  M.go()\nend\n"},types=T)
case("lua M.go + global go elsewhere",{"lib/m.lua":"local M = {}\nfunction M.go() end\nreturn M\n","z.lua":"function go() end\n","a.lua":"local M = require('lib.m')\nlocal function run()\n  M.go()\nend\n"},types=T)
case("lua string.format-like method",{"z.lua":"function format() end\n","a.lua":"local function run(s)\n  s:format()\nend\n"},types=T)
