"""Facture / devis en vrai fichier PDF (même mise en page que doc_print.html).
Sert au bouton « Télécharger le PDF » : sur smartphone, « Imprimer > Enregistrer en PDF » n'existe pas
ou ne marche pas toujours ; un fichier PDF envoyé par le serveur se télécharge partout.
"""
import os
from datetime import datetime

import segno
from fpdf import FPDF

# Police Unicode du système si possible (accents, tirets longs, €…), sinon Helvetica intégrée (latin-1)
_FONTS = [
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("C:\\Windows\\Fonts\\arial.ttf", "C:\\Windows\\Fonts\\arialbd.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
]
_LATIN1 = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"',
                         "\u201d": '"', "\u2026": "...", "\u20ac": "EUR", "\u00a0": " "})


def _dch(v):
    if not v:
        return ""
    try:
        return datetime.strptime(v, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return v


class _Doc(FPDF):
    def __init__(self):
        super().__init__(format="A4", unit="mm")
        self.set_auto_page_break(False)
        self.set_margins(0, 0, 0)
        self.c_margin = 0
        self.unicode = False
        for reg, bold in _FONTS:
            if os.path.exists(reg) and os.path.exists(bold):
                self.add_font("doc", "", reg)
                self.add_font("doc", "B", bold)
                self.unicode = True
                break

    def f(self, size, bold=False):
        self.set_font("doc" if self.unicode else "helvetica", "B" if bold else "", size)

    def t(self, text):
        text = str(text or "")
        if not self.unicode:
            text = text.translate(_LATIN1).encode("latin-1", "replace").decode("latin-1")
        return text

    def at(self, x, y, text, size, bold=False, w=0, align="L", lh=None):
        """Texte (multi-lignes) à une position ; renvoie le y sous le texte."""
        self.f(size, bold)
        self.set_xy(x, y)
        self.multi_cell(w, (lh or 1.25) * size * 0.3528, self.t(text), align=align,
                        new_x="LMARGIN", new_y="NEXT")
        return self.get_y()

    def dashed(self, x1, y1, x2, y2):
        self.set_line_width(0.2)
        self.set_dash_pattern(dash=1, gap=1)
        self.line(x1, y1, x2, y2)
        self.set_dash_pattern()


def _qr(pdf, payload, x, y, size=46):
    q = segno.make(payload, error="m", micro=False, encoding="utf-8")
    rows = list(q.matrix)
    n = len(rows)
    u = size / n
    pdf.set_fill_color(0, 0, 0)
    for r, row in enumerate(rows):
        c = 0
        while c < n:  # regroupe les modules noirs consécutifs : PDF plus léger
            if row[c]:
                s = c
                while c < n and row[c]:
                    c += 1
                pdf.rect(x + s * u, y + r * u, (c - s) * u, u, style="F")
            else:
                c += 1
    # croix suisse 7 mm au centre
    cs = 7 * size / 46
    o = (size - cs) / 2
    k = cs / 7
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(x + o, y + o, cs, cs, style="F")
    pdf.set_fill_color(0, 0, 0)
    pdf.rect(x + o + k * 0.5, y + o + k * 0.5, k * 6, k * 6, style="F")
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(x + o + k * 3, y + o + k * 1.6, k, k * 3.8, style="F")
    pdf.rect(x + o + k * 1.6, y + o + k * 3, k * 3.8, k, style="F")
    pdf.set_fill_color(0, 0, 0)


def _addr(c):
    return f"{c['name']}\n{c['street']} {c['house_no']}\n{c['zip']} {c['city']}"


def render(d, c, lines, total, s, L, closing, info, qr_payload=None):
    """Renvoie le PDF (bytes). Mêmes données que le gabarit doc_print.html."""
    pdf = _Doc()
    pdf.set_title(f"{L[d['kind']]}-{d['number'] or L['draft'].lower()}")
    pdf.set_author(s.get("name", ""))
    pdf.add_page()
    pdf.set_draw_color(0, 0, 0)

    # Expéditeur, souligné
    y = pdf.at(118, 38, f"{s['name']}, {s['street']} {s['house_no']}, {s['zip']} {s['city']}", 7.5, w=74)
    pdf.set_line_width(0.3)
    pdf.line(118, y + 1, 192, y + 1)
    # Destinataire
    if c:
        a = c["name"] + "\n" + (c["contact"] + "\n" if c["contact"] else "")
        a += f"{c['street']} {c['house_no']}\n{c['zip']} {c['city']}"
        pdf.at(118, 52, a, 10.5, w=80, lh=1.3)
    # Numéro, dates
    meta = [(L["no_" + d["kind"]], d["number"] or L["draft"]), (L["date"], _dch(d["doc_date"]))]
    if d["kind"] == "facture":
        meta.append((L["due"], _dch(d["due_date"])))
    else:
        meta.append((L["valid"], _dch(d["due_date"])))
    if d["event_date"]:
        meta.append((L["event"], d["event_date"]))
    pdf.f(8)
    lw = max(pdf.get_string_width(pdf.t(k + ":")) for k, _ in meta) + 8
    y = 63
    for k, v in meta:
        pdf.set_xy(20, y)
        pdf.cell(lw, 3.6, pdf.t(k + ":"))
        pdf.cell(0, 3.6, pdf.t(v))
        y += 3.6

    # Corps
    X, W = 20, 172
    bottom = 185 if qr_payload else 280  # au-delà : page suivante (le bulletin QR va sur la dernière page)
    y = pdf.at(X, 80, d["title"], 11, bold=True, w=W) + 6
    if d["intro"]:
        y = pdf.at(X, y, d["intro"], 10.5, w=W)
    y += 6
    cols = [(12, "pos", "R"), (82, "desc", "L"), (22, "qty", "R"), (28, "unit", "R"), (28, "price", "R")]

    def header(y):
        pdf.f(7.5, True)
        x = X
        for w, k, al in cols:
            pdf.set_xy(x + 1.5, y + 2)
            pdf.cell(w - 3, 3, pdf.t(L[k]), align=al)
            x += w
        pdf.set_line_width(0.3)
        pdf.line(X, y + 7, X + W, y + 7)
        return y + 7

    y = header(y)
    pdf.f(10)
    lh = 10 * 0.3528 * 1.2
    for ln in lines:
        vals = [str(ln["pos"]), ln["description"], "%.2f" % ln["qty"], "%.2f" % ln["unit_price"],
                "%.2f" % (ln["qty"] * ln["unit_price"])]
        desc = pdf.multi_cell(cols[1][0] - 3, lh, pdf.t(vals[1]), dry_run=True, output="LINES")
        h = max(1, len(desc)) * lh + 3
        if y + h > bottom:
            pdf.add_page()
            y = header(20)
            pdf.f(10)
        x = X
        for (w, _, al), v in zip(cols, vals):
            pdf.set_xy(x + 1.5, y + 1.5)
            pdf.multi_cell(w - 3, lh, pdf.t(v), align=al)
            x += w
        y += h
    if y + 20 > bottom:
        pdf.add_page()
        y = 20
    pdf.set_line_width(0.3)
    pdf.line(X, y, X + W, y)
    pdf.f(10, True)
    pdf.set_xy(X + cols[0][0] + 1.5, y + 1.5)
    pdf.cell(cols[1][0] - 3, lh, pdf.t(L["total"]))
    pdf.set_xy(X + W - cols[4][0] + 1.5, y + 1.5)
    pdf.cell(cols[4][0] - 3, lh, "%.2f" % total, align="R")
    y += lh + 3
    pdf.line(X, y, X + W, y)
    y += 6
    pdf.at(X, y, f"{closing}\n{s['name']}" if closing else s["name"], 10.5, w=W)

    # QR-facture (norme SIX) : bas de la dernière page, 105 mm
    if qr_payload:
        top = 192
        pdf.dashed(0, top, 210, top)
        pdf.dashed(62, top, 62, 297)
        # Récépissé
        x = 5
        y = pdf.at(x, top + 5, L["receipt"], 11, True, w=52) + 5
        y = pdf.at(x, y, L["account"], 6, True, w=52)
        y = pdf.at(x, y, f"{s['iban']}\n{s['name']}\n{s['street']} {s['house_no']}\n{s['zip']} {s['city']}",
                   8, w=52) + 3
        if c:
            y = pdf.at(x, y, L["payer"], 6, True, w=52)
            pdf.at(x, y, _addr(c), 8, w=52)
        pdf.at(x, top + 68, L["currency"], 6, True, w=20)
        pdf.at(x, top + 71, "CHF", 8, w=20)
        pdf.at(x + 18, top + 68, L["amount"], 6, True, w=30)
        pdf.at(x + 18, top + 71, "%.2f" % total, 8, w=30)
        pdf.at(x, top + 82, L["depot"], 6, True, w=52, align="R")
        # Section paiement
        x = 67
        y = pdf.at(x, top + 5, L["payment"], 11, True, w=51) + 5
        _qr(pdf, qr_payload, x, y)
        y += 46 + 5
        pdf.at(x, y, L["currency"], 8, True, w=20)
        pdf.at(x, y + 4, "CHF", 10, w=20)
        pdf.at(x + 18, y, L["amount"], 8, True, w=33)
        pdf.at(x + 18, y + 4, "%.2f" % total, 10, w=33)
        x, w = 118, 87
        y = pdf.at(x, top + 5, L["account"], 8, True, w=w)
        y = pdf.at(x, y, f"{s['iban']}\n{s['name']}\n{s['street']} {s['house_no']}\n{s['zip']} {s['city']}",
                   10, w=w) + 4
        y = pdf.at(x, y, L["info"], 8, True, w=w)
        y = pdf.at(x, y, info, 10, w=w) + 4
        if c:
            y = pdf.at(x, y, L["payer"], 8, True, w=w)
            pdf.at(x, y, _addr(c), 10, w=w)
    return bytes(pdf.output())
