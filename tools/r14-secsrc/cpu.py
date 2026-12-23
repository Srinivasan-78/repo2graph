import sys,time,signal
sys.path.insert(0,"/home/user/wt/rev-sec")
import repo2graph.security as s
units={
 "pair":'"password" to ', "pair2":'"a" -> ', "pair_ws":'"password"'+' '*40,
 "parenless":'password ', "parenless2":'a.b.c.d.set_password "x", ', "parenless_nl":'password "abcdefgh"\n', "parenless_ws":'password'+' '*200,
 "compare":'password -eq ', "compare2":'password.'*3+'}) shouldBe ', "shell":'[ "$PASSWORD" = ', "shell2":'test $x ', "rev":'[ "abcdefgh" = ',
 "assert":'assert_equal "abcdefgh", ', "case":'case x when ', "casenl":'case password\n', "barepair":'(password to ', "barepair_nl":'\n  ',
 "ann":'@A(', "ann2":'@Value("abcdefgh")\n', "ann3":'@a()\n@b()\n', "ann4":'#[x(y)] ', "ann_ws":'@a() '+' '*50, "commander":'.option("--password", "d", ',
 "default":'default ', "default2":'password default(', "default_sql":'password text default \'abcdefgh\' ', "defaulted_long":'x default: "abcdefgh" ',
 "body":'"abcdefgh"\n', "body_head":'def password\n"Abcdef12"\n', "getter":'def password(', "getter2":'password() : ', "getter3":'val password: ',
 "heredoc":'password = @"\n', "heredoc2":'password: <<~S\n', "extra":'aes_key: ', "extra_call":'set_passphrase( ', "one_def":'def password; ',
 "fill":'fill_in "password" ', "pos":'bcrypt.hash(', "pos2":'set_password((', "posfill":'.fill(', "cmd":'vault kv put \\\n', "cmdcfg":'config set --a ',
 "deco":'r#"', "deco2":'N\'', "deco3":'%(', "deco4":'"""a', "deco5":'password = r#"Abcdefgh12"# ', "uuid":'password == "3f2b9c1e-7a4d-4e8b-9c2a-1d5e6f7a8b9c" ',
 "starstar":'password.', "ws_to":'"k" to'+' '*39+'\n', "esc":'\\"password\\": ', "annot_args":'@Value(' + ')'*10, "name_":'password_', "br":'password(', "brace":'{ "password": [',
}
def cpu(t,path):
    best=9e9
    for _ in range(1):
        a=time.process_time(); s.redact_content(t,path=path); best=min(best,time.process_time()-a)
    return best
class TO(Exception): pass
def h(*a): raise TO()
signal.signal(signal.SIGALRM,h)
bad=[]
for k,u in units.items():
    for path in ("a.py","a.kt"):
        n=16000//len(u)*3
        try:
            signal.alarm(60); a=cpu(u*n,path); b=cpu(u*n*4,path); signal.alarm(0)
        except TO: print(k,path,"TIMEOUT",n); break
        r=b/max(a,1e-3)
        if (r>7 and b>0.5) or b>5: print(k,path,f"{len(u*n)} {a:.2f}s -> {b:.2f}s x{r:.1f}", flush=True)
print("done",len(units))
