import sys,shutil,subprocess,pathlib,base64,random
W=pathlib.Path("exp").resolve(); shutil.rmtree(W,ignore_errors=True); (W/"r").mkdir(parents=True)
m="aB3xK9"+"mQ2vL8pRt5Zn"
pp="Xk9#mQ2!vL8p"
files={
"a1.ts":f'export class K {{\n  private apiKey = `{m}1`;\n}}\n',
"a2.js":f'export function connect() {{\n  const password = `{m}2`;\n  return password;\n}}\n',
"a3.js":f'export default {{\n  apiKey: `{m}3`,\n}};\n',
"a4.ts":f'export const config = {{\n  secretKey: `{m}4`,\n  host: "h",\n}};\n',
"a5.ts":f'export class K {{\n  private apiKey = "{m}5";\n}}\n',
"a6.js":f'export function f(client) {{\n  client.setPassword("{m}6");\n}}\n',
"a7.py":f'from x import (\n    y,  # password={m}7\n)\n',
"a8.rs":f'pub use a::{{\n    b, // secret_key = {m}8\n}};\n',
"a9.go":f'package p\nimport (\n\t"fmt" // password: {m}9\n)\n',
}
for k,s in files.items(): (W/"r"/k).write_text(s)
subprocess.run(["nice","-n","10",sys.executable,"-m","repo2graph","build",str(W/"r"),"-o",str(W/"o")],capture_output=True,timeout=300)
for i in range(1,10):
    v=(m+str(i)).encode()
    print(i, files[[k for k in files if k.startswith(f"a{i}.")][0]].split("\n")[0], [str(f.relative_to(W/"o")) for f in (W/"o").rglob("*") if f.is_file() and v in f.read_bytes()])
