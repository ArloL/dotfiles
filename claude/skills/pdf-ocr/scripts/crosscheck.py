# usage: crosscheck.py file.md ...   (after ocr.sh; compares pages that kept their text layer with the Vision runs)
# Words that most runs read differently -> $OCR_WORK/final/<base>.suspects.json, for mkjob.py.
# Pages with text only Vision sees (figures, dropped lines) -> $OCR_WORK/triage/crosscheck.json, for mkpages.py retranscribe.
import sys, os, json, difflib, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
from assemble import DPIS, load, dehyph_tokens, core
from clean import ok
SAME = str.maketrans({"“":'"',"”":'"',"‘":"'","’":"'","—":"-","–":"-","−":"-","•":"","·":""})
def norm(w): return w.translate(SAME)
def segments(run): # reading order between paragraphs is unreliable, so each is matched on its own
    return [dehyph_tokens(p["t"].split()) for p in run.get("paragraphs", [])] or [l[0].split() for l in run.get("lines", [])]
def window(words, seg): # short segments (table cells) would match common words anywhere: find their spot first
    if len(seg) > 12: return 0, len(words)
    size = len(seg) + 2; want = set(seg)
    best = max(range(max(1, len(words)-size+1)), key=lambda i: (len(want & set(words[i:i+size])), words[i] == seg[0]))
    return best, best + size
def noise(words, i, alt): # Vision's own slips, not the text layer's
    w, a, b = words[i], core(words[i]), core(alt)
    if not w or not alt: return True
    if a.isalpha() and b.isalpha() and ok(a) and not ok(b): return True
    if re.sub(r"\W", "", w) == re.sub(r"\W", "", alt): return len(w) < 2 or w[-1] == alt[-1] or w[-1].isalnum()
    if re.fullmatch(re.escape(re.sub(r"\d+$", "", w)) + r"\W?", alt) and not w[0].isdigit(): return True  # footnote mark
    near = "".join(words[max(0, i-2):i+3])
    return " " not in alt and len(alt) > len(w) and alt in near and ok(a)  # only the space is missing
flags = []
os.makedirs(f"{W}/final", exist_ok=True); os.makedirs(f"{W}/triage", exist_ok=True)
for md in map(os.path.abspath, sys.argv[1:]):
    b = stem(md); runs = [load(f"{W}/doc/{b}.{d}.jsonl") for d in DPIS] + [load(f"{W}/ocr/{b}.jsonl")]
    out = f"{W}/final/{b}.suspects.json"; todo = {pg: body for pg, src, body in pages(md) if "Vision" not in src and "LLM" not in src}
    sus = [s for s in json.load(open(out)) if s["page"] not in todo] if os.path.exists(out) else []
    new = checked = 0
    for pg, body in todo.items():
        toks = body.split(); words = [norm(w) for w in toks]; votes = [collections.Counter() for _ in toks]; extra = collections.Counter()
        seen = [r[pg] for r in runs if pg in r]
        if not seen: continue
        checked += 1
        for run in seen:
            for seg in segments(run):
                seg = [norm(w) for w in seg]
                if not seg: continue
                lo, hi = window(words, seg)
                ops = [(tag, lo+i1, lo+i2, j1, j2) for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, words[lo:hi], seg, autojunk=False).get_opcodes()]
                same = sum(j2-j1 for tag, _, _, j1, j2 in ops if tag == "equal")
                if len(seg) >= 4 and same < len(seg) / 2: extra[" ".join(seg[:8])] += len(seg); continue
                if same < 2: continue
                for n, (tag, i1, i2, j1, j2) in enumerate(ops):
                    if tag == "equal":
                        for i in range(i1, i2): votes[i][words[i]] += 1
                        continue
                    if tag != "replace": continue
                    if n == len(ops)-1: i2 = min(i2, i1+j2-j1)   # the segment ends here, the page goes on
                    elif n == 0: i1 = max(i1, i2-(j2-j1))
                    if i2-i1 <= 3 and j2-j1 <= 3:
                        for i in range(i1, i2): votes[i][" ".join(seg[j1:j2])] += 1
        count = collections.Counter()
        for i, w in enumerate(toks):
            count[w] += 1
            if not votes[i]: continue
            total, own = sum(votes[i].values()), votes[i][words[i]]
            if total < 3 or own >= total / 2: continue
            best = next(x for x, _ in votes[i].most_common() if x != words[i])
            if noise(words, i, best): continue
            sus.append({"page": pg, "token": w, "occurrence": count[w], "ocr": best,
                        "context": " ".join(toks[max(0, i-6):i]) + " [[" + w + "]] " + " ".join(toks[i+1:i+7])}); new += 1
        if sum(extra.values()) >= 10 * len(seen):
            flags.append({"file": md, "page": pg, "problem": "Vision sees text the text layer lacks or scrambles, e.g. " + "; ".join(k for k, _ in extra.most_common(3))})
    json.dump(sorted(sus, key=lambda s: s["page"]), open(out, "w"), indent=0)
    print(b, checked, "of", len(todo), "text-layer pages checked,", new, "suspects")
json.dump(flags, open(f"{W}/triage/crosscheck.json", "w"), indent=1)
print(f"{W}/triage/crosscheck.json", len(flags), "pages", *(f"{stem(f['file'])}:{f['page']}" for f in flags))
