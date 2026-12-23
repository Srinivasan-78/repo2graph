S=SCRATCH/r14-uncovered
. /home/user/wt/rev-base/.venv/bin/activate
for r in flask gin zod ripgrep; do for q in "url handler" "parse options error" "register route middleware" "string format value" "config load file" "test request"; do for st in memory sqlite; do for h in 1 2; do PYTHONHASHSEED=$h repo2graph rag -o $S/idx_$r "$q" --store $st --budget 5000 2>/dev/null | md5sum; done; done | sort -u | wc -l | sed "s/^/$r '$q' distinct=/"; done; done
