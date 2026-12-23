S=SCRATCH/r14-uncovered
cd $S/w; git checkout -q main 2>/dev/null || git checkout -q master; rm -f .repo2graph.toml
start(){ timeout -s INT 60 repo2graph build $S/w -o $S/wi --watch --watch-interval 0.2 --watch-quiet 0.3 "$@" >$S/w.out 2>$S/w.err & P=$!; sleep 2; }
alive(){ kill -0 $P 2>/dev/null && echo alive || echo DEAD; tail -2 $S/w.err; }
echo LOCK; start
python - <<'P' &
import time,sys
from repo2graph.lock import BuildLock
with BuildLock(__import__('pathlib').Path('SCRATCH/r14-uncovered/wi')): time.sleep(5)
P
sleep 0.5; echo "def z(): pass" >> a.py; sleep 2; alive; kill -INT $P 2>/dev/null; wait $P; echo rc=$?; sleep 4
echo INTERRUPT-midbuild
for i in $(seq 1 600); do echo "def f$i(): f1()" > m$i.py; done
repo2graph build $S/w -o $S/wi >/dev/null 2>&1
for d in 0.3 0.6 0.9; do echo "def q$d(): pass" >> a.py 2>/dev/null; repo2graph build $S/w -o $S/wi >/dev/null 2>$S/int.err & Q=$!; sleep $d; kill -INT $Q; wait $Q; echo "d=$d rc=$? $(tail -1 $S/int.err)"; repo2graph query -o $S/wi f1 -k 1 >/dev/null 2>&1; echo query=$?; ls -a $S | grep -i 'wi\b\|wi\.\|r2g'; done
rm m*.py
echo DELETED-ROOT; start; mv $S/w $S/w_moved; sleep 2; alive; mv $S/w_moved $S/w; kill -INT $P 2>/dev/null; wait $P; echo rc=$?
