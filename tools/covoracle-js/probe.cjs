// Defines globalThis.__p; R2G_OUT = hit file, R2G_TEST = test file (when one per process).
const fs = require("fs");
const seen = new Set();
globalThis.__r2gPh = process.env.R2G_CHILD ? "child" : "load"; // spawned CLIs
process.env.R2G_CHILD = "1";
globalThis.__r2gT = process.env.R2G_TEST || "";
globalThis.__p = (id) => {
  const k = globalThis.__r2gT + "\t" + globalThis.__r2gPh + "\t" + id;
  if (!seen.has(k)) { seen.add(k); fs.appendFileSync(process.env.R2G_OUT, k + "\n"); }
};
