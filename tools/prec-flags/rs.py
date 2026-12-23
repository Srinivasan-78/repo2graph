"""Classify reason strings; per-reason fire / only / hit. rs.py DIR [names...]"""
import json, re, sys
from collections import Counter, defaultdict
from pathlib import Path

PAT = {  # key: (regex, repo-wide?)
 "max_hops": r"the reverse walk still had",
 "registered": r"are registered with a framework",
 "url_routes": r"reached route handler",
 "go_uncalled": r"Go function\(s\) reached have no callers",
 "shadowed_builtin": r"skipped as calls to a shadowed builtin",
 "module_holds": r"hold an edited function in a module-level value",
 "conftest_hook": r"reached conftest code that is not a fixture",
 "conftest_noconsumers": r"but no fixture consumers could be identified",
 "conftest_unconsumed": r"but unconsumed fixture",
 "conftest_untracked": r"rebuild with `--framework-edges`",
 "custom_js_match": r"sets its own jest/vitest test patterns",
 "jsconf_bare": r"a jest module path or vite alias is configured",
 "setup_files_unsure": r"setup files named by",
 "setup_loads": r"loads changed code for every test it runs",
 "patterns_unread": r"that could not be applied",
 "protocol": r"edited protocol method",
 "unused_value": r"no user was found for the changed package-level",
 "unreferenced": r"used by name rather than called",
 "pytest_plugins": r"`pytest_plugins` in",
 "unindexed": r"not indexed code",
 "build_cut": r"own build was cut",
 "pruned": r"were pruned by",
 "inline_test": r"live inside source files",
 "removed_defs": r"deleted definition\(s\)",
 "deleted_files": r"deleted file\(s\) whose",
 "ruby": r"Ruby file\(s\) changed",
 "surefire": r"Surefire", "spring": r"Spring bean", "c_global": r"file-scope code changed",
 "excluded": r"index was built without", "karma": r"karma loads", "load_tests": r"`load_tests`",
 "rust_macro": r"proptest", "bats": r"bats tests", "alias": r"alias",
}
def keys(reason):
    k = [n for n, p in PAT.items() if re.search(p, reason)]
    if "jsconf_bare" in k and "alias" in k: k.remove("alias")
    return k or (["OTHER:" + reason[:100]] if reason else [])

if __name__ == "__main__":
    d = Path(sys.argv[1])
    names = sys.argv[2:] or [p.stem for p in sorted(d.glob("*.json"))]
    for n in names:
        rows = json.loads((d / f"{n}.json").read_text())
        fire, only, hit, onlyhit = Counter(), Counter(), Counter(), Counter()
        for r in rows:
            miss = bool(set(r["truth"]) - set(r["sel"]))
            ks = keys(r["reason"])
            for k in ks:
                fire[k] += 1; hit[k] += miss
                if len(ks) == 1: only[k] += 1; onlyhit[k] += miss
        flagged = sum(r["trunc"] for r in rows); N = len(rows)
        print(f"== {n}: n={N} flagged {flagged} ({flagged/N:.0%}); true misses flagged {sum(bool(set(r['truth'])-set(r['sel'])) and r['trunc'] for r in rows)}, silent {sum(bool(set(r['truth'])-set(r['sel'])) and not r['trunc'] for r in rows)}")
        for k, v in fire.most_common():
            print(f"   {k:22} fire {v:4} only {only[k]:4} hit {hit[k]:4} ({hit[k]/v:.0%}) only-with-miss {onlyhit[k]}")
