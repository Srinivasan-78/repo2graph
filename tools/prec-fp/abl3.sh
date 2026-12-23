cd SCRATCH/prec-fp
L="/TESTS/CALLSamb+CALLSlow/CALLSamb_untyped/capped/CALLSamb+CALLSlow+CALLSamb_untyped+TESTS/INHERITS/owner/ctor/value_users/override/bind+typeonly+annot/imp_walked+imp_edited"
for n in flask httpx; do timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py $n "$L" 40 > abl3-$n.log 2>&1; done
M="typeonly+annotfwd/bind+typeonly+annot/imp_walked+imp_edited"
timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py starlette "$M" 60 > abl3-starlette.log 2>&1
timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py click "$L" 40 > abl3-click.log 2>&1
