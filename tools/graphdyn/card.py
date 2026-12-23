import subprocess, sys
c = subprocess.run([sys.executable, "scripts/generate_language_scorecard.py"], capture_output=True, text=True, check=True).stdout.strip("\n")
b, e = "<!-- BEGIN GENERATED: language-scorecard -->", "<!-- END GENERATED: language-scorecard -->"
if b in c:
    c = c.split(b)[1].split(e)[0].strip("\n")
d = open("docs/architecture.md").read()
i, j = d.index(b) + len(b), d.index(e)
old = d[i:j]
lead, tail = old[: len(old) - len(old.lstrip("\n"))], old[len(old.rstrip("\n")) :]
open("docs/architecture.md", "w").write(d[:i] + lead + c + tail + d[j:])
