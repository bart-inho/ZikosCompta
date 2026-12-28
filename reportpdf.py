"""Bilan et compte de résultat en deux fichiers PDF séparés (mêmes données que report.html).

Comptabilité simplifiée (art. 957 al. 2 CO) : la déclaration d'impôt demande les relevés des recettes et des
dépenses, de l'état de fortune (actifs et passifs) et des prélèvements et apports privés (art. 125 al. 2 LIFD).
  - compte de résultat : recettes et dépenses de l'exercice, résultat, relevés détaillés en annexe ;
  - bilan : actifs et passifs au 31.12, évolution du capital propre (prélèvements et apports privés), débiteurs.
"""
import re

from pdfdoc import _Doc, _dch

X, W = 20, 170  # marge gauche et largeur utile (A4 : 210 mm)


def _chf(v):
    v = float(v or 0)
    return ("-" if v < 0 else "") + f"{abs(v):,.2f}".replace(",", "'")


def _plain(heading):
    """« 2. État des actifs… » -> « État des actifs… » : chaque PDF numérote ses propres sections."""
    return re.sub(r"^\d+\.\s*", "", heading)


class _Report(_Doc):
    def __init__(self, footer):
        super().__init__()
        self.footer_text = footer
        self.set_margins(X, 18, 210 - X - W)
        self.set_auto_page_break(True, 18)
        self.c_margin = 1
        self.alias_nb_pages()

    def t(self, text):
        text = str(text or "")
        return super().t(text if self.unicode else text.replace("\u2212", "-"))

    def footer(self):
        self.set_y(-12)
        self.f(7.5)
        self.set_text_color(90, 90, 90)
        self.cell(W / 2, 4, self.t(self.footer_text))
        self.cell(W / 2, 4, f"{self.page_no()} / {{nb}}", align="R")
        self.set_text_color(0, 0, 0)

    # ---- blocs
    def para(self, text, size=9.5, bold=False, muted=False, gap=1.5):
        self.f(size, bold)
        if muted:
            self.set_text_color(70, 70, 70)
        self.set_x(X)
        self.multi_cell(W, size * 0.3528 * 1.35, self.t(text), new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(0, 0, 0)
        self.ln(gap)

    def h1(self, text):
        self.para(text, 16, True, gap=1)

    def h2(self, text):
        if self.get_y() > 297 - 18 - 30:  # pas de titre seul en bas de page
            self.add_page()
        self.ln(5)
        self.f(12, True)
        self.set_x(X)
        self.cell(W, 6, self.t(text), new_x="LMARGIN", new_y="NEXT")
        self.set_line_width(0.4)
        self.line(X, self.get_y() + 0.5, X + W, self.get_y() + 0.5)
        self.ln(3)

    def row(self, label, amount=None, style="", x=X, w=W, indent=0):
        """Ligne libellé / montant. style : '' | 'head' (titre en gras) | 'sub' (sous-total) | 'big' (total)."""
        h = 5.2
        bold = style in ("head", "sub", "big")
        self.f(10, bold)
        y = self.get_y()
        if style in ("sub", "big"):
            self.set_line_width(0.3)
            self.line(x, y, x + w, y)
        self.set_xy(x + indent, y)
        self.cell(w - indent - 30, h, self.t(label))
        self.cell(30, h, "" if amount is None else _chf(amount), align="R", new_x="LMARGIN", new_y="NEXT")
        if style == "big":
            yb = self.get_y()
            self.line(x, yb, x + w, yb)
            self.line(x, yb + 0.7, x + w, yb + 0.7)
            self.ln(1)

    def listing(self, cols, rows, total=None, bold_last=False):
        """Tableau détaillé. cols : [(largeur, titre, alignement)] ; rows : listes de textes ;
        total : (libellé, montant) en pied. L'en-tête est répété à chaque nouvelle page."""
        lh = 9 * 0.3528 * 1.25

        def header():
            self.f(8, True)
            self.set_x(X)
            for w, title, al in cols:
                self.cell(w, 5, self.t(title), align=al)
            self.ln(5)
            self.set_line_width(0.3)
            self.line(X, self.get_y(), X + W, self.get_y())
            self.ln(0.5)

        header()
        self.f(9)
        for i, vals in enumerate(rows):
            last = bold_last and i == len(rows) - 1
            self.f(9, last)
            n = max(len(self.multi_cell(w, lh, self.t(v), dry_run=True, output="LINES")) or 1
                    for (w, _, _), v in zip(cols, vals))
            h = n * lh + 1.6
            if self.will_page_break(h):
                self.add_page()
                header()
                self.f(9, last)
            y = self.get_y()
            x = X
            for (w, _, al), v in zip(cols, vals):
                self.set_xy(x, y + 0.8)
                self.multi_cell(w, lh, self.t(v), align=al)
                x += w
            self.set_y(y + h)
            self.set_line_width(0.15)
            self.set_draw_color(150, 150, 150)
            self.line(X, self.get_y(), X + W, self.get_y())
            self.set_draw_color(0, 0, 0)
        if total:
            if self.will_page_break(7):
                self.add_page()
            self.ln(0.5)
            self.row(total[0], total[1], "sub")

    def signature(self, L):
        if self.will_page_break(30):
            self.add_page()
        self.ln(4)
        self.para(L["certify"], 10)
        self.ln(12)
        y = self.get_y()
        self.set_line_width(0.3)
        half = (W - 10) / 2
        for i, label in enumerate((L["place"], L["sign"])):
            x = X + i * (half + 10)
            self.line(x, y, x + half, y)
            self.f(8.5)
            self.set_xy(x, y + 1)
            self.cell(half, 4, self.t(label))
        self.set_y(y + 6)


def _start(r, s, L, title, printed):
    pdf = _Report(f"{title} – {s.get('name', '')}")
    pdf.set_title(title)
    pdf.set_author(s.get("name", ""))
    pdf.add_page()
    pdf.h1(title)
    pdf.para(f"{s['name']}, {s['street']} {s['house_no']}, {s['zip']} {s['city']} — {L['who']}", 10, gap=0.5)
    pdf.para(f"{L['method']} · {L['mixed'] if r['mixed'] else L['separate']} · {L['printed']} {_dch(printed)}",
             8.5, muted=True, gap=1)
    return pdf


def income_statement(r, s, L, LC, EC, printed):
    """Compte de résultat (relevé des recettes et des dépenses) avec relevés détaillés en annexe."""
    y = r["year"]
    pdf = _start(r, s, L, L["cr_title"].format(y=y), printed)
    pl = L["profit"] if r["result"] >= 0 else L["loss"]

    pdf.h2(f"{L['period']} 01.01.{y} {L['to']} 31.12.{y}")
    pdf.row(L["income"], style="head")
    for k, v in r["income"].items():
        if v or k in ("prestation", "defraiement"):
            pdf.row(LC.get(k, k), v, indent=4)
    pdf.row(L["total_income"], r["total_income"], "sub")
    pdf.ln(3)
    pdf.row(L["costs"], style="head")
    for k, v in r["costs"].items():
        if v:
            pdf.row(EC.get(k, k), v, indent=4)
    pdf.row(L["total_costs"], r["total_costs"], "sub")
    pdf.ln(2)
    pdf.row(f"{pl} {L['of_year']}", r["result"], "big")
    pdf.ln(2)
    pdf.para(L["detail"].format(y=y, v=_chf(r["invest"])), 8.5, muted=True)
    pdf.para(L["see_bilan"].format(y=y), 8.5, muted=True)
    pdf.signature(L)

    # Annexes : relevés détaillés
    pdf.add_page()
    pdf.h2(f"{L['annex_a']} {y}")
    if r["receipts"]:
        cols = [(21, L["paid_on"], "L"), (29, L["doc"], "L"), (40, L["payer"], "L"), (56, L["object"], "L"),
                (24, "CHF", "R")]
        rows = []
        for d in r["receipts"]:
            doc = (d["number"] or "") + (f" ({L['statement']})" if d["statement"] else "")
            obj = (d["title"] or "") + (" (" + L["gross_fee"].format(g=_chf(d["total"]), f=_chf(d["fee"])) + ")"
                                        if d["fee"] else "")
            rows.append([_dch(d["paid_date"]), doc, d["cname"] or "", obj, _chf(d["total"])])
        pdf.listing(cols, rows, (L["total"], r["total_income"]))
    else:
        pdf.para(L["no_income"], 10)

    pdf.h2(f"{L['annex_b']} {y}")
    if r["spendings"]:
        cols = [(19, L["date"], "L"), (22, L["no"], "L"), (32, L["supplier"], "L"), (47, L["nature"], "L"),
                (28, L["category"], "L"), (22, "CHF", "R")]
        rows = []
        for e in r["spendings"]:
            nature = (f"{L['fee_row']} {e['number']} – " if e.get("fee_of") else "") + (e["description"] or "")
            rows.append([_dch(e["exp_date"]), (e["number"] or "") + ("" if e["receipt"] else " °"),
                         e["supplier"] or "", nature, EC.get(e["category"], e["category"]), _chf(e["amount"])])
        pdf.listing(cols, rows, (L["total_b"].format(v=_chf(r["invest"])), r["cash_costs"] + r["invest"]))
        pdf.ln(1)
        pdf.para(L["no_receipt"], 8.5, muted=True)
    else:
        pdf.para(L["no_costs"], 10)
    return bytes(pdf.output())


def balance_sheet(r, s, L, AC, DC, printed):
    """Bilan (état des actifs et des passifs au 31.12), prélèvements et apports privés, plan d'amortissement,
    débiteurs. AC : libellés courts des classes d'amortissement, DC : motifs de sortie."""
    y = r["year"]
    pdf = _start(r, s, L, L["bilan_title"].format(y=y), printed)
    pl = L["profit"] if r["result"] >= 0 else L["loss"]

    pdf.h2(f"1. {_plain(L['s2'])} 31.12.{y}")
    top = pdf.get_y()
    half = (W - 10) / 2
    pdf.row(L["assets"], style="head", w=half)
    if not r["mixed"]:
        pdf.row(L["bank"] + (" *" if r["bank_estimated"] else ""), r["bank"], w=half)
    pdf.row(L["equipment"], r["equipment"], w=half)
    pdf.row(L["total_assets"], r["total_assets"], "big", w=half)
    left_end = pdf.get_y()
    pdf.set_y(top)
    xr = X + half + 10
    pdf.row(L["liabilities"], style="head", x=xr, w=half)
    pdf.row(L["debts"], 0, x=xr, w=half)
    pdf.row(L["capital_end"], r["capital_end"], x=xr, w=half)
    pdf.row(L["total_liab"], r["capital_end"], "big", x=xr, w=half)
    pdf.set_y(max(left_end, pdf.get_y()) + 2)
    notes = []
    if r["mixed"]:
        notes.append(L["no_bank"])
    if r["bank_estimated"]:
        notes.append(L["bank_est"])
    notes += [L["no_debts"], L["no_amort"]]
    pdf.para("\n".join(notes), 8.5, muted=True)

    pdf.h2(f"2. {_plain(L['s3'])} {y}")
    pdf.row(f"{L['capital_start']} 01.01.{y}", r["capital_start"])
    pdf.row(f"+ {pl} {L['of_year']}", r["result"])
    pdf.row(f"+ {L['contrib']}" + (f" {L['contrib_mixed']}" if r["mixed"] else ""), r["contributions"])
    pdf.row(f"− {L['withdr']} {L['withdr_mixed'] if r['mixed'] else L['withdr_sep']}", r["withdrawals"])
    pdf.row(f"{L['capital_start']} 31.12.{y}", r["capital_end"], "big")
    if not r["mixed"]:
        pdf.ln(1)
        pdf.para(L["net_formula"].format(a=_chf(r["bank_start"]), b=_chf(r["bank"])), 8.5, muted=True)
    pdf.para(L["see_cr"].format(y=y), 8.5, muted=True)

    pdf.h2(f"3. {L['s_amort']} {y}")
    if r["assets"]:
        out = any(a["disposed"] for a in r["assets"])  # colonne « Sortie » seulement si l'année en a une
        widths = (18, 31, 21, 10, 19, 18, 17, 17, 19) if out else (18, 40, 24, 11, 19, 19, 19, 0, 20)
        heads = ("a_bought", "a_item", "a_class", "a_rate", "a_cost", "a_open", "a_amort", "a_out", "a_close")
        cols = [(w, L[h], "L" if i < 3 else "R") for i, (w, h) in enumerate(zip(widths, heads))]
        rows = [[_dch(a["bought"]), f"{a['number'] or ''} {a['item'] or ''}".strip()
                 + (f" ({L['out_on'].format(d=_dch(a['disposed']), r=DC[a['disposal']])})" if a["disposed"] else ""), AC.get(a["cls"]) or "°",
                 f"{round(a['rate'] * 100)} %" if a["rate"] else "–", _chf(a["cost"]), _chf(a["open"]),
                 _chf(a["amort"]), _chf(a["written_off"]), _chf(a["close"])] for a in r["assets"]]
        rows.append(["", L["total"], "", "", "", _chf(sum(a["open"] for a in r["assets"])), _chf(r["amort"]),
                     _chf(r["disposals"]), _chf(r["equipment"])])
        if not out:
            for line in (cols, *rows):
                del line[7]
        pdf.listing(cols, rows, bold_last=True)
        pdf.ln(1)
        notes = [L["amort_note"]] + ([L["out_note"]] if out else [])
        if r["pre_start"]:
            notes.append(L["amort_start_note"].format(y=r["amort_start"]))
        if any(not a["cls"] for a in r["assets"]):
            notes.append(L["amort_none"])
        pdf.para("\n".join(notes), 8.5, muted=True)
    else:
        pdf.para(L["no_assets"], 10)

    pdf.h2(f"4. {_plain(L['s4'])} 31.12.{y}")
    if r["debtor_rows"]:
        cols = [(24, L["invoice"], "L"), (21, L["date"], "L"), (44, L["client"], "L"), (57, L["object"], "L"),
                (24, "CHF", "R")]
        rows = [[d["number"] or "", _dch(d["doc_date"]), d["cname"] or "", d["title"] or "", _chf(d["total"])]
                for d in r["debtor_rows"]]
        pdf.listing(cols, rows, (L["open_total"], r["debtors"]))
        pdf.ln(1)
        pdf.para(L["debt_note"], 8.5, muted=True)
    else:
        pdf.para(f"{L['no_open']} 31.12.{y}.", 10)
    pdf.signature(L)
    return bytes(pdf.output())
