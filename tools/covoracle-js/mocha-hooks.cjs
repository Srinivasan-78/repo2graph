// mocha --require mocha-hooks.cjs : phase "run" once tests start.
require("./probe.cjs");
exports.mochaHooks = { beforeAll() { globalThis.__r2gPh = "run"; } };
