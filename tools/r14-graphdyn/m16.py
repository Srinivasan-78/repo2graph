from h import *
case("static on ext import only",{"z.js":"export class Client { static build(){} }\n","a.js":"import {Client} from 'vendor';\nexport function run(){ Client.build() }\n"},types=("CALLS",))
case("new on ext import only",{"z.js":"export class Client { send(){} }\n","a.js":"import {Client} from 'vendor';\nexport function run(){ const c = new Client(); c.send() }\n"},types=("CALLS",))
case("default ext import",{"z.js":"export class Stripe { charge(){} }\n","a.js":"import Stripe from 'stripe';\nexport function run(){ const c = new Stripe(k); c.charge() }\n"},types=("CALLS",))
case("php use ext static",{"z.php":"<?php\nnamespace Z;\nclass Log { static function info(){} }\n","a.php":"<?php\nnamespace App;\nuse Illuminate\\Support\\Facades\\Log;\nclass A { function run(){ Log::info('x'); } }\n"},types=("CALLS",))
case("php use ext new+method",{"z.php":"<?php\nnamespace Z;\nclass Carbon { function addDay(){} }\n","a.php":"<?php\nnamespace App;\nuse Carbon\\Carbon;\nclass A { function run(){ $c = new Carbon(); $c->addDay(); } }\n"},types=("CALLS",))
