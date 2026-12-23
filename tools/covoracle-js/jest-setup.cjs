// jest setupFilesAfterEach: per-test-file attribution.
const fs = require("fs");
const seen = new Set();
let ph = "load";
const file = expect.getState().testPath;
globalThis.__p = (id) => {
  const k = file + "\t" + ph + "\t" + id;
  if (!seen.has(k)) { seen.add(k); fs.appendFileSync(process.env.R2G_OUT, k + "\n"); }
};
beforeAll(() => { ph = "run"; });
