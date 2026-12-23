cd SCRATCH/prec-fp
while pgrep -f "sh abl.sh" >/dev/null; do sleep 20; done
L="imp_walked+imp_edited/typeonly+annotfwd/typeonly+annot/bind+typeonly+annot/imp_walked+imp_edited+heldvalue"
for n in starlette flask httpx click; do timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py $n "$L" 60 > abl2-$n.log 2>&1; done
timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py click > click-base.log 2>&1
