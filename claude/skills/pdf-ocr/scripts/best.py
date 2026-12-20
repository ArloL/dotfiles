# usage: best.py file.pdf > file.md   (per page, the cleanest of four text-layer extractors)
import sys, re, subprocess
sys.path.insert(0, sys.argv[0].rsplit("/",1)[0])
from clean import ok, LIG, WM
CIDX = {177:"–",178:"—",179:"“",180:"”",181:"‘",182:"’"}
def cid(m):
    n = int(m.group(1))
    return CIDX.get(n) or (chr(n+29) if 32 <= n+29 <= 126 else m.group(0))
def dehyph(t):
    def j(m):
        a, b = m.group(1), m.group(2)
        if ok(a+b) or not ok(a) or not ok(b): return a+b+"\n"
        return a+"-"+b+"\n"
    return re.sub(r"([A-Za-z]+)-\n\s*([a-z]+)[ \t]?", j, t)
def clean(p):
    p = re.sub(r"\(cid:(\d+)\)", cid, p)
    p = "".join(LIG.get(c, c) for c in p)
    p = "\n".join(l.rstrip() for l in p.split("\n") if not WM.search(l))
    p = dehyph(p)
    return re.sub(r"\n{3,}", "\n\n", p).strip()
def toks(p): return re.findall(r"[A-Za-z]{3,}", p)
def bad(p):
    t = toks(p); return (sum(not ok(w) for w in t) / len(t)) if t else 1.0
def ext_pypdf(f):
    import pypdf; return [p.extract_text() or "" for p in pypdf.PdfReader(f).pages]
def ext_pdfminer(f):
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTTextContainer
    return ["".join(e.get_text() for e in pg if isinstance(e, LTTextContainer)) for pg in extract_pages(f)]
def ext_pdftotext(f):
    r = subprocess.run(["pdftotext","-enc","UTF-8",f,"-"],capture_output=True,text=True,check=True).stdout.split("\f")
    return r[:-1] if r and not r[-1].strip() else r
def ext_pymupdf(f):
    import pymupdf; return [p.get_text() for p in pymupdf.open(f)]
EXT = {"pypdf":ext_pypdf,"pdfminer":ext_pdfminer,"pdftotext":ext_pdftotext,"pymupdf":ext_pymupdf}
def run(f):
    res = {}
    for k, fn in EXT.items():
        try: res[k] = [clean(p) for p in fn(f)]
        except Exception as e: print(f"{k} failed: {e}", file=sys.stderr)
    n = max(len(v) for v in res.values())
    out, pick = [], {}
    for i in range(n):
        cands = {k: v[i] for k, v in res.items() if i < len(v)}
        mx = max(len(toks(p)) for p in cands.values())
        ok_c = {k: p for k, p in cands.items() if len(toks(p)) >= 0.9*mx} or cands
        best = min(bad(p) for p in ok_c.values())
        near = {k: p for k, p in ok_c.items() if bad(p) <= best + 0.005}
        k = min(near, key=lambda k: (near[k].count("\n"), list(EXT).index(k)))
        pick[k] = pick.get(k, 0) + 1
        out.append(f"<!-- PDF page {i+1} ({k}) -->\n\n{ok_c[k] if k in ok_c else cands[k]}\n")
    return "\n".join(out), pick
if __name__ == "__main__":
    text, pick = run(sys.argv[1])
    sys.stdout.write(text); print(pick, file=sys.stderr)
