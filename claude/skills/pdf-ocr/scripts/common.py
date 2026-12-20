import os, re, subprocess
HERE = os.path.dirname(os.path.abspath(__file__))
W = os.path.abspath(os.environ["OCR_WORK"])
def stem(f): return os.path.splitext(os.path.basename(f))[0]
def pages(md):
    """[(page, source, body)] from the <!-- PDF page N (source) --> markers"""
    p = re.split(r"<!-- PDF page (\d+) \(([^)]*)\) -->", open(md, encoding="utf-8").read())
    return [(int(p[i]), p[i+1], p[i+2]) for i in range(1, len(p), 3)]
def image(pdf, pg):
    img = f"{W}/img/{stem(pdf)}.p{pg}.png"; os.makedirs(f"{W}/img", exist_ok=True)
    if not os.path.exists(img):
        subprocess.run(["uv","run","--quiet","--with","pymupdf","python","-I",f"{HERE}/render.py",pdf,str(pg),img], check=True, stdout=subprocess.DEVNULL)
    return img
def prompt(brief, out, **values):
    os.makedirs(f"{W}/zoom", exist_ok=True)
    values = {"RENDER": f"{HERE}/render.py", "ZOOMDIR": f"{W}/zoom", **values}
    t = open(f"{HERE}/../briefs/{brief}.md", encoding="utf-8").read()
    t = re.sub("|".join(values), lambda m: values[m[0]], t)
    open(out, "w", encoding="utf-8").write(t)
    print(out)
