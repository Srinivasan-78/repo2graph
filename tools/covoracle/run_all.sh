#!/bin/sh
# Usage: sh run_all.sh OUTDIR : score.py on the four repos, two at a time.
d=$1; mkdir -p $d
for pair in "flask httpx" "starlette click"; do
  for n in $pair; do timeout 3000 python score.py ../affected/$n oracle-$n.json $d/$n.json > $d/$n.log 2>&1 & done; wait
done
