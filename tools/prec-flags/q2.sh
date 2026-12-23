cd SCRATCH/prec-flags
P="nice -n 10 timeout 3000 /home/user/wt/rev-prec/.venv/bin/python -I run.py"
for n in viper gin cobra; do $P $n gov2 gov2.py 2>&1 | tail -3; done
