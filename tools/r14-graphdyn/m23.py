from h import *
for n in (3,8,12,14,18,30,60):
    names=[f"someExportedName{i}" for i in range(n)]
    lib="".join(f"export function {x}(){{}}\n" for x in names)
    body="import {\n"+"".join(f"  {x},\n" for x in names)+"} from './x'\nexport function run(){ "+names[0]+"(); "+names[-1]+"() }\n"
    print(n,len(body)); run({"x.ts":lib,"m.ts":body,"z.ts":"export function "+names[0]+"(){}\n"},types=("IMPORTS","CALLS"))
    print(" export-from"); run({"x.ts":lib,"i.ts":body.split("export function run")[0].replace("import","export"),"m.ts":"import {"+names[-1]+"} from './i'\nexport function run(){ "+names[-1]+"() }\n"},types=("IMPORTS","CALLS"))
