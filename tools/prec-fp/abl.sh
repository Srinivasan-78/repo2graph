#!/bin/sh
# ablations on a sample, one repo after another; waits for the base job first
cd SCRATCH/prec-fp

L="/imp_walked/imp_edited/typeonly/nohelper/bind/ref/bind+typeonly/sureimp/TESTS/CALLSamb+CALLSlow/CALLSamb_untyped/capped/INHERITS/owner/ctor/value_users/override/factory/handler/urls"
for n in starlette flask httpx click; do timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py $n "$L" 60 > abl-$n.log 2>&1; done
