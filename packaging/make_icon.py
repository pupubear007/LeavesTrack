"""Draws the LeavesTrack app icon (1024 px PNG): a leaf in a Petri dish with a lesion growing from the plug, on a
dark-green rounded square. Usage: python make_icon.py icon_1024.png"""
import math, sys
from PIL import Image, ImageDraw, ImageFilter

S = 1024
out = sys.argv[1] if len(sys.argv) > 1 else 'icon_1024.png'
im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
pad, r = 92, 190
sh = Image.new('RGBA', (S, S), (0, 0, 0, 0))
ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 18, S - pad, S - pad + 18], r, fill=(0, 0, 0, 90))
im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(22)))
d.rounded_rectangle([pad, pad, S - pad, S - pad], r, fill=(31, 74, 55, 255))
c = S // 2
# Petri dish: glass rim + filter paper
d.ellipse([c - 330, c - 330, c + 330, c + 330], fill=(214, 226, 222, 255))
d.ellipse([c - 312, c - 312, c + 312, c + 312], fill=(242, 244, 240, 255))
# leaf (ovate, pointed), tilted
def leaf_poly(cx, cy, L, W, ang):
    pts = []
    for k in range(200):
        t = 2 * math.pi * k / 200
        x = L / 2 * math.cos(t)
        y = W / 2 * math.sin(t) * (1 - 0.28 * math.cos(t))
        if math.cos(t) > 0.9:
            y *= (1 - math.cos(t)) / 0.1
        pts.append((x, y))
    a = math.radians(ang)
    return [(cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)) for x, y in pts]
d.polygon(leaf_poly(c, c, 520, 330, -55), fill=(58, 140, 70, 255))
# midrib and veins
a = math.radians(-55); ux, uy = math.cos(a), math.sin(a)
d.line([(c - ux * 250, c - uy * 250), (c + ux * 250, c + uy * 250)], fill=(150, 200, 120, 255), width=10)
for s in (-0.55, -0.25, 0.05, 0.35):
    bx, by = c + ux * s * 250, c + uy * s * 250
    for side in (-1, 1):
        ex, ey = bx + (ux * 0.5 - side * uy) * 110, by + (uy * 0.5 + side * ux) * 110
        d.line([(bx, by), (ex, ey)], fill=(120, 180, 100, 255), width=6)
# lesion: chlorotic halo, water-soaked ring, necrotic centre, plug
lx, ly = c + ux * 30, c + uy * 30
for rad, col in ((150, (214, 206, 74, 255)), (122, (86, 110, 70, 255)), (92, (150, 104, 58, 255))):
    pts = [(lx + rad * (1 + 0.08 * math.sin(3 * t)) * math.cos(t), ly + rad * (1 + 0.08 * math.sin(3 * t)) * math.sin(t))
           for t in [2 * math.pi * k / 90 for k in range(90)]]
    d.polygon(pts, fill=col)
d.ellipse([lx - 30, ly - 30, lx + 30, ly + 30], fill=(228, 234, 236, 255), outline=(255, 255, 255, 255), width=4)
# measuring outline around the lesion
d.ellipse([lx - 135, ly - 135, lx + 135, ly + 135], outline=(255, 64, 64, 255), width=8)
im.save(out)
print(out)
