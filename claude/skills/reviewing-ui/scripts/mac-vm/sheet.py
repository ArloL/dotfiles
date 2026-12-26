import sys
from PIL import Image, ImageDraw
d=sys.argv[1]; out=sys.argv[2]; cols=int(sys.argv[3]); ims=[(n,Image.open(f"{d}/{n}.png").convert("RGB")) for n in sys.argv[4:]]
W=max(i.width for _,i in ims)+8; rows=[ims[k:k+cols] for k in range(0,len(ims),cols)]
H=[max(i.height for _,i in r)+22 for r in rows]; s=Image.new("RGB",(W*cols,sum(H)),"white"); g=ImageDraw.Draw(s); y=0
for r,h in zip(rows,H):
    for c,(n,i) in enumerate(r): g.text((c*W+4,y+4),n,fill="red"); s.paste(i,(c*W+4,y+18))
    y+=h
s.save(f"{d}/{out}.png")
