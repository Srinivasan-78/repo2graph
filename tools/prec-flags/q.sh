cd SCRATCH/prec-flags
P="nice -n 10 timeout 7000 /home/user/wt/rev-prec/.venv/bin/python -I run.py"
:
for n in zod tanstack; do $P $n tail tail.py 2>&1 | tail -3; done
for n in httpx starlette flask click; do FW=1 HALF=0 $P $n pyfw tail.py 2>&1 | tail -3; done
for n in httpx starlette flask click; do FW=1 HALF=1 $P $n pyfw tail.py 2>&1 | tail -3; done
echo DONE
