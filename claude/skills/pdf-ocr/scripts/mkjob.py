# usage: mkjob.py file.md job first last
# Suspect words of those pages (from build.py or crosscheck.py) -> $OCR_WORK/jobs/<job>.json and .prompt; the agent writes fixes/<job>.json.
import sys, json, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
md, job, first, last = os.path.abspath(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
b, pdf = stem(md), md[:-3] + ".pdf"
sus = [s for s in json.load(open(f"{W}/final/{b}.suspects.json")) if first <= s["page"] <= last]
done = {pg for pg, src, _ in pages(md) if "LLM" in src}; sus = [s for s in sus if s["page"] not in done]
for d in ("jobs", "fixes"): os.makedirs(f"{W}/{d}", exist_ok=True)
items = [{"page": pg, "image": image(pdf, pg), "suspects": [{k: s[k] for k in ("token", "occurrence", "ocr", "context") if k in s} for s in sus if s["page"] == pg]}
         for pg in sorted({s["page"] for s in sus})]
json.dump({"base": b, "pdf": pdf, "pages": items}, open(f"{W}/jobs/{job}.json", "w"), indent=1)
prompt("suspects", f"{W}/jobs/{job}.prompt", JOBFILE=f"{W}/jobs/{job}.json", OUTFILE=f"{W}/fixes/{job}.json")
print(len(items), "pages", len(sus), "suspects")
