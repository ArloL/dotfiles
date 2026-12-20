import sys, re, json, difflib, collections, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clean import ok, WM
DPIS = [200, 300, 400, 500, 600]
def core(w): return re.sub(r"^[^\w]+|[^\w]+$", "", w)
def wok(w):
    c = core(w)
    return bool(c) and (not re.search(r"[A-Za-z]", c) or ok(c) or ok(c.lower()))
def garble(text):
    t = re.findall(r"[A-Za-z]{3,}", text)
    return sum(not ok(w) for w in t) / len(t) if t else 1.0
def load(path):
    out = {}
    if os.path.exists(path):
        for l in open(path): d = json.loads(l); out[d["page"]] = d
    return out
def valid_table(t):
    rows = t["rows"]; cells = [c for r in rows for c in r]
    return len(rows) >= 2 and max(len(r) for r in rows) >= 2 and cells and sum(bool(c.strip()) for c in cells) / len(cells) >= 0.5
def inside(a, b):  # fraction of box a inside box b
    ax, ay, aw, ah = a; bx, by, bw, bh = b
    ix = max(0, min(ax+aw, bx+bw) - max(ax, bx)); iy = max(0, min(ay+ah, by+bh) - max(ay, by))
    return ix*iy / (aw*ah) if aw*ah else 0
def structure(d):
    """elements in reading order: ('p', text) or ('t', rows)"""
    paras = [p for p in d.get("paragraphs", []) if not WM.search(p["t"])]
    tables = [t for t in d.get("tables", []) if valid_table(t)]
    els, placed = [], set()
    for p in paras:
        hit = next((i for i, t in enumerate(tables) if inside(p["b"], t["b"]) > 0.6), None)
        if hit is None: els.append(["p", p["t"]])
        elif hit not in placed: els.append(["t", tables[hit]["rows"]]); placed.add(hit)
    for i, t in enumerate(tables):
        if i not in placed: els.append(["t", t["rows"]])
    def edge(p):
        x, y, w, h = p["b"]; return len(p["t"].split()) <= 12 and (y + h < 0.075 or y > 0.925)
    pmap = {id(p["t"]): p for p in paras}
    heads = [e for e in els if e[0] == "p" and any(edge(p) and p["b"][1] < 0.5 and p["t"] == e[1] for p in paras)]
    feet = [e for e in els if e[0] == "p" and any(edge(p) and p["b"][1] >= 0.5 and p["t"] == e[1] for p in paras)]
    body = [e for e in els if not any(e is h for h in heads + feet)]
    return [["h", e[1]] for e in heads] + body + [["h", e[1]] for e in feet]
def flat(d):
    return " ".join(p["t"] for p in d.get("paragraphs", []))
def vote(pivot_tokens, others):
    cands = [collections.Counter({w: 1}) for w in pivot_tokens]
    for o in others:
        sm = difflib.SequenceMatcher(None, pivot_tokens, o, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal" or (tag == "replace" and i2-i1 == j2-j1):
                for k in range(i2-i1): cands[i1+k][o[j1+k]] += 1
    out, disputed = [], 0
    global WEAK
    for w, c in zip(pivot_tokens, cands):
        top = c.most_common(); best = top[0][1]
        tied = [x for x, n in top if n == best]
        pick = w if w in tied and (wok(w) or not any(wok(x) for x in tied)) else next((x for x in tied if wok(x)), tied[0])
        if len(top) > 1: disputed += 1
        if c[pick] < 0.6 * sum(c.values()): WEAK.add(core(pick))
        out.append(pick)
    return out, disputed
def dehyph_tokens(ts):
    res = []
    i = 0
    while i < len(ts):
        w = ts[i]
        if i+1 < len(ts) and w.endswith("-") and re.match(r"^[a-z]", ts[i+1]):
            a, b = core(w[:-1]), core(ts[i+1])
            if ok(a+b) or not ok(a) or not ok(b): res.append(w[:-1] + ts[i+1]); i += 2; continue
        m = re.match(r"^(\W*)([A-Za-z]+)-([a-z]+)(\W*)$", w)
        if m and ok(m[2]+m[3]) and not (ok(m[2]) and ok(m[3])): w = m[1]+m[2]+m[3]+m[4]
        if i+1 < len(ts) and re.fullmatch(r"[a-z]+", core(w) or "x") and re.fullmatch(r"[a-z]+", core(ts[i+1]) or "x") \
           and not ok(core(w)) and not ok(core(ts[i+1])) and ok(core(w)+core(ts[i+1])) and w == core(w):
            res.append(w + ts[i+1]); i += 2; continue
        if i+1 < len(ts) and re.fullmatch(r"[A-Za-z]*[a-z]", w) and re.fullmatch(r"[a-z]{3,}\W*", ts[i+1]) \
           and not ok(core(ts[i+1])) and ok((w + core(ts[i+1])).lower()):
            res.append(w + ts[i+1]); i += 2; continue
        res.append(w); i += 1
    return res
def md_table(rows):
    n = max(len(r) for r in rows)
    rows = [[c.replace("|", "\\|").replace("\n", " ").strip() for c in r] + [""]*(n-len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|"*n]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)
WEAK = set()
def page_text(docruns, lineruns):
    WEAK.clear()
    runs = {k: v for k, v in docruns.items() if v.get("paragraphs")}
    if not runs: return None, 0, 0
    piv_dpi = min(runs, key=lambda k: (garble(flat(runs[k])), abs(k-400)))
    els = structure(runs[piv_dpi])
    # flatten pivot tokens with slots
    toks, slots = [], []
    for ei, (kind, val) in enumerate(els):
        if kind in ("p", "h"):
            for ti, w in enumerate(val.split()): toks.append(w); slots.append((ei, None, ti))
        else:
            for ri, r in enumerate(val):
                for ci, c in enumerate(r):
                    for ti, w in enumerate(c.split()): toks.append(w); slots.append((ei, (ri, ci), ti))
    best = garble(flat(runs[piv_dpi]))
    cand = [flat(v) for k, v in runs.items() if k != piv_dpi]
    cand += [" ".join(l[0] for l in v["lines"]) for v in lineruns if v]
    others = [c.split() for c in cand if garble(c) <= best + 0.02]
    voted, disputed = vote(toks, others)
    # write back
    buf = collections.defaultdict(list)
    for (ei, cell, ti), w in zip(slots, voted): buf[(ei, cell)].append(w)
    parts = []
    for ei, (kind, val) in enumerate(els):
        if kind in ("p", "h"):
            parts.append(" ".join(dehyph_tokens(buf[(ei, None)])))
        else:
            rows = [[" ".join(dehyph_tokens(buf[(ei, (ri, ci))])) for ci in range(len(r))] for ri, r in enumerate(val)]
            parts.append(md_table(rows))
    kinds = [k for k, _ in els]
    seq = [[k, txt] for k, txt in zip(kinds, parts) if txt.strip()]
    i = 0
    while i < len(seq):
        k, txt = seq[i]
        if k == "p" and (re.search(r"[A-Za-z]-$", txt) or not re.search(r"[.!?:;\"'”’)\]]$", txt)):
            nxt = seq[i+1][1] if i+1 < len(seq) else ""
            if not re.match(r"[a-z]", nxt):
                for j in range(i+2, min(i+5, len(seq))):
                    if seq[j][0] == "p" and re.match(r"[a-z]", seq[j][1]):
                        seq.insert(i+1, seq.pop(j)); break
        i += 1
    merged = []
    for k, txt in seq:
        if not txt.strip(): continue
        if merged and k == "p" and merged[-1][0] == "p":
            prev = merged[-1][1]
            if re.search(r"[A-Za-z]-$", prev) and re.match(r"[a-z]", txt):
                a = re.search(r"([A-Za-z]+)-$", prev)[1]; b = re.match(r"[a-z]+", txt)[0]
                merged[-1][1] = prev[:-1] + txt if (ok(a+b) or not ok(a) or not ok(b)) else prev + txt
                continue
            if not re.search(r"[.!?:;\"'”’)\]]$", prev) and re.match(r"[a-z]", txt):
                merged[-1][1] = prev + " " + txt; continue
        merged.append([k, txt])
    return "\n\n".join(t for _, t in merged), disputed, len(toks)
