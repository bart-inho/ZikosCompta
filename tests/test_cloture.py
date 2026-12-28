"""Clôture et réouverture d'un exercice : rien ne change plus le rapport d'une année clôturée.
Lancer depuis la racine du dépôt : python tests/test_cloture.py   (base temporaire, n'ouvre pas data/)"""
import os
import sys
import tempfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ZIKOS_HOME"] = tempfile.mkdtemp()
os.environ["ZIKOS_LOCAL"] = "1"
import app as A  # noqa: E402
from flask import session  # noqa: E402

THIS = date.today().year
Y, N = THIS - 1, THIS  # exercice clôturé, exercice en cours
web = A.app.test_client()


def ok(cond, what):
    if not cond:
        sys.exit(f"ÉCHEC : {what}")


def post(url, code=302, **data):
    with web.session_transaction() as s:
        data["csrf_token"] = s["csrf"]
    r = web.post(url, data=data)
    ok(r.status_code == code, f"POST {url} {data} -> {r.status_code}")
    return r.headers.get("Location")


def inside(fn):
    with A.app.test_request_context():
        session["uid"] = 1
        return fn()


report = lambda y=Y: inside(lambda: A.report_data(y))  # noqa: E731
one = lambda sql: inside(lambda: A.db().execute(sql).fetchone()[0])  # noqa: E731
closing = lambda action, y=Y, code=302: post("/rapport/cloture", code, action=action, year=y)  # noqa: E731


def invoice(day, **extra):
    url = post("/doc/new/facture", client_id="1", title="Concert", doc_date=day, l_desc="Set", l_qty="1", l_price="500", l_cat="prestation")
    if extra.get("issue", True):
        post(url + "/action", action="emettre")
    return url


web.get("/login")
post("/profils/nouveau", name="Test")
web.get("/reglages")
post("/reglages", amort_start=str(Y))
post("/clients/new", name="Festival")
cost = dict(description="Ampli", category="repas", amount="100")
gain = dict(description="SUISA", category="droits", gross="80")
post("/frais/new", exp_date=f"{Y}-05-01", **cost)                                                      # frais 1
post("/frais/new", exp_date=f"{Y}-06-01", **{**cost, "asset_class": "live", "amount": "1000"})          # frais 2 : amorti
post("/recettes/new", inc_date=f"{Y}-07-01", **gain)
unpaid, paid, draft = invoice(f"{Y}-12-10"), invoice(f"{Y}-03-01"), invoice(f"{Y}-12-20", issue=False)
cancelled = invoice(f"{Y}-04-01")
post(cancelled + "/action", action="annuler")
post(paid + "/action", action="payee", paid_date=f"{Y}-03-20")

closing("cloturer", N, 400)  # année pas terminée
closing("rouvrir", Y, 400)   # pas clôturée
ok('value="cloturer"' in web.get(f"/rapport?year={Y}").text, "bouton Clôturer")
before = report()
closing("cloturer")
page = web.get(f"/rapport?year={Y}").text
ok("Clôturé</span>" in page and 'value="rouvrir"' in page, "page Bilan d'un exercice clôturé")

# Tout ce qui toucherait l'exercice clôturé (ou un précédent) est refusé
post("/frais/new", 400, exp_date=f"{Y}-08-01", **cost)
post("/frais/new", 400, exp_date=f"{Y - 1}-08-01", **cost)
post("/frais/1", exp_date=f"{N}-01-05", **cost)
post("/frais/1", delete="1")
post("/recettes/new", 400, inc_date=f"{Y}-08-01", **gain)
post("/recettes/1", inc_date=f"{N}-01-05", **gain)
post("/recettes/1", delete="1")
post("/materiel", c2="outils", c1="live")
post("/materiel/2/sortie", action="sortir", disposed=f"{Y}-12-31", disposal="casse")
for a in ("impayee", "annuler", "emettre"):
    post(paid + "/action", action=a)
post(paid + "/action", action="payee", paid_date=f"{N}-01-10")
post(unpaid + "/action", action="payee", paid_date=f"{Y}-12-31")
post(unpaid + "/action", action="annuler")
post(unpaid + "/edit", client_id="1", title="x", doc_date=f"{N}-01-01")
post(draft + "/action", action="emettre")
for a in ("reactiver", "supprimer"):
    post(cancelled + "/action", action=a)
post("/reglages", 400, amort_start=str(N))
post("/reglages", 400, bank_mode="separe")
post("/reglages", 400, year=str(Y), opening_bank="5")
post("/reglages", closed_year="0", payment_days="20")  # le formulaire des Réglages ne lève pas la clôture
ok(report() == before, "le rapport de l'exercice clôturé a changé")
ok(one("SELECT COUNT(*) FROM documents") == 4, "facture supprimée malgré la clôture")
ok("disabled" in web.get("/frais/1").text and "disabled" in web.get("/recettes/1").text, "formulaires en lecture seule")
ok("Modifier</a>" not in web.get(unpaid).text and "Marquer payée" in web.get(unpaid).text, "facture ouverte : encaissable seulement")

# L'exercice suivant continue : saisie, encaissement d'une ancienne facture, amortissement
post("/frais/new", exp_date=f"{N}-01-05", **cost)
post(unpaid + "/action", action="payee", paid_date=f"{N}-01-10")
r = report(N)
ok(r["total_income"] == 500 and r["amort"] == 210, "exercice suivant (encaissement et amortissement)")
post(unpaid + "/action", action="impayee")
post(unpaid + "/action", action="payee", paid_date=f"{N}-01-11")
ok(report() == before, "encaisser en N a changé l'exercice clôturé")
post(draft + "/edit", client_id="1", title="Concert", doc_date=f"{N}-01-12")  # un brouillon se redate, puis s'émet
post(draft + "/action", action="emettre")
ok(one("SELECT COUNT(*) FROM documents WHERE status='envoyee'") == 1, "brouillon redaté puis émis")

# Sortie de matériel : dans l'exercice ouvert, annulable tant qu'il n'est pas clôturé
out = lambda code=302, **d: post("/materiel/2/sortie", code, **{**dict(action="sortir", disposed=f"{N}-01-01", disposal="casse"), **d})  # noqa: E731
out(disposed="2999-01-01")                       # futur
out(400, disposal="vendu")                       # raison inconnue
post("/materiel/1/sortie", 404, action="sortir")  # un frais ordinaire
ok(one("SELECT disposed FROM expenses WHERE id=2") is None, "sortie refusée mais enregistrée")
ok('value="sortir"' in web.get("/frais/2").text, "sortie proposée même si l'achat est dans un exercice clôturé")
out()
ok(report(N)["disposals"] == 700 and report(N)["amort"] == 0 and report(N)["equipment"] == 0, "sortie dans l'exercice ouvert")
ok(report() == before, "sortir en N a changé l'exercice clôturé")
ok("Matériel sorti (1)" in web.get("/materiel").text and 'value="annuler"' in web.get("/frais/2").text, "pages après la sortie")
ok("700.00" in web.get(f"/rapport?year={N}").text, "page Bilan après la sortie")
for lg in ("fr", "de"):
    ok(web.get(f"/rapport/bilan.pdf?year={N}&lang={lg}").data.startswith(b"%PDF-"), "PDF avec une sortie")
    with A.app.test_request_context():
        session["uid"] = 1
        ok("700.00" in A.render_report(N, lg), "rapport de l'archive avec une sortie")
inside(lambda: (A.db().execute("UPDATE settings SET value=? WHERE key='closed_year'", (str(N),)), A.db().commit()))
out(action="annuler")
ok(one("SELECT disposed FROM expenses WHERE id=2"), "sortie annulée dans un exercice clôturé")
inside(lambda: (A.db().execute("UPDATE settings SET value=? WHERE key='closed_year'", (str(Y),)), A.db().commit()))
out(action="annuler")
ok(report(N)["disposals"] == 0 and report(N)["amort"] == 210, "amortissement repris après annulation")

# Réouverture : seulement le dernier exercice clôturé
closing("rouvrir", Y - 1, 400)
closing("rouvrir")
post("/frais/1", exp_date=f"{Y}-05-01", **{**cost, "amount": "120"})
ok(report()["total_costs"] == before["total_costs"] + 20, "exercice rouvert modifiable")
out(disposed=f"{Y}-07-01")
post("/frais/2", 400, exp_date=f"{Y}-08-01", **{**cost, "asset_class": "live"})  # achat après la sortie
post("/frais/2", 400, exp_date=f"{Y}-06-01", **cost)                              # redevient un frais ordinaire
ok(report()["disposals"] == 1000 and report()["amort"] == 0 and report(N)["assets"] == [], "sortie l'année de l'achat")
ok(web.get(f"/rapport?year={Y - 1}").text.count('value="rouvrir"') == 1, "l'année précédente reste clôturée")
print("OK : clôture et réouverture")
