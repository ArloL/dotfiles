# usage: render.py file.pdf page out.png [x0 y0 x1 y1]   (fractions of the page, default whole page)
import sys, pymupdf
f, pg, out = sys.argv[1], int(sys.argv[2]), sys.argv[3]
box = [float(v) for v in sys.argv[4:8]] if len(sys.argv) >= 8 else [0, 0, 1, 1]
p = pymupdf.open(f)[pg-1]; r = p.rect
clip = pymupdf.Rect(r.x0 + box[0]*r.width, r.y0 + box[1]*r.height, r.x0 + box[2]*r.width, r.y0 + box[3]*r.height)
long_side = max(clip.width, clip.height)
zoom = 1900 / long_side
p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip).save(out)
print(out)
