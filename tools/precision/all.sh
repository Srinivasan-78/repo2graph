#!/bin/sh
# all.sh OUTDIR : every oracle, two at a time, on a snapshot of the precision worktree.
cd SCRATCH/precision
mkdir -p $1/code && rm -rf $1/code/repo2graph && cp -r /home/user/wt/precision/repo2graph $1/code/
for pair in "express express-validator" "commander gin" "cobra viper" "httpx starlette" "flask click" "zod tanstack"; do
  for n in $pair; do PYTHONPATH=$PWD/$1/code timeout 6000 /home/user/wt/precision/.venv/bin/python bench.py $1 $n > log-$1-$n 2>&1 & done; wait
done
