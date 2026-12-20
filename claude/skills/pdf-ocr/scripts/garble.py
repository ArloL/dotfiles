# usage: garble.py file.md ...   (share of non-dictionary words, leftover hyphenation and watermarks)
import sys, re
W = set(w.strip().lower() for w in open("/usr/share/dict/words"))
def ok(w):
    if w in W: return True
    for suf, rep in (("ies","y"),("es",""),("s",""),("ed",""),("ed","e"),("ing",""),("ing","e"),("ly",""),("al",""),("ation","e"),("er",""),("ers","")):
        if w.endswith(suf) and w[:-len(suf)]+rep in W: return True
    return False
for f in sys.argv[1:]:
    t = open(f, encoding="utf-8").read()
    t = re.sub(r"<!-- PDF page[^>]*-->", "", t.split("\n---\n",1)[-1])
    toks = [w.lower() for w in re.findall(r"[A-Za-z]{3,}", t)]
    bad = [w for w in toks if not ok(w)]
    hy = len(re.findall(r"[a-z]-\n[a-z]", t))
    wm = len(re.findall(r"(?i)downloaded from|this content downloaded|all use subject to", t))
    print(f"{100*len(bad)/max(1,len(toks)):5.1f}% bad  hyph={hy:5d} wm={wm:4d} {f}")
