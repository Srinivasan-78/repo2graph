import subprocess,sys
g=subprocess.run([sys.executable,'scripts/generate_language_scorecard.py'],capture_output=True,text=True,check=True).stdout.strip()
p='docs/architecture.md'; s=open(p,encoding='utf-8',newline='').read()
b,e="<!-- BEGIN GENERATED: language-scorecard -->","<!-- END GENERATED: language-scorecard -->"
h,r=s.split(b,1); m,t=r.split(e,1)
lead=m[:len(m)-len(m.lstrip())]; tail=m[len(m.rstrip()):]
assert '<<<<<<<' not in h+t
open(p,'w',encoding='utf-8',newline='').write(h+b+lead+g+tail+e+t)
