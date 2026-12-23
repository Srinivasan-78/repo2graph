from t import case
pk = '{"devDependencies":{"jest":"29"},"scripts":{"test":"jest"}}'
F = {"src/db.js": "function fmt(s){ return s.toUpperCase() }\nfunction load(s){ return fmt(s) }\nfunction service(s){ return load(s) }\nmodule.exports = { fmt, load, service };\n",
     "src/handlers.js": "const { service } = require('./db');\nfunction getUser(req, res){ res.send(service(req.id)) }\nmodule.exports = { getUser };\n",
     "src/app.js": "const express = require('express');\nconst { getUser } = require('./handlers');\nconst app = express();\napp.get('/u', getUser);\nmodule.exports = app;\n",
     "tests/http.test.js": "const request = require('supertest');\nconst app = require('../src/app');\ntest('u', () => request(app).get('/u'));\n",
     "tests/db.test.js": "const { fmt } = require('../src/db');\ntest('f', () => fmt('a'));\n"}
for n, fn in [("service", "return load(s)"), ("load", "return fmt(s)"), ("fmt", "return s.toUpperCase()")]:
    case("route-" + n, F, "src/db.js", fn, fn + " || ''", pkg=pk)
