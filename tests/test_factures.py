"""Factures (échéance, QR code, PDF) et pages lisibles sur téléphone.
Lancer depuis la racine du dépôt : python tests/test_factures.py   (base temporaire, n'ouvre pas data/)"""
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ZIKOS_HOME"] = tempfile.mkdtemp()
os.environ["ZIKOS_LOCAL"] = "1"
import app as A  # noqa: E402


def ok(cond, what):
    if not cond:
        sys.exit(f"ÉCHEC : {what}")


web = A.app.test_client()


def get(url):
    r = web.get(url)
    ok(r.status_code == 200, f"GET {url} -> {r.status_code}")
    return r


def post(url, **data):
    with web.session_transaction() as s:
        data["csrf_token"] = s["csrf"]
    r = web.post(url, data=data)
    ok(r.status_code == 302, f"POST {url} -> {r.status_code}")
    return r.headers["Location"]


get("/login")
post("/profils/nouveau", name="Test")
get("/reglages")
post("/reglages", name="Camille Exemple", street="Rue de l'Essai", zip="1004", city="Lausanne", iban="CH93 0076 2011 6238 5295 7")
post("/clients/new", name="Festival", street="Avenue de la Gare", house_no="1", zip="1003", city="Lausanne", country="CH")

facture = dict(client_id="1", title="Concert", doc_date="2026-05-01", due_date="2026-06-15", lang="fr",
               l_desc="Set", l_qty="1", l_price="250.50", l_cat="prestation")
doc = post("/doc/new/facture", **facture)

# QR code dans l'aperçu et dans le PDF
page = get(doc + "/print").text
ok('viewBox="0 0' in page, "QR code absent de l'aperçu")
ok("QR code" not in get(doc).text, "avertissement QR alors que la facture a un prix")
ok("exemple" not in get(doc).text, "habiter Lausanne n'est pas une coordonnée d'exemple")
pdf = get(doc + "/pdf")
ok(pdf.data.startswith(b"%PDF-") and pdf.mimetype == "application/pdf", "PDF de la facture")

# Modifier une facture garde son échéance (le champ doit être dans le formulaire)
form = get(doc + "/edit").text
ok("Modifier la facture" in form, "titre du formulaire de modification")
ok('name="due_date" value="2026-06-15"' in form, "échéance absente du formulaire de modification")

# Sans prix : pas de QR possible, l'app le dit au lieu de l'omettre en silence
zero = post("/doc/new/facture", **{**facture, "l_price": ""})
ok("pas de QR code" in get(zero).text, "avertissement facture à 0 CHF")

# Client sans adresse (import ClubDesk) : jamais « None » sur la facture
with A.app.test_request_context():
    con = A.sqlite3.connect(A.user_db_path(1))
    con.execute("INSERT INTO clients (id, name) VALUES (2, 'Sans adresse')")
    con.commit()
    con.close()
bare = post("/doc/new/facture", **{**facture, "client_id": "2"})
ok("None" not in get(bare).text and "None" not in get(bare + "/print").text, "« None » dans l'adresse")
get(bare + "/pdf")

# Rapports : vrais fichiers PDF, avec un nom
for kind in A.REPORT_PDFS:
    r = get(f"/rapport/{kind}.pdf?year=2026")
    ok(r.data.startswith(b"%PDF-") and "2026.pdf" in r.headers["Content-Disposition"], f"PDF {kind}")

# Téléphone : dans les tableaux affichés en fiches, chaque cellule de données a son libellé
post("/frais/new", exp_date="2026-03-01", description="Micro", category="materiel", amount="100", asset_class="live")
post("/frais/new", exp_date="2026-03-02", description="Câble", category="materiel", amount="20")
post("/recettes/new", inc_date="2026-03-03", description="SUISA", category="droits", gross="100", fee="10")
for url in ("/", "/factures?year=2026", "/deviss?year=2026", "/frais?year=2026", "/recettes?year=2026", "/materiel", "/clients",
            "/rapport?year=2026", "/rapport?year=2026&lang=de", doc, doc + "/edit"):
    html = get(url).text
    ok('name="viewport"' in html, f"{url} : viewport")
    for table in re.findall(r'<table[^>]*class="[^"]*\bstack\b.*?</table>', html, re.S):
        for row in re.findall(r"<tr.*?</tr>", table, re.S):
            if "colspan" in row:  # ligne de total : son libellé est dans la ligne
                continue
            for attrs, body in re.findall(r"<td([^>]*)>(.*?)</td>", row, re.S):
                ok("data-l=" in attrs or "<button" in body or " doc." in body or not body.strip(),
                   f"{url} : cellule sans libellé {body.strip()[:40]!r}")
print("OK : factures, QR code, PDF et libellés téléphone")
