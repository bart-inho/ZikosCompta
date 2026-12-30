"""Continuité d'une année à l'autre (amortissement, actifs, passifs, capital), dans les deux modes bancaires.
Lancer depuis la racine du dépôt : python tests/test_continuite.py   (base temporaire, n'ouvre pas data/)"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ZIKOS_HOME"] = tempfile.mkdtemp()
os.environ["ZIKOS_LOCAL"] = "1"
import app as A  # noqa: E402
from flask import session  # noqa: E402

YEARS = range(2024, 2031)
ok = lambda a, b, what: abs(a - b) < 0.005 or sys.exit(f"ÉCHEC {what} : {a:.2f} ≠ {b:.2f}")  # noqa: E731


def setup(mode, bank_rows):
    con = A.db()
    for t in ("lines", "documents", "clients", "incomes", "expenses", "years"):
        con.execute(f"DELETE FROM {t}")
    con.execute("UPDATE settings SET value=? WHERE key='bank_mode'", (mode,))
    con.execute("INSERT INTO clients (id, name) VALUES (1, 'Client')")
    # facture émise en décembre, payée en janvier : recette de l'année suivante (principe d'encaissement)
    for i, (doc, paid) in enumerate([("2025-12-10", "2026-01-15"), ("2026-03-01", "2026-03-20"),
                                     ("2026-12-20", None), ("2027-02-01", "2027-02-10")], 1):
        con.execute("""INSERT INTO documents (id, kind, number, client_id, doc_date, status, paid_date)
                       VALUES (?, 'facture', ?, 1, ?, ?, ?)""", (i, f"F-{i}", doc, "payee" if paid else "envoyee", paid))
        con.execute("INSERT INTO lines (doc_id, pos, description, qty, unit_price) VALUES (?, 1, 'x', 1, ?)", (i, 1000 + i))
    con.execute("INSERT INTO incomes (number, inc_date, payer, category, gross, fee) VALUES ('R-1', '2026-06-30', 'SUISA', 'droits', 812.4, 81.24)")
    for n, d, cat, amt, cls in [("B-1", "2024-05-01", "investissement", 800, "live"),       # avant le 1er exercice amorti
                                ("B-2", "2025-03-01", "investissement", 217.25, None),       # pas classé : jamais amorti
                                ("B-3", "2026-02-01", "investissement", 2398.70, "informatique"),
                                ("B-4", "2026-09-01", "investissement", 3.00, "outils"),       # petit reste < 1 CHF
                                ("B-5", "2027-01-15", "investissement", 1500, "mobilier"),
                                ("B-8", "2026-05-01", "investissement", 1000, "live"),         # sorti en 2028
                                ("B-9", "2026-05-01", "investissement", 400, None),            # sorti l'année d'achat, sans classe
                                ("B-6", "2026-04-01", "repas", 50, None), ("B-7", "2027-04-01", "local", 1300, None)]:
        con.execute("INSERT INTO expenses (number, exp_date, description, category, amount, asset_class) VALUES (?,?,?,?,?,?)",
                    (n, d, n, cat, amt, cls))
    con.execute("UPDATE expenses SET disposed='2028-03-01', disposal='casse' WHERE number='B-8'")
    con.execute("UPDATE expenses SET disposed='2026-12-31', disposal='inutilise' WHERE number='B-9'")
    for y, o, c in bank_rows:
        con.execute("INSERT INTO years (year, opening_bank, closing_bank) VALUES (?,?,?)", (y, o, c))
    con.commit()


def check(label):
    prev = None
    for y in YEARS:
        r = A.report_data(y)
        ok(r["total_assets"], r["capital_end"], f"{label} {y} actifs = passifs")
        ok(r["result"], r["total_income"] - r["total_costs"], f"{label} {y} résultat")
        ok(sum(a["open"] for a in r["assets"]) + r["invest"] - r["amort"] - r["disposals"], r["equipment"], f"{label} {y} matériel")
        months = A.monthly(r)
        ok(sum(m["income"] for m in months), r["total_income"], f"{label} {y} recettes par mois")
        ok(sum(m["costs"] for m in months), r["cash_costs"], f"{label} {y} dépenses par mois")
        if prev:
            ok(prev["capital_end"], r["capital_start"], f"{label} capital 31.12.{y - 1} → 01.01.{y}")
            ok(prev["equipment"], sum(a["open"] for a in r["assets"]), f"{label} matériel 31.12.{y - 1} → 01.01.{y}")
            if not r["mixed"]:
                ok(prev["bank"], r["bank_start"], f"{label} banque 31.12.{y - 1} → 01.01.{y}")
            nxt = {a["id"]: a["open"] for a in r["assets"]}
            for a in prev["assets"]:
                ok(a["close"], nxt.get(a["id"], 0.0), f"{label} {a['number']} 31.12.{y - 1} → 01.01.{y}")
        prev = r
    # chaque objet amorti finit à 0, et la somme des amortissements = prix d'achat
    total = {}
    for y in range(2024, 2061):
        for a in A.depreciation_plan(y):
            total[a["number"]] = total.get(a["number"], 0) + a["amort"]
    ok(total["B-3"], 2398.70, f"{label} B-3 amorti en entier")
    ok(total["B-4"], 3.00, f"{label} B-4 amorti en entier")
    ok(total["B-2"], 0.0, f"{label} B-2 sans classe : pas amorti")
    # sortie : valeur restante en charge l'année de la sortie, sans amortissement en plus, puis plus rien
    ok(total["B-8"], 300 + 210, f"{label} B-8 amorti jusqu'à la sortie")
    ok(A.report_data(2028)["disposals"], 490, f"{label} B-8 sorti")
    ok(A.report_data(2026)["disposals"], 400, f"{label} B-9 sorti l'année d'achat")
    ok(any(a["number"] in ("B-8", "B-9") for a in A.depreciation_plan(2029)), False, f"{label} objets sortis hors du plan")
    ok(A.report_data(2025)["amort"], 0.0, f"{label} rien d'amorti avant le 1er exercice amorti")


with A.app.test_request_context():
    session["uid"] = 1
    A.init_user_data(1)
    setup("mixte", [])
    check("mixte")
    # compte séparé : 2024 saisi, 2026 relevé saisi, 2025 et 2027+ sans ligne -> report du solde de l'année précédente
    setup("separe", [(2024, 5000, 4200), (2026, None, 9000)])
    check("séparé")
print("OK : continuité vérifiée de", YEARS[0], "à", YEARS[-1])
