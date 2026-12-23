import pickle, random, re, string
from repo2graph.security import redact_content
FORMS = {
 "ruby": ('config.password "@"\n', "a.rb"), "lua": ('client:set_password "@"\n', "a.lua"),
 "two-arg": ('set_password "admin" "@"\n', "a.rb"), "ps": ('Set-ApiKey -Value "@"\n', "a.ps1"),
 "pair": ('mapOf("password" to "@")\n', "a.kt"), "pair-split": ('mapOf("password" to\n "@")\n', "a.kt"),
 "pair-split2": ('mapOf("password"\n    to "@")\n', "a.kt"),
}
CAMEL = re.compile(r"[a-z]{2,}(?:[A-Z][a-z]+)+V?\d{1,2}")
def general(rng, n):
    while True:
        s = "".join(rng.choices(string.ascii_letters + string.digits, k=n))
        if re.search("[a-z]", s) and re.search("[A-Z]", s) and re.search(r"\d", s): return s
def camel(rng, n):
    while True:
        s = "".join(rng.choices(string.ascii_letters, k=n - 1)) + rng.choice(string.digits)
        if CAMEL.fullmatch(s): return s
for dist in (general, camel):
    for n in (12, 16, 24, 32):
        rng = random.Random(1000 + n)
        vals = [dist(rng, n) for _ in range(2000)]
        row = []
        for name, (t, p) in FORMS.items():
            leak = sum(v in redact_content(t.replace("@", v), path=p)[0] for v in vals)
            row.append(f"{name}={100*leak/2000:.2f}%")
        print(dist.__name__, n, " ".join(row), flush=True)
ids = pickle.load(open("idents.pkl", "rb"))
for name, (t, p) in FORMS.items():
    red = [v for v in ids if v not in redact_content(t.replace("@", v), path=p)[0]]
    print("FP", name, len(red), "/", len(ids), red[:40] if name == "pair" else "")
