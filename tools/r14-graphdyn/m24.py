from h import *
names=[f"someExportedName{i}" for i in range(20)]
lib="".join(f"export function {x}(){{}}\n" for x in names)
imp="import {\n"+"".join(f"  {x},\n" for x in names)+"} from './x'\n"
case("barrel export * chain + long",{"x.ts":lib,"i.ts":"export * from './x'\n","m.ts":imp.replace("'./x'","'./i'")+"export function run(){ "+names[0]+"() }\n"},types=("IMPORTS","CALLS"))
pn="from pkg.x import (\n"+"".join(f"    {x},\n" for x in names)+")\n"
case("python long",{"pkg/__init__.py":"","pkg/x.py":"".join(f"def {x}(): pass\n" for x in names),"m.py":pn+"def run():\n    "+names[0]+"()\n"},types=("IMPORTS","CALLS"))
