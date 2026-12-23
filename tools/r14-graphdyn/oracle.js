const ts=require('/opt/node22/lib/node_modules/typescript');
const fs=require('fs'),path=require('path');
const [root,gfile]=process.argv.slice(2);
const g=JSON.parse(fs.readFileSync(gfile));
const files=[];
(function walk(d){for(const e of fs.readdirSync(d,{withFileTypes:true})){if(e.name==='node_modules'||e.name.startsWith('.'))continue;const p=path.join(d,e.name);
 if(e.isDirectory())walk(p);else if(/\.(ts|tsx|js|jsx|mjs|cjs|mts|cts)$/.test(e.name)&&!/\.d\.ts$/.test(e.name))files.push(p);}})(root);
let paths={};
if(fs.existsSync(path.join(root,'packages/zod'))){paths={"zod":["packages/zod/src/index.ts"],"zod/*":["packages/zod/src/*","packages/zod/src/*/index.ts"],"@zod/mini":["packages/mini/src/index.ts"],"@zod/core":["packages/core/src/index.ts"]};}
const opts={allowJs:true,checkJs:false,noEmit:true,target:ts.ScriptTarget.ESNext,module:ts.ModuleKind.ESNext,moduleResolution:ts.ModuleResolutionKind.Bundler,baseUrl:root,paths,allowImportingTsExtensions:true};
const prog=ts.createProgram(files,opts); const tc=prog.getTypeChecker();
const rel=f=>path.relative(root,f);
const bySpan={};for(const [id,n] of Object.entries(g.nodes)){(bySpan[n.path]=bySpan[n.path]||[]).push([id,n])}
const lineOf=(sf,pos)=>sf.getLineAndCharacterOfPosition(pos).line+1;
function symFor(file,s,e,name){ // graph node for a decl
  const c=(bySpan[file]||[]).filter(([i,n])=>n.start_line>=s-2&&n.start_line<=s+0&&(!name||n.name===name||n.name.endsWith('.'+name)));
  return c.length?c[0][0]:null;}
function enclosing(file,line){let best=null;for(const [id,n] of bySpan[file]||[]){if(['class','function','method'].includes(n.kind)&&n.start_line<=line&&line<=n.end_line){if(!best||n.end_line-n.start_line<best[1].end_line-best[1].start_line)best=[id,n]}}return best&&best[0];}
function declsOf(node){let s=tc.getSymbolAtLocation(node);if(!s)return[];
  if(node.parent&&ts.isShorthandPropertyAssignment(node.parent))s=tc.getShorthandAssignmentValueSymbol(node.parent)||s;
  if(s.flags&ts.SymbolFlags.Alias){try{s=tc.getAliasedSymbol(s)}catch{}}
  return (s.declarations||[]);}
const calls={}; // caller|name -> [{line,decls}]
const heritage={};
for(const sf of prog.getSourceFiles()){ if(sf.fileName.includes('node_modules')||!sf.fileName.startsWith(root))continue; const file=rel(sf.fileName);
 (function visit(n){
  let callee=null;
  if(ts.isCallExpression(n)||ts.isNewExpression(n))callee=n.expression;
  else if(ts.isTaggedTemplateExpression(n))callee=n.tag;
  else if(ts.isJsxOpeningElement(n)||ts.isJsxSelfClosingElement(n))callee=n.tagName;
  if(callee){const id=ts.isPropertyAccessExpression(callee)?callee.name:ts.isIdentifier(callee)?callee:null;
    if(id){const line=lineOf(sf,id.getStart());const c=enclosing(file,line);if(c){(calls[c+'|'+id.text]=calls[c+'|'+id.text]||[]).push({line,member:ts.isPropertyAccessExpression(callee),decls:declsOf(id).map(d=>{const f=d.getSourceFile().fileName;return{f:f.startsWith(root)&&!f.includes('node_modules')?rel(f):'EXT',s:lineOf(d.getSourceFile(),d.getStart()),e:lineOf(d.getSourceFile(),d.getEnd()),k:ts.SyntaxKind[d.kind],n:d.name&&d.name.text}}),txt:n.getText().slice(0,80)})}}}
  if(ts.isHeritageClause(n)&&n.parent.name){const c=(bySpan[file]||[]).find(([i,x])=>x.name===n.parent.name.text&&Math.abs(x.start_line-lineOf(sf,n.parent.getStart()))<=1);
    if(c)for(const t of n.types){const e=t.expression;const id=ts.isPropertyAccessExpression(e)?e.name:e;(heritage[c[0]]=heritage[c[0]]||[]).push({name:id.getText(),decls:declsOf(id).map(d=>{const f=d.getSourceFile().fileName;return{f:f.startsWith(root)&&!f.includes('node_modules')?rel(f):'EXT',s:lineOf(d.getSourceFile(),d.getStart()),e:lineOf(d.getSourceFile(),d.getEnd()),k:ts.SyntaxKind[d.kind]}})})}}
  ts.forEachChild(n,visit);})(sf);}
const match=(d,n)=>d.f===n.path&&d.s<=n.end_line&&d.e>=n.start_line&&(Math.abs(d.s-n.start_line)<=2||(n.kind==='class'&&d.s>=n.start_line&&d.s<=n.end_line));
let tot={ok:0,wrong:0,nosite:0,noinfo:0}, wrong=[];
for(const e of g.edges){ if(e.t!=='CALLS'||e.c!==1||!e.s.startsWith('sym:'))continue; const dn=g.nodes[e.d]; if(!dn){continue}
  if(!/\.[mc]?[jt]sx?$/.test(dn.path))continue;
  const name=dn.name.split('.').pop(); let sites=calls[e.s+'|'+name];
  if(!sites){tot.nosite++;if(process.env.NOSITE)console.log('NOSITE',e.s.slice(4),'->',e.d.slice(4),e.r,e.l);continue}
  const known=sites.filter(s=>s.decls.length);
  if(!known.length){tot.noinfo++;continue}
  if(known.some(s=>s.decls.some(d=>match(d,dn)||(dn.kind==='class'&&d.k==='Constructor'&&d.f===dn.path&&d.s>=dn.start_line&&d.e<=dn.end_line))))tot.ok++; else{tot.wrong++;wrong.push({s:e.s.slice(4),d:e.d.slice(4),r:e.r,site:known[0].line,txt:known[0].txt,decl:known[0].decls[0]})}}
console.log('CALLS 1.0',JSON.stringify(tot));
const cat={};for(const w of wrong){const k=(w.decl.f==='EXT'?'ext':w.decl.f===w.d.split('::')[0]?'samefile':'otherfile')+':'+w.decl.k;(cat[k]=cat[k]||[]).push(w)}
for(const [k,v] of Object.entries(cat)){console.log('##',k,v.length);for(const w of v.slice(0,6))console.log('  ',w.s,'->',w.d,w.r,'| L'+w.site,w.txt.replace(/\n/g,' '),'| real',w.decl.f+':'+w.decl.s)}
// inherits
let h={ok:0,wrong:0,noinfo:0},hw=[];
for(const e of g.edges){if(e.t!=='INHERITS'||e.c!==1)continue;const dn=g.nodes[e.d];const hs=(heritage[e.s]||[]).filter(x=>x.decls.length&&x.name.split('.').pop()===dn.name.split('.').pop());
 if(!hs.length){h.noinfo++;continue} if(hs.some(x=>x.decls.some(d=>match(d,dn))))h.ok++;else{h.wrong++;hw.push([e.s,e.d,hs[0].decls[0]])}}
console.log('INHERITS 1.0',JSON.stringify(h));for(const w of hw.slice(0,8))console.log('  ',JSON.stringify(w));
// missing
const have={};for(const e of g.edges){if(e.t==='CALLS')(have[e.s+'|'+e.d]=Math.max(have[e.s+'|'+e.d]||0,e.c))}
const miss={},seen=new Set();let exp=0,got1=0,gotlow=0;
for(const [k,sites] of Object.entries(calls)){const caller=k.split('|')[0];for(const s of sites){for(const d of s.decls){if(d.f==='EXT')continue;
  if(!['FunctionDeclaration','MethodDeclaration','ClassDeclaration','VariableDeclaration','FunctionExpression','ArrowFunction','BinaryExpression','PropertyAccessExpression'].includes(d.k))continue;
  const t=(bySpan[d.f]||[]).find(([i,n])=>['function','method','class'].includes(n.kind)&&n.start_line===d.s);if(!t)continue;
  const key=caller+'|'+t[0];if(seen.has(key))continue;seen.add(key);exp++;const c=have[key];if(c===1)got1++;else if(c)gotlow++;else{const m=(s.member?'member':'bare')+':'+d.k+':'+(d.f===caller.slice(4).split('::')[0]?'same':'other');(miss[m]=miss[m]||[]).push(caller.slice(4)+' -> '+t[0].slice(4)+' | L'+s.line+' '+s.txt.replace(/\n/g,' '))}}}}
console.log('expected',exp,'at1.0',got1,'lower',gotlow,'missing',exp-got1-gotlow);
for(const [k,v] of Object.entries(miss)){console.log('##miss',k,v.length);for(const x of v.slice(0,process.env.ALL?999:5))console.log('  ',x)}
// imports
let im={ok:0,wrong:0,noinfo:0},iw=[];const resolved={};
for(const sf of prog.getSourceFiles()){if(!sf.fileName.startsWith(root)||sf.fileName.includes('node_modules'))continue;const file=rel(sf.fileName);
 (function visit(n){let spec=null;if((ts.isImportDeclaration(n)||ts.isExportDeclaration(n))&&n.moduleSpecifier)spec=n.moduleSpecifier.text;
  else if(ts.isCallExpression(n)&&n.arguments.length===1&&ts.isStringLiteral(n.arguments[0])&&(n.expression.kind===ts.SyntaxKind.ImportKeyword||n.expression.getText()==='require'))spec=n.arguments[0].text;
  if(spec){const r=ts.resolveModuleName(spec,sf.fileName,opts,ts.sys).resolvedModule;if(r&&!r.resolvedFileName.includes('node_modules')&&r.resolvedFileName.startsWith(root))(resolved[file]=resolved[file]||new Map()).set(rel(r.resolvedFileName),spec)}ts.forEachChild(n,visit)})(sf)}
const got={};for(const e of g.edges){if(e.t==='IMPORTS'&&e.d.startsWith('file:')&&/\.[mc]?[jt]sx?$/.test(e.s)){(got[e.s.slice(5)]=got[e.s.slice(5)]||new Set()).add(e.d.slice(5))}}
let mi=[],ex=[];for(const [f,m] of Object.entries(resolved))for(const [t,sp] of m){if(t.endsWith('.d.ts')||t===f)continue;if(got[f]?.has(t))im.ok++;else mi.push([f,sp,t])}
for(const [f,s] of Object.entries(got))for(const t of s)if(!resolved[f]?.has(t))ex.push([f,t]);
console.log('IMPORTS ok',im.ok,'missing',mi.length,'extra',ex.length);console.log(mi.slice(0,10));console.log(ex.slice(0,10));
