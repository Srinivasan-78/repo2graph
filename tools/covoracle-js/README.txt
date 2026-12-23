covoracle-js: function -> test-files oracle vs `repo2graph diff --affected-tests` (JS/TS and Go).
Layout: repos/NAME (pristine git clone), work/NAME (copy with node_modules, instrumented in place),
tool/ (npm i typescript@5), units-NAME.json, hits-NAME.tsv, idx/NAME, out/NAME.json.
JS:  node instrument.js repos/N work/N units-N.json SRC...
     mocha:     sh run_each.sh work/N hits-N.tsv "node_modules/.bin/mocha --require $PWD/mocha-hooks.cjs ..." FILES
     node:test: sh run_each.sh work/N hits-N.tsv "node --require $PWD/nodetest-hooks.cjs" FILES
     jest:      jest-setup.cjs as setupFilesAfterEnv, ts-jest diagnostics off, R2G_OUT=hits
     vitest:    vitest-setup.mjs as setupFiles, typecheck off, isolate on, R2G_OUT=hits
Go:  go build -C gofuncs -o ../gofuncs.bin .; python -I gooracle.py repos/N gobin/N units-N.json hits-N.tsv
Score (repo2graph venv): python -I score.py N [sample] [seed]; python -I misses.py N
     python -I nonfunc.py (express deletions); python -I gobare.py N (bare Go calls bound to another package)
