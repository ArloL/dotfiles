# usage: nonwords.py file.md ...   -> flags pages with non-dictionary words in $OCR_WORK/triage/nonwords.json
# Words used 3+ times across the files count as known. Read the printed list and drop pages that only hold jargon.
import sys, re, json, os, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
D = {w.strip().lower() for f in ("web2", "propernames") for w in open(f"/usr/share/dict/{f}")}
tok = re.compile(r"(?<![\w/@.-])[a-z]{3,}(?![\w@/-])")
todo, freq = [], collections.Counter()
for md in map(os.path.abspath, sys.argv[1:]):
    for pg, src, body in pages(md):
        ws = tok.findall(body); freq.update(ws)
        if "LLM" not in src and "Vision" not in src: todo.append((md, pg, ws))
SUF = (("s",""),("es",""),("ies","y"),("ed",""),("ed","e"),("ing",""),("ing","e"),("ly",""),("er",""),("ers",""),("ation","ate"),("ations","ate"),("ness",""),("ment",""),("ments",""),("al",""),("ity",""),("ize",""),("able",""),("ability",""),("ful",""),("less",""),("ist",""),("ists",""))
PRE = ("un","re","non","pre","post","multi","inter","sub","over","under","mis","de","co","counter","cyber","micro","meta","self","semi","super","anti","intra","out")
def k(w): return w in D or freq[w] >= 3
def stemmed(w): return k(w) or any(w.endswith(s) and len(w)-len(s) >= 3 and k(w[:-len(s)]+r) for s, r in SUF)
def known(w):
    v = re.sub(r"is(e|ed|es|ing|ation|ations)$", r"iz\1", w); v = re.sub(r"our(s|ed)?$", r"or\1", v)  # British spelling
    v = v.replace("ogue", "og").replace("tre", "ter").replace("yse", "yze")
    if stemmed(w) or stemmed(v): return True
    if re.search(r"(.)\1(ed|ing|er)$", w) and k(re.sub(r"(.)\1(ed|ing|er)$", r"\1", w)): return True
    if any(w.startswith(p) and len(w)-len(p) >= 4 and stemmed(w[len(p):]) for p in PRE): return True
    return any(k(w[:i]) and k(w[i:]) for i in range(4, len(w)-3))  # compounds
flags = []
for md, pg, ws in todo:
    bad = [w for w in ws if not known(w)]
    if bad: flags.append({"file": md, "page": pg, "problem": "possible non-words: " + ", ".join(dict.fromkeys(bad))}); print(stem(md), pg, *dict.fromkeys(bad))
os.makedirs(f"{W}/triage", exist_ok=True)
json.dump(flags, open(f"{W}/triage/nonwords.json", "w"), indent=1)
print(f"{W}/triage/nonwords.json", len(flags), "of", len(todo), "pages")
