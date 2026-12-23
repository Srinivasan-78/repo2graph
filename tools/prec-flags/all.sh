#!/bin/sh
# all.sh OUTDIR [patch]
cd SCRATCH/prec-flags
for n in express express-validator commander cobra gin viper httpx starlette flask zod click tanstack; do
  nice -n 10 timeout 7000 /home/user/wt/rev-prec/.venv/bin/python -I run.py $n $1 $2 2>&1 | tail -3
done
