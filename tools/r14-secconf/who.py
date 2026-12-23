import pickle,os,sys
c=pickle.load(open("cells.pkl","rb"))
for i in map(int,sys.argv[2:]):
    x=c[i]; print(i,x['f'],x['s'],repr(x['text']), "->", repr(x.get('out')))
    for d,_,fs in os.walk(sys.argv[1]):
        for f in fs:
            s=open(os.path.join(d,f),"rb").read().decode("utf-8","replace")
            for fr in x['frags']:
                j=s.find(fr)
                if j>=0: print("   IN",f,fr,repr(s[max(0,j-150):j+40]))
