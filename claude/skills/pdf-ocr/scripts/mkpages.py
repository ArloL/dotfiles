# usage: mkpages.py retranscribe|proofread flags.json ...
#        mkpages.py retranscribe|proofread file.md [page ...]   (default: every page not yet re-transcribed)
# Renders the pages and writes one prompt per 8 pages of a PDF.
# Each prompt $OCR_WORK/jobs/<job>.prompt has a <job>.json beside it for apply.py; agents write fixes/<job>.json.
import sys, json, os, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
kind, args = sys.argv[1], sys.argv[2:]
assert kind in ("retranscribe", "proofread"), kind
want = collections.defaultdict(dict)
if args[0].endswith(".md"):
    md = os.path.abspath(args[0]); want[md] = dict.fromkeys(map(int, args[1:]) if args[1:] else [p[0] for p in pages(md)], "")
else:
    for a in args:
        for x in json.load(open(a)):
            old = want[x["file"]].get(int(x["page"]))
            want[x["file"]][int(x["page"])] = "; ".join(filter(None, (old, x.get("problem"))))
for d in ("jobs", "fixes", "text"): os.makedirs(f"{W}/{d}", exist_ok=True)
total = 0
for md, notes in sorted(want.items()):
    pdf, b = md[:-3] + ".pdf", stem(md)
    text = {pg: body for pg, src, body in pages(md) if "LLM" not in src}
    todo = sorted(set(notes) & set(text)); n = 0; total += len(todo)
    for i in range(0, len(todo), 8):
        while os.path.exists(f"{W}/jobs/{b}.{kind}{n}.json"): n += 1
        job = f"{b}.{kind}{n}"; lines = []
        for pg in todo[i:i+8]:
            tf = f"{W}/text/{job}.p{pg}.txt"; open(tf, "w", encoding="utf-8").write(text[pg])
            lines.append(f"- page {pg}: image {image(pdf, pg)}; current text {tf}" + (f"; triage note: {notes[pg]}" if notes[pg] else ""))
        json.dump({"base": b, "pdf": pdf, "pages": [{"page": pg, "suspects": []} for pg in todo[i:i+8]]}, open(f"{W}/jobs/{job}.json", "w"), indent=1)
        prompt(kind, f"{W}/jobs/{job}.prompt", PDFFILE=pdf, PAGELIST="\n".join(lines), OUTFILE=f"{W}/fixes/{job}.json")
print(total, "pages;", sum(map(len, want.values())) - total, "skipped (already re-transcribed or not in the file)")
