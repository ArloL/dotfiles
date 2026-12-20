# usage: apply.py final.md job.json fixes.json [job2.json fixes2.json ...]
# Places each fix at the token whose surrounding words best match the suspect's recorded context.
import sys, re, json, difflib, collections
md = sys.argv[1]; t = open(md, encoding="utf-8").read()
fixes = collections.defaultdict(list)
for jf, ff in zip(sys.argv[2::2], sys.argv[3::2]):
    ctx = {(p["page"], s["token"], s["occurrence"]): s["context"] for p in json.load(open(jf))["pages"] for s in p["suspects"]}
    for x in json.load(open(ff)):
        if "replace_page" in x: fixes[int(x["page"])].append(("PAGE", x["replace_page"], None, 0)); continue
        if x.get("fix") is None or x["fix"] == x["token"]: continue
        c = ctx.get((int(x["page"]), x["token"], int(x["occurrence"])))
        fixes[int(x["page"])].append((x["token"], x["fix"], c, int(x.get("occurrence", 1))))
parts = re.split(r"(<!-- PDF page (\d+) \([^)]*\) -->)", t)
applied = missed = pages = 0
out = [parts[0]]
for i in range(1, len(parts), 3):
    marker, pg, body = parts[i], int(parts[i+1]), parts[i+2]
    fx = fixes.get(pg, [])
    whole = [f for f in fx if f[0] == "PAGE"]
    if whole:
        body = "\n\n" + whole[-1][1].strip() + "\n\n"; pages += 1
        marker = re.sub(r"\(([^)]*?)(, page re-transcribed by LLM vision)?\) -->", r"(\1, page re-transcribed by LLM vision) -->", marker)
        out += [marker, body]; continue
    pieces = re.split(r"(\s+)", body)
    idx = [k for k, w in enumerate(pieces) if w and not w.isspace()]
    words = [pieces[k] for k in idx]
    used = set()
    for tok, fix, c, occ in fx:
        cands = [n for n, w in enumerate(words) if w == tok and n not in used]
        if not cands: missed += 1; continue
        if c:
            before, after = c.split("[[" + tok + "]]")[0].split(), c.split("[[" + tok + "]]")[-1].split()
            def score(n):
                b = words[max(0, n-len(before)):n]; a = words[n+1:n+1+len(after)]
                return difflib.SequenceMatcher(None, b, before).ratio() + difflib.SequenceMatcher(None, a, after).ratio()
            n = max(cands, key=score)
        else: n = ([n for n, w in enumerate(words) if w == tok][occ-1:occ] or cands[:1])[0]
        if n in used: missed += 1; continue
        pieces[idx[n]] = fix; used.add(n); applied += 1
    out += [marker, "".join(pieces)]
open(md, "w", encoding="utf-8").write("".join(out))
print(md.split("/")[-1], "applied", applied, "missed", missed, "pages replaced", pages)
