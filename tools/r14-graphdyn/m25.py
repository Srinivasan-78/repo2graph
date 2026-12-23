from h import *
names=[f"someExportedName{i}" for i in range(20)]
lib="".join(f"export const {x} = 1\n" for x in names)
body="import {\n"+"".join(f"  {x},\n" for x in names)+"} from './x'\nexport function run(){ return "+names[0]+" }\n"
case("constants only, long import",{"x.ts":lib,"x.test.ts":body},types=("IMPORTS",))
case("long require",{"x.js":"exports.a=1\n","m.js":"const {\n"+"".join(f"  {x},\n" for x in names)+"} = require('./x')\n"},types=("IMPORTS",))
