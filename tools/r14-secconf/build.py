import pickle,os,shutil
c=pickle.load(open("cells.pkl","rb"))
shutil.rmtree("repo",ignore_errors=True)
for x in c:
    p="repo/"+x["path"]; os.makedirs(os.path.dirname(p),exist_ok=True)
    open(p,"w",newline="").write(x["text"])
