from h import *
T=("CALLS","CALLS_EXTERNAL","INHERITS","IMPORTS")
# lua
case("lua require local",{"lib/m.lua":"local M = {}\nfunction M.go() end\nreturn M\n","z.lua":"function go() end\n","a.lua":"local M = require('lib.m')\nlocal function run() M.go() end\n"},types=T)
case("lua return fn value",{"lib/m.lua":"local go = wrap(x)\nreturn { go = go }\n","z.lua":"function go() end\n","a.lua":"local m = require('lib.m')\nlocal function run() m.go() end\n"},types=T)
case("lua local alias shadows global",{"z.lua":"function go() end\n","a.lua":"local go = require('ext').go\nlocal function run() go() end\n"},types=T)
case("lua param shadows",{"z.lua":"function go() end\n","a.lua":"local function run(go) go() end\n"},types=T)
case("lua module param shadows",{"z.lua":"local M={}\nfunction M.go() end\nreturn M\n","a.lua":"local M = require('z')\nlocal function run(M) M.go() end\n"},types=T)
case("lua local fn in other file",{"z.lua":"local function helper() end\n","a.lua":"local function run() helper() end\n"},types=T)
case("lua nested local",{"a.lua":"local function a() local function f() end end\nlocal function run() f() end\n"},types=T)
# bash
case("bash source",{"lib.sh":"go() { :; }\n","z.sh":"go() { :; }\n","a.sh":". ./lib.sh\nrun() { go; }\n"},types=T)
case("bash no source",{"z.sh":"deploy() { :; }\n","a.sh":"run() { deploy prod; }\n"},types=T)
case("bash command name",{"z.sh":"install() { :; }\ntest() { :; }\n","a.sh":"run() { install -m 755 a b; test -f x; }\n"},types=T)
case("bash git wrapper",{"z.sh":"git() { command git \"$@\"; }\n","a.sh":"run() { git status; docker ps; }\ndocker() { :; }\n","b.sh":"other() { git push; }\n"},types=T)
# ruby
case("rb param shadows",{"z.rb":"class Logger\n  def self.flush; end\nend\n","a.rb":"def run(logger)\n  logger.flush\nend\n"},types=T)
case("rb local shadows method",{"a.rb":"class A\n  def total; end\n  def go\n    total = 1\n    total\n  end\nend\n"},types=T)
case("rb external const",{"z.rb":"class Client\n  def get; end\n  def self.build; end\nend\n","a.rb":"def run\n  HTTP::Client.build\n  Faraday::Client.new.get\nend\n"},types=T)
