import re,sys
p=sys.argv[1]; s=open(p,encoding='utf-8',newline='').read()
n=len(re.findall(r'(?m)^<<<<<<< ',s))
s=re.sub(r'(?ms)^<<<<<<< [^\n]*\n(.*?)(?:^\|\|\|\|\|\|\| [^\n]*\n.*?)?^=======\r?\n(.*?)^>>>>>>> [^\n]*\n',lambda m:m[1]+('' if not m[1].strip() or m[1].endswith('\n\n') or m[2].startswith(('- ','\n','  ')) else '\n')+m[2],s)
open(p,'w',encoding='utf-8',newline='').write(s); print('hunks',n)
