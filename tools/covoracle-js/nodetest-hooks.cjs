// node --require nodetest-hooks.cjs FILE : phase "run" once a test starts.
require("./probe.cjs");
require("node:test").beforeEach(() => { globalThis.__r2gPh = "run"; });
