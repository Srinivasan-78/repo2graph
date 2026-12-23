// vitest setupFiles: per-test-file attribution (isolate: true).
import fs from "node:fs";
import { beforeAll, expect } from "vitest";
const seen = (globalThis.__r2gS ||= new Set());
globalThis.__r2gPh = "load";
globalThis.__r2gT = expect.getState().testPath || "";
globalThis.__p = (id) => {
  const k = globalThis.__r2gT + "\t" + globalThis.__r2gPh + "\t" + id;
  if (!seen.has(k)) { seen.add(k); fs.appendFileSync(process.env.R2G_OUT, k + "\n"); }
};
beforeAll(() => { globalThis.__r2gPh = "run"; });
