# usage: ligatures.py [--fix] file.md ...   -> lists (or repairs) broken ligatures and glyph names:
# split words ("Offi ce"), wrong glyphs ("speci® c", "HoŒman", "di/bullet4 cult"), digit names ("/five.prop")
import sys, re, os, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clean import ok
LIGS = ("fi", "fl", "ff", "ffi", "ffl")
GLYPH = re.compile(r"([A-Za-z]*)(®|¯|Œ|/bullet\d)( ?)([a-z]*)")
DIGITS = {f"/{w}.prop": str(i) for i, w in enumerate("zero one two three four five six seven eight nine".split())}
def word(a, lig, z): return bool(z or a) and (ok(a+lig+z) or (len(a) > 2 and len(z) > 2 and ok(a) and ok(lig+z)))
def repair(t):
    hits = collections.Counter()
    # which ligature a glyph stands for depends on the font: take the one that makes the most dictionary words
    votes = collections.defaultdict(collections.Counter)
    for a, g, sp, z in GLYPH.findall(t):
        for lig in LIGS: votes[g][lig] += word(a, lig, z)
    means = {g: c.most_common(1)[0][0] for g, c in votes.items() if c.most_common(1)[0][1] >= 3}
    def glyph(m):
        a, g, sp, z = m.groups(); lig = means.get(g)
        if not lig: return m[0]
        if word(a, lig, z) or (a and z and not sp): new = a+lig+z
        elif word(a, lig, ""): new = a+lig+sp+z
        else: return m[0]
        hits[m[0]] += 1; return new
    def split(m):
        a, z = m[1], m[2]
        if ok(a+z) and not (ok(a) and ok(z)): hits[m[0]] += 1; return a+z
        return m[0]
    def digit(m): hits[m[0]] += 1; return DIGITS[m[0]]
    t = re.sub("|".join(map(re.escape, DIGITS)), digit, t)
    t = GLYPH.sub(glyph, t)
    return re.sub(r"\b([A-Za-z]*?(?:ffi|ffl|fi|fl|ff)) ([a-z]+)\b", split, t), hits
for f in (a for a in sys.argv[1:] if a != "--fix"):
    new, hits = repair(open(f, encoding="utf-8").read())
    left = collections.Counter(m[0] for m in GLYPH.finditer(new))
    print(f, sum(hits.values()), "repairs", dict(hits.most_common(8)), *(["left:", dict(left.most_common(8))] if left else []))
    if "--fix" in sys.argv and hits: open(f, "w", encoding="utf-8").write(new)
