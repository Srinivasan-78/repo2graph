S=SCRATCH/r14-uncovered
rm -rf $S/w $S/wi; mkdir -p $S/w; cd $S/w; git init -q .; git config user.email a@b; git config user.name t
echo "def a(): pass" > a.py; git add .; git commit -qm i
start(){ timeout -s INT 60 repo2graph build $S/w -o $S/wi --watch --watch-interval 0.2 --watch-quiet 0.3 "$@" >$S/w.out 2>$S/w.err & P=$!; sleep 2; }
names(){ python -c "
import json;print(sorted(json.loads(l)['id'] for l in open('$S/wi/agent/nodes.jsonl') if '\"file:' in l or 'sym:' in l))" 2>&1 | tail -1; }
start
echo "def b(): pass" > b.py; sleep 1.5; echo after-add; names
for i in $(seq 1 15); do echo "def c$i(): pass" >> c.py; sleep 0.1; done; sleep 1.5; echo after-burst; names | head -c 100; echo
rm b.py c.py; sleep 1.5; echo after-del; names
git checkout -qb br; echo "def br(): pass">br.py; git add br.py; git commit -qm br; git checkout -q -; sleep 1.5; echo after-checkout-back; names
git checkout -q br; sleep 1.5; echo on-br; names
echo '--- config edit'
printf 'exclude = ["br.py"]\n' > .repo2graph.toml; sleep 0.5; echo "def a2(): pass" >> a.py; sleep 2; echo cfg-exclude; names; grep -i warn $S/w.err | tail -3
printf 'exclude = ["br.py"\n' > .repo2graph.toml; echo "def a3(): pass" >> a.py; sleep 2; echo alive-after-bad-config; kill -0 $P && echo alive || echo DEAD; tail -5 $S/w.err
kill -INT $P 2>/dev/null; wait $P; echo rc=$?
