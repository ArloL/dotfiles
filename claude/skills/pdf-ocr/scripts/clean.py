import sys, re, subprocess, unicodedata
W = set(w.strip().lower() for w in open("/usr/share/dict/words"))
def ok(w):
    w = w.lower()
    if w in W: return True
    for suf, rep in (("ies","y"),("ied","y"),("es",""),("s",""),("ed",""),("ed","e"),("ing",""),("ing","e"),("ly",""),("al",""),("ation","e"),("er",""),("ers",""),("ment",""),("ments",""),("ness",""),("ity","e"),("ive","e"),("ions",""),("ion","e")):
        if w.endswith(suf) and w[:-len(suf)]+rep in W: return True
    return False
LIG = {"ﬀ":"ff","ﬁ":"fi","ﬂ":"fl","ﬃ":"ffi","ﬄ":"ffl","­":""}
WM = re.compile(r"(?i)(downloaded from .*(sagepub|on [A-Z][a-z]+ \d)|^.*\bdownloaded from\b.*$|this content downloaded from|all use subject to|^\s*by guest on\b|at UNIV OF .* on .* \d{4})")
def dehyph(text):
    def j(m):
        a, b = m.group(1), m.group(2)
        joined = a + b
        if ok(joined) or not ok(a) or not ok(b): return joined + "\n"
        return a + "-" + b + "\n"
    return re.sub(r"([A-Za-z]+)-\n\s*([a-z]+)[ \t]?", j, text)
def extract(pdf):
    raw = subprocess.run(["pdftotext", "-enc", "UTF-8", pdf, "-"], capture_output=True, text=True, check=True).stdout
    pages = raw.split("\f")
    if pages and not pages[-1].strip(): pages = pages[:-1]
    out = []
    for i, p in enumerate(pages, 1):
        p = "".join(LIG.get(c, c) for c in p)
        lines = [l for l in p.split("\n") if not WM.search(l)]
        p = dehyph("\n".join(lines))
        p = re.sub(r"\n{3,}", "\n\n", p).strip()
        out.append(f"<!-- PDF page {i} -->\n\n{p}\n")
    return "\n".join(out)
if __name__ == "__main__":
    sys.stdout.write(extract(sys.argv[1]))
