// JS/TS oracle probes.  Usage:
//   node instrument.js PRISTINE_DIR WORK_DIR UNITS.json SRCDIR_OR_FILE...
// Parses each source file under PRISTINE_DIR (test files skipped), writes an instrumented
// copy into WORK_DIR (a copy of the repo with node_modules) calling globalThis.__p(id) at
// the top of every function body, and writes UNITS.json (utf-16 offsets for later edits).
const fs = require("fs"), path = require("path");
const ts = require(path.join(__dirname, "tool/node_modules/typescript"));
const [pristine, work, out, ...roots] = process.argv.slice(2);
const isTest = (r) => /(^|\/)(__tests__|tests?|__mocks__|node_modules|dist)(\/|$)|\.(test|spec|test-d)\.[cm]?[jt]sx?$|\.d\.[cm]?ts$/.test(r);
function files(r) {
  const p = path.join(pristine, r);
  if (fs.statSync(p).isFile()) return [r];
  return fs.readdirSync(p, { withFileTypes: true }).flatMap((e) => {
    const c = path.posix.join(r, e.name);
    if (isTest(c)) return [];
    return e.isDirectory() ? files(c) : /\.[cm]?[jt]sx?$/.test(c) ? [c] : [];
  });
}
const units = [];
for (const rel of roots.flatMap(files).sort()) {
  const src = fs.readFileSync(path.join(pristine, rel), "utf8");
  const sf = ts.createSourceFile(rel, src, ts.ScriptTarget.Latest, true);
  const ins = [];
  const visit = (n, encl) => {
    let e = encl;
    if (ts.isFunctionLike(n) && n.body) {
      const own = n.name ? n.name.getText(sf)
        : n.parent && (ts.isVariableDeclaration(n.parent) || ts.isPropertyAssignment(n.parent) || ts.isPropertyDeclaration(n.parent)) ? n.parent.name.getText(sf)
        : n.parent && ts.isBinaryExpression(n.parent) ? n.parent.left.getText(sf)
        : ts.isConstructorDeclaration(n) ? "constructor" : "";
      const id = units.length;
      let u = null;
      const call = `globalThis.__p&&globalThis.__p(${id})`;
      if (ts.isBlock(n.body)) {
        const st = n.body.statements.filter((s) => !(ts.isExpressionStatement(s) && ts.isStringLiteral(s.expression)));
        if (st.length) {
          const pos = st[0].getStart(sf);
          u = { expr: false, pos, end: pos };
          ins.push([pos, call + ";"]);
        }
      } else {
        const pos = n.body.getStart(sf), end = n.body.end;
        u = { expr: true, pos, end };
        ins.push([pos, `(${call}, `]);
        ins.push([end, ")", true]);
      }
      if (u) {
        const line = sf.getLineAndCharacterOfPosition(u.pos).line + 1;
        units.push({ id, path: rel, name: own, encl: encl, line, ...u,
          method: !!(n.parent && (ts.isClassLike(n.parent) || ts.isObjectLiteralExpression(n.parent))) });
        e = own || encl;
      }
    }
    ts.forEachChild(n, (c) => visit(c, e));
  };
  visit(sf, "");
  // closers before openers at the same offset; inner closers first
  ins.sort((a, b) => b[0] - a[0] || (a[2] ? 1 : 0) - (b[2] ? 1 : 0));
  let s = src;
  for (const [p, t] of ins) s = s.slice(0, p) + t + s.slice(p);
  fs.writeFileSync(path.join(work, rel), s);
}
fs.writeFileSync(out, JSON.stringify(units));
console.log(units.length, "functions");
