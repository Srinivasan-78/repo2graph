import repo2graph.security as S
t='@Column({ default: "aB3xK9mQ2vL8pRt5Zn" })\npassword: string;\n'
for m in S._ANNOTATION_RE.finditer(t):
    print(m.groupdict(), S._context_names(m["decl"]), S._DEFAULT_ARGUMENT_RE.search(m["args"]))
print(S._annotation_spans(t,S._fold(t)))
t='token = os.getenv("TOKEN") or "my-app-config-v2"\n'
w=S._keyword_windows(t)
print(S.scan_content_secrets(t,"a.py"), S._context_spans(t), S._syntax_spans(t,S._fold(t)), S._header_and_env_spans(t,S._keyword_windows(t,S._LOOSE_HINT_RE)))
