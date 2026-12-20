# usage: build.py file.md [scan|imagepages]
# Merges the OCR runs into file.md's pages; writes $OCR_WORK/final/<base>.md and <base>.suspects.json, leaves file.md alone.
import sys, re, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from assemble import *
S = os.environ["OCR_WORK"]
md = sys.argv[1]; pdf = md[:-3] + ".pdf"
b = os.path.splitext(os.path.basename(pdf))[0]
os.makedirs(f"{S}/final", exist_ok=True)
mode = sys.argv[2] if len(sys.argv) > 2 else "scan"   # scan | imagepages
docs = {d: load(f"{S}/doc/{b}.{d}.jsonl") for d in DPIS}
lines = load(f"{S}/ocr/{b}.jsonl")
src = open(md, encoding="utf-8").read()
fm_end = src.index("\n---\n", 4) + 5 if src.startswith("---\n") else 0
cur = re.split(r"<!-- PDF page (\d+)[^>]*-->\n?", src[fm_end:])
curp = {int(cur[i]): (cur[i+1].strip(), re.search(r"<!-- PDF page %s \(([^)]*)\)" % cur[i], src[fm_end:])) for i in range(1, len(cur), 2)}
import subprocess
n = int(subprocess.run(["uv","run","--quiet","--with","pymupdf","python","-I","-c","import pymupdf,sys;print(len(pymupdf.open(sys.argv[1])))",pdf],capture_output=True,text=True,check=True).stdout)
suspects = []
out, stats = [], {"ocr": 0, "kept": 0, "disputed": 0, "tokens": 0}
for pg in range(1, n+1):
    old, m = curp.get(pg, ("", None)); oldsrc = m[1] if m else "text layer"
    new, dis, ntok = page_text({d: docs[d][pg] for d in DPIS if pg in docs[d]}, [lines.get(pg)])
    oldt = len(re.findall(r"[A-Za-z]{3,}", old)); newt = len(re.findall(r"[A-Za-z]{3,}", new or ""))
    if mode == "scan":
        use = new is not None and newt >= 0.7*oldt and garble(new) <= garble(old) + 0.015
    else:
        use = new is not None and newt >= max(30, 2*oldt)
    if use:
        out.append(f"<!-- PDF page {pg} (Vision OCR) -->\n\n{new}\n"); stats["ocr"] += 1; stats["disputed"] += dis; stats["tokens"] += ntok
        import assemble
        toks = new.split(); seen = {}
        for i, w in enumerate(toks):
            c = core(w); seen[w] = seen.get(w, 0) + 1
            if c and (c in assemble.WEAK or (re.search(r"[A-Za-z]", c) and not wok(w))):
                suspects.append({"page": pg, "token": w, "occurrence": seen[w], "context": " ".join(toks[max(0,i-6):i]) + " [[" + w + "]] " + " ".join(toks[i+1:i+7])})
    else:
        out.append(f"<!-- PDF page {pg} ({oldsrc}) -->\n\n{old}\n"); stats["kept"] += 1
body = "\n".join(out)
open(f"{S}/final/{b}.md", "w", encoding="utf-8").write((src[:fm_end] + "\n" if fm_end else "") + body)
json.dump(suspects, open(f"{S}/final/{b}.suspects.json","w"), indent=0)
stats["suspects"] = len(suspects)
print(b, stats, f"garble {garble(src[fm_end:])*100:.1f}% -> {garble(body)*100:.1f}%")
