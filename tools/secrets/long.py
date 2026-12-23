import time, cProfile, pstats, sys
from repo2graph.security import redact_content
for n in (3000, 12000):
    line = "{" + ",".join(f'"password{i}": "Kx9mQ2vLpz{i:04d}"' for i in range(n)) + "}"
    a=time.process_time(); redact_content(line); print(n, round(time.process_time()-a,2))
if len(sys.argv)>1:
    line = "{" + ",".join(f'"password{i}": "Kx9mQ2vLpz{i:04d}"' for i in range(3000)) + "}"
    cProfile.run("redact_content(line)", "SCRATCH/secrets/prof")
    pstats.Stats("SCRATCH/secrets/prof").sort_stats("tottime").print_stats(10)
