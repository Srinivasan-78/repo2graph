import repo2graph.security as S
for p,t in [("a.go",'secretName := "db-credentials-v2"'),("a.go",'token := tokens[i+1]'),("a.java",'LicenseKey = LicenseAccessorTests.WellFormedKey,'),("a.php","'password' => ['SQLCMDPASSWORD' => $c['password']],")]:
    for name in ["ASSIGNMENT_RE","UNQUOTED_SECRET_RE"]:
        for m in getattr(S,name).finditer(t):
            print(name,m.groupdict())
    for f in ["_context_spans","_yaml_spans","_tuple_spans","_hcl_spans","_syntax_spans"]:
        fn=getattr(S,f)
        r=fn(t,S._keyword_windows(t)) if f=="_yaml_spans" else fn(t,S._fold(t)) if f=="_syntax_spans" else fn(t)
        if r: print(f,r)
    print(S.scan_content_secrets(t,p))
