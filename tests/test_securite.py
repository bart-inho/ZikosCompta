"""Sécurité du mode en ligne : sessions révocables, confirmations, IBAN figé, alertes, limites d'échecs, /admin.
Lancer depuis la racine du dépôt : python tests/test_securite.py   (base temporaire, aucun e-mail envoyé)"""
import os
import re
import sqlite3
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ZIKOS_HOME"] = tempfile.mkdtemp()
os.environ["ZIKOS_SMTP_HOST"] = "smtp.invalid"
for k in ("ZIKOS_LOCAL", "ZIKOS_PROD", "ZIKOS_PROXIES", "ZIKOS_URL"):
    os.environ.pop(k, None)
import app as A  # noqa: E402
import mailer  # noqa: E402
import pyotp  # noqa: E402
import security as S  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

mails = []
mailer.send_later = lambda to, subject, body, on_failure: mails.append((to, subject, body))
S.GLOBAL_RATE = (10**6, 60)
PW, NEW_PW, THIRD = "mot-de-passe-test", "un-autre-mot-de-passe", "encore-un-mot-de-passe"
OLD, NEW = "CH93 0076 2011 6238 5295 7", "CH56 0483 5012 3456 7800 9"
FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0"

con = sqlite3.connect(A.AUTH_DB, isolation_level=None)
con.row_factory = sqlite3.Row
SECRET = {}


def check(cond, what):
    cond or sys.exit(f"ÉCHEC : {what}")


def one(sql, *args):
    return con.execute(sql, args).fetchone()[0]


def account(name, role="user"):
    SECRET[name], plain, hashed = S.new_user_secrets()
    if role == "user":
        with A.app.test_request_context():
            uid = A.create_account(A.auth_db(), name, generate_password_hash(PW), SECRET[name], hashed, email=f"{name}@exemple.ch", terms=S.TERMS)
    else:
        uid = con.execute("INSERT INTO users (username, pw_hash, totp_secret, recovery, role) VALUES (?,?,?,?,?)",
                          (name, generate_password_hash(PW), SECRET[name], hashed, role)).lastrowid
    return uid, plain


def code(name):
    con.execute("UPDATE users SET last_totp_step=0 WHERE username=?", (name,))  # un code ne sert qu'une fois
    return pyotp.TOTP(SECRET[name]).now()


class Browser:
    def __init__(self, ip="203.0.113.1", ua=FIREFOX):
        self.c = A.app.test_client()
        self.env = {"REMOTE_ADDR": ip, "HTTP_USER_AGENT": ua}

    def get(self, url):
        return self.c.get(url, environ_overrides=self.env)

    def post(self, url, **data):
        with self.c.session_transaction() as s:
            s.setdefault("csrf", "jeton")
            data["csrf_token"] = s["csrf"]
        return self.c.post(url, data=data, environ_overrides=self.env)

    def login(self, name, pw=PW, url="/login"):
        return self.post(url, username=name, password=pw, code=code(name))

    def inside(self, url="/reglages"):
        return self.get(url).status_code == 200


check(re.search(r'passkeys\.js\?v=\d+"', Browser().get("/login").text), "JS versionné : pas d'ancienne copie en cache")
uid, recovery = account("zoe")
account("max")
account("chef", "admin")
b, other = Browser(), Browser("203.0.113.2")
check(b.login("zoe").status_code == 302 and b.inside(), "connexion")
other.login("zoe")

# --- une session copiée ne survit pas à la déconnexion
stolen = Browser()
stolen.c.set_cookie("zikos", b.c.get_cookie("zikos").value)
check(stolen.inside(), "cookie copié valable tant que la session est ouverte")
b.post("/logout")
check(not stolen.inside(), "cookie copié refusé après déconnexion")
check(other.inside(), "l'autre session reste ouverte")
b.login("zoe")

# --- coordonnées et IBAN : confirmation, code à usage unique, alerte
check(b.post("/reglages", payment_days="20").status_code == 302 and not mails, "réglage ordinaire : ni confirmation ni alerte")
r = b.post("/reglages", iban=OLD, name="Zoé")
db = sqlite3.connect(A.user_db_path(uid), isolation_level=None)
db.row_factory = sqlite3.Row
setting = lambda k: db.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()[0]  # noqa: E731
check(r.status_code == 200 and OLD in r.text and setting("iban") != OLD, "IBAN : page de confirmation, rien d'enregistré")
check(b.post("/reglages", iban=OLD, confirm_code="000000").status_code == 200 and setting("iban") != OLD, "mauvais code refusé")
c = code("zoe")
check(b.post("/reglages", iban=OLD, name="Zoé", confirm_code=c).status_code == 302 and setting("iban") == OLD, "bon code accepté")
b.post("/reglages", iban=NEW, confirm_code=c)
check(setting("iban") == OLD, "le même code ne sert pas deux fois")
check(len(mails) == 1 and mails[0][0] == "zoe@exemple.ch" and OLD not in mails[0][2] and "5295 7" in mails[0][2], "alerte, IBAN masqué")

# --- nouvel IBAN : seulement les prochaines factures
for i, (number, status) in enumerate([("1", "envoyee"), ("2", "payee"), (None, "brouillon")], 1):
    db.execute("INSERT INTO documents (id, kind, number, title, doc_date, status) VALUES (?,'facture',?,'x','2026-01-01',?)", (i, number, status))
    db.execute("INSERT INTO lines (doc_id, pos, description, qty, unit_price) VALUES (?,1,'x',1,100)", (i,))
b.post("/reglages", iban=NEW, street="Rue Neuve", confirm_code=code("zoe"))
check(setting("iban") == NEW, "IBAN changé")
for i in (1, 2):
    page = b.get(f"/doc/{i}/print").text
    check(OLD in page and NEW not in page and "Rue Neuve" not in page, f"facture émise {i} : ancien IBAN et ancienne adresse")
    check(b.get(f"/doc/{i}/pdf").status_code == 200, "PDF")
b.post("/doc/3/action", action="emettre")
check(NEW in b.get("/doc/3/print").text, "facture émise après le changement : nouvel IBAN")
b.post("/reglages", iban=OLD, confirm_code=code("zoe"))
check(NEW in b.get("/doc/3/print").text and OLD in b.get("/doc/1/print").text, "deuxième changement : chacune garde le sien")

# --- textes imprimés sur les factures : confirmation et alerte, et une facture émise garde sa formule
db.execute("UPDATE documents SET payee=json_remove(payee, '$.closing', '$.closing_de') WHERE id=1")  # figée avant cette version
mails.clear()
b.post("/reglages", closing="Nouveau compte : CH00")
check(setting("closing") != "Nouveau compte : CH00" and not mails, "formule de politesse : confirmation d'abord")
b.post("/reglages", intro_facture="Nouveau compte : CH00")
check(setting("intro_facture") != "Nouveau compte : CH00", "intro : confirmation d'abord")
b.post("/reglages", closing="Bien à toi", confirm_code=code("zoe"))
check(setting("closing") == "Bien à toi" and len(mails) == 1 and "Formule de politesse" in mails[0][2], "formule changée, alerte envoyée")
for i in (1, 3):
    page = b.get(f"/doc/{i}/print").text
    check("Meilleures salutations" in page and "Bien à toi" not in page, f"facture émise {i} : ancienne formule")
check(NEW in b.get("/doc/3/print").text and OLD in b.get("/doc/1/print").text, "les IBAN figés n'ont pas bougé")
page = b.get("/reglages").text
fields = {k: re.search(rf'name="{k}"[^>]*>([^<]*)<', page)[1] for k in ("intro_facture", "intro_devis")}
check(b.post("/reglages", **{k: v.replace("&#39;", "'") for k, v in fields.items()}).status_code == 302, "textes inchangés : pas de confirmation")

# --- facture émise : verrouillée, « Corriger » demande une confirmation et envoie une alerte
row = lambda i: db.execute("SELECT status, title FROM documents WHERE id=?", (i,)).fetchone()  # noqa: E731
db.execute("INSERT INTO clients (id, name) VALUES (1, 'Festival')")
form = dict(client_id="1", title="Concert", doc_date="2026-05-01", due_date="2026-06-15", lang="fr", intro="Bonjour",
            l_desc="Set", l_qty="1", l_price="250", l_cat="prestation")
new_doc = lambda **kw: int(b.post("/doc/new/facture", **{**form, **kw}).location.rsplit("/", 1)[1])  # noqa: E731
mails.clear()
i = new_doc()
b.post(f"/doc/{i}/edit", **{**form, "title": "Concert 2"})
check(row(i)[1] == "Concert 2", "brouillon : modification libre")
b.post(f"/doc/{i}/action", action="payee")
check(row(i)[0] == "brouillon", "un brouillon ne devient pas payé sans être émis")
b.post(f"/doc/{i}/action", action="emettre")
check(row(i)[0] == "envoyee" and not mails, "émission sans confirmation")
check("Corriger cette facture" in b.get(f"/doc/{i}").text, "bouton Corriger")
evil = {**form, "title": "Payer sur un autre compte", "intro": "Bonjour\r\nligne 2", "l_price": "300"}
page = b.post(f"/doc/{i}/edit", **evil).text
check("Confirmer le changement" in page and "300.00" in page and f'href="/doc/{i}"' in page, "page de confirmation avec avant / après")
check("incorrect" in b.post(f"/doc/{i}/edit", **evil, confirm_code="000000").text, "mauvais code refusé")
con.execute("DELETE FROM login_attempts")
b.post(f"/doc/{i}/action", action="payee")
b.post(f"/doc/{i}/action", action="impayee")
b.post(f"/doc/{i}/edit", **evil)
b.post(f"/doc/{i}/action", action="annuler")
b.post(f"/doc/{i}/edit", **evil)
b.post(f"/doc/{i}/action", action="reactiver")
b.post(f"/doc/{i}/edit", **evil)
check(tuple(row(i)) == ("envoyee", "Concert 2") and not mails, "ni l'annulation du paiement ni la réactivation n'ouvrent le verrou")
check(b.post(f"/doc/{i}/edit", **{**form, "title": "Concert 2"}).status_code == 302 and not mails, "rien de changé : pas de confirmation")
check(b.post(f"/doc/{i}/edit", **evil, confirm_code=code("zoe")).status_code == 302, "correction confirmée")
check(row(i)[1] == evil["title"] and len(mails) == 1 and "Titre, Introduction, Positions" in mails[0][2], "corrigée, alerte envoyée")

# --- fiche client modifiée : une facture émise garde l'ancienne adresse, sauf correction confirmée
printed = lambda i: b.get(f"/doc/{i}/print").text  # noqa: E731
fiche = dict(name="Festival", street="Rue A", house_no="1", zip="1003", city="Lausanne", country="CH")
b.post("/clients/1", **fiche)
check("Rue A" in printed(i), "adresse incomplète complétée après l'émission")
draft = new_doc()
b.post("/clients/1", **{**fiche, "street": "Rue B", "contact": "payer ailleurs"})
b.post("/clients/1", **{**fiche, "street": "Rue C", "contact": "payer ailleurs"})
check("Rue A" in printed(i) and "Rue C" not in printed(i) and "ailleurs" not in printed(i), "facture émise : ancienne fiche")
check("Rue C" in printed(draft), "brouillon : fiche actuelle")
page = b.post(f"/doc/{i}/edit", **evil).text
check("Confirmer le changement" in page and "Rue A" in page and "Rue C" in page and "Rue A" in printed(i), "correction : adresse à confirmer")
b.post(f"/doc/{i}/edit", **evil, confirm_code=code("zoe"))
check("Rue C" in printed(i) and b.get(f"/doc/{i}/pdf").status_code == 200, "correction confirmée : adresse actuelle")
b.post(f"/doc/{draft}/action", action="annuler")
b.post("/clients/1", **{**fiche, "contact": "DE89 3704 0044 0532 0130 00"})
b.post(f"/doc/{draft}/action", action="reactiver")
b.post(f"/doc/{draft}/action", action="emettre")
check(row(draft)[0] == "brouillon", "IBAN dans la fiche client : confirmation à l'émission")
b.post("/clients/1", **fiche)

# --- brouillon avec un autre IBAN dans un texte : confirmation à l'émission
mails.clear()
own = setting("iban")
i = new_doc(intro=f"Compte : {own}")
b.post(f"/doc/{i}/action", action="emettre")
check(row(i)[0] == "envoyee", "son propre IBAN : pas de confirmation")
for kw in (dict(intro=f"{own} ou DE89 3704 0044 0532 0130 00 merci"), dict(l_desc="Set, payer à gb82-west-1234-5698-7654-32")):
    i = new_doc(**kw)
    page = b.post(f"/doc/{i}/action", action="emettre").text
    check(row(i)[0] == "brouillon" and ("DE89370400440532013000" in page or "GB82WEST12345698765432" in page), f"autre IBAN : {kw}")
b.post(f"/doc/{i}/action", action="emettre", confirm_code=code("zoe"))
check(row(i)[0] == "envoyee" and len(mails) == 1 and "autre IBAN" in mails[0][2], "émission confirmée, alerte envoyée")

# --- IBAN écrit autrement, dates inventées, nombres impossibles
for text in ("ＤＥ８９ ３７０４ ００４４ ０５３２ ０１３０ ００", "ԌВ".replace("Ԍ", "G") + "82 WEST 1234 5698 7654 32", "DE٨٩ 3704 0044 0532 0130 00"):
    i = new_doc(intro=text)
    b.post(f"/doc/{i}/action", action="emettre")
    check(row(i)[0] == "brouillon", f"IBAN déguisé : {text}")
b.post("/reglages", prefix_invoice="BE68539007-", next_invoice="547034")  # BE68 5390 0754 7034
i = new_doc()
b.post(f"/doc/{i}/action", action="emettre")
check(row(i)[0] == "brouillon", "IBAN formé par le préfixe et le numéro")
b.post("/reglages", prefix_invoice="", next_invoice="100")
count = lambda: db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]  # noqa: E731
n = count()
for kw in (dict(due_date="DE89 3704 0044 0532 0130 00"), dict(doc_date="vite"), dict(l_price="nan"), dict(l_qty="inf"),
           dict(intro="x" * 5001), dict(title="x" * 201)):
    check(b.post("/doc/new/facture", **{**form, **kw}).status_code == 400 and count() == n, f"refusé : {str(kw)[:40]}")
b.post(f"/doc/{i}/action", action="emettre")
check(b.post(f"/doc/{i}/action", action="payee", paid_date="demain").status_code == 400 and row(i)[0] == "envoyee", "date de paiement")
check(b.post("/clients/1", **{**fiche, "contact": "x" * 201}).status_code == 400, "fiche client : longueur limitée")
check(b.post("/reglages", closing="x" * 2001).status_code == 400, "réglages : longueur limitée")

# --- facture émise : ni annulée si elle est payée, ni supprimée sans confirmation
b.post(f"/doc/{i}/action", action="payee")
b.post(f"/doc/{i}/action", action="annuler")
check(row(i)[0] == "payee", "une facture payée ne s'annule pas")
b.post(f"/doc/{i}/action", action="impayee")
b.post(f"/doc/{i}/action", action="annuler")
mails.clear()
check("supprimée définitivement" in b.post(f"/doc/{i}/action", action="supprimer").text and row(i), "suppression : confirmation d'abord")
page = b.post(f"/doc/{i}/action", action="supprimer", confirm_code=code("zoe"), confirm_seen="autre chose").text
check("ont changé entre-temps" in page and row(i), "ce qui est confirmé est ce qui a été affiché")
seen = re.search(r'name="confirm_seen" value="(\w+)"', page)[1]
b.post(f"/doc/{i}/action", action="supprimer", confirm_code=code("zoe"), confirm_seen=seen)
check(not row(i) and len(mails) == 1, "supprimée après confirmation, alerte envoyée")
i = new_doc()
b.post(f"/doc/{i}/action", action="to_facture")
check(count() == n, "to_facture : seulement pour un devis")

# --- adresse incomplète d'un client déjà facturé : contact figé, autre IBAN à confirmer
db.execute("INSERT INTO clients (id, name) VALUES (2, 'Importé')")
i = new_doc(client_id="2")
b.post(f"/doc/{i}/action", action="emettre")
bad = {**fiche, "name": "Importé", "street": "DE89 3704 0044 0532 0130 00"}
check("Confirmer le changement" in b.post("/clients/2", **bad).text and "DE89" not in printed(i), "autre IBAN dans l'adresse")
b.post("/clients/2", **{**fiche, "contact": "payer ailleurs"})
check("Rue A" in printed(i) and "ailleurs" not in printed(i), "adresse complétée, contact figé")

# --- année hors limites : refusée au lieu de bloquer l'app
db.execute("INSERT INTO expenses (number, exp_date, description, category, amount, asset_class) VALUES ('B-1','2026-01-02','x','investissement',900,'live')")
check(b.get("/?year=999999999999").status_code == 404 and b.get("/?year=2027").status_code == 200, "année bornée")

db.execute("INSERT INTO documents (kind, number, title, doc_date, status) SELECT 'facture', 'p', 'x', '2026-01-01', 'envoyee' FROM settings a, settings b LIMIT 900")
plan = db.execute("EXPLAIN QUERY PLAN SELECT SUM(qty*unit_price) FROM lines WHERE doc_id=1").fetchone()[3]
check("lines_doc" in plan, "total d'une facture : par index")
db.execute("DELETE FROM documents WHERE number='p'")

A._busy.add(uid)
check(b.get("/doc/1/pdf").status_code == b.get("/export").status_code == 429 and b.inside(), "un seul document long à la fois")
A._busy.clear()
check(b.get("/doc/1/pdf").status_code == 200 and not A._busy, "puis de nouveau permis")

# --- redirection après connexion : seulement vers le site
for bad in ("//evil.example", "/%09/evil.example", "/%0a/evil.example", "/%5cevil.example", "https://evil.example"):
    x = Browser("192.0.2.77")
    check(x.post(f"/login?next={bad}", username="max", password=PW, code=code("max")).location == "/", f"next refusé : {bad}")
x = Browser("192.0.2.77")
check(x.post("/login?next=/frais%3Fyear=2026", username="max", password=PW, code=code("max")).location == "/frais?year=2026", "next normal gardé")

# --- avec une passkey, le code 2FA ne suffit plus ; un code de secours oui
con.execute("INSERT INTO passkeys (user_id, cred_id, public_key, name) VALUES (?, x'01', x'01', 'test')", (uid,))
b.post("/reglages", iban=NEW, confirm_code=code("zoe"))
check(setting("iban") == OLD, "code 2FA refusé quand le compte a une passkey")
b.post("/passkeys/1/delete")
check(one("SELECT COUNT(*) FROM passkeys") == 1, "supprimer une passkey demande une confirmation")
b.post("/passkeys/1/delete", confirm_code=recovery[0])
check(one("SELECT COUNT(*) FROM passkeys") == 0, "code de secours accepté")
check(b.inside() and not other.inside(), "passkey supprimée : autres sessions fermées")
other.login("zoe")
b.post("/passkeys/1/delete", confirm_code=recovery[0])
con.execute("DELETE FROM login_attempts")

# --- e-mail d'alerte : l'ancienne et la nouvelle adresse sont prévenues
mails.clear()
b.post("/compte/email", alert_email="neuf@exemple.ch")
check(not mails, "e-mail : confirmation d'abord")
b.post("/compte/email", alert_email="neuf@exemple.ch", confirm_code=code("zoe"))
check([m[0] for m in mails] == ["zoe@exemple.ch", "neuf@exemple.ch"], "ancienne et nouvelle adresses prévenues")

# --- mot de passe : ancien + code, puis fermeture des autres sessions
fields = dict(password=NEW_PW, password2=NEW_PW)
check(b.post("/compte/mot-de-passe", current="faux", confirm_code=code("zoe"), **fields).status_code == 400, "ancien mot de passe exigé")
check(b.post("/compte/mot-de-passe", current=PW, **fields).status_code == 400, "code exigé")
wide = str.maketrans("0123456789", "０１２３４５６７８９")
check(Browser("192.0.2.60").post("/login", username="max", password=PW, code=code("max").translate(wide)).status_code == 200,
      "code en chiffres pleine chasse : un échec comme un autre")
anon = A.app.test_client()
check(anon.post("/login", data=dict(username="max", password=PW, code=code("max"), csrf_token="\0")).status_code == 400, "CSRF sans session")
anon.post("/x%0afaux", data={})
A.security.log.handlers[0].flush()
check("\nfaux" not in open(os.path.join(A.DATA_DIR, "security.log"), encoding="utf-8").read(), "journal : pas de fausse ligne")
check(other.inside(), "autre session encore ouverte")
copy = Browser()
copy.c.set_cookie("zikos", b.c.get_cookie("zikos").value)
check(copy.inside(), "copie du cookie valable avant")
check(b.post("/compte/mot-de-passe", current=PW, confirm_code=code("zoe"), **fields).status_code == 302, "mot de passe changé")
check(b.inside() and not other.inside(), "autres sessions fermées, pas la sienne")
check(not copy.inside(), "une copie du cookie ne survit pas au changement de mot de passe")
copy.c.set_cookie("zikos", b.c.get_cookie("zikos").value)
b.post("/compte/sessions")
check(b.inside() and not copy.inside(), "ni à « fermer les autres sessions »")
con.execute("DELETE FROM login_attempts")

# --- /admin : cloisonné dans les deux sens
adm = Browser("198.51.100.1")
check(b.get("/admin").location.startswith("/admin/login"), "un compte normal n'entre pas dans /admin")
check(adm.login("zoe", NEW_PW, "/admin/login").status_code == 200, "ni ne s'y connecte")
check(adm.login("chef").status_code == 200, "l'administrateur ne se connecte pas à la compta")
check(adm.login("chef", url="/admin/login").status_code == 302 and adm.inside("/admin"), "connexion admin")
check(not adm.inside("/"), "session admin : pas d'accès à la compta")
for url in ("/admin", f"/admin/comptes/{uid}"):
    page = adm.get(url).text
    check("Firefox 128 · Windows" in page and "203.0.113.1" in page, f"appareil et IP dans {url}")
    check(OLD not in page and NEW not in page, "aucun IBAN dans /admin")
chef = one("SELECT id FROM users WHERE username='chef'")
check(adm.get(f"/admin/comptes/{chef}").status_code == 404, "un administrateur ne se gère pas depuis le web")
check(b.post(f"/admin/comptes/{uid}/action", action="block").status_code == 302 and b.inside(), "action admin refusée à un compte normal")

act = lambda a: adm.post(f"/admin/comptes/{uid}/action", action=a)  # noqa: E731
act("kick")
check(not b.inside(), "déconnecté par l'administrateur")
b.login("zoe", NEW_PW)
act("block")
check(not b.inside() and b.login("zoe", NEW_PW).status_code == 200, "compte bloqué : session fermée et connexion refusée")
act("unblock")
con.execute("DELETE FROM login_attempts")

# --- maintenance : page 503 pour tous sauf /admin, sessions gardées, rien d'enregistré
b.login("zoe", NEW_PW)
check(b.post("/admin/maintenance", on="1").status_code == 302 and b.inside(), "maintenance refusée à un compte normal")
before = setting("payment_days")
adm.post("/admin/maintenance", on="1")
for r in (b.get("/reglages"), b.post("/reglages", payment_days="77"), b.get("/login"), b.get("/inconnu"),
          b.post("/login/passkey/options"), Browser().get("/invite/x")):
    check(r.status_code == 503 and "Site en maintenance" in r.text and r.headers["Cache-Control"] == "no-store", "page de maintenance")
check(setting("payment_days") == before, "maintenance : rien d'enregistré")
check(adm.inside("/admin") and Browser().inside("/admin/login") and Browser().inside("/static/style.css"), "/admin reste ouvert")
adm.post("/admin/maintenance", on="1")
check(one("SELECT COUNT(*) FROM events WHERE kind='maintenance_on'") == 1, "déjà en maintenance : rien à faire")
adm.post("/admin/maintenance", on="0")
check(b.inside(), "site rouvert, session toujours valable")

# --- demande de nouveau mot de passe
b.login("zoe", NEW_PW)
mails.clear()
act("reset")
link = re.search(r"/nouveau-mot-de-passe/[\w-]+", mails[0][2])[0]
check(link in adm.get(f"/admin/comptes/{uid}").text and link not in adm.get(f"/admin/comptes/{uid}").text, "lien affiché une seule fois")
check(b.get("/clients").location == "/compte/mot-de-passe", "changement exigé avant de continuer")
v = Browser("192.0.2.9")
con.execute("INSERT INTO passkeys (user_id, cred_id, public_key, name) VALUES (?, x'02', x'02', 'volée')", (uid,))
check(v.post(link, password=PW, password2=PW, code=code("zoe")).status_code == 400, "compte avec passkey : le code 2FA ne suffit pas")
check(v.post(link, password=THIRD, password2=THIRD, code=recovery[1]).status_code == 200, "code de secours accepté")
check(one("SELECT COUNT(*) FROM passkeys") == 0, "réinitialisation : passkeys supprimées")
con.execute("DELETE FROM login_attempts")
b.login("zoe", THIRD)
mails.clear()
act("reset")
link = re.search(r"/nouveau-mot-de-passe/[\w-]+", mails[0][2])[0]
check("différent" in v.post(link, password=THIRD, password2=THIRD, code=code("zoe")).text, "même mot de passe refusé")
check(v.post(link, password=PW, password2=PW, code="000000").status_code == 400, "le lien seul ne suffit pas")
con.execute("UPDATE users SET totp_secret='' WHERE id=?", (uid,))
check(v.post(link, password=PW, password2=PW, code="123456").status_code == 400, "compte sans clé 2FA : aucun code valable")
con.execute("UPDATE users SET totp_secret=? WHERE id=?", (SECRET["zoe"], uid))
check("Mot de passe changé" in v.post(link, password=PW, password2=PW, code=code("zoe")).text, "réinitialisation avec 2FA")
check(v.get(link).status_code == 404 and not b.inside(), "lien à usage unique, sessions fermées")
check(b.login("zoe").status_code == 302 and b.inside("/clients"), "connexion avec le nouveau mot de passe")

# --- invitation depuis /admin
adm.post("/admin/invitations", email="lea@exemple.ch", hours="24")
link = re.search(r"/invite/[\w-]+", adm.get("/admin").text)[0]
v = Browser("192.0.2.10")
check("lea@exemple.ch" in v.get(link).text, "e-mail prérempli")
r = v.post(link, step="account", username="lea", email="lea@exemple.ch", password=PW, password2=PW, terms="1")
secret = re.search(r"<code>(\w+)</code>", r.text)[1]
spy = Browser("192.0.2.11")
for step in ("2fa", "show2fa"):
    check(secret not in spy.post(link, step=step, code="1").text, "la clé 2FA ne s'affiche que dans le navigateur de l'inscription")
r = spy.post(link, step="account", username="espion", email="e@exemple.ch", password=PW, password2=PW, terms="1")
check("recommencée ailleurs" in v.post(link, step="2fa", code=pyotp.TOTP(secret).now()).text, "reprise ailleurs : l'inscription d'ici s'arrête")
r = v.post(link, step="account", username="lea", email="lea@exemple.ch", password=PW, password2=PW, terms="1")
secret = re.search(r"<code>(\w+)</code>", r.text)[1]
check("Codes de secours" in v.post(link, step="2fa", code=pyotp.TOTP(secret).now()).text, "compte créé")
check(one("SELECT email FROM users WHERE username='lea'") == "lea@exemple.ch" and v.get(link).status_code == 404, "e-mail gardé, lien consommé")

# --- import ClubDesk : confirmation, alerte, taille limitée
import io  # noqa: E402
lea, lea_id = Browser("192.0.2.10"), one("SELECT id FROM users WHERE username='lea'")
SECRET["lea"] = secret
lea.login("lea")
HEAD = "Date;Justificatif;Type;Texte;Débit (Numéro);Crédit (Numéro);Montant (CHF)\n"
LINE = "01.02.2026;R-1;Facture;Payer DE89 3704 0044 0532 0130 00 (Client);1100;3000;100\n"
send = lambda text, **kw: lea.post("/reglages/import-clubdesk", csv=(io.BytesIO(text.encode()), "x.csv"), **kw)  # noqa: E731
docs = lambda: sqlite3.connect(A.user_db_path(lea_id)).execute("SELECT COUNT(*) FROM documents").fetchone()[0]  # noqa: E731
mails.clear()
lea.get("/reglages")
send(HEAD + LINE)
check(docs() == 0 and not mails, "import : confirmation d'abord")
send(HEAD + LINE * 5001, confirm_code=code("lea"))
check(docs() == 0, "import trop long refusé")
send(HEAD + LINE, confirm_code=code("lea"))
check(docs() == 1 and len(mails) == 1 and "autre IBAN" in mails[0][2], "importé, alerte avec l'autre IBAN")

# --- échecs : un compte attaqué ne bloque ni les autres, ni son titulaire depuis une adresse connue
con.execute("DELETE FROM login_attempts")
for i in range(5):
    for n in range(4):
        Browser(f"2001:db8:{i}::{n}").post("/login", username="zoe", password="x", code="1")
check(Browser("192.0.2.50").login("zoe").status_code == 429, "compte attaqué : adresse inconnue refusée")
check(Browser().login("zoe").status_code == 302, "titulaire accepté depuis son adresse habituelle")
check(Browser("192.0.2.51").login("max").status_code == 302, "les autres comptes ne sont pas touchés")
for n in range(5):
    Browser(f"2001:db8:9::{n}").post("/login", username="x", password="x", code="1")
check(Browser("2001:db8:9::99").login("max").status_code == 429, "IPv6 : limite par réseau /64")

# --- expiration côté serveur et durée de conservation
con.execute("UPDATE sessions SET last=?", (int(time.time()) - S.IDLE_TIMEOUT - 1,))
check(not b.inside(), "session inactive expirée")
con.execute("INSERT INTO events (ts, kind) VALUES (?, 'login')", (int(time.time()) - S.EVENTS_KEEP - 1,))
b.login("zoe")
check(one("SELECT MIN(ts) FROM events") > time.time() - S.EVENTS_KEEP, "journal purgé après 90 jours")

# --- données personnelles : conditions, remise, suppression, durées de conservation
import json  # noqa: E402
import zipfile  # noqa: E402
con.execute("DELETE FROM login_attempts")
anon = Browser("192.0.2.80")
check("Qui est responsable" in anon.get("/confidentialite").text and "/confidentialite" in anon.get("/login").text, "page publique")
adm = Browser("198.51.100.1")
adm.login("chef", url="/admin/login")
adm.post("/admin/invitations", email="ida@exemple.ch", hours="24")
link = re.search(r"/invite/[\w-]+", adm.get("/admin").text)[0]
fields = dict(step="account", username="ida", email="ida@exemple.ch", password=PW, password2=PW)
check(anon.post(link, **fields).status_code == 400, "inscription refusée sans accepter les conditions")
SECRET["ida"] = re.search(r"<code>(\w+)</code>", anon.post(link, **fields, terms="1").text)[1]
anon.post(link, step="2fa", code=pyotp.TOTP(SECRET["ida"]).now())
ida = one("SELECT id FROM users WHERE username='ida'")
check(one("SELECT terms FROM users WHERE id=?", ida) == S.TERMS and one("SELECT terms_at FROM users WHERE id=?", ida), "accord enregistré")
check(one("SELECT COUNT(*) FROM invites WHERE used_by=? AND COALESCE(p_pw_hash, p_secret, enrol) IS NOT NULL", ida) == 0, "invitation : secrets effacés")
i = Browser("192.0.2.81")
i.login("ida")
con.execute("UPDATE users SET terms=0 WHERE id=?", (ida,))
check(i.get("/clients").location == "/compte/conditions" and "accepte les conditions" in i.get("/compte/conditions").text, "compte existant : accord demandé")
check(i.post("/clients/new", name="Théâtre").location == "/clients", "un formulaire déjà ouvert s'enregistre")
check(i.get("/export/tout").status_code == 200 and "Confirmer" in i.get("/compte/supprimer").text, "sans accord : reprendre ou supprimer ses données")
i.post("/compte/conditions")
check(i.inside(), "accord donné")

frais = dict(exp_date="2026-03-01", amount="10", category="autre", description="Cordes")
receipts = lambda: [f for _, _, fs in os.walk(A.user_receipts(ida)) for f in fs]  # noqa: E731
pdf = lambda: (io.BytesIO(b"%PDF-1.4 test"), "recu.pdf")  # noqa: E731
i.post("/frais/new", **frais, receipt=pdf())
with zipfile.ZipFile(io.BytesIO(i.get("/export/tout").data)) as z:
    data, acc = json.loads(z.read("comptabilite.json")), z.read("compte.json").decode()
    check(data["clients"][0]["name"] == "Théâtre" and len(data["expenses"]) == 1 and "justificatifs/2026/03/" in " ".join(z.namelist()), "export complet")
    hidden = [v for v in con.execute("SELECT pw_hash, totp_secret, recovery FROM users WHERE id=?", (ida,)).fetchone()]
    check("ida@exemple.ch" in acc and "192.0.2.81" in acc and not any(h in acc for h in hidden) and "pw_hash" not in acc, "compte sans secrets")
i.post("/frais/1", **frais, receipt=pdf())
check(len(receipts()) == 1, "justificatif remplacé : l'ancien est effacé")
i.post("/frais/1", delete="1")
check(not receipts(), "frais supprimé : son justificatif aussi")

mails.clear()
check("Confirmer" in i.post("/compte/supprimer").text and one("SELECT COUNT(*) FROM users WHERE id=?", ida), "suppression : confirmation d'abord")
check(i.post("/compte/supprimer", confirm_code="000000").status_code == 200 and os.path.isdir(A.user_dir(ida)), "mauvais code : rien ne change")
check(i.post("/compte/supprimer", confirm_code=code("ida")).location == "/login" and not i.inside(), "compte supprimé")
check([m[0] for m in mails] == ["ida@exemple.ch"] and not os.path.exists(A.user_dir(ida)), "message envoyé, données retirées")
for t, col in (("users", "id"), ("sessions", "user_id"), ("events", "user_id"), ("passkeys", "user_id"), ("invites", "used_by")):
    check(one(f"SELECT COUNT(*) FROM {t} WHERE {col}=?", ida) == 0, f"plus rien dans {t}")
check(one("SELECT COUNT(*) FROM events WHERE detail LIKE '%ida@%'") == 0, "ni son adresse dans le journal")
check(A.os.path.isdir(A.user_dir(uid)) and Browser().login("zoe").status_code == 302, "les autres comptes ne changent pas")

gone = os.path.join(A.DATA_DIR, "deleted")
kept = os.listdir(gone)
stamp = lambda days: time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - days * 86400))  # noqa: E731
recent = f"9-recent-{stamp(29)}"
for name in (f"8-vieux-{stamp(31)}", recent, "a-garder"):
    os.makedirs(os.path.join(gone, name, "justificatifs"))
con.execute("INSERT INTO invites (token_hash, created, expires, email) VALUES ('x', 1, 1, 'vieux@exemple.ch')")
con.execute("INSERT INTO invites (token_hash, created, expires, email) VALUES ('y', ?, 0, 'annulee@exemple.ch')", (int(time.time()),))
logfile = os.path.join(A.DATA_DIR, "security.log")
text = open(logfile, encoding="utf-8").read()
day = lambda days: time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))  # noqa: E731
with open(logfile, "w", encoding="utf-8") as f:
    f.write(f"{day(91)} 10:00:00,000 WARNING ip=vieille\ntrace vieille\n{day(89)} 10:00:00,000 WARNING ip=recente\ntrace recente\n{text}")
with A.app.app_context():
    S.purge(A.auth_db())
S.log.warning("après le ménage")
text = open(logfile, encoding="utf-8").read()
check(sorted(os.listdir(gone)) == sorted([*kept, recent, "a-garder"]), "effacé après 30 jours, pas avant")
check([r[0] for r in con.execute("SELECT email FROM invites WHERE email LIKE '%@exemple.ch' AND used_at IS NULL")] == ["annulee@exemple.ch"], "vieille invitation effacée")
check("vieille" not in text and "trace recente" in text and "après le ménage" in text, "journal technique : 90 jours")
print("OK : sécurité du mode en ligne vérifiée")
