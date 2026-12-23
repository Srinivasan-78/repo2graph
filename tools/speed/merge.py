import pstats, sys, glob
S="SCRATCH/speed"
st=pstats.Stats(*glob.glob(f"{S}/prof/{sys.argv[1]}-*.pstats"))
st.strip_dirs()
st.sort_stats("tottime").print_stats(int(sys.argv[2]))
st.sort_stats("cumulative").print_stats(int(sys.argv[3]))
