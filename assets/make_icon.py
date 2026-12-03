"""Dessine l'icône de l'application (note de musique blanche sur tuile bleue) sans police ni emoji tiers.
  python assets/make_icon.py   ->  assets/icon.png (1024 px), assets/icon.ico, assets/icon.icns, static/icon.png
Nécessite Pillow (pip install pillow). Les fichiers produits sont versionnés : inutile de relancer pour compiler.
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
S = 4                      # sur-échantillonnage pour lisser les bords
W = 1024 * S
TOP, BOTTOM = (0x7B, 0x8C, 0xFF), (0x44, 0x58, 0xD6)
K = 560 / 24              # le pictogramme occupe ~55 % de la tuile
OFF = (1024 - 24 * K) / 2
STROKE = 2.0


def P(x, y):
    """Coordonnées du pictogramme (grille 24 x 24, comme les icônes du site) -> pixels sur-échantillonnés."""
    return (OFF + x * K) * S, (OFF + y * K) * S


def draw():
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    # Tuile : dégradé diagonal comme le logo du site, coins arrondis
    grad = Image.new("RGB", (W, W))
    gd = ImageDraw.Draw(grad)
    for i in range(2 * W):
        t = i / (2 * W)
        c = tuple(round(TOP[k] + (BOTTOM[k] - TOP[k]) * t) for k in range(3))
        gd.line([(i, 0), (0, i)], fill=c, width=2)
    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, W - 1), radius=230 * S, fill=255)
    img.paste(grad, (0, 0), mask)

    note = Image.new("RGBA", (W, W), (0, 0, 0, 0))  # calque à part : les trous des cercles laissent voir la tuile
    d = ImageDraw.Draw(note)
    # Note de musique : même tracé que le logo de la fiche de présentation
    # (path "M9 18V5l11-2v13", cercles (6,18) et (17,16) de rayon 3, trait arrondi)
    w = STROKE * K * S
    pts = [P(9, 18), P(9, 5), P(20, 3), P(20, 16)]
    d.line(pts, fill="white", width=round(w))
    for x, y in pts:  # extrémités et angles arrondis
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill="white")
    for cx, cy in ((6, 18), (17, 16)):
        x, y = P(cx, cy)
        r = 3 * K * S
        d.ellipse((x - r - w / 2, y - r - w / 2, x + r + w / 2, y + r + w / 2), fill="white")
        d.ellipse((x - r + w / 2, y - r + w / 2, x + r - w / 2, y + r - w / 2), fill=(0, 0, 0, 0))
    img.alpha_composite(note)
    return img.resize((1024, 1024), Image.LANCZOS)


def main():
    icon = draw()
    icon.save(os.path.join(HERE, "icon.png"))
    icon.resize((256, 256), Image.LANCZOS).save(os.path.join(HERE, "..", "static", "icon.png"))
    icon.save(os.path.join(HERE, "icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon.save(os.path.join(HERE, "icon.icns"))
    print("Icônes écrites dans assets/ et static/icon.png")


if __name__ == "__main__":
    main()
