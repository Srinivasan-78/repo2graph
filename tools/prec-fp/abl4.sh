cd SCRATCH/prec-fp
while pgrep -f "sh abl3.sh" >/dev/null; do sleep 20; done
L="/annotval/fieldonly/annotval+fieldonly/owner2/within/annotval+fieldonly+owner2/annotval+fieldonly+owner2+bind+typeonly+annotfwd"
for n in flask httpx starlette click; do timeout 4000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py $n "$L" 60 > abl4-$n.log 2>&1; done
timeout 3000 nice -n 10 /home/user/wt/rev-prec/.venv/bin/python run.py click > click-base.log 2>&1
