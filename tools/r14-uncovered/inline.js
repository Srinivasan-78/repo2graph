
"use strict";
const DATA = {"name": "h", "nodes": [{"id": "repo:h", "label": "h", "type": "repo", "deg": 10, "path": "."}, {"id": "file:\u003c!--\u003cscript>/x.py", "label": "x.py", "type": "file", "deg": 2, "path": "\u003c!--\u003cscript>/x.py", "lang": "python", "lines": 4}, {"id": "dir:\u003c!--\u003cscript>", "label": "\u003c!--\u003cscript>", "type": "dir", "deg": 2, "path": "\u003c!--\u003cscript>"}, {"id": "sym:\u003c!--\u003cscript>/x.py::K", "label": "K", "type": "symbol", "deg": 3, "path": "\u003c!--\u003cscript>/x.py", "kind": "class", "lang": "python", "start_line": 1, "end_line": 3, "sig": "class K:"}, {"id": "sym:\u003c!--\u003cscript>/x.py::K.m", "label": "K.m", "type": "symbol", "deg": 2, "path": "\u003c!--\u003cscript>/x.py", "kind": "method", "lang": "python", "start_line": 2, "end_line": 2, "sig": "def m(self):"}, {"id": "sym:\u003c!--\u003cscript>/x.py::K.n", "label": "K.n", "type": "symbol", "deg": 2, "path": "\u003c!--\u003cscript>/x.py", "kind": "method", "lang": "python", "start_line": 3, "end_line": 3, "sig": "def n(self):"}, {"id": "file:\u003c/script>.py", "label": "script>.py", "type": "file", "deg": 2, "path": "\u003c/script>.py", "lang": "python", "lines": 2}, {"id": "dir:\u003c", "label": "\u003c", "type": "dir", "deg": 2, "path": "\u003c"}, {"id": "sym:\u003c/script>.py::h", "label": "h", "type": "symbol", "deg": 2, "path": "\u003c/script>.py", "kind": "function", "lang": "python", "start_line": 1, "end_line": 1, "sig": "def h():"}, {"id": "file:\u003cimg src=x onerror=alert(1)>.py", "label": "\u003cimg src=x one…", "type": "file", "deg": 2, "path": "\u003cimg src=x onerror=alert(1)>.py", "lang": "python", "lines": 2}, {"id": "sym:\u003cimg src=x onerror=alert(1)>.py::j", "label": "j", "type": "symbol", "deg": 1, "path": "\u003cimg src=x onerror=alert(1)>.py", "kind": "function", "lang": "python", "start_line": 1, "end_line": 1, "sig": "def j():"}, {"id": "file:R.java", "label": "R.java", "type": "file", "deg": 3, "path": "R.java", "lang": "java", "lines": 2}, {"id": "sym:R.java::R", "label": "R", "type": "symbol", "deg": 3, "path": "R.java", "kind": "class", "lang": "java", "start_line": 1, "end_line": 1, "sig": "class R"}, {"id": "sym:R.java::R.f", "label": "R.f", "type": "symbol", "deg": 2, "path": "R.java", "kind": "method", "lang": "java", "start_line": 1, "end_line": 1, "sig": "void f(int a)"}, {"id": "sym:R.java::R.f@L1", "label": "R.f", "type": "symbol", "deg": 4, "path": "R.java", "kind": "method", "lang": "java", "start_line": 1, "end_line": 1, "sig": "void f(String b)"}, {"id": "module:a.b", "label": "a.b", "type": "module", "deg": 1}, {"id": "file:a\"b'c.py", "label": "a\"b'c.py", "type": "file", "deg": 3, "path": "a\"b'c.py", "lang": "python", "lines": 6}, {"id": "sym:a\"b'c.py::f", "label": "f", "type": "symbol", "deg": 2, "path": "a\"b'c.py", "kind": "function", "lang": "python", "start_line": 1, "end_line": 3, "sig": "def f():", "doc": "doc \\\" \u003c/script>\u003cscript>alert(1)\u003c/script> ` ${x} \\\\u0022"}, {"id": "sym:a\"b'c.py::g", "label": "g", "type": "symbol", "deg": 2, "path": "a\"b'c.py", "kind": "function", "lang": "python", "start_line": 4, "end_line": 5, "sig": "def g():"}, {"id": "file:a.ts", "label": "a.ts", "type": "file", "deg": 3, "path": "a.ts", "lang": "typescript", "lines": 3}, {"id": "sym:a.ts::\"a\\nb\"", "label": "\"a\\nb\"", "type": "symbol", "deg": 1, "path": "a.ts", "kind": "method", "lang": "typescript", "start_line": 2, "end_line": 2, "sig": "\"a\\nb\"()"}, {"id": "sym:a.ts::\"q'\\\"q\"", "label": "\"q'\\\"q\"", "type": "symbol", "deg": 1, "path": "a.ts", "kind": "method", "lang": "typescript", "start_line": 2, "end_line": 2, "sig": "\"q'\\\"q\"()"}, {"id": "file:pipe|`tick`*[x](y).py", "label": "pipe|`tick`*[x…", "type": "file", "deg": 2, "path": "pipe|`tick`*[x](y).py", "lang": "python", "lines": 2}, {"id": "sym:pipe|`tick`*[x](y).py::i", "label": "i", "type": "symbol", "deg": 2, "path": "pipe|`tick`*[x](y).py", "kind": "function", "lang": "python", "start_line": 1, "end_line": 1, "sig": "def i():"}, {"id": "file:pkg.json", "label": "pkg.json", "type": "file", "deg": 1, "path": "pkg.json", "lang": "json", "lines": 1}, {"id": "file:r.md", "label": "r.md", "type": "file", "deg": 1, "path": "r.md", "lang": "md", "lines": 7}, {"id": "file:uni😀.py", "label": "uni😀.py", "type": "file", "deg": 2, "path": "uni😀.py", "lang": "python", "lines": 2}, {"id": "sym:uni😀.py::k", "label": "k", "type": "symbol", "deg": 1, "path": "uni😀.py", "kind": "function", "lang": "python", "start_line": 1, "end_line": 1, "sig": "def k():"}], "edges": [{"s": 0, "t": 2, "type": "CONTAINS"}, {"s": 2, "t": 1, "type": "CONTAINS"}, {"s": 1, "t": 3, "type": "DEFINES"}, {"s": 3, "t": 4, "type": "DEFINES"}, {"s": 3, "t": 5, "type": "DEFINES"}, {"s": 0, "t": 7, "type": "CONTAINS"}, {"s": 7, "t": 6, "type": "CONTAINS"}, {"s": 6, "t": 8, "type": "DEFINES"}, {"s": 0, "t": 9, "type": "CONTAINS"}, {"s": 9, "t": 10, "type": "DEFINES"}, {"s": 0, "t": 11, "type": "CONTAINS"}, {"s": 11, "t": 12, "type": "DEFINES"}, {"s": 12, "t": 13, "type": "DEFINES"}, {"s": 12, "t": 14, "type": "DEFINES"}, {"s": 11, "t": 15, "type": "IMPORTS"}, {"s": 0, "t": 16, "type": "CONTAINS"}, {"s": 16, "t": 17, "type": "DEFINES"}, {"s": 16, "t": 18, "type": "DEFINES"}, {"s": 0, "t": 19, "type": "CONTAINS"}, {"s": 19, "t": 20, "type": "DEFINES"}, {"s": 19, "t": 21, "type": "DEFINES"}, {"s": 0, "t": 22, "type": "CONTAINS"}, {"s": 22, "t": 23, "type": "DEFINES"}, {"s": 0, "t": 24, "type": "CONTAINS"}, {"s": 0, "t": 25, "type": "CONTAINS"}, {"s": 0, "t": 26, "type": "CONTAINS"}, {"s": 26, "t": 27, "type": "DEFINES"}, {"s": 4, "t": 5, "type": "CALLS"}, {"s": 14, "t": 13, "type": "CALLS"}, {"s": 14, "t": 14, "type": "CALLS"}, {"s": 17, "t": 18, "type": "CALLS"}, {"s": 23, "t": 8, "type": "CALLS"}], "colors": {"repo": "#F16667", "dir": "#D9C8AE", "file": "#F79767", "symbol": "#57C7E3", "module": "#8DCC93", "external": "#ECB5C9", "route": "#FFC454", "_": "#C9CBCF"}, "nodeDesc": {"repo": "the repository itself; one per index", "dir": "a directory", "file": "a source, doc or config file", "symbol": "a function, method, class, struct, trait, interface, type or module", "module": "an import target that is not a file in this repo", "external": "a call target that could not be resolved in this repo (stdlib or third-party)"}, "edgeDesc": {"CONTAINS": "repo -> dir -> file", "DEFINES": "file -> symbol, and symbol -> symbol nested inside it", "IMPORTS": "file -> file (internal: true) or file -> module", "CALLS": "symbol -> symbol in this repo; carries count and confidence", "CALLS_EXTERNAL": "symbol -> external, a name that resolved to nothing in-repo", "INHERITS": "symbol -> base class or interface", "CO_CHANGE": "file \u003c-> file, edited together in 3+ of the commits read by --git-history", "TESTS": "test symbol -> non-test symbol it reaches through at most 2 CALLS hops; reachability, not assertion"}, "hidden": {"nodes": ["external"], "edges": ["CALLS_EXTERNAL", "TESTS"]}, "nodeTypes": [["dir", 2], ["file", 10], ["module", 1], ["repo", 1], ["symbol", 14]], "edgeTypes": [["CALLS", 5], ["CONTAINS", 12], ["DEFINES", 14], ["IMPORTS", 1]], "totals": {"nodes": 28, "edges": 32}};
const NS = "http://www.w3.org/2000/svg";
// The graph on screen: DATA itself (detail) or DATA.dirs (the directory summary).
let nodes = [], links = [], current = DATA;
let mode = "detail";
// Detail view only: show just the nodes under this directory (null = all).
let dirFilter = null;
const svg = document.getElementById("svg");
const view = document.getElementById("view");
const gEdges = document.getElementById("g-edges");
const gEdgeLabels = document.getElementById("g-edge-labels");
const gNodes = document.getElementById("g-nodes");
const panel = document.getElementById("details");
const stage = document.getElementById("stage");
const progress = document.getElementById("progress");
const progressBar = document.getElementById("progress-bar");

const colorOf = n => DATA.colors[n.type] || DATA.colors._;
const radius = n => 13 + Math.min(20, Math.sqrt(n.deg || 1) * 3.2);
const hiddenNodeTypes = new Set(DATA.hidden.nodes);
const hiddenEdgeTypes = new Set(DATA.hidden.edges);
const hiddenLangs = new Set();
// The directory a node lives in, as the summary groups it (viz._home_dir).
function homeOf(n) {
  if (n.path === undefined) return null;
  if (n.type === "dir") return n.path;
  const i = n.path.lastIndexOf("/");
  return i < 0 ? "" : n.path.slice(0, i);
}
// A summary group: everything under its path, minus subdirectories carved out.
function underGroup(n, group) {
  const h = homeOf(n);
  if (h === null) return false;
  const under = p => p === "" || h === p || h.startsWith(p + "/");
  return under(group.path) && !(group.except || []).some(under);
}
function inDir(n) {
  return dirFilter === null || mode !== "detail" || underGroup(n, dirFilter);
}
const nodeShown = n =>
  !hiddenNodeTypes.has(n.type) && !(n.lang && hiddenLangs.has(n.lang)) && inDir(n);
const linkShown = l => !hiddenEdgeTypes.has(l.type) && nodeShown(l.source) && nodeShown(l.target);

let tx = 0, ty = 0, scale = 1, alpha = 1, raf = null, drag = null, pan = null, selected = null;
// The in-flight incremental settle, so a second relayout can cancel the first.
let settleRaf = null;
// A node named by the page's #node=<id> link, selected once the layout settles,
// or the id it named when that node is not drawn (see applySeed).
let pendingSeed = null, seedMissing = null;

// ---------- model ----------
const adjacency = new Map();
function neighbours(id) {
  let list = adjacency.get(id);
  if (!list) { list = []; adjacency.set(id, list); }
  return list;
}
function model() {
  adjacency.clear();
  for (const l of links) {
    l.source = nodes[l.s];
    l.target = nodes[l.t];
    neighbours(l.source.id).push({ other: l.target, type: l.type, dir: "out" });
    neighbours(l.target.id).push({ other: l.source, type: l.type, dir: "in" });
  }
  for (const n of nodes) n.hay = (n.id + " " + n.label + " " + (n.path || "")).toLowerCase();
}

// A fixed seed keeps two runs of the same graph looking the same.
let seed = 20260823;
function rnd() { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; }
function scatter() {
  const ring = Math.max(180, Math.sqrt(nodes.length) * 55);
  nodes.forEach((n, i) => {
    const a = (i / nodes.length) * Math.PI * 2;
    const r = ring * (0.35 + rnd() * 0.65);
    n.x = Math.cos(a) * r; n.y = Math.sin(a) * r; n.vx = 0; n.vy = 0;
    n.fx = null; n.fy = null;
  });
}

// ---------- drawing surface ----------
function draw() {
gEdges.replaceChildren(); gEdgeLabels.replaceChildren(); gNodes.replaceChildren();
for (const l of links) {
  l.line = document.createElementNS(NS, "line");
  l.line.setAttribute("class", "link");
  l.line.setAttribute("marker-end", "url(#arrow)");
  // A summary edge stands for `w` relationships; its width says how many.
  if (l.w) l.line.style.strokeWidth = (1 + Math.log2(l.w)).toFixed(2) + "px";
  gEdges.appendChild(l.line);
  l.text = document.createElementNS(NS, "text");
  l.text.setAttribute("class", "link-label");
  l.text.textContent = l.w ? l.type + " ×" + l.w : l.type;
  gEdgeLabels.appendChild(l.text);
}
for (const n of nodes) {
  const g = document.createElementNS(NS, "g");
  g.setAttribute("class", "node");
  const circle = document.createElementNS(NS, "circle");
  circle.setAttribute("r", radius(n));
  circle.setAttribute("fill", colorOf(n));
  const text = document.createElementNS(NS, "text");
  text.textContent = n.label;
  const title = document.createElementNS(NS, "title");
  title.textContent = n.id;
  g.append(circle, text, title);
  g.addEventListener("pointerdown", ev => startDrag(ev, n));
  g.addEventListener("click", ev => { ev.stopPropagation(); selectNode(n); });
  g.addEventListener("dblclick", ev => {
    ev.stopPropagation();
    n.fx = null; n.fy = null; g.classList.remove("pinned"); reheat(0.4);
  });
  gNodes.appendChild(g);
  n.el = g;
}
}

// ---------- force layout ----------
const REPEL = 22000, SPRING = 0.028, DAMP = 0.82, GRAVITY = 0.004, MAX_STEP = 30;
function step() {
  const active = nodes.filter(nodeShown);
  for (let i = 0; i < active.length; i++) {
    const a = active[i];
    for (let j = i + 1; j < active.length; j++) {
      const b = active[j];
      let dx = a.x - b.x, dy = a.y - b.y;
      let d = Math.hypot(dx, dy);
      if (d < 0.01) { dx = rnd() - 0.5; dy = rnd() - 0.5; d = 0.01; }
      let f = REPEL / (d * d);
      const touch = radius(a) + radius(b) + 10;
      if (d < touch) f += (touch - d) * 0.5;   // collision: circles never overlap
      const ux = dx / d * f * alpha, uy = dy / d * f * alpha;
      a.vx += ux; a.vy += uy; b.vx -= ux; b.vy -= uy;
    }
  }
  for (const l of links) {
    if (!linkShown(l)) continue;
    const a = l.source, b = l.target;
    const dx = b.x - a.x, dy = b.y - a.y;
    const d = Math.hypot(dx, dy) || 0.01;
    const rest = radius(a) + radius(b) + (l.type === "CONTAINS" ? 100 : 180);
    const f = (d - rest) * SPRING * alpha;
    const ux = dx / d * f, uy = dy / d * f;
    a.vx += ux; a.vy += uy; b.vx -= ux; b.vy -= uy;
  }
  for (const n of active) {
    if (n.fx !== null && n.fx !== undefined) {
      n.x = n.fx; n.y = n.fy; n.vx = 0; n.vy = 0; continue;
    }
    n.vx = (n.vx - n.x * GRAVITY * alpha) * DAMP;
    n.vy = (n.vy - n.y * GRAVITY * alpha) * DAMP;
    n.x += Math.max(-MAX_STEP, Math.min(MAX_STEP, n.vx));
    n.y += Math.max(-MAX_STEP, Math.min(MAX_STEP, n.vy));
  }
  alpha *= 0.985;
}

function render() {
  const shownLinks = links.reduce((n, l) => n + (linkShown(l) ? 1 : 0), 0);
  const showLabels = scale >= 0.45 && shownLinks <= 420;
  for (const l of links) {
    const on = linkShown(l);
    l.line.style.display = on ? "" : "none";
    l.text.style.display = on && showLabels ? "" : "none";
    if (!on) continue;
    const a = l.source, b = l.target;
    const dx = b.x - a.x, dy = b.y - a.y;
    const d = Math.hypot(dx, dy) || 0.01;
    const ux = dx / d, uy = dy / d;
    const x1 = a.x + ux * (radius(a) + 2), y1 = a.y + uy * (radius(a) + 2);
    const x2 = b.x - ux * (radius(b) + 7), y2 = b.y - uy * (radius(b) + 7);
    l.line.setAttribute("x1", x1.toFixed(1)); l.line.setAttribute("y1", y1.toFixed(1));
    l.line.setAttribute("x2", x2.toFixed(1)); l.line.setAttribute("y2", y2.toFixed(1));
    if (showLabels) {
      let ang = Math.atan2(dy, dx) * 180 / Math.PI;
      if (ang > 90 || ang < -90) ang += 180;   // labels stay right way up
      l.text.setAttribute("transform",
        "translate(" + ((x1 + x2) / 2).toFixed(1) + "," + ((y1 + y2) / 2).toFixed(1) +
        ") rotate(" + ang.toFixed(1) + ")");
    }
  }
  for (const n of nodes) {
    n.el.style.display = nodeShown(n) ? "" : "none";
    n.el.setAttribute("transform",
      "translate(" + n.x.toFixed(1) + "," + n.y.toFixed(1) + ")");
  }
  view.setAttribute("transform",
    "translate(" + tx.toFixed(1) + "," + ty.toFixed(1) + ") scale(" + scale.toFixed(3) + ")");
}

function frame() {
  step(); render();
  raf = (alpha > 0.02 || drag) ? requestAnimationFrame(frame) : null;
}
function reheat(a) {
  alpha = Math.max(alpha, a === undefined ? 0.6 : a);
  if (!raf) raf = requestAnimationFrame(frame);
}
function fit() {
  const active = nodes.filter(nodeShown);
  if (!active.length) return;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const n of active) {
    const r = radius(n) + 26;
    x0 = Math.min(x0, n.x - r); y0 = Math.min(y0, n.y - r);
    x1 = Math.max(x1, n.x + r); y1 = Math.max(y1, n.y + r);
  }
  const box = svg.getBoundingClientRect();
  scale = Math.max(0.15, Math.min(box.width / (x1 - x0), box.height / (y1 - y0), 1.6));
  tx = box.width / 2 - ((x0 + x1) / 2) * scale;
  ty = box.height / 2 - ((y0 + y1) / 2) * scale;
  render();
}
// How many settle iterations a relayout may run before it gives up and fits
// whatever it has. Overridable per page with data-max-iterations on #stage, so
// a very large graph can be given a longer settle without a rebuild.
const DEFAULT_MAX_ITERATIONS = 500;
// Iterations per animation frame. The browser gets control back between
// batches, so the page stays responsive and the progress bar actually paints.
const SETTLE_BATCH = 20;

function maxIterations() {
  const raw = parseInt(stage.dataset.maxIterations, 10);
  return (Number.isFinite(raw) && raw > 0) ? raw : DEFAULT_MAX_ITERATIONS;
}

function showProgress(done, total) {
  progress.hidden = false;
  progressBar.style.width = Math.round((done / total) * 100) + "%";
}

function relayout() {
  scatter();
  document.querySelectorAll(".node.pinned").forEach(el => el.classList.remove("pinned"));
  alpha = 1;
  // The settle used to run as one synchronous `while` loop, which blocks the
  // browser's main thread for its whole duration: on a large graph the page is
  // frozen -- no paint, no input, no scroll -- and looks hung. Iteration count
  // was capped to bound that, but a bounded freeze is still a freeze.
  //
  // Now it runs in small batches across animation frames. The thread is handed
  // back between batches, so the layout is visibly converging and the page
  // stays interactive while it does. Cancelling an in-flight settle matters
  // too: two overlapping relayouts would otherwise fight over `alpha`.
  if (settleRaf) cancelAnimationFrame(settleRaf);
  const cap = maxIterations();
  let iters = 0;
  function settle() {
    for (let i = 0; i < SETTLE_BATCH && alpha > 0.02 && iters < cap; i++) {
      step(); iters++;
    }
    showProgress(iters, cap);
    render();
    if (alpha > 0.02 && iters < cap) {
      settleRaf = requestAnimationFrame(settle);
      return;
    }
    settleRaf = null;
    progress.hidden = true;
    fit();
    if (pendingSeed && mode === "detail") {
      const n = pendingSeed;
      pendingSeed = null;
      selectNode(n, true);
    }
  }
  settleRaf = requestAnimationFrame(settle);
}

// ---------- selection + details ----------
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function kv(parent, key, value) {
  if (value === undefined || value === null || value === "") return;
  const row = el("div", "kv");
  row.append(el("span", "", key), el("span", "", String(value)));
  parent.appendChild(row);
}
function emptyDetails() {
  panel.replaceChildren(el("p", "sub", "Click a node to see what it is and what it touches."));
}
function showDetails(n) {
  panel.replaceChildren();
  const chip = el("span", "chip", n.type);
  chip.style.background = colorOf(n);
  panel.append(chip, el("h2", "", n.label));
  const box = el("div");
  kv(box, "id", n.id);
  kv(box, "path", n.path);
  kv(box, "kind", n.kind);
  kv(box, "lang", n.lang);
  kv(box, "lines", n.start_line ? n.start_line + "-" + n.end_line : n.lines);
  kv(box, "files", n.files);
  kv(box, "symbols", n.symbols);
  kv(box, "degree", n.deg);
  panel.appendChild(box);
  if (mode === "dirs") {
    kv(box, "holds", n.except ? "all of it except " + n.except.join(", ") : "everything under it");
    const drawn = DATA.nodes.filter(m => underGroup(m, n)).length;
    if (drawn) {
      const open = el("button", "nb", "Show its " + drawn + " drawn nodes in the detail view");
      open.addEventListener("click", () => { dirFilter = n; show("detail"); });
      panel.appendChild(open);
    } else {
      panel.appendChild(el("p", "sub", "None of its nodes made the " + DATA.nodes.length +
        "-node detail view. Raise --viz-nodes, or ask the index: repo2graph query."));
    }
    if (n.top && n.top.length) {
      panel.append(el("h2", "", "best-connected inside"), el("pre", "", n.top.join("\n")));
    }
  }
  if (n.sig) { panel.append(el("h2", "", "signature"), el("pre", "", n.sig)); }
  if (n.doc) { panel.append(el("h2", "", "doc"), el("pre", "", n.doc)); }

  const list = neighbours(n.id);
  panel.appendChild(el("h2", "", "connections (" + list.length + ")"));
  for (const link of list.slice(0, 80)) {
    const b = el("button", "nb");
    const dot = el("span", "swatch");
    dot.style.background = colorOf(link.other);
    dot.style.display = "inline-block";
    dot.style.marginRight = "6px";
    b.append(dot, document.createTextNode(
      (link.dir === "out" ? "-[" : "<-[") + link.type + (link.dir === "out" ? "]-> " : "]- ") +
      link.other.label));
    b.addEventListener("click", () => selectNode(link.other, true));
    panel.appendChild(b);
  }
}
// ---------- focus mode + search: opacity combines, most restrictive wins ----------
// focus mode: clicked node 1, 1-hop .8, 2-hop .4, everything else .1
// search mode: matching 1, non-matching .15
// A node under both dims to whichever number is lower -- Math.min, per node.
const FOCUS_OPACITY = [1, 0.8, 0.4];
const FOCUS_FAR_OPACITY = 0.1;
const SEARCH_MISS_OPACITY = 0.15;
let focusNode = null;
let focusDist = new Map();
let searchQuery = "";

function computeFocusDistances(n) {
  const dist = new Map([[n.id, 0]]);
  const frontier = neighbours(n.id).map(l => l.other);
  for (const m of frontier) if (!dist.has(m.id)) dist.set(m.id, 1);
  for (const m of frontier) {
    for (const link of neighbours(m.id)) {
      if (!dist.has(link.other.id)) dist.set(link.other.id, 2);
    }
  }
  return dist;
}
function opacityFor(n) {
  let o = 1;
  if (focusNode) {
    const d = focusDist.get(n.id);
    o = Math.min(o, d === undefined ? FOCUS_FAR_OPACITY : FOCUS_OPACITY[d]);
  }
  if (searchQuery) {
    o = Math.min(o, n.hay.includes(searchQuery) ? 1 : SEARCH_MISS_OPACITY);
  }
  return o;
}
function applyOpacity() {
  for (const n of nodes) {
    n.el.style.opacity = opacityFor(n);
    n.el.classList.toggle("hit", searchQuery !== "" && n.hay.includes(searchQuery));
    n.el.classList.toggle("focused", focusNode === n);
  }
}
function clearFocus() {
  focusNode = null;
  focusDist = new Map();
  applyOpacity();
}

function selectNode(n, centre) {
  selected = n;
  focusNode = n;
  focusDist = computeFocusDistances(n);
  applyOpacity();
  for (const l of links) {
    const on = l.source.id === n.id || l.target.id === n.id;
    l.line.classList.toggle("dim", !on);
    l.text.classList.toggle("dim", !on);
  }
  if (centre) centreOn(n);
  showDetails(n);
}
function clearSelection() {
  selected = null;
  clearFocus();
  for (const l of links) { l.line.classList.remove("dim"); l.text.classList.remove("dim"); }
  emptyDetails();
}
function centreOn(n) {
  const box = svg.getBoundingClientRect();
  tx = box.width / 2 - n.x * scale;
  ty = box.height / 2 - n.y * scale;
  render();
}

// ---------- controls ----------
function legendRow(host, key, count, colour, kind, desc) {
  const wrap = el("div");
  const label = el("label");
  const box = el("input");
  box.type = "checkbox";
  box.checked = !(kind === "node" ? hiddenNodeTypes : hiddenEdgeTypes).has(key);
  box.addEventListener("change", () => {
    const hidden = kind === "node" ? hiddenNodeTypes : hiddenEdgeTypes;
    if (box.checked) hidden.delete(key); else hidden.add(key);
    reheat(0.5);
  });
  const mark = el("span", kind === "node" ? "swatch" : "bar");
  if (colour) mark.style.background = colour;
  label.append(box, mark, el("span", "", key), el("span", "count", count));
  wrap.appendChild(label);
  if (desc) wrap.appendChild(el("div", "legend-desc", desc));
  host.appendChild(wrap);
}
function langRow(host, lang, count) {
  const label = el("label");
  const box = el("input");
  box.type = "checkbox";
  box.checked = !hiddenLangs.has(lang);
  box.addEventListener("change", () => {
    if (box.checked) hiddenLangs.delete(lang); else hiddenLangs.add(lang);
    reheat(0.5);
  });
  label.append(box, el("span", "", lang), el("span", "count", count));
  host.appendChild(label);
}
function legends() {
  const nodeLegend = document.getElementById("node-legend");
  const edgeLegend = document.getElementById("edge-legend");
  const langLegend = document.getElementById("lang-legend");
  nodeLegend.replaceChildren(); edgeLegend.replaceChildren(); langLegend.replaceChildren();
  for (const [type, count] of current.nodeTypes) {
    legendRow(nodeLegend, type, count, DATA.colors[type] || DATA.colors._, "node",
              DATA.nodeDesc[type]);
  }
  for (const [type, count] of current.edgeTypes) {
    legendRow(edgeLegend, type, count, null, "edge", DATA.edgeDesc[type]);
  }
  const langs = new Map();
  for (const n of nodes) if (n.lang) langs.set(n.lang, (langs.get(n.lang) || 0) + 1);
  const sorted = [...langs].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  for (const [lang, count] of sorted) langRow(langLegend, lang, count);
  document.getElementById("lang-pad").hidden = sorted.length < 2;
}
function counts() {
  document.getElementById("counts").textContent = mode === "dirs"
    ? nodes.length + " directories summarising " + DATA.totals.nodes + " nodes · " +
      links.length + " links"
    : nodes.length + " of " + DATA.totals.nodes + " nodes · " +
      links.length + " of " + DATA.totals.edges + " edges";
}
// Said on the page itself, not only by the CLI: a sampled map that looks
// complete is a wrong answer (#305).
const banner = document.getElementById("banner");
function bannerText() {
  banner.replaceChildren();
  const s = DATA.sampled;
  if (seedMissing !== null) {
    banner.append("The node this link names (" + seedMissing + ") is not among the " +
      DATA.nodes.length + " drawn nodes" + (s ? "; raise --viz-nodes to draw more" : "") + ".");
  } else if (mode === "detail" && dirFilter !== null) {
    banner.append("Only the drawn nodes in " + (dirFilter.path || "(root)") +
      (dirFilter.except ? ", except its subdirectories shown separately" : "") + ".");
    const clear = el("button", "", "Show all");
    clear.addEventListener("click", () => { dirFilter = null; show("detail"); });
    banner.appendChild(clear);
  } else if (mode === "dirs") {
    banner.append("Summary: every node, counted in its directory. A link is the " +
      "relationships between two directories; its width is how many. A name ending /… " +
      "is the rest of a directory whose biggest parts are shown separately. " +
      "Click a directory to see inside it.");
  } else if (s) {
    banner.append("Sampled: drawing " + s.nodes + " of " + DATA.totals.nodes +
      " nodes — " + s.rule + "." + (s.shrunk_from !== undefined
        ? " Cut from " + s.shrunk_from + " to fit the page size limit." : "") +
      (DATA.dirs ? " The Directories view counts all of them." : ""));
  }
  banner.hidden = !banner.childNodes.length;
}
const btnDirs = document.getElementById("btn-dirs");
const btnDetail = document.getElementById("btn-detail");
function show(next) {
  if (settleRaf) { cancelAnimationFrame(settleRaf); settleRaf = null; }
  if (raf) { cancelAnimationFrame(raf); raf = null; }
  mode = next;
  current = mode === "dirs" ? DATA.dirs : DATA;
  nodes = current.nodes; links = current.edges;
  selected = null; focusNode = null; focusDist = new Map();
  model(); draw(); legends(); counts(); bannerText();
  btnDirs.classList.toggle("on", mode === "dirs");
  btnDetail.classList.toggle("on", mode === "detail");
  emptyDetails();
  relayout();
}
document.getElementById("view-btns").hidden = !DATA.dirs;
btnDirs.addEventListener("click", () => { seedMissing = null; show("dirs"); });
btnDetail.addEventListener("click", () => { seedMissing = null; dirFilter = null; show("detail"); });

// ---------- legend collapse, persisted per-viewer ----------
const legendToggle = document.getElementById("legend-toggle");
const legendBody = document.getElementById("legend-body");
const legendChevron = document.getElementById("legend-chevron");
const LEGEND_COLLAPSE_KEY = "r2g-legend-collapsed";
function setLegendCollapsed(collapsed) {
  legendBody.classList.toggle("collapsed", collapsed);
  legendChevron.textContent = collapsed ? "▸" : "▾";
  try { localStorage.setItem(LEGEND_COLLAPSE_KEY, collapsed ? "1" : "0"); } catch (_) {}
}
let legendCollapsed = false;
try { legendCollapsed = localStorage.getItem(LEGEND_COLLAPSE_KEY) === "1"; } catch (_) {}
setLegendCollapsed(legendCollapsed);
legendToggle.addEventListener("click", () => {
  setLegendCollapsed(!legendBody.classList.contains("collapsed"));
});

// ---------- search: highlight, dropdown, pan/zoom to a result ----------
const search = document.getElementById("search");
const searchWrap = document.getElementById("search-wrap");
const searchResults = document.getElementById("search-results");
function matchesFor(q) {
  return q ? nodes.filter(n => n.hay.includes(q)).slice(0, 30) : [];
}
function renderSearchResults(q) {
  searchResults.replaceChildren();
  const matches = matchesFor(q);
  if (!matches.length) { searchResults.hidden = true; return; }
  for (const n of matches) {
    const row = el("div", "search-result");
    row.tabIndex = 0;
    const dot = el("span", "swatch");
    dot.style.background = colorOf(n);
    row.append(dot, document.createTextNode(n.label + "  ·  " + n.type));
    row.addEventListener("click", () => {
      searchResults.hidden = true;
      selectNode(n, true);
    });
    searchResults.appendChild(row);
  }
  searchResults.hidden = false;
}
function applySearch(q) {
  searchQuery = q;
  applyOpacity();
  renderSearchResults(q);
}
search.addEventListener("input", () => applySearch(search.value.trim().toLowerCase()));
search.addEventListener("keydown", ev => {
  if (ev.key !== "Enter") return;
  const q = search.value.trim().toLowerCase();
  const hit = q && nodes.find(n => nodeShown(n) && n.hay.includes(q));
  if (hit) { searchResults.hidden = true; selectNode(hit, true); }
});
document.addEventListener("pointerdown", ev => {
  if (!searchWrap.contains(ev.target)) searchResults.hidden = true;
});
// Cmd/Ctrl+F focuses the search box instead of the browser's own find-in-page;
// Escape clears whichever of search / focus mode is active, search box first.
window.addEventListener("keydown", ev => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "f") {
    ev.preventDefault();
    search.focus();
    search.select();
    return;
  }
  if (ev.key !== "Escape") return;
  if (document.activeElement === search && search.value) {
    search.value = "";
    applySearch("");
    searchResults.hidden = true;
  } else if (focusNode) {
    clearSelection();
  }
});

document.getElementById("btn-fit").addEventListener("click", fit);
document.getElementById("btn-relayout").addEventListener("click", relayout);
document.getElementById("btn-unpin").addEventListener("click", () => {
  for (const n of nodes) { n.fx = null; n.fy = null; n.el.classList.remove("pinned"); }
  reheat(0.6);
});
document.getElementById("btn-clear-focus").addEventListener("click", clearSelection);

// ---------- pointer: drag nodes, pan and zoom the canvas ----------
function toGraph(ev) {
  const box = svg.getBoundingClientRect();
  return [(ev.clientX - box.left - tx) / scale, (ev.clientY - box.top - ty) / scale];
}
function startDrag(ev, n) {
  ev.stopPropagation();
  drag = n;
  n.fx = n.x; n.fy = n.y;
  n.el.classList.add("pinned");
  svg.setPointerCapture(ev.pointerId);
  reheat(0.4);
}
svg.addEventListener("pointerdown", ev => {
  if (ev.target.closest(".node")) return;
  pan = { x: ev.clientX, y: ev.clientY, tx: tx, ty: ty, moved: false };
  svg.classList.add("panning");
  svg.setPointerCapture(ev.pointerId);
});
svg.addEventListener("pointermove", ev => {
  if (drag) {
    const p = toGraph(ev);
    drag.fx = p[0]; drag.fy = p[1];
    reheat(0.3);
  } else if (pan) {
    tx = pan.tx + (ev.clientX - pan.x);
    ty = pan.ty + (ev.clientY - pan.y);
    if (Math.abs(ev.clientX - pan.x) + Math.abs(ev.clientY - pan.y) > 3) pan.moved = true;
    render();
  }
});
svg.addEventListener("pointerup", ev => {
  if (pan && !pan.moved && selected) clearSelection();
  drag = null; pan = null;
  svg.classList.remove("panning");
  try { svg.releasePointerCapture(ev.pointerId); } catch (_) {}
});
svg.addEventListener("pointercancel", ev => {
  drag = null; pan = null;
  svg.classList.remove("panning");
  try { svg.releasePointerCapture(ev.pointerId); } catch (_) {}
});
svg.addEventListener("wheel", ev => {
  ev.preventDefault();
  const box = svg.getBoundingClientRect();
  const mx = ev.clientX - box.left, my = ev.clientY - box.top;
  const next = Math.max(0.12, Math.min(4, scale * Math.exp(-ev.deltaY * 0.0015)));
  tx = mx - (mx - tx) * (next / scale);
  ty = my - (my - ty) * (next / scale);
  scale = next;
  render();
}, { passive: false });
window.addEventListener("resize", render);

// ---------- seed: graph.html#node=<id> opens selected on that node (#400) ----------
// The fragment never leaves the browser. Its text is only ever compared, by
// exact id, against the drawn nodes and shown through textContent, so a
// crafted link can pick a node but cannot put markup on the page.
const MAX_SEED_CHARS = 2000;
function seedFromHash() {
  const m = /^#node=([^&]*)/.exec(location.hash || "");
  if (!m) return null;
  let id;
  try { id = decodeURIComponent(m[1]); } catch (_) { return null; }
  return id && id.length <= MAX_SEED_CHARS ? id : null;
}
function applySeed() {
  const id = seedFromHash();
  pendingSeed = null;
  seedMissing = null;
  if (id === null) return false;
  const n = DATA.nodes.find(x => x.id === id);
  if (!n) { seedMissing = id; return false; }
  pendingSeed = n;
  return true;
}
window.addEventListener("hashchange", () => {
  if (!applySeed()) { bannerText(); return; }
  if (mode !== "detail" || dirFilter !== null) { dirFilter = null; show("detail"); return; }
  bannerText();
  if (settleRaf) return;   // the layout still settling selects it when it is done
  const n = pendingSeed;
  pendingSeed = null;
  selectNode(n, true);
});

show(applySeed() || !DATA.dirs ? "detail" : "dirs");
