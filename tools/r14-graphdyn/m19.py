from h import *
z="export class Stripe { charge(){} }\nexport function moment(){}\nexport const u = { utc(){} }\nexport function utc(){}\nexport function express(){}\n"
for n,a in {"new":"const Stripe = require('stripe');\nfunction run(){ const s = new Stripe(); s.charge() }\n","factory call":"const express = require('express');\nfunction run(){ express() }\n","member":"const moment = require('moment');\nfunction run(){ moment.utc() }\n","call":"const moment = require('moment');\nfunction run(){ moment() }\n","in-repo nonexistent path":"const express = require('./missing');\nfunction run(){ express() }\n"}.items():
    case(n,{"z.js":z,"a.js":a},types=("CALLS",))
