// Top-level statements (kind, start, end, name) of a JS file.  node toplevel.js FILE
const fs = require("fs"), ts = require(__dirname + "/tool/node_modules/typescript");
const s = fs.readFileSync(process.argv[2], "utf8"), sf = ts.createSourceFile("f.js", s, ts.ScriptTarget.Latest, true);
console.log(JSON.stringify(sf.statements.map((n) => ({ kind: ts.SyntaxKind[n.kind], start: n.getStart(sf), end: n.end, head: n.getText(sf).split("\n")[0].slice(0, 70),
  fn: /=\s*(async\s+)?function|^function/.test(n.getText(sf).split("\n")[0]) }))));
