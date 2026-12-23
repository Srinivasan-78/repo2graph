cd SCRATCH/precision
rm -rf r2g_base && mkdir r2g_base && cp -r /home/user/wt/precision/repo2graph r2g_base/
for n in express express-validator commander gin cobra viper zod tanstack; do
  PYTHONPATH=$PWD/r2g_base timeout 6000 /home/user/wt/precision/.venv/bin/python bench.py base $n > log-base-$n 2>&1
done
