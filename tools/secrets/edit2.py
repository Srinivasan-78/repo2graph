p='repo2graph/security.py'
s=open(p).read()
def sub(old,new,count=1):
    global s
    assert s.count(old)==count,(old,s.count(old))
    s=s.replace(old,new)

# --- camelCase labels
i=s.index('_CAMEL_LABEL_RE = re.compile(')
j=s.index('\n',i)+1
line=s[i:j]
s=s[:j]+'''#: The commonest letter pairs of English words and identifiers, to tell words from noise.
_WORD_BIGRAMS = frozenset(
    "th he in er an re on at en nd ti es or te of ed is it al ar st to nt ng se ha as ou io le "
    "ve co me de hi ri ro ic ne ea ra ce li ch ll be ma si om ur ca el ta la ns di fo ho pe ec "
    "pr no ct us ac ot il tr ly nc et ut ss so rs un lo wa ge ie wh ee wi em ad ol rt po we na "
    "ul ni ts mo ow pa im mi ai sh ir su id os iv ia am fi ci vi pl ig ck ey tp pt ue ui ld ty "
    "ry mp ex ab ap od sp do bu ov ep oc ef ff ag ub db ms tx".split()
)


def _camel_label(value: str) -> bool:
    """`accessTokenV2`: words run together, ending in a number. A random value of the
    same shape (`xlTrKqrXzWdIz5`) is mostly letter pairs that no word holds."""
    if not _CAMEL_LABEL_RE.fullmatch(value):
        return False
    words = re.findall(r"[A-Z]?[a-z]+", re.sub(r"V?\\d+$", "", value))
    pairs = [w[k : k + 2].lower() for w in words for k in range(len(w) - 1)]
    return sum(pair in _WORD_BIGRAMS for pair in pairs) >= 0.6 * len(pairs)

'''+s[j:]
n=s.count('_CAMEL_LABEL_RE.fullmatch(')
s=s.replace('_CAMEL_LABEL_RE.fullmatch(m.group("value"))','_camel_label(m.group("value"))')
s=s.replace('_CAMEL_LABEL_RE.fullmatch(value)\n            or','_camel_label(value)\n            or')
import re
# every use outside the helper
head,sep,tail=s.partition('def _camel_label(value: str) -> bool:')
body,sep2,rest=tail.partition('return sum(pair in _WORD_BIGRAMS')
head=head.replace('_CAMEL_LABEL_RE.fullmatch(','_camel_label(')
rest=rest.replace('_CAMEL_LABEL_RE.fullmatch(','_camel_label(')
s=head+sep+body+sep2+rest

# --- pairs split over lines
sub('''(?P=kq)(?:[ \\t]+to[ \\t]+|[ \\t]*[-=]>[ \\t]*)""" + _LIT''','''(?P=kq)(?:\\s{1,40}to\\s{1,40}|[ \\t]*[-=]>\\s{0,40})""" + _LIT''')
sub('''[ \\t]+to[ \\t]+""" + _LIT''','''[ \\t]+to\\s{1,40}""" + _LIT''')
sub('''    (("->", "=>", " to ", "\\tto "), _PAIR_RE),''','''    (("->", "=>", " to", "\\tto", "\\nto"), _PAIR_RE),''')
sub('''    ((" to ",), _BARE_PAIR_RE),''','''    ((" to",), _BARE_PAIR_RE),''')
open(p,'w').write(s)
