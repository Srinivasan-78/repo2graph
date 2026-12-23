from h import *
for name, main in {"member":"var f = require('./utils').f;\nfunction run(){ f(1) }\n","member in proto":"var f = require('./utils').f;\nvar app = module.exports = {};\napp.set = function set(v){ f(v) };\n",
  "destr":"const {f} = require('./utils');\nfunction run(){ f(1) }\n"}.items():
    case(name, {"lib/utils.js":"exports.f = function(v) {};\n","lib/a.js":main}, types=("CALLS","CALLS_EXTERNAL"))
