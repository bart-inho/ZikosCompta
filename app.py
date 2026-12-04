"""ZikosCompta - compta simple pour musicien indépendant.
Lancer : python zikos.py  (ouvre le navigateur ; voir README.md)
"""
import hmac
import os
import re
import sqlite3
import tempfile
import time
import zipfile
from datetime import date, datetime, timedelta

import pyotp
import segno
from werkzeug.security import generate_password_hash
from werkzeug.utils import secure_filename
from flask import (Flask, abort, g, redirect, render_template, request,
                   send_file, send_from_directory, session, url_for, flash)
from markupsafe import Markup

import import_clubdesk as clubdesk
import passkeys
import security

BASE = os.environ.get("ZIKOS_HOME") or os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
# Comptes (identifiants, 2FA, tentatives de connexion) : une base centrale sans données comptables
AUTH_DB = os.path.join(DATA_DIR, "auth.db")
# Données de chaque compte : data/users/<id>/zikos.db + data/users/<id>/justificatifs/
USERS_DIR = os.path.join(DATA_DIR, "users")
# Ancienne version mono-compte (migrée au démarrage vers le premier compte)
LEGACY_DB = os.path.join(DATA_DIR, "zikos.db")
LEGACY_RECEIPTS = os.path.join(BASE, "justificatifs")

app = Flask(__name__)

# Catégories volontairement simples
LINE_CATS = {"prestation": "Prestation (revenu)", "defraiement": "Défraiement / frais refacturés"}
EXPENSE_CATS = {
    "transport": "Transports / déplacements",
    "carburant": "Carburant",
    "repas": "Repas",
    "materiel": "Matériel (petit, < 1000 CHF)",
    "investissement": "Matériel durable (investissement)",
    "logiciel": "Logiciels / abonnements",
    "local": "Loyer studio / local",
    "autre": "Autres frais",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS clients (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, contact TEXT, street TEXT, house_no TEXT,
  zip TEXT, city TEXT, country TEXT DEFAULT 'CH', email TEXT);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL,          -- 'facture' | 'devis'
  number TEXT, client_id INTEGER REFERENCES clients(id), title TEXT,
  doc_date TEXT, due_date TEXT, event_date TEXT, intro TEXT,
  status TEXT NOT NULL DEFAULT 'brouillon',            -- facture: brouillon/envoyee/payee/annulee ; devis: brouillon/envoye/accepte/refuse
  paid_date TEXT, source_id INTEGER);
CREATE TABLE IF NOT EXISTS lines (
  id INTEGER PRIMARY KEY, doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
  pos INTEGER, description TEXT, qty REAL, unit_price REAL, category TEXT DEFAULT 'prestation');
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY, number TEXT, exp_date TEXT, description TEXT, category TEXT,
  amount REAL, receipt TEXT, supplier TEXT);
-- closing_bank : solde réel au 31.12 (compte séparé uniquement ; NULL = pas saisi)
CREATE TABLE IF NOT EXISTS years (year INTEGER PRIMARY KEY, opening_bank REAL DEFAULT 0, closing_bank REAL);
"""
# Colonnes ajoutées après coup : ajoutées aux bases existantes au premier accès
ADDED_COLUMNS = {"expenses": {"supplier": "TEXT"}, "years": {"closing_bank": "REAL"}}
BANK_MODES = {"mixte": "Un seul compte (privé et activité mélangés)",
              "separe": "Compte bancaire séparé pour l'activité"}

DEFAULT_SETTINGS = {
    # Valeurs neutres : les vraies coordonnées se saisissent dans Réglages (stockées dans data/)
    "name": "Prénom Nom", "street": "Rue", "house_no": "1",
    "zip": "1000", "city": "Lausanne", "iban": "CH00 0000 0000 0000 0000 0",
    "email": "", "phone": "", "payment_days": "30",
    "next_invoice": "1", "next_quote": "1", "next_expense": "1",
    "intro_facture": "Pour le paiement de la facture dans le délai fixé, nous vous remercions d'avance.",
    "intro_devis": "Nous avons le plaisir de vous soumettre l'offre suivante.",
    "closing": "Meilleures salutations",
    # mixte : l'activité n'a pas de compte à elle (recettes = prélèvements, frais = apports)
    "bank_mode": "mixte",
}


# ---------------------------------------------------------------- DB helpers
def _private(path):
    try:  # lecture réservée au propriétaire (sans effet sous Windows)
        os.chmod(path, 0o700 if os.path.isdir(path) else 0o600)
    except OSError:
        pass


def user_dir(uid):
    # int() : le chemin ne dépend que d'un entier, jamais d'une saisie
    return os.path.join(USERS_DIR, str(int(uid)))


def user_db_path(uid):
    return os.path.join(user_dir(uid), "zikos.db")


def user_receipts(uid):
    return os.path.join(user_dir(uid), "justificatifs")


def init_user_data(uid):
    """Crée (si besoin) le dossier, la base et les réglages par défaut d'un compte."""
    for p in (USERS_DIR, user_dir(uid), user_receipts(uid)):
        os.makedirs(p, exist_ok=True)
        _private(p)
    con = sqlite3.connect(user_db_path(uid))
    con.executescript(SCHEMA)
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    for k, v in DEFAULT_SETTINGS.items():
        con.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", (k, v))
    con.commit()
    con.close()
    _private(user_db_path(uid))


USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,40}$")
# Mode local : nom de profil libre (« Les Zikos », « Trio Jazz »…), sans caractères de contrôle
PROFILE_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,40}$")


def create_account(con, name, pw_hash, totp_secret, recovery_hashed, invite_hash=None, used_step=0):
    """Crée un compte et son dossier de données, en une transaction. Renvoie l'id.
    Avec invite_hash, l'invitation est consommée dans la même transaction (une seule fois).
    used_step : pas TOTP déjà utilisé (le code saisi à l'invitation ne resservira pas à la connexion).
    Lève ValueError (message affichable) si c'est impossible."""
    if not (PROFILE_RE if security.LOCAL else USERNAME_RE).match(name or ""):
        raise ValueError("Nom du profil : 1 à 40 caractères." if security.LOCAL else
                         "Nom d'utilisateur : 3 à 40 caractères (lettres, chiffres, . _ -).")
    try:
        cur = con.execute("INSERT INTO users (username,pw_hash,totp_secret,last_totp_step,recovery) VALUES (?,?,?,?,?)",
                          (name, pw_hash, totp_secret, used_step, recovery_hashed))
    except sqlite3.IntegrityError:
        con.rollback()
        raise ValueError("Ce nom est déjà pris.")
    uid = cur.lastrowid
    if invite_hash:
        used = con.execute("UPDATE invites SET used_at=?, used_by=? WHERE token_hash=? AND used_at IS NULL AND expires>?",
                           (int(time.time()), uid, invite_hash, int(time.time()))).rowcount
        if not used:
            con.rollback()
            raise ValueError("Invitation déjà utilisée ou expirée.")
    # Un identifiant ne doit jamais retomber sur les données d'un autre compte
    if os.path.exists(user_db_path(uid)):
        con.rollback()
        raise ValueError(f"{user_dir(uid)} existe déjà : déplace-le avant de créer un compte.")
    init_user_data(uid)
    con.commit()
    return uid


_ready = set()


def db():
    """Base du compte connecté, et uniquement celle-là."""
    if "db" not in g:
        uid = session.get("uid")
        if not uid:
            abort(403)
        if uid not in _ready:
            init_user_data(uid)
            _ready.add(uid)
        g.db = sqlite3.connect(user_db_path(uid))
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def auth_db():
    if "auth" not in g:
        g.auth = sqlite3.connect(AUTH_DB)
        g.auth.row_factory = sqlite3.Row
    return g.auth


def receipts_dir():
    return user_receipts(session["uid"])


@app.teardown_appcontext
def close_db(_):
    for k in ("db", "auth"):
        d = g.pop(k, None)
        if d:
            d.close()


security.init_app(app, DATA_DIR, auth_db)
passkeys.init_app(app, auth_db)


def migrate_legacy():
    """Ancienne version : data/zikos.db contenait comptes + données, justificatifs/ à la racine.
    Les comptes passent dans auth.db, les données au premier compte (data/users/<id>/)."""
    if os.path.exists(AUTH_DB) or not os.path.exists(LEGACY_DB):
        return
    con = sqlite3.connect(LEGACY_DB)
    security.ensure_schema(con)
    users = con.execute("SELECT id, username, pw_hash, totp_secret, last_totp_step, recovery FROM users ORDER BY id").fetchall()
    if not users:  # jamais utilisée : rien à migrer
        con.close()
        return
    owner = users[0][0]
    tmp = AUTH_DB + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    auth = sqlite3.connect(tmp)
    security.ensure_schema(auth)
    auth.executemany("INSERT INTO users (id, username, pw_hash, totp_secret, last_totp_step, recovery) VALUES (?,?,?,?,?,?)", users)
    auth.commit()
    auth.close()
    # Les identifiants ne restent pas dans la base de données comptables
    con.execute("DROP TABLE users")
    con.execute("DROP TABLE IF EXISTS login_attempts")
    con.commit()
    con.close()
    os.makedirs(user_dir(owner), exist_ok=True)
    os.replace(LEGACY_DB, user_db_path(owner))
    if os.path.isdir(LEGACY_RECEIPTS) and not os.path.exists(user_receipts(owner)):
        os.replace(LEGACY_RECEIPTS, user_receipts(owner))
    os.replace(tmp, AUTH_DB)  # en dernier : marque la migration comme terminée
    print(f"ZikosCompta : données migrées vers le compte {users[0][1]!r} ({user_dir(owner)})")


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    migrate_legacy()
    con = sqlite3.connect(AUTH_DB)
    security.ensure_schema(con)
    con.commit()
    con.close()
    _private(AUTH_DB)


def settings():
    return {r["key"]: r["value"] for r in db().execute("SELECT * FROM settings")}


def next_number(key):
    s = settings()
    n = int(s[key])
    db().execute("UPDATE settings SET value=? WHERE key=?", (str(n + 1), key))
    return n


def doc_total(doc_id):
    r = db().execute("SELECT COALESCE(SUM(qty*unit_price),0) t FROM lines WHERE doc_id=?", (doc_id,)).fetchone()
    return round(r["t"], 2)


# ---------------------------------------------------------------- filters
@app.template_filter("chf")
def chf(v):
    v = float(v or 0)
    s = f"{abs(v):,.2f}".replace(",", "'")
    return ("-" if v < 0 else "") + s


@app.template_filter("dch")
def dch(v):
    """ISO -> JJ.MM.AAAA"""
    if not v:
        return ""
    try:
        return datetime.strptime(v, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return v


@app.template_filter("ts")
def ts(v):
    """Horodatage Unix -> JJ.MM.AAAA"""
    return datetime.fromtimestamp(int(v)).strftime("%d.%m.%Y") if v else ""


@app.context_processor
def inject():
    return {"LINE_CATS": LINE_CATS, "EXPENSE_CATS": EXPENSE_CATS, "BANK_MODES": BANK_MODES, "today": date.today().isoformat()}


# ---------------------------------------------------------------- Dashboard
@app.route("/")
def index():
    year = int(request.args.get("year", date.today().year))
    r = report_data(year)
    open_inv = db().execute("""SELECT d.*, c.name cname FROM documents d LEFT JOIN clients c ON c.id=d.client_id
        WHERE kind='facture' AND status='envoyee' ORDER BY due_date""").fetchall()
    open_inv = [dict(d, total=doc_total(d["id"]), late=(d["due_date"] or "9") < date.today().isoformat()) for d in open_inv]
    return render_template("index.html", r=r, year=year, open_inv=open_inv)


# ---------------------------------------------------------------- Clients
@app.route("/clients")
def clients():
    rows = db().execute("""SELECT c.*, (SELECT COUNT(*) FROM documents d WHERE d.client_id=c.id) ndocs
                           FROM clients c ORDER BY c.name COLLATE NOCASE""").fetchall()
    return render_template("clients.html", clients=rows)


@app.route("/clients/<int:cid>/supprimer", methods=["POST"])
def client_delete(cid):
    """Supprime un client sans facture ni devis. Les documents se conservent 10 ans :
    un client qui en a reste dans la liste (sinon ses factures perdraient leur destinataire)."""
    c = db().execute("SELECT * FROM clients WHERE id=?", (cid,)).fetchone()
    if not c:
        abort(404)
    n = db().execute("SELECT COUNT(*) FROM documents WHERE client_id=?", (cid,)).fetchone()[0]
    if n:
        flash(f"« {c['name']} » a {n} facture(s) ou devis : impossible de le supprimer.")
    else:
        db().execute("DELETE FROM clients WHERE id=?", (cid,))
        db().commit()
        flash(f"Client « {c['name']} » supprimé.")
    return redirect(url_for("clients"))


@app.route("/clients/new", methods=["GET", "POST"])
@app.route("/clients/<int:cid>", methods=["GET", "POST"])
def client_edit(cid=None):
    c = db().execute("SELECT * FROM clients WHERE id=?", (cid,)).fetchone() if cid else None
    if request.method == "POST":
        f = request.form
        vals = [f.get(k, "").strip() for k in ("name", "contact", "street", "house_no", "zip", "city", "country", "email")]
        if cid:
            db().execute("UPDATE clients SET name=?,contact=?,street=?,house_no=?,zip=?,city=?,country=?,email=? WHERE id=?", vals + [cid])
        else:
            db().execute("INSERT INTO clients (name,contact,street,house_no,zip,city,country,email) VALUES (?,?,?,?,?,?,?,?)", vals)
        db().commit()
        return redirect(security.safe_next(request.args.get("next")) or url_for("clients"))
    ndocs = db().execute("SELECT COUNT(*) FROM documents WHERE client_id=?", (cid,)).fetchone()[0] if c else 0
    return render_template("client_form.html", c=c, ndocs=ndocs)


# ---------------------------------------------------------------- Documents (factures / devis)
@app.route("/<kind>s")
def doc_list(kind):
    if kind not in ("facture", "devis"):
        abort(404)
    year = request.args.get("year", str(date.today().year))
    rows = db().execute("""SELECT d.*, c.name cname FROM documents d LEFT JOIN clients c ON c.id=d.client_id
        WHERE kind=? AND substr(doc_date,1,4)=? ORDER BY doc_date DESC, id DESC""", (kind, year)).fetchall()
    rows = [dict(d, total=doc_total(d["id"])) for d in rows]
    return render_template("doc_list.html", docs=rows, kind=kind, year=year)


@app.route("/doc/new/<kind>", methods=["GET", "POST"])
@app.route("/doc/<int:did>/edit", methods=["GET", "POST"])
def doc_edit(kind=None, did=None):
    d = db().execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone() if did else None
    if not d and kind not in ("facture", "devis"):
        abort(404)
    if d:
        kind = d["kind"]
        if d["status"] == "payee":
            flash("Facture payée : elle n'est plus modifiable.")
            return redirect(url_for("doc_view", did=did))
    s = settings()
    if request.method == "POST":
        f = request.form
        fields = (f["client_id"] or None, f["title"].strip(), f["doc_date"], f.get("due_date") or None,
                  f.get("event_date") or None, f.get("intro", ""))
        if d:
            db().execute("UPDATE documents SET client_id=?,title=?,doc_date=?,due_date=?,event_date=?,intro=? WHERE id=?", fields + (did,))
        else:
            cur = db().execute("INSERT INTO documents (kind,client_id,title,doc_date,due_date,event_date,intro) VALUES (?,?,?,?,?,?,?)", (kind,) + fields)
            did = cur.lastrowid
        db().execute("DELETE FROM lines WHERE doc_id=?", (did,))
        pos = 0
        for desc, qty, price, cat in zip(f.getlist("l_desc"), f.getlist("l_qty"), f.getlist("l_price"), f.getlist("l_cat")):
            if not desc.strip():
                continue
            if cat not in LINE_CATS:
                raise ValueError("catégorie")
            pos += 1
            db().execute("INSERT INTO lines (doc_id,pos,description,qty,unit_price,category) VALUES (?,?,?,?,?,?)",
                         (did, pos, desc.strip(), float(qty or 1), float(price or 0), cat))
        db().commit()
        return redirect(url_for("doc_view", did=did))
    lines = db().execute("SELECT * FROM lines WHERE doc_id=? ORDER BY pos", (did,)).fetchall() if did else []
    today = date.today()
    defaults = {"doc_date": today.isoformat(),
                "due_date": (today + timedelta(days=int(s["payment_days"]))).isoformat(),
                "intro": s["intro_" + kind]}
    cl = db().execute("SELECT * FROM clients ORDER BY name").fetchall()
    return render_template("doc_form.html", d=d, kind=kind, lines=lines, clients=cl, defaults=defaults)


@app.route("/doc/<int:did>")
def doc_view(did):
    d, c, lines = load_doc(did)
    return render_template("doc_view.html", d=d, c=c, lines=lines, total=doc_total(did))


def load_doc(did):
    d = db().execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone() or abort(404)
    c = db().execute("SELECT * FROM clients WHERE id=?", (d["client_id"],)).fetchone()
    lines = db().execute("SELECT * FROM lines WHERE doc_id=? ORDER BY pos", (did,)).fetchall()
    return d, c, lines


@app.route("/doc/<int:did>/action", methods=["POST"])
def doc_action(did):
    d = db().execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone() or abort(404)
    a = request.form["action"]
    if a == "emettre":  # attribue le numéro définitif
        if not d["number"]:
            key = "next_invoice" if d["kind"] == "facture" else "next_quote"
            prefix = "" if d["kind"] == "facture" else "D-"
            db().execute("UPDATE documents SET number=? WHERE id=?", (f"{prefix}{next_number(key)}", did))
        db().execute("UPDATE documents SET status=? WHERE id=?", ("envoyee" if d["kind"] == "facture" else "envoye", did))
    elif a == "payee":
        db().execute("UPDATE documents SET status='payee', paid_date=? WHERE id=?", (request.form.get("paid_date") or date.today().isoformat(), did))
    elif a == "impayee":
        db().execute("UPDATE documents SET status='envoyee', paid_date=NULL WHERE id=?", (did,))
    elif a == "annuler":
        db().execute("UPDATE documents SET status='annulee' WHERE id=?", (did,))
    elif a in ("accepte", "refuse"):
        db().execute("UPDATE documents SET status=? WHERE id=?", (a, did))
    elif a == "supprimer" and d["status"] == "brouillon":
        db().execute("DELETE FROM documents WHERE id=?", (did,))
        db().commit()
        return redirect(url_for("doc_list", kind=d["kind"]))
    elif a == "to_facture":  # devis -> nouvelle facture brouillon
        s = settings()
        today = date.today()
        cur = db().execute("""INSERT INTO documents (kind,client_id,title,doc_date,due_date,event_date,intro,source_id)
            VALUES ('facture',?,?,?,?,?,?,?)""", (d["client_id"], d["title"], today.isoformat(),
            (today + timedelta(days=int(s["payment_days"]))).isoformat(), d["event_date"], s["intro_facture"], did))
        new = cur.lastrowid
        db().execute("""INSERT INTO lines (doc_id,pos,description,qty,unit_price,category)
            SELECT ?,pos,description,qty,unit_price,category FROM lines WHERE doc_id=?""", (new, did))
        db().execute("UPDATE documents SET status='accepte' WHERE id=?", (did,))
        db().commit()
        flash("Facture créée à partir du devis : vérifie et modifie les lignes si besoin.")
        return redirect(url_for("doc_edit", did=new))
    db().commit()
    return redirect(url_for("doc_view", did=did))


@app.route("/doc/<int:did>/print")
def doc_print(did):
    d, c, lines = load_doc(did)
    s = settings()
    total = doc_total(did)
    qr = None
    if d["kind"] == "facture" and total > 0:
        qr = Markup(qr_svg(qr_payload(s, c, d, total)))
    return render_template("doc_print.html", d=d, c=c, lines=lines, total=total, s=s, qr=qr)


# ---------------------------------------------------------------- QR-facture suisse
def qr_payload(s, c, d, total):
    info = f"N° de facture: {d['number'] or ''} {d['title'] or ''}".strip()[:140]
    c = c or {}
    g_ = lambda k: (c[k] if c and c[k] else "")
    lines = [
        "SPC", "0200", "1", s["iban"].replace(" ", ""),
        "S", s["name"][:70], s["street"][:70], s["house_no"][:16], s["zip"][:16], s["city"][:35], "CH",
        "", "", "", "", "", "", "",
        f"{total:.2f}", "CHF",
    ]
    # Débiteur seulement si l'adresse est complète (sinon QR invalide pour la banque : le payeur la saisit lui-même)
    if c and g_("name") and g_("zip") and g_("city"):
        lines += ["S", g_("name")[:70], g_("street")[:70], g_("house_no")[:16], g_("zip")[:16], g_("city")[:35], g_("country") or "CH"]
    else:
        lines += ["", "", "", "", "", "", ""]
    lines += ["NON", "", info, "EPD"]
    return "\r\n".join(lines)


def qr_svg(payload):
    q = segno.make(payload, error="m", micro=False, encoding="utf-8")
    svg = q.svg_inline(scale=1, border=0, dark="#000")
    n = q.symbol_size(scale=1, border=0)[0]
    # croix suisse (7mm sur 46mm) superposée
    cs = n * 7 / 46
    o = (n - cs) / 2
    u = cs / 7  # unité
    cross = (f'<rect x="{o}" y="{o}" width="{cs}" height="{cs}" fill="#fff"/>'
             f'<rect x="{o+u*0.5}" y="{o+u*0.5}" width="{u*6}" height="{u*6}" fill="#000"/>'
             f'<rect x="{o+u*3}" y="{o+u*1.6}" width="{u}" height="{u*3.8}" fill="#fff"/>'
             f'<rect x="{o+u*1.6}" y="{o+u*3}" width="{u*3.8}" height="{u}" fill="#fff"/>')
    svg = re.sub(r'width="\d+" height="\d+"', f'width="46mm" height="46mm" viewBox="0 0 {n} {n}"', svg, count=1)
    return svg.replace("</svg>", cross + "</svg>")


# ---------------------------------------------------------------- Frais
@app.route("/frais")
def expenses():
    year = request.args.get("year", str(date.today().year))
    rows = db().execute("SELECT * FROM expenses WHERE substr(exp_date,1,4)=? ORDER BY exp_date DESC, id DESC", (year,)).fetchall()
    return render_template("expenses.html", rows=rows, year=year, total=sum(r["amount"] for r in rows))


@app.route("/frais/new", methods=["GET", "POST"])
@app.route("/frais/<int:eid>", methods=["GET", "POST"])
def expense_edit(eid=None):
    e = db().execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone() if eid else None
    if request.method == "POST":
        f = request.form
        if f.get("delete") and e:
            db().execute("DELETE FROM expenses WHERE id=?", (eid,))
            db().commit()
            flash("Frais supprimé (le justificatif reste dans le dossier).")
            return redirect(url_for("expenses"))
        if f["category"] not in EXPENSE_CATS:
            raise ValueError("catégorie")
        datetime.strptime(f["exp_date"], "%Y-%m-%d")
        number = e["number"] if e else f"B-{next_number('next_expense'):03d}"
        receipt = e["receipt"] if e else None
        file = request.files.get("receipt")
        if file and file.filename:
            try:
                receipt = security.save_receipt(file, f["exp_date"], number, f["description"], receipts_dir())
            except ValueError as err:
                flash(str(err))
                return render_template("expense_form.html", e=e), 400
        vals = (number, f["exp_date"], f["description"].strip(), f["category"], float(f["amount"]), receipt,
                f.get("supplier", "").strip()[:80])
        if e:
            db().execute("UPDATE expenses SET number=?,exp_date=?,description=?,category=?,amount=?,receipt=?,supplier=? WHERE id=?",
                         vals + (eid,))
        else:
            db().execute("INSERT INTO expenses (number,exp_date,description,category,amount,receipt,supplier) VALUES (?,?,?,?,?,?,?)",
                         vals)
        db().commit()
        flash(f"Frais {number} enregistré.")
        return redirect(url_for("expense_edit") if f.get("again") else url_for("expenses"))
    return render_template("expense_form.html", e=e)


@app.route("/justificatifs/<path:p>")
def receipt(p):
    return send_from_directory(receipts_dir(), p, as_attachment=False)


# ---------------------------------------------------------------- Rapports
def report_data(year):
    """Comptabilité simplifiée (art. 957 al. 2 CO, art. 125 al. 2 LIFD), principe d'encaissement :
    recettes = factures payées dans l'année, dépenses = frais payés dans l'année.
    Compte mixte : l'activité n'a pas de compte bancaire, l'argent passe par le compte privé
      -> chaque recette est un prélèvement privé, chaque frais (et investissement) un apport privé.
    Compte séparé : prélèvements nets = ce qui manque sur le compte au 31.12 (solde réel saisi)."""
    y = str(year)
    end = f"{y}-12-31"
    mixed = settings().get("bank_mode", "mixte") != "separe"
    row = db().execute("SELECT opening_bank, closing_bank FROM years WHERE year=?", (year,)).fetchone()
    opening = (row["opening_bank"] or 0.0) if row and not mixed else 0.0
    closing_real = row["closing_bank"] if row and not mixed else None
    inc = db().execute("""SELECT l.category, SUM(l.qty*l.unit_price) t FROM lines l JOIN documents d ON d.id=l.doc_id
        WHERE d.kind='facture' AND d.status='payee' AND substr(d.paid_date,1,4)=? GROUP BY l.category""", (y,)).fetchall()
    income = {k: 0.0 for k in LINE_CATS}
    for r in inc:
        income[r["category"]] = r["t"]
    exp = db().execute("SELECT category, SUM(amount) t FROM expenses WHERE substr(exp_date,1,4)=? GROUP BY category", (y,)).fetchall()
    costs = {k: 0.0 for k in EXPENSE_CATS}
    for r in exp:
        costs[r["category"]] = r["t"]
    invest = costs.pop("investissement")
    invest_before = db().execute("SELECT COALESCE(SUM(amount),0) t FROM expenses WHERE category='investissement' AND substr(exp_date,1,4)<?", (y,)).fetchone()["t"]
    total_income = sum(income.values())
    total_costs = sum(costs.values())
    result = total_income - total_costs
    equipment = invest_before + invest  # porté à l'actif, non amorti

    # Débiteurs au 31.12 : factures émises jusqu'au 31.12 et pas encore payées à cette date
    debtor_rows = [dict(d, total=doc_total(d["id"])) for d in db().execute(
        """SELECT d.id, d.number, d.doc_date, d.due_date, d.title, c.name cname FROM documents d
           LEFT JOIN clients c ON c.id=d.client_id
           WHERE d.kind='facture' AND d.doc_date<=? AND (d.status='envoyee' OR (d.status='payee' AND d.paid_date>?))
           ORDER BY d.doc_date, d.number""", (end, end))]
    debtors = sum(d["total"] for d in debtor_rows)

    if mixed:
        bank_start = bank = 0.0
        withdrawals = total_income              # recettes encaissées sur le compte privé
        contributions = total_costs + invest    # frais et matériel payés avec l'argent privé
        bank_estimated = False
    else:
        bank_start = opening
        computed = opening + total_income - total_costs - invest
        bank_estimated = closing_real is None
        bank = computed if bank_estimated else closing_real
        net = computed - bank                   # > 0 : argent sorti vers le privé
        withdrawals, contributions = max(net, 0.0), max(-net, 0.0)
    capital_start = bank_start + invest_before
    capital_end = capital_start + result + contributions - withdrawals

    # Relevés détaillés (date, contrepartie, nature, montant)
    receipts = [dict(d, total=doc_total(d["id"])) for d in db().execute(
        """SELECT d.id, d.number, d.paid_date, d.title, c.name cname FROM documents d LEFT JOIN clients c ON c.id=d.client_id
           WHERE d.kind='facture' AND d.status='payee' AND substr(d.paid_date,1,4)=? ORDER BY d.paid_date, d.number""", (y,))]
    spendings = db().execute("""SELECT number, exp_date, supplier, description, category, amount, receipt FROM expenses
                                WHERE substr(exp_date,1,4)=? ORDER BY exp_date, number""", (y,)).fetchall()
    return dict(year=year, mixed=mixed, opening=opening, income=income, costs=costs, invest=invest,
                total_income=total_income, total_costs=total_costs, result=result,
                bank=bank, bank_start=bank_start, bank_estimated=bank_estimated,
                equipment=equipment, total_assets=bank + equipment,
                capital_start=capital_start, capital_end=capital_end,
                withdrawals=withdrawals, contributions=contributions,
                debtors=debtors, debtor_rows=debtor_rows, receipts=receipts, spendings=spendings)


def _standalone(html):
    """Page HTML autonome pour l'archive : sans script, icône ni barre d'outils de l'app."""
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)
    html = re.sub(r'<link rel="icon"[^>]*>', "", html)
    return re.sub(r'<div class="noprint">.*?</div>', "", html, count=1, flags=re.S)


@app.route("/export")
def export_year():
    """Archive ZIP d'une année : factures et devis (pages prêtes à imprimer en PDF), justificatifs des frais
    de l'année et rapport « Bilan ». Pour la fiduciaire, l'archivage (10 ans) ou un changement d'outil."""
    year = request.args.get("year", type=int) or date.today().year
    if not 2000 <= year <= 2100:
        abort(404)
    root = os.path.realpath(receipts_dir())
    buf = tempfile.SpooledTemporaryFile(max_size=50 * 1024 * 1024)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        docs = db().execute("""SELECT id, kind, number FROM documents WHERE substr(doc_date,1,4)=? AND status!='brouillon'
                               ORDER BY doc_date, number""", (str(year),)).fetchall()
        for d in docs:
            name = secure_filename(d["number"] or "") or f"{d['kind']}-{d['id']}"
            z.writestr(f"{'factures' if d['kind'] == 'facture' else 'devis'}/{name}.html", _standalone(doc_print(d["id"])))
        added = set()
        for e in db().execute("SELECT receipt FROM expenses WHERE substr(exp_date,1,4)=? AND receipt IS NOT NULL", (str(year),)):
            p = os.path.realpath(os.path.join(root, e["receipt"]))
            # uniquement des fichiers du dossier du compte (jamais de chemin qui en sort)
            if p.startswith(root + os.sep) and os.path.isfile(p) and p not in added:
                added.add(p)
                z.write(p, "justificatifs/" + os.path.relpath(p, root).replace(os.sep, "/"))
        z.writestr(f"bilan-{year}.html", _standalone(render_template(
            "report.html", r=report_data(year), s=settings(), printed=date.today().isoformat())))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=f"ZikosCompta-{year}.zip")


@app.route("/rapport")
def report():
    year = int(request.args.get("year", date.today().year))
    return render_template("report.html", r=report_data(year), s=settings(), printed=date.today().isoformat())


# ---------------------------------------------------------------- Réglages
@app.route("/reglages", methods=["GET", "POST"])
def settings_page():
    if request.method == "POST":
        for k in DEFAULT_SETTINGS:
            if k in request.form:
                if k in ("payment_days", "next_invoice", "next_quote", "next_expense"):
                    int(request.form[k])  # doit être un entier
                if k == "bank_mode" and request.form[k] not in BANK_MODES:
                    raise ValueError("bank_mode")
                db().execute("UPDATE settings SET value=? WHERE key=?", (request.form[k].strip(), k))
        if request.form.get("year"):
            closing = request.form.get("closing_bank", "").strip()
            db().execute("""INSERT INTO years (year, opening_bank, closing_bank) VALUES (?,?,?) ON CONFLICT(year)
                            DO UPDATE SET opening_bank=excluded.opening_bank, closing_bank=excluded.closing_bank""",
                         (int(request.form["year"]), float(request.form.get("opening_bank") or 0),
                          float(closing) if closing else None))
        db().commit()
        flash("Réglages enregistrés.")
        return redirect(url_for("settings_page"))
    yrs = db().execute("SELECT * FROM years ORDER BY year DESC").fetchall()
    empty = not (db().execute("SELECT 1 FROM documents LIMIT 1").fetchone() or db().execute("SELECT 1 FROM expenses LIMIT 1").fetchone())
    pks = [] if security.LOCAL else auth_db().execute(
        "SELECT id, name, created, last_used FROM passkeys WHERE user_id=? ORDER BY created", (session["uid"],)).fetchall()
    return render_template("settings.html", s=settings(), years=yrs, can_import=empty, passkeys=pks)


@app.route("/reglages/import-clubdesk", methods=["POST"])
def import_clubdesk():
    file = request.files.get("csv")
    if not file or not file.filename:
        flash("Choisis un fichier CSV exporté depuis ClubDesk.")
        return redirect(url_for("settings_page"))
    try:
        n = clubdesk.import_csv(db(), clubdesk.decode(file.read()))
    except clubdesk.ImportRefused as e:
        flash(str(e))
        return redirect(url_for("settings_page"))
    flash(f"Import ClubDesk : {n['clients']} clients, {n['factures']} factures, {n['paiements']} paiements, "
          f"{n['frais']} frais. Complète les adresses des clients.")
    return redirect(url_for("clients"))


# ---------------------------------------------------------------- Profils (mode local uniquement)
@app.route("/profils/nouveau", methods=["POST"])
def profile_new():
    """Logiciel local : un profil par band / activité, chacun avec sa base. Pas de mot de passe :
    l'ordinateur (session, chiffrement du disque) protège les données."""
    if not security.LOCAL:
        abort(404)
    name = " ".join(request.form.get("name", "").split())[:40]
    try:
        uid = create_account(auth_db(), name, security.NO_PASSWORD, security.NO_PASSWORD, "[]")
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("login"))
    security.open_profile(uid)
    flash(f"Profil « {name} » créé. Commence par tes coordonnées.")
    return redirect(url_for("settings_page"))


# ---------------------------------------------------------------- Invitations (création de compte)
def _valid_invite(con, token):
    if not token or len(token) > 100:
        return None
    row = con.execute("SELECT * FROM invites WHERE token_hash=?", (security._h(token),)).fetchone()
    if not row or row["used_at"] or row["expires"] < time.time():
        return None
    return row


@app.route("/invite/<token>", methods=["GET", "POST"])
def invite(token):
    """Lien à usage unique créé par « manage.py invite ». 1) nom + mot de passe, 2) vérification du 2FA,
    3) le compte n'est créé qu'une fois le code 2FA validé, puis les codes de secours s'affichent une fois."""
    con = auth_db()
    ip = request.remote_addr or "?"
    if request.method == "POST" and security.throttled(con, ip):
        abort(429)
    inv = _valid_invite(con, token)
    if not inv:
        if request.method == "POST":
            security.record_failure(con, ip)
        security.log.warning("Invitation invalide ip=%s", ip)
        return render_template("invite.html", step="invalid"), 404
    f = request.form
    step = f.get("step") if request.method == "POST" else None

    if step == "account":
        name = f.get("username", "").strip()[:80]
        pw, pw2 = f.get("password", "")[:200], f.get("password2", "")[:200]
        error = None
        if not USERNAME_RE.match(name):
            error = "Nom d'utilisateur : 3 à 40 caractères (lettres, chiffres, . _ -)."
        elif con.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
            error = "Ce nom d'utilisateur est déjà pris."
        elif len(pw) < 12:
            error = "Mot de passe : 12 caractères minimum."
        elif pw != pw2:
            error = "Les mots de passe diffèrent."
        if error:
            return render_template("invite.html", step="account", error=error, username=name), 400
        secret = pyotp.random_base32()
        con.execute("UPDATE invites SET p_username=?, p_pw_hash=?, p_secret=? WHERE token_hash=?",
                    (name, generate_password_hash(pw), secret, inv["token_hash"]))
        con.commit()
        inv = _valid_invite(con, token)
        step = "show2fa"

    if step == "2fa" and inv["p_secret"]:
        code = f.get("code", "").strip().replace(" ", "")[:20]
        totp, now_step = pyotp.TOTP(inv["p_secret"]), int(time.time()) // 30
        step_ok = next((st for st in (now_step, now_step - 1, now_step + 1)
                        if code.isdigit() and len(code) == 6 and hmac.compare_digest(totp.at(st * 30), code)), None)
        if step_ok is None:
            security.record_failure(con, ip)
            step, error = "show2fa", "Code incorrect : vérifie l'heure du téléphone et réessaie."
        else:
            _, plain, hashed = security.new_user_secrets()
            try:
                create_account(con, inv["p_username"], inv["p_pw_hash"], inv["p_secret"], hashed, inv["token_hash"],
                               used_step=step_ok)
            except ValueError as e:
                return render_template("invite.html", step="account", error=str(e)), 400
            security.log.info("Compte créé par invitation ip=%s user=%r", ip, inv["p_username"])
            return render_template("invite.html", step="done", username=inv["p_username"], codes=plain)
    else:
        error = None

    if step == "show2fa" and inv["p_secret"]:
        uri = pyotp.TOTP(inv["p_secret"]).provisioning_uri(name=inv["p_username"], issuer_name="ZikosCompta")
        # omitsize : viewBox au lieu d'une taille fixe, pour que le CSS mette tout le code à l'échelle sans le rogner ;
        # border=4 : zone blanche réglementaire autour du code, nécessaire à certaines apps
        qr = Markup(segno.make(uri, error="m").svg_inline(border=4, omitsize=True, dark="#000", light="#fff"))
        return render_template("invite.html", step="2fa", qr=qr, secret=inv["p_secret"],
                               username=inv["p_username"], error=error)
    return render_template("invite.html", step="account", error=None, username="")


init_db()

if __name__ == "__main__":
    import webbrowser
    webbrowser.open("http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
