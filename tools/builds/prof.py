import cProfile, pstats, sys
from perf import cpu
lang,shape,n=sys.argv[1],sys.argv[2],int(sys.argv[3])
cpu(lang,"funcs",5)
pr=cProfile.Profile(); t=cpu(lang,shape,n,pr); print("cpu",t)
st=pstats.Stats(pr); st.sort_stats("tottime").print_stats(14)
st.sort_stats("cumulative").print_stats(30)
