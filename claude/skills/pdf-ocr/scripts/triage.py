# usage: triage.py legibility|typos file.md ...
# Splits the pages into ~200 KB batches with one prompt each; the agents write flags to $OCR_WORK/triage/<kind>/*.json.
# Skips pages already checked by an LLM; typos also skips Vision OCR pages (proofread those against the images).
import sys, os, glob
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
kind, files = sys.argv[1], sys.argv[2:]
assert kind in ("legibility", "typos"), kind
d = f"{W}/triage/{kind}"; os.makedirs(d, exist_ok=True)
for f in glob.glob(f"{d}/*"): os.remove(f)
batches, size = [[]], 0
for md in map(os.path.abspath, files):
    for pg, src, body in pages(md):
        if "LLM" in src or (kind == "typos" and "Vision" in src): continue
        if size > 200000: batches.append([]); size = 0
        batches[-1].append(f"\n=== {md} | page {pg} ===\n{body.strip()}\n"); size += len(body)
for k, b in enumerate(batches):
    if not b: continue
    open(f"{d}/b{k:02d}.txt", "w", encoding="utf-8").write("".join(b))
    prompt(f"triage-{kind}", f"{d}/b{k:02d}.prompt", INFILE=f"{d}/b{k:02d}.txt", OUTFILE=f"{d}/b{k:02d}.json")
print(sum(map(len, batches)), "pages")
