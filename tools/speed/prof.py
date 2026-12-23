import cProfile, sys, os, shutil, io, contextlib
S="SCRATCH/speed"
from repo2graph.cli import main
if __name__=="__main__":
    phase, repos = sys.argv[1], sys.argv[2].split(",")
    os.makedirs(f"{S}/prof", exist_ok=True)
    for r in repos:
        out=f"{S}/out/prof/{r}"; os.chdir(f"{S}/repos/{r}")
        if phase=="build":
            shutil.rmtree(out,ignore_errors=True); argv=["build",".","-o",out,"--jobs","1","--parse-timeout","0"]
        elif phase=="noop": argv=["build",".","-o",out,"--jobs","1","--parse-timeout","0","--incremental"]
        elif phase=="query": argv=["rag","-o",out,"how is configuration loaded"]
        elif phase=="status": argv=["index-status","-o",out]
        elif phase=="affected": argv=["diff","--affected-tests","--base-commit","HEAD","-r",".","-o",out]
        pr=cProfile.Profile(); pr.enable()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try: main(argv)
            except SystemExit: pass
        pr.disable(); pr.dump_stats(f"{S}/prof/{phase}-{r}.pstats")
        print(phase,r,flush=True)
