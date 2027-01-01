"""ZikosCompta - compta simple pour musicien indépendant.
Lancer : python zikos.py  (ouvre le navigateur ; voir README.md)
"""
import functools
import hmac
import io
import json
import math
import os
import re
import secrets
import sqlite3
import tempfile
import time
import unicodedata
import zipfile
from datetime import date, datetime, timedelta

import pyotp
import segno
from werkzeug.security import generate_password_hash
from werkzeug.utils import secure_filename
from flask import (Flask, abort, g, redirect, render_template, request,
                   send_file, send_from_directory, session, url_for, flash)
from markupsafe import Markup

import account
import admin
import i18n
import import_clubdesk as clubdesk
import mailer
import passkeys
import pdfdoc
import reportpdf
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

# Catégories volontairement simples (libellés de l'interface ; traductions des documents dans i18n.py)
LINE_CATS = i18n.LINE_CATS["fr"]        # recettes : lignes de facture et recettes sur décompte
EXPENSE_CATS = i18n.EXPENSE_CATS["fr"]  # « commission » : aussi les commissions retenues sur les décomptes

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
  paid_date TEXT, source_id INTEGER, lang TEXT DEFAULT 'fr', payee TEXT, client TEXT);
CREATE TABLE IF NOT EXISTS lines (
  id INTEGER PRIMARY KEY, doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
  pos INTEGER, description TEXT, qty REAL, unit_price REAL, category TEXT DEFAULT 'prestation');
CREATE INDEX IF NOT EXISTS lines_doc ON lines (doc_id);
CREATE INDEX IF NOT EXISTS documents_client ON documents (client_id);
-- Recettes sans facture émise : le payeur envoie un décompte (SUISA, plateforme de cours, cachet…).
-- gross = montant brut, fee = commission retenue par le payeur (comptée en frais), versé = gross - fee.
CREATE TABLE IF NOT EXISTS incomes (
  id INTEGER PRIMARY KEY, number TEXT, inc_date TEXT, payer TEXT, description TEXT, category TEXT,
  gross REAL, fee REAL DEFAULT 0, receipt TEXT);
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY, number TEXT, exp_date TEXT, description TEXT, category TEXT,
  amount REAL, receipt TEXT, supplier TEXT);
-- closing_bank : solde réel au 31.12 (compte séparé uniquement ; NULL = pas saisi)
CREATE TABLE IF NOT EXISTS years (year INTEGER PRIMARY KEY, opening_bank REAL DEFAULT 0, closing_bank REAL);
"""
# Colonnes ajoutées après coup : ajoutées aux bases existantes au premier accès
# disposed : date de sortie du matériel durable (NULL = encore utilisé) ; disposal : raison (i18n.DISPOSALS)
ADDED_COLUMNS = {"expenses": {"supplier": "TEXT", "asset_class": "TEXT", "disposed": "TEXT", "disposal": "TEXT"},
                 "years": {"closing_bank": "REAL"},
                 # payee : coordonnées et IBAN figés (JSON), voir freeze_payee ; NULL = réglages actuels
                 # client : nom et adresse du client figés (JSON), voir freeze_client ; NULL = fiche actuelle
                 "documents": {"lang": "TEXT DEFAULT 'fr'", "payee": "TEXT", "client": "TEXT"}}
# Amortissement dégressif sur la valeur comptable : taux annuels de l'AFC (notice A 1995, entreprises commerciales).
# Méthode linéaire (sur le prix d'achat) : la moitié de ces taux. Libellés : i18n.ASSET_CLASSES.
ASSET_RATES = {
    "live": 0.30,          # machines et appareils servant à la production
    "informatique": 0.40,  # installations informatiques (matériel et logiciels), machines de bureau
    "mobilier": 0.25,      # mobilier commercial, installations d'atelier et d'entrepôt
    "outils": 0.45,        # outils, ustensiles, appareils, emballages (flight cases)
}
ASSET_CLASSES = i18n.ASSET_CLASSES["fr"]
DISPOSALS = i18n.DISPOSALS["fr"]
MONTHS = [("Jan", "Janvier"), ("Fév", "Février"), ("Mar", "Mars"), ("Avr", "Avril"), ("Mai", "Mai"), ("Juin", "Juin"),
          ("Juil", "Juillet"), ("Août", "Août"), ("Sep", "Septembre"), ("Oct", "Octobre"), ("Nov", "Novembre"),
          ("Déc", "Décembre")]
BANK_MODES = {"mixte": "Un seul compte (privé et activité mélangés)",
              "separe": "Compte bancaire séparé pour l'activité"}

DEFAULT_SETTINGS = {
    # Valeurs neutres : les vraies coordonnées se saisissent dans Réglages (stockées dans data/)
    "name": "Prénom Nom", "street": "Rue", "house_no": "1",
    "zip": "1000", "city": "Lausanne", "iban": "CH00 0000 0000 0000 0000 0",
    "email": "", "phone": "", "payment_days": "30",
    "next_invoice": "1", "next_quote": "1", "next_expense": "1", "next_income": "1",
    # Préfixe des numéros (ex. « 2026- » -> 2026-42) ; « D- » : valeur historique des devis
    "prefix_invoice": "", "prefix_quote": "D-",
    # Message au destinataire du paiement (QR-facture, « Informations supplémentaires »), avant le n° de facture
    "qr_message": "",
    # Langue par défaut des nouveaux documents et du bilan ; textes par langue (intro_facture, intro_facture_de…)
    "doc_lang": "fr",
    **{i18n.text_key(k, lg): v for lg, texts in i18n.DEFAULT_TEXTS.items() for k, v in texts.items()},
    # mixte : l'activité n'a pas de compte à elle (recettes = prélèvements, frais = apports)
    "bank_mode": "mixte",
    # Premier exercice amorti : le matériel acheté avant est amorti dès cette année, sur son prix d'achat
    # (les comptes déjà déposés sans amortissement ne sont pas réécrits ; pas de rattrapage, notice A ch. 3)
    "amort_start": "2026",
}

# Encore à la valeur d'exemple = coordonnées pas complétées (sans la localité : on peut vraiment habiter Lausanne)
UNSET_KEYS = ("name", "street", "iban")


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


def create_account(con, name, pw_hash, totp_secret, recovery_hashed, invite_hash=None, used_step=0, email=None, terms=0):
    """Crée un compte et son dossier de données, en une transaction. Renvoie l'id.
    Avec invite_hash, l'invitation est consommée dans la même transaction (une seule fois).
    used_step : pas TOTP déjà utilisé (le code saisi à l'invitation ne resservira pas à la connexion).
    terms : version des conditions acceptées à l'inscription (0 : demandées à la première connexion).
    Lève ValueError (message affichable) si c'est impossible."""
    if not (PROFILE_RE if security.LOCAL else USERNAME_RE).match(name or ""):
        raise ValueError("Nom du profil : 1 à 40 caractères." if security.LOCAL else
                         "Nom d'utilisateur : 3 à 40 caractères (lettres, chiffres, . _ -).")
    try:
        cur = con.execute("""INSERT INTO users (username,pw_hash,totp_secret,last_totp_step,recovery,email,created,terms,terms_at)
                             VALUES (?,?,?,?,?,?,?,?,?)""",
                          (name, pw_hash, totp_secret, used_step, recovery_hashed, email, int(time.time()), terms,
                           int(time.time()) if terms else None))
    except sqlite3.IntegrityError:
        con.rollback()
        raise ValueError("Ce nom est déjà pris.")
    uid = cur.lastrowid
    # SQLite redonne le numéro d'un compte supprimé : rien de l'ancien ne doit rester
    for t in ("passkeys", "sessions", "resets", "events"):
        con.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    if invite_hash:
        used = con.execute("UPDATE invites SET used_at=?, used_by=?, p_pw_hash=NULL, p_secret=NULL, enrol=NULL WHERE token_hash=? AND used_at IS NULL AND expires>?",
                           (int(time.time()), uid, invite_hash, int(time.time()))).rowcount
        if not used:
            con.rollback()
            raise ValueError("Invitation déjà utilisée ou expirée.")
    # Un identifiant ne doit jamais retomber sur les données d'un autre compte
    if os.path.exists(user_db_path(uid)):
        con.rollback()
        security.log.error("Compte non créé : %s existe déjà, à déplacer", user_dir(uid))
        raise ValueError("Compte non créé : un ancien dossier de données occupe sa place (voir data/security.log sur le serveur).")
    init_user_data(uid)
    security.event(con, "account_created", uid)
    con.commit()
    return uid


def delete_account(con, user):
    """Supprime un compte et tout ce qui le concerne dans auth.db. Ses données sont mises de côté dans data/deleted/,
    hors des sauvegardes, puis effacées par security.purge (mode en ligne). Renvoie ce dossier (None : pas de données)."""
    uid, name, dest = user["id"], user["username"], None
    con.execute("DELETE FROM users WHERE id=?", (uid,))
    for t in ("passkeys", "sessions", "events", "resets"):
        con.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    con.execute("DELETE FROM login_attempts WHERE username=?", (name,))
    con.execute("DELETE FROM invites WHERE used_by=?", (uid,))
    con.execute("DELETE FROM events WHERE kind='invited' AND detail=?", (user["email"],))
    if os.path.exists(user_dir(uid)):
        root = os.path.join(DATA_DIR, "deleted")
        os.makedirs(root, exist_ok=True)
        _private(root)
        dest = os.path.join(root, f"{uid}-{name}-{time.strftime('%Y%m%d-%H%M%S')}")
        os.replace(user_dir(uid), dest)
    con.commit()
    _ready.discard(uid)
    return dest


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
        if request.method == "POST":  # deux envois simultanés passent l'un après l'autre : aucun ne décide sur un état périmé
            g.db.execute("BEGIN IMMEDIATE")
    return g.db


def auth_db():
    if "auth" not in g:
        g.auth = sqlite3.connect(AUTH_DB)
        g.auth.row_factory = sqlite3.Row
    return g.auth


_busy = set()  # comptes dont un document long se prépare


def one_at_a_time(view):
    """PDF et archives : un seul à la fois par compte, pour qu'un compte n'occupe pas tous les fils du serveur."""
    @functools.wraps(view)
    def wrapped(*args, **kw):
        uid = session["uid"]
        if uid in _busy:
            abort(429)
        _busy.add(uid)
        try:
            return view(*args, **kw)
        finally:
            _busy.discard(uid)
    return wrapped


def receipts_dir():
    return user_receipts(session["uid"])


def drop_receipt(rel):
    """Efface un justificatif retiré de la compta (après le commit). En local il reste dans le dossier de la personne ;
    en ligne, elle ne pourrait plus ni le voir ni l'effacer."""
    if security.LOCAL or not rel:
        return
    root = os.path.realpath(receipts_dir())
    p = os.path.realpath(os.path.join(root, rel))
    if p.startswith(root + os.sep) and os.path.isfile(p):
        os.remove(p)


@app.teardown_appcontext
def close_db(_):
    for k in ("db", "auth"):
        d = g.pop(k, None)
        if d:
            d.close()


security.init_app(app, DATA_DIR, auth_db)
passkeys.init_app(app, auth_db)
account.init_app(app, auth_db)
admin.init_app(app, auth_db, user_dir)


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


# Ce qu'une facture émise garde : le compte à créditer, son titulaire et la référence de paiement vont ensemble ;
# la formule de politesse aussi, car on peut y écrire des consignes de paiement
PAYEE_KEYS = ("iban", "name", "street", "house_no", "zip", "city", "qr_message", *(i18n.text_key("closing", lg) for lg in i18n.LANGS))


def freeze_payee(s):
    """À appeler juste avant un changement de PAYEE_KEYS, avec les anciens réglages : les factures déjà émises
    les gardent, seules les suivantes (et les brouillons) prennent les nouveaux.
    Coordonnées d'exemple : rien à figer, la facture n'était pas payable."""
    if any(s.get(k) == DEFAULT_SETTINGS[k] for k in ("iban", "name")):
        return
    now = {k: s.get(k, "") for k in PAYEE_KEYS}
    for d in db().execute("SELECT id, payee FROM documents WHERE kind='facture' AND status!='brouillon'").fetchall():
        # Déjà figée : ses valeurs l'emportent, seules les clés ajoutées depuis (formule de politesse) sont complétées
        db().execute("UPDATE documents SET payee=? WHERE id=?",
                     (json.dumps({**now, **json.loads(d["payee"] or "{}")}, ensure_ascii=False), d["id"]))


CLIENT_KEYS = ("name", "contact", "street", "house_no", "zip", "city", "country")  # imprimés sur les documents


def freeze_client(c):
    """À appeler juste avant de modifier une fiche client, avec l'ancienne fiche : ses factures déjà émises la gardent.
    Adresse incomplète (client importé) : ses champs vides ne sont pas figés, on peut encore les compléter.
    Le contact l'est toujours : c'est un texte libre, il n'est pas nécessaire à l'adresse."""
    now = {k: c[k] or "" for k in CLIENT_KEYS if c[k] or k == "contact" or (c["zip"] and c["city"])}
    for d in db().execute("SELECT id, client FROM documents WHERE client_id=? AND kind='facture' AND status!='brouillon'",
                          (c["id"],)).fetchall():
        db().execute("UPDATE documents SET client=? WHERE id=?",
                     (json.dumps({**now, **json.loads(d["client"] or "{}")}, ensure_ascii=False), d["id"]))


def doc_settings(d):
    """Réglages à utiliser pour ce document : ceux de son émission s'ils ont changé depuis."""
    return {**settings(), **json.loads(d["payee"] or "{}")}


def next_number(key):
    s = settings()
    n = int(s[key])
    db().execute("UPDATE settings SET value=? WHERE key=?", (str(n + 1), key))
    return n


def closed_year():
    """Dernier exercice clôturé (0 : aucun). Les précédents le sont aussi : leurs soldes et amortissements se reportent.
    Hors de DEFAULT_SETTINGS : le formulaire des Réglages ne peut pas l'écrire."""
    return int(settings().get("closed_year") or 0)


def closed_problem(*dates):
    """Message d'erreur si une de ces dates (AAAA-MM-JJ ou None) tombe dans un exercice clôturé, sinon None."""
    c = closed_year()
    y = next((int(d[:4]) for d in dates if d and int(d[:4]) <= c), None)
    return y and (f"Exercice {y} clôturé : ses écritures ne changent plus. Utilise une date dès le 01.01.{c + 1}, "
                  "ou rouvre l'exercice dans Bilan.")


def iso_day(v):
    """v si c'est une vraie date AAAA-MM-JJ de 1900 à 2100, sinon ValueError (page « Requête invalide »)."""
    day = datetime.strptime(v or "", "%Y-%m-%d").date()
    if v != day.isoformat() or not 1900 <= day.year <= 2100:
        raise ValueError("date")
    return v


def money(v):
    """Nombre saisi ; refuse « nan » et « inf », que float() accepte et qui fausseraient tous les totaux."""
    v = float(v or 0)
    if not math.isfinite(v):
        raise ValueError("montant")
    return v


def short(v, n=200):
    """Texte saisi, sans espaces autour ; trop long : ValueError. Les textes sont recopiés sur chaque facture et page."""
    v = v.strip()
    if len(v) > n:
        raise ValueError("texte trop long")
    return v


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


@app.url_defaults
def static_version(endpoint, values):
    """?v=<date du fichier> : après une mise à jour, ni Cloudflare ni le navigateur ne servent l'ancien JS ou CSS."""
    if endpoint == "static" and "filename" in values:
        try:
            values["v"] = int(os.path.getmtime(os.path.join(app.static_folder, values["filename"])))
        except OSError:
            pass


@app.context_processor
def inject():
    return {"LINE_CATS": LINE_CATS, "EXPENSE_CATS": EXPENSE_CATS, "ASSET_CLASSES": ASSET_CLASSES, "ASSET_RATES": ASSET_RATES, "DISPOSALS": DISPOSALS, "BANK_MODES": BANK_MODES, "LANGS": i18n.LANGS,
            "today": date.today().isoformat()}


# ---------------------------------------------------------------- Dashboard
@app.route("/")
def index():
    year = request.args.get("year", type=int) or date.today().year
    if not 2000 <= year <= 2100:  # l'amortissement parcourt chaque année : une année énorme bloquerait l'app
        abort(404)
    r = report_data(year)
    open_inv = db().execute("""SELECT d.*, c.name cname FROM documents d LEFT JOIN clients c ON c.id=d.client_id
        WHERE kind='facture' AND status='envoyee' ORDER BY due_date""").fetchall()
    open_inv = [dict(d, total=doc_total(d["id"]), late=(d["due_date"] or "9") < date.today().isoformat()) for d in open_inv]
    return render_template("index.html", r=r, year=year, open_inv=open_inv)


# ---------------------------------------------------------------- Clients
def client_stats(today=None):
    """Tableau de bord des clients. Comptent les factures émises (ni brouillon ni annulée), à leur date de facture ;
    montant = total facturé."""
    today = today or date.today()
    y = str(today.year)
    m = today.month - 6  # même jour, 6 mois plus tôt (au plus le dernier jour du mois visé)
    yy, mm = (today.year, m) if m > 0 else (today.year - 1, m + 12)
    since = date(yy, mm, min(today.day, 28 if mm == 2 else 30 if mm in (4, 6, 9, 11) else 31)).isoformat()

    def top(where="", args=(), order="n DESC, total DESC", limit=3):
        return db().execute(f"""
            SELECT c.id, c.name, COUNT(*) n, SUM(t.total) total, MIN(d.doc_date) first FROM documents d
            JOIN clients c ON c.id=d.client_id
            JOIN (SELECT doc_id, COALESCE(SUM(qty*unit_price),0) total FROM lines GROUP BY doc_id) t ON t.doc_id=d.id
            WHERE d.kind='facture' AND d.status NOT IN ('brouillon','annulee') {where}
            GROUP BY c.id ORDER BY {order}, c.name COLLATE NOCASE LIMIT {int(limit)}""", args).fetchall()

    year_rows = top("AND substr(d.doc_date,1,4)=?", (y,), limit=10**6)
    # Nouveau client : sa toute première facture émise date de cette année
    firsts = {r["id"]: r["first"] for r in top(limit=10**6)}
    return dict(year=today.year, since=since,
                year_count=len(year_rows), year_total=sum(r["total"] for r in year_rows),
                new_count=sum(1 for r in year_rows if (firsts.get(r["id"]) or "")[:4] == y),
                recurring=top("AND d.doc_date>=?", (since,)),
                best=top(order="total DESC, n DESC"))


@app.route("/clients")
def clients():
    rows = db().execute("""SELECT c.*, (SELECT COUNT(*) FROM documents d WHERE d.client_id=c.id) ndocs
                           FROM clients c ORDER BY c.name COLLATE NOCASE""").fetchall()
    return render_template("clients.html", clients=rows, st=client_stats())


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
        vals = [short(f.get(k, "")) for k in ("name", "contact", "street", "house_no", "zip", "city", "country", "email")]
        # Adresse incomplète : ce qu'on y ajoute s'imprime aussi sur les factures déjà émises
        if c and not security.LOCAL and not (c["zip"] and c["city"]) and (other := other_iban("\n".join(vals))) and db().execute(
                "SELECT 1 FROM documents WHERE client_id=? AND kind='facture' AND status!='brouillon'", (cid,)).fetchone():
            changes = [("IBAN écrit dans l'adresse du client, donc sur ses factures émises", settings()["iban"], other)]
            problem = passkeys.confirm(auth_db(), f, changes)
            if problem is not None:
                return passkeys.confirm_page(url_for("client_edit", cid=cid, next=request.args.get("next")), changes, problem,
                                             f.items(multi=True), cancel=url_for("client_edit", cid=cid))
            alert_invoice(f"Un autre IBAN que le tien a été écrit dans l'adresse d'un client : {mask_iban(other)}.")
        if c:
            freeze_client(c)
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
        # Une facture émise figure dans les factures ouvertes au 31.12 ; un brouillon ou un devis n'entre pas dans la compta
        if kind == "facture" and d["status"] != "brouillon" and (
                problem := closed_problem(d["doc_date"], request.form.get("doc_date"))):
            flash(problem)
            return redirect(url_for("doc_view", did=did))
    s = settings()
    if request.method == "POST":
        f = request.form
        due = f.get("due_date") or None
        fields = (f["client_id"] or None, short(f["title"]), iso_day(f["doc_date"]), due and iso_day(due),
                  short(f.get("event_date", "")) or None, short(f.get("intro", ""), 5000), i18n.lang(f.get("lang")))
        rows = []
        for desc, qty, price, cat in zip(f.getlist("l_desc"), f.getlist("l_qty"), f.getlist("l_price"), f.getlist("l_cat")):
            if not desc.strip():
                continue
            if cat not in LINE_CATS:
                raise ValueError("catégorie")
            rows.append((short(desc, 1000), money(qty or 1), money(price), cat))
        if len(rows) > 200:
            raise ValueError("trop de positions")
        # Facture émise : le client l'a peut-être déjà ; une session volée ne doit pas pouvoir y changer le paiement
        correction = d and kind == "facture" and d["status"] != "brouillon" and not security.LOCAL
        if correction:
            changes = doc_changes(d, fields, rows)
            if not changes:
                return redirect(url_for("doc_view", did=did))
            problem = passkeys.confirm(auth_db(), f, changes)
            if problem is not None:
                return passkeys.confirm_page(url_for("doc_edit", did=did), changes, problem, f.items(multi=True),
                                             cancel=url_for("doc_view", did=did))
        if d:
            db().execute("UPDATE documents SET client_id=?,title=?,doc_date=?,due_date=?,event_date=?,intro=?,lang=?,client=NULL WHERE id=?", fields + (did,))
        else:
            cur = db().execute("INSERT INTO documents (kind,client_id,title,doc_date,due_date,event_date,intro,lang) VALUES (?,?,?,?,?,?,?,?)", (kind,) + fields)
            did = cur.lastrowid
        db().execute("DELETE FROM lines WHERE doc_id=?", (did,))
        for pos, row in enumerate(rows, 1):
            db().execute("INSERT INTO lines (doc_id,pos,description,qty,unit_price,category) VALUES (?,?,?,?,?,?)", (did, pos) + row)
        db().commit()
        if correction:
            alert_invoice(f"La facture {d['number'] or ''}, déjà émise, a été corrigée : {', '.join(c[0] for c in changes)}.")
        return redirect(url_for("doc_view", did=did))
    lines = db().execute("SELECT * FROM lines WHERE doc_id=? ORDER BY pos", (did,)).fetchall() if did else []
    today = date.today()
    lg = i18n.lang(s.get("doc_lang"))
    # Intro par défaut de chaque langue : le formulaire la change avec la langue (tant qu'elle n'est pas modifiée)
    intros = {k: s.get(i18n.text_key("intro_" + kind, k), "") for k in i18n.LANGS}
    defaults = {"doc_date": today.isoformat(),
                "due_date": (today + timedelta(days=int(s["payment_days"]))).isoformat(),
                "intro": intros[lg], "lang": lg}
    cl = db().execute("SELECT * FROM clients ORDER BY name").fetchall()
    return render_template("doc_form.html", d=d, kind=kind, lines=lines, clients=cl, defaults=defaults, intros=intros)


def doc_changes(d, fields, rows):
    """[(libellé, avant, après)] entre une facture enregistrée et le formulaire (fields et rows de doc_edit)."""
    def address(c):
        return "\n".join(str(c[k]) for k in CLIENT_KEYS if c[k]) if c else ""

    def text(lines):
        return "\n".join(f"{desc} : {qty:g} × {price:.2f} ({LINE_CATS[cat]})" for desc, qty, price, cat in lines)

    # La correction reprend la fiche actuelle du client : son adresse compte aussi comme un changement
    before = address(load_doc(d["id"])[1])
    after = address(db().execute("SELECT * FROM clients WHERE id=?", (fields[0],)).fetchone())
    out = [("Client", before, after)] if before != after or str(d["client_id"] or "") != str(fields[0] or "") else []
    keys = {"title": "Titre", "doc_date": "Date", "due_date": "Échéance",
            "event_date": "Date de l'événement", "intro": "Introduction", "lang": "Langue"}
    for (k, label), new in zip(keys.items(), fields[1:]):
        # Texte comparé sans tenir compte des fins de ligne : le navigateur envoie \r\n
        old, new = ("\n".join(str(v or "").splitlines()) for v in (d[k], new))
        if old != new:
            out.append((label, old, new))
    lines = [tuple(r) for r in db().execute(
        "SELECT description,qty,unit_price,category FROM lines WHERE doc_id=? ORDER BY pos", (d["id"],))]
    if lines != rows:
        out.append(("Positions", text(lines), text(rows)))
    return out


def alert_invoice(what):
    """Journal et e-mail après une confirmation sur une facture."""
    con, uid = auth_db(), session["uid"]
    security.event(con, "invoice", uid)
    con.commit()
    security.notify(con, uid, what)


@app.route("/doc/<int:did>")
def doc_view(did):
    d, c, lines = load_doc(did)
    s = settings()
    unset = any(s.get(k) == DEFAULT_SETTINGS[k] for k in UNSET_KEYS)
    default_due = (date.today() + timedelta(days=int(s["payment_days"]))).isoformat()  # facture créée depuis un devis
    issued = d["kind"] == "facture" and d["status"] != "brouillon"
    return render_template("doc_view.html", d=d, c=c, lines=lines, total=doc_total(did), unset=unset,
                           doc_closed=issued and closed_problem(d["doc_date"]), paid_closed=issued and closed_problem(d["paid_date"]),
                           default_due=default_due, frozen_iban=json.loads(d["payee"] or "{}").get("iban"))


def load_doc(did):
    d = db().execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone() or abort(404)
    c = db().execute("SELECT * FROM clients WHERE id=?", (d["client_id"],)).fetchone()
    if c:  # adresse pas encore complétée (client importé) : vide, pas « None » sur la facture
        c = {k: c[k] or "" for k in c.keys()}
        if d["status"] != "brouillon":
            c.update(json.loads(d["client"] or "{}"))
    lines = db().execute("SELECT * FROM lines WHERE doc_id=? ORDER BY pos", (did,)).fetchall()
    return d, c, lines


@app.route("/doc/<int:did>/action", methods=["POST"])
def doc_action(did):
    d = db().execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone() or abort(404)
    a = request.form["action"]
    if d["kind"] == "facture":
        paid = [d["paid_date"]] if d["status"] == "payee" else []
        if a in ("payee", "impayee") and d["status"] in ("envoyee", "payee"):
            # Seule la date du paiement compte : une facture de l'exercice clôturé reste encaissable l'année suivante
            dates = paid + [iso_day(request.form.get("paid_date") or date.today().isoformat())] * (a == "payee")
        elif a == "supprimer" and d["status"] == "brouillon":
            dates = []
        else:
            dates = paid + [d["doc_date"]]
        if problem := closed_problem(*dates):
            flash(problem)
            return redirect(url_for("doc_view", did=did))
    if a == "emettre":  # attribue le numéro définitif
        if d["status"] != "brouillon":
            return redirect(url_for("doc_view", did=did))
        other = foreign_iban(did) if d["kind"] == "facture" and not security.LOCAL else None
        if other:
            changes = [("IBAN écrit dans le texte de la facture", settings()["iban"], other)]
            problem = passkeys.confirm(auth_db(), request.form, changes)
            if problem is not None:
                return passkeys.confirm_page(url_for("doc_action", did=did), changes, problem, [("action", a)],
                                             cancel=url_for("doc_view", did=did))
            alert_invoice(f"Une facture a été émise avec un autre IBAN que le tien dans son texte : {mask_iban(other)}.")
        if not d["number"]:
            kind = "invoice" if d["kind"] == "facture" else "quote"
            prefix = settings().get("prefix_" + kind, "")
            db().execute("UPDATE documents SET number=?, payee=NULL, client=NULL WHERE id=?", (f"{prefix}{next_number('next_' + kind)}", did))
        db().execute("UPDATE documents SET status=? WHERE id=?", ("envoyee" if d["kind"] == "facture" else "envoye", did))
    elif a == "payee" and d["status"] == "envoyee":
        db().execute("UPDATE documents SET status='payee', paid_date=? WHERE id=?", (request.form.get("paid_date") or date.today().isoformat(), did))
    elif a == "impayee" and d["status"] == "payee":
        db().execute("UPDATE documents SET status='envoyee', paid_date=NULL WHERE id=?", (did,))
    elif a == "annuler" and d["kind"] == "facture" and d["status"] in ("brouillon", "envoyee"):
        db().execute("UPDATE documents SET status='annulee' WHERE id=?", (did,))
    elif a in ("accepte", "refuse") and d["kind"] == "devis":
        db().execute("UPDATE documents SET status=? WHERE id=?", (a, did))
    elif a == "reactiver" and d["status"] == "annulee":
        # Facture annulée par erreur : de nouveau envoyée (ou brouillon si elle n'a jamais été numérotée)
        db().execute("UPDATE documents SET status=? WHERE id=?", ("envoyee" if d["number"] else "brouillon", did))
        flash("Facture réactivée.")
    elif a == "supprimer" and (d["status"] in ("brouillon", "annulee") or d["kind"] == "devis"):
        # Un devis n'entre pas dans la compta : supprimable à tout stade (la facture qui en est issue reste)
        issued = d["kind"] == "facture" and d["number"] and not security.LOCAL
        if issued:
            changes = [("Facture émise", f"{d['number']} – {d['title']}", "supprimée définitivement")]
            problem = passkeys.confirm(auth_db(), request.form, changes)
            if problem is not None:
                return passkeys.confirm_page(url_for("doc_action", did=did), changes, problem, [("action", a)],
                                             cancel=url_for("doc_view", did=did))
        db().execute("DELETE FROM documents WHERE id=?", (did,))
        db().commit()
        if issued:
            alert_invoice(f"La facture {d['number']}, émise puis annulée, a été supprimée.")
        what = "Facture" if d["kind"] == "facture" else "Devis"
        flash(f"{what} {d['number']} supprimé{'e' if d['kind'] == 'facture' else ''}." if d["number"] else "Brouillon supprimé.")
        return redirect(url_for("doc_list", kind=d["kind"]))
    elif a == "to_facture" and d["kind"] == "devis":  # devis -> nouvelle facture brouillon
        s = settings()
        today = date.today()
        lg = i18n.lang(d["lang"])
        due = request.form.get("due_date") or (today + timedelta(days=int(s["payment_days"]))).isoformat()
        iso_day(due)
        cur = db().execute("""INSERT INTO documents (kind,client_id,title,doc_date,due_date,event_date,intro,source_id,lang)
            VALUES ('facture',?,?,?,?,?,?,?,?)""", (d["client_id"], d["title"], today.isoformat(), due, d["event_date"],
            s.get(i18n.text_key("intro_facture", lg), ""), did, lg))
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
    s = doc_settings(d)
    lg = i18n.lang(d["lang"])
    L = i18n.DOC[lg]
    total = doc_total(did)
    qr = None
    if d["kind"] == "facture" and total > 0:
        qr = Markup(qr_svg(qr_payload(s, c, d, total, L["info_no"])))
    info = qr_info(s, d, L["info_no"])
    return render_template("doc_print.html", d=d, c=c, lines=lines, total=total, s=s, qr=qr, L=L, lang=lg,
                           closing=s.get(i18n.text_key("closing", lg), ""), info=info)


@app.route("/doc/<int:did>/pdf")
@one_at_a_time
def doc_pdf(did):
    """Vrai fichier PDF à télécharger (sur smartphone, « Imprimer > PDF » ne marche pas toujours)."""
    d, c, lines = load_doc(did)
    s = doc_settings(d)
    lg = i18n.lang(d["lang"])
    L = i18n.DOC[lg]
    total = doc_total(did)
    payload = qr_payload(s, c, d, total, L["info_no"]) if d["kind"] == "facture" and total > 0 else None
    data = pdfdoc.render(d, c, lines, total, s, L, s.get(i18n.text_key("closing", lg), ""),
                         qr_info(s, d, L["info_no"]), payload)
    name = secure_filename(f"{L[d['kind']]}-{d['number'] or L['draft'].lower()}.pdf") or "document.pdf"
    return send_file(io.BytesIO(data), mimetype="application/pdf", as_attachment=True, download_name=name)


# ---------------------------------------------------------------- QR-facture suisse
# Caractères admis dans une QR-facture (Swiss Payment Standards) : latin de base et étendu A, Ș ș Ț ț, €
QR_CHARS = "\x20-\x7e\xa0-\u017f\u0218-\u021b\u20ac"


def qr_clean(text):
    """Retire ce que les banques refuseraient (emoji, tirets longs, retours à la ligne…)."""
    text = re.sub("[\u2013\u2014]", "-", text or "").replace("\u2019", "'")
    return re.sub(" {2,}", " ", re.sub(f"[^{QR_CHARS}]", "", text))


def qr_info(s, d, info_no="N° de facture"):
    """Message non structuré de la QR-facture (140 caractères max.), identique sur le bulletin imprimé.
    Si un message est défini dans les Réglages, il est repris tel quel et seul (certaines banques,
    comme Revolut, exigent une référence exacte). Sinon : n° de facture puis motif."""
    message = s.get("qr_message", "").strip()
    if message:
        return message[:140]
    # Séparateur « - » : la norme n'accepte que les caractères latins (pas de tiret long « – »)
    head = f"{info_no}: {d['number'] or ''}".strip()
    title = qr_clean(d["title"]).strip()
    return (f"{head} - {title}" if title else head)[:140].strip()


def qr_payload(s, c, d, total, info_no="N° de facture"):
    info = qr_info(s, d, info_no)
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
    closed = closed_problem(e["exp_date"]) if e else None
    if request.method == "POST":
        f = request.form
        if closed:
            flash(closed)
            return redirect(url_for("expense_edit", eid=eid))
        if f.get("delete") and e:
            db().execute("DELETE FROM expenses WHERE id=?", (eid,))
            db().commit()
            drop_receipt(e["receipt"])
            flash("Frais supprimé" + (" (le justificatif reste dans le dossier)." if security.LOCAL else ", avec son justificatif."))
            return redirect(url_for("expenses"))
        if f["category"] not in EXPENSE_CATS or (f.get("asset_class") or None) not in (None, *ASSET_RATES):
            raise ValueError("catégorie")
        iso_day(f["exp_date"])
        # Une classe d'amortissement choisie fait du frais du matériel durable, quelle que soit la catégorie
        asset_class = f.get("asset_class") or None
        category = "investissement" if asset_class else f["category"]
        problem = closed_problem(f["exp_date"]) or disposed_problem(e, category, f["exp_date"]) or asset_problem(e, category, asset_class, f["exp_date"])
        if problem:
            flash(problem)
            return render_template("expense_form.html", e={**(dict(e) if e else {}), **f.to_dict()}), 400
        number = e["number"] if e else f"B-{next_number('next_expense'):03d}"
        receipt = e["receipt"] if e else None
        file = request.files.get("receipt")
        if file and file.filename:
            try:
                receipt = security.save_receipt(file, f["exp_date"], number, f["description"], receipts_dir())
            except ValueError as err:
                flash(str(err))
                return render_template("expense_form.html", e=e), 400
        vals = (number, f["exp_date"], short(f["description"], 500), category, money(f["amount"]), receipt,
                f.get("supplier", "").strip()[:80], asset_class)
        if e:
            db().execute("""UPDATE expenses SET number=?,exp_date=?,description=?,category=?,amount=?,receipt=?,supplier=?,
                            asset_class=? WHERE id=?""", vals + (eid,))
        else:
            db().execute("""INSERT INTO expenses (number,exp_date,description,category,amount,receipt,supplier,asset_class)
                            VALUES (?,?,?,?,?,?,?,?)""", vals)
        db().commit()
        if e and e["receipt"] != receipt:
            drop_receipt(e["receipt"])
        flash(f"Frais {number} enregistré" + (" comme matériel durable (amorti)." if category != f["category"] else "."))
        return redirect(url_for("expense_edit") if f.get("again") else url_for("expenses"))
    asset = book = None
    if e and e["category"] == "investissement":
        asset, y = e, int((e["disposed"] or date.today().isoformat())[:4])
        row = next((a for a in depreciation_plan(y) if a["id"] == eid), None)
        # valeur à passer en charge : celle du 01.01, ou le prix d'achat si l'objet est de l'année
        book = 0.0 if row is None else row["cost"] if row["new"] else row["open"]
    return render_template("expense_form.html", e=e, closed=closed, asset=asset, book=book,
                           disposal_closed=closed_problem(e["disposed"]) if asset else None)


@app.route("/materiel/<int:eid>/sortie", methods=["POST"])
def asset_disposal(eid):
    """Sort un objet cassé ou plus utilisé (sa valeur restante passe en charge à cette date), ou annule la sortie."""
    e = db().execute("SELECT * FROM expenses WHERE id=? AND category='investissement'", (eid,)).fetchone()
    if not e:
        abort(404)
    f, back = request.form, redirect(url_for("expense_edit", eid=eid) + "#sortie")
    if f["action"] == "annuler":
        day = reason = None
        problem = closed_problem(e["disposed"])
        msg = f"Sortie de {e['number']} annulée : l'amortissement reprend."
    elif f["action"] == "sortir" and f["disposal"] in DISPOSALS:
        day, reason = datetime.strptime(f["disposed"], "%Y-%m-%d").date().isoformat(), f["disposal"]
        problem = closed_problem(e["disposed"], day)
        if not problem and not e["exp_date"] <= day <= date.today().isoformat():
            problem = f"Date de sortie : entre l'achat ({dch(e['exp_date'])}) et aujourd'hui."
        msg = f"{e['number']} sorti le {dch(day)}."
    else:
        abort(400)
    if problem:
        flash(problem)
        return back
    db().execute("UPDATE expenses SET disposed=?, disposal=? WHERE id=?", (day, reason, eid))
    db().commit()
    flash(msg)
    return back


def disposed_problem(e, category, exp_date):
    """Message d'erreur si cette modification contredit la sortie déjà enregistrée de l'objet, sinon None."""
    if e and e["disposed"] and (category != "investissement" or exp_date > e["disposed"]):
        return f"{e['number']} est sorti le {dch(e['disposed'])} : annule d'abord la sortie, ou garde une date d'achat antérieure."
    return None


def asset_problem(e, category, asset_class, exp_date):
    """Message d'erreur si ce classement est refusé, sinon None. e : le frais avant modification (None si nouveau)."""
    if category != "investissement":
        return None
    if asset_class not in ASSET_RATES:
        return "Matériel durable : choisis la classe d'amortissement."
    y = int(exp_date[:4])
    if e and e["category"] != "investissement" and y < amort_start():
        # déjà déduit en charge l'année de l'achat (déclaration déposée) : l'amortir le déduirait une 2e fois
        return (f"« {e['description']} » ({y}) a déjà été compté en frais en {y} : l'amortir maintenant le déduirait "
                f"deux fois. Laisse-le en frais, ou mets « Premier exercice amorti » à {y} dans Réglages si la "
                f"déclaration {y} n'est pas encore déposée.")
    return None


@app.route("/materiel", methods=["GET", "POST"])
def assets_page():
    """Classer d'un coup le matériel durable déjà saisi (toutes années) et les achats de matériel encore en frais."""
    start = amort_start()
    assets = db().execute("""SELECT * FROM expenses WHERE category='investissement'
                             ORDER BY asset_class IS NOT NULL, exp_date DESC, id DESC""").fetchall()
    others = db().execute("""SELECT * FROM expenses WHERE category IN ('materiel', 'logiciel', 'autre')
                             AND substr(exp_date,1,4)>=? ORDER BY amount DESC, exp_date DESC""", (str(start),)).fetchall()
    # Matériel durable acheté avant le premier exercice amorti : la classe ne compte que dès cet exercice
    last = closed_year()
    closed = {e["id"] for e in list(assets) + list(others)
              if max(int(e["exp_date"][:4]), start if e["category"] == "investissement" else 0) <= last}
    if request.method == "POST":
        f = request.form
        done, errs = 0, []
        for e in list(assets) + list(others):
            v = f.get(f"c{e['id']}")
            if v is None or (v or None) == e["asset_class"]:
                continue
            if v and v not in ASSET_RATES:
                abort(400)
            if e["id"] in closed:
                errs.append(f"{e['number']} : exercice clôturé, la classe ne change plus.")
                continue
            if not v and e["category"] == "investissement":
                errs.append(f"{e['number']} : le matériel durable doit garder une classe (ou change sa catégorie dans le frais).")
                continue
            problem = asset_problem(e, "investissement", v, e["exp_date"]) if v else None
            if problem:
                errs.append(problem)
                continue
            db().execute("UPDATE expenses SET category=?, asset_class=? WHERE id=?",
                         ("investissement" if v else e["category"], v or None, e["id"]))
            done += 1
        db().commit()
        for m in errs:
            flash(m)
        flash(f"{done} objet(s) mis à jour.")
        return redirect(url_for("assets_page"))
    year = date.today().year
    plan = {a["id"]: a for a in depreciation_plan(year)}
    return render_template("assets.html", assets=assets, others=others, start=start, plan=plan, year=year,
                           closed=closed)


# ---------------------------------------------------------------- Recettes sur décompte
@app.route("/recettes")
def incomes():
    year = request.args.get("year", str(date.today().year))
    rows = db().execute("SELECT * FROM incomes WHERE substr(inc_date,1,4)=? ORDER BY inc_date DESC, id DESC", (year,)).fetchall()
    return render_template("incomes.html", rows=rows, year=year,
                           gross=sum(r["gross"] for r in rows), fee=sum(r["fee"] or 0 for r in rows))


@app.route("/recettes/new", methods=["GET", "POST"])
@app.route("/recettes/<int:iid>", methods=["GET", "POST"])
def income_edit(iid=None):
    """Recette reçue sans facture émise : décompte SUISA, plateforme de cours, cachet payé par l'organisateur…
    Brut en recette ; la commission retenue par le payeur est comptée en frais (catégorie « commission »)."""
    e = db().execute("SELECT * FROM incomes WHERE id=?", (iid,)).fetchone() if iid else None
    if iid and not e:
        abort(404)
    closed = closed_problem(e["inc_date"]) if e else None
    payers = [r[0] for r in db().execute(
        "SELECT name FROM clients UNION SELECT payer FROM incomes WHERE payer!='' ORDER BY 1 COLLATE NOCASE")]
    if request.method == "POST":
        f = request.form
        if closed:
            flash(closed)
            return redirect(url_for("income_edit", iid=iid))
        if f.get("delete") and e:
            db().execute("DELETE FROM incomes WHERE id=?", (iid,))
            db().commit()
            drop_receipt(e["receipt"])
            flash("Recette supprimée" + (" (le justificatif reste dans le dossier)." if security.LOCAL else ", avec son justificatif."))
            return redirect(url_for("incomes"))
        if f["category"] not in LINE_CATS:
            raise ValueError("catégorie")
        iso_day(f["inc_date"])
        if problem := closed_problem(f["inc_date"]):
            flash(problem)
            return render_template("income_form.html", e={**(dict(e) if e else {}), **f.to_dict()}, payers=payers), 400
        gross, fee = money(f["gross"]), money(f.get("fee"))
        if gross <= 0 or not 0 <= fee <= gross:
            flash("Montant brut positif, et commission entre 0 et le montant brut.")
            return render_template("income_form.html", e=e, payers=payers), 400
        number = e["number"] if e else f"E-{next_number('next_income'):03d}"
        receipt = e["receipt"] if e else None
        file = request.files.get("receipt")
        if file and file.filename:
            try:
                receipt = security.save_receipt(file, f["inc_date"], number, f["description"], receipts_dir())
            except ValueError as err:
                flash(str(err))
                return render_template("income_form.html", e=e, payers=payers), 400
        vals = (number, f["inc_date"], f.get("payer", "").strip()[:80], short(f["description"], 500), f["category"],
                round(gross, 2), round(fee, 2), receipt)
        if e:
            db().execute("UPDATE incomes SET number=?,inc_date=?,payer=?,description=?,category=?,gross=?,fee=?,receipt=? WHERE id=?",
                         vals + (iid,))
        else:
            db().execute("INSERT INTO incomes (number,inc_date,payer,description,category,gross,fee,receipt) VALUES (?,?,?,?,?,?,?,?)",
                         vals)
        db().commit()
        if e and e["receipt"] != receipt:
            drop_receipt(e["receipt"])
        flash(f"Recette {number} enregistrée.")
        return redirect(url_for("income_edit") if f.get("again") else url_for("incomes"))
    return render_template("income_form.html", e=e, payers=payers, closed=closed)


@app.route("/justificatifs/<path:p>")
def receipt(p):
    return send_from_directory(receipts_dir(), p, as_attachment=False)


# ---------------------------------------------------------------- Rapports
def opening_balance(year):
    """Solde du compte séparé au 01.01, s'il n'est pas saisi : dernier solde connu, plus les mouvements depuis.
    Dernier solde connu : solde réel au 31.12 ou solde d'ouverture saisi ; aucun : 0 au premier exercice enregistré."""
    rows = db().execute("SELECT year, opening_bank, closing_bank FROM years WHERE year<? ORDER BY year DESC", (year,)).fetchall()
    if not rows:
        return 0.0
    balance, first = 0.0, rows[-1]["year"]
    for r in rows:
        if r["closing_bank"] is not None:
            balance, first = r["closing_bank"], r["year"] + 1
            break
        if r["opening_bank"] is not None:
            balance, first = r["opening_bank"], r["year"]
            break
    span = (str(first), str(year - 1))
    for sql in ("""SELECT SUM(l.qty*l.unit_price) FROM lines l JOIN documents d ON d.id=l.doc_id
                   WHERE d.kind='facture' AND d.status='payee' AND substr(d.paid_date,1,4) BETWEEN ? AND ?""",
                "SELECT SUM(gross-COALESCE(fee,0)) FROM incomes WHERE substr(inc_date,1,4) BETWEEN ? AND ?",
                "SELECT -SUM(amount) FROM expenses WHERE substr(exp_date,1,4) BETWEEN ? AND ?"):
        balance += db().execute(sql, span).fetchone()[0] or 0.0
    return balance


def report_data(year):
    """Comptabilité simplifiée (art. 957 al. 2 CO, art. 125 al. 2 LIFD), principe d'encaissement :
    recettes = factures payées dans l'année + recettes sur décompte (brut), dépenses = frais payés dans l'année
    + commissions retenues sur les décomptes (jamais passées par le compte : ni prélèvement ni apport).
    Compte mixte : l'activité n'a pas de compte bancaire, l'argent passe par le compte privé
      -> chaque recette est un prélèvement privé, chaque frais (et investissement) un apport privé.
    Compte séparé : prélèvements nets = ce qui manque sur le compte au 31.12 (solde réel saisi)."""
    y = str(year)
    end = f"{y}-12-31"
    mixed = settings().get("bank_mode", "mixte") != "separe"
    row = db().execute("SELECT opening_bank, closing_bank FROM years WHERE year=?", (year,)).fetchone()
    opening = 0.0
    if not mixed:
        opening = row["opening_bank"] if row else None
        if opening is None:  # pas saisi : solde au 31.12 de l'année précédente (réel, sinon calculé)
            opening = opening_balance(year)
    closing_real = row["closing_bank"] if row and not mixed else None
    inc = db().execute("""SELECT l.category, SUM(l.qty*l.unit_price) t FROM lines l JOIN documents d ON d.id=l.doc_id
        WHERE d.kind='facture' AND d.status='payee' AND substr(d.paid_date,1,4)=? GROUP BY l.category""", (y,)).fetchall()
    income = {k: 0.0 for k in LINE_CATS}
    for r in inc:
        income[r["category"]] = r["t"]
    for r in db().execute("SELECT category, SUM(gross) t FROM incomes WHERE substr(inc_date,1,4)=? GROUP BY category", (y,)):
        income[r["category"]] = income.get(r["category"], 0.0) + r["t"]
    fees = db().execute("SELECT COALESCE(SUM(fee),0) t FROM incomes WHERE substr(inc_date,1,4)=?", (y,)).fetchone()["t"]
    exp = db().execute("SELECT category, SUM(amount) t FROM expenses WHERE substr(exp_date,1,4)=? GROUP BY category", (y,)).fetchall()
    costs = {k: 0.0 for k in EXPENSE_CATS}
    for r in exp:
        costs[r["category"]] = r["t"]
    costs["commission"] += fees
    invest = costs.pop("investissement")
    assets = depreciation_plan(year)
    amort = sum(a["amort"] for a in assets)
    total_income = sum(income.values())
    cash_costs = sum(costs.values())   # dépenses payées (sans l'amortissement, qui ne sort pas d'argent)
    if amort:
        costs["amortissement"] = amort
    disposals = sum(a["written_off"] for a in assets)
    if disposals:
        costs["sortie"] = disposals
    total_costs = cash_costs + amort + disposals
    result = total_income - total_costs
    equipment_start = sum(a["open"] for a in assets)
    equipment = sum(a["close"] for a in assets)  # valeur comptable au 31.12

    # Débiteurs au 31.12 : factures émises jusqu'au 31.12 et pas encore payées à cette date
    debtor_rows = [dict(d, total=doc_total(d["id"])) for d in db().execute(
        """SELECT d.id, d.number, d.doc_date, d.due_date, d.title, c.name cname FROM documents d
           LEFT JOIN clients c ON c.id=d.client_id
           WHERE d.kind='facture' AND d.doc_date<=? AND (d.status='envoyee' OR (d.status='payee' AND d.paid_date>?))
           ORDER BY d.doc_date, d.number""", (end, end))]
    debtors = sum(d["total"] for d in debtor_rows)

    if mixed:
        bank_start = bank = 0.0
        withdrawals = total_income - fees              # recettes versées sur le compte privé (net des commissions)
        contributions = cash_costs - fees + invest     # frais et matériel payés avec l'argent privé
        bank_estimated = False
    else:
        bank_start = opening
        computed = opening + total_income - cash_costs - invest
        bank_estimated = closing_real is None
        bank = computed if bank_estimated else closing_real
        net = computed - bank                   # > 0 : argent sorti vers le privé
        withdrawals, contributions = max(net, 0.0), max(-net, 0.0)
    capital_start = bank_start + equipment_start
    capital_end = capital_start + result + contributions - withdrawals

    # Relevés détaillés (date, contrepartie, nature, montant)
    receipts = [dict(d, total=doc_total(d["id"]), fee=0, statement=False) for d in db().execute(
        """SELECT d.id, d.number, d.paid_date, d.title, c.name cname FROM documents d LEFT JOIN clients c ON c.id=d.client_id
           WHERE d.kind='facture' AND d.status='payee' AND substr(d.paid_date,1,4)=?""", (y,))]
    statements = db().execute("""SELECT number, inc_date, payer, description, gross, fee, receipt FROM incomes
                                 WHERE substr(inc_date,1,4)=?""", (y,)).fetchall()
    receipts += [dict(number=r["number"], paid_date=r["inc_date"], title=r["description"], cname=r["payer"],
                      total=r["gross"], fee=r["fee"] or 0, statement=True, receipt=r["receipt"]) for r in statements]
    receipts.sort(key=lambda d: (d["paid_date"] or "", d["number"] or ""))
    spendings = [dict(r) for r in db().execute("""SELECT number, exp_date, supplier, description, category, amount, receipt
                                                  FROM expenses WHERE substr(exp_date,1,4)=?""", (y,))]
    # Commission retenue : une ligne de dépense par décompte (justificatif = le décompte)
    spendings += [dict(number=r["number"], exp_date=r["inc_date"], supplier=r["payer"], description=r["description"],
                       category="commission", amount=r["fee"], receipt=r["receipt"], fee_of=True)
                  for r in statements if r["fee"]]
    spendings.sort(key=lambda e: (e["exp_date"] or "", e["number"] or ""))
    return dict(year=year, mixed=mixed, opening=opening, income=income, costs=costs, invest=invest,
                total_income=total_income, total_costs=total_costs, result=result,
                bank=bank, bank_start=bank_start, bank_estimated=bank_estimated,
                equipment=equipment, total_assets=bank + equipment,
                capital_start=capital_start, capital_end=capital_end,
                withdrawals=withdrawals, contributions=contributions,
                debtors=debtors, debtor_rows=debtor_rows, receipts=receipts, spendings=spendings,
                cash_costs=cash_costs, amort=amort, disposals=disposals, assets=assets, amort_start=amort_start(),
                pre_start=any(int(a["bought"][:4]) < amort_start() and a["cls"] for a in assets))


def amort_start():
    try:
        return int(settings().get("amort_start") or DEFAULT_SETTINGS["amort_start"])
    except ValueError:
        return int(DEFAULT_SETTINGS["amort_start"])


def depreciation_plan(year):
    """Plan d'amortissement de l'exercice : une ligne par objet encore au bilan (ou acheté dans l'année).
    Dégressif sur la valeur comptable, taux annuel complet dès l'année d'achat (ou dès amort_start pour le matériel
    plus ancien) ; reste < 1 CHF amorti entièrement. Sans classe : porté au prix d'achat, non amorti.
    Objet sorti : toute la valeur restante part en charge l'année de la sortie (written_off), puis il quitte le plan."""
    start = amort_start()
    rows = []
    for e in db().execute("""SELECT id, number, exp_date, description, supplier, amount, asset_class, disposed, disposal
                             FROM expenses WHERE category='investissement' AND substr(exp_date,1,4)<=?
                             AND (disposed IS NULL OR substr(disposed,1,4)>=?) ORDER BY exp_date, number""",
                          (str(year), str(year))):
        out = (e["disposed"] or "").startswith(str(year))
        bought = int(e["exp_date"][:4])
        rate = ASSET_RATES.get(e["asset_class"])
        bv, open_, amort = e["amount"], None, 0.0
        for yy in range(max(bought, min(start, year)) if rate else year, year + 1):  # avant start, rien ne s'amortit
            if yy == year:
                open_ = bv if bought < year else 0.0
            d = 0.0
            if rate and yy >= start and bv > 0 and not (out and yy == year):
                d = round(bv * rate, 2)
                if bv - d < 1:
                    d = bv
            if yy == year:
                amort = d
            bv = round(bv - d, 2)
        if open_ == 0 and bought < year:
            continue  # entièrement amorti les années précédentes
        written_off = bv if out else 0.0
        rows.append(dict(id=e["id"], number=e["number"], bought=e["exp_date"], item=e["description"], supplier=e["supplier"],
                         cls=e["asset_class"] if rate else None, rate=rate, cost=e["amount"], open=open_,
                         amort=amort, written_off=written_off, close=round(bv - written_off, 2), new=bought == year,
                         disposed=e["disposed"] if out else None, disposal=e["disposal"] if out else None))
    return rows


def _standalone(html):
    """Page HTML autonome pour l'archive : sans script, icône ni barre d'outils de l'app."""
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)
    html = re.sub(r'<link rel="icon"[^>]*>', "", html)
    return re.sub(r'<div class="noprint">.*?</div>', "", html, count=1, flags=re.S)


@app.route("/export")
@one_at_a_time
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
        for e in db().execute("""SELECT receipt FROM expenses WHERE substr(exp_date,1,4)=? AND receipt IS NOT NULL
                                 UNION ALL SELECT receipt FROM incomes WHERE substr(inc_date,1,4)=? AND receipt IS NOT NULL""",
                              (str(year), str(year))):
            p = os.path.realpath(os.path.join(root, e["receipt"]))
            # uniquement des fichiers du dossier du compte (jamais de chemin qui en sort)
            if p.startswith(root + os.sep) and os.path.isfile(p) and p not in added:
                added.add(p)
                z.write(p, "justificatifs/" + os.path.relpath(p, root).replace(os.sep, "/"))
        z.writestr(f"rapport-{year}.html", render_report(year, settings().get("doc_lang")))
        for kind in REPORT_PDFS:
            lg = settings().get("doc_lang")
            z.writestr(report_pdf_name(kind, year, lg), report_pdf_bytes(kind, year, lg))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=f"ZikosCompta-{year}.zip")


# Colonnes d'auth.db remises à la personne : ni hachages, ni clé 2FA, ni codes de secours, ni jetons
ACCOUNT_EXPORT = {
    "compte": "SELECT username, email, created, terms, terms_at FROM users WHERE id=?",
    "sessions": "SELECT created, last, ip, ua, method FROM sessions WHERE user_id=?",
    "journal": "SELECT ts, kind, ip, ua, detail FROM events WHERE user_id=? ORDER BY ts",
    "passkeys": "SELECT name, created, last_used FROM passkeys WHERE user_id=?"}


@app.route("/export/tout")
@one_at_a_time
def export_all():
    """Toutes les données du compte dans un format réutilisable (droit d'accès et remise des données) :
    chaque table en JSON, et tous les justificatifs."""
    con, uid, root = auth_db(), session["uid"], os.path.realpath(receipts_dir())
    rows = lambda c, sql, *a: [dict(r) for r in c.execute(sql, a)]  # noqa: E731
    buf = tempfile.SpooledTemporaryFile(max_size=50 * 1024 * 1024)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        put = lambda name, data: z.writestr(name, json.dumps(data, ensure_ascii=False, indent=1))  # noqa: E731
        put("compte.json", {k: rows(con, sql, uid) for k, sql in ACCOUNT_EXPORT.items()})
        put("comptabilite.json", {t: rows(db(), f"SELECT * FROM {t}") for t in
                                  ("settings", "clients", "documents", "lines", "incomes", "expenses", "years")})
        for d, _, files in os.walk(root):
            for f in files:
                p = os.path.join(d, f)
                z.write(p, "justificatifs/" + os.path.relpath(p, root).replace(os.sep, "/"))
    security.event(con, "export", uid)
    con.commit()
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name="ZikosCompta-mes-donnees.zip")


@app.route("/compte/supprimer", methods=["GET", "POST"])
def account_delete():
    """Suppression par la personne elle-même, avec confirmation (passkey ou code). GET : la page de confirmation."""
    con, uid = auth_db(), session["uid"]
    user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    days = security.DELETED_KEEP // 86400
    changes = [("Compte", user["username"], "supprimé"),
               ("Factures, devis, clients, frais et justificatifs", "sur le site", f"effacés (définitivement après {days} jours)")]
    problem = passkeys.confirm(con, request.form, changes) if request.method == "POST" else ""
    if problem is not None:
        return passkeys.confirm_page(url_for("account_delete"), changes, problem)
    delete_account(con, user)
    security.event(con, "account_deleted")
    con.commit()
    security.log.info("Compte supprimé par son titulaire uid=%s", uid)
    if user["email"]:
        who = os.environ.get("ZIKOS_CONTACT") or "l'administrateur du site"
        security.send_mail(None, user["email"], "ZikosCompta : ton compte est supprimé",
                           f"Bonjour {user['username']},\n\nTon compte et ses données ont été retirés du site. Ils seront effacés "
                           f"définitivement dans {days} jours.\n\nSi ce n'est pas toi, ou si c'est une erreur, écris avant ce délai à {who}.\n")
    session.clear()
    flash("Ton compte est supprimé.")
    return redirect(url_for("login"))


def render_report(year, lang):
    """Rapport complet en une page HTML autonome, pour l'archive ZIP."""
    lg = i18n.lang(lang)
    return render_template("report.html", r=report_data(year), s=settings(), printed=date.today().isoformat(),
                           L=i18n.REPORT[lg], LC=i18n.LINE_CATS[lg], EC=report_cats(lg), AC=i18n.ASSET_SHORT[lg],
                           DC=i18n.DISPOSALS[lg],
                           lang=lg)


def report_cats(lg):
    """Catégories de dépenses du rapport : celles du formulaire + « Amortissements » et matériel sorti (calculés, jamais saisis)."""
    return {**i18n.EXPENSE_CATS[lg], "amortissement": i18n.REPORT[lg]["amort"], "sortie": i18n.REPORT[lg]["disposals"]}


def monthly(r):
    """Recettes encaissées et dépenses payées, mois par mois. Hors matériel durable (à l'actif), amortissement et sorties (annuels)."""
    months = [dict(name=n, long=lg, income=0.0, costs=0.0) for n, lg in MONTHS]
    for d in r["receipts"]:
        months[int(d["paid_date"][5:7]) - 1]["income"] += d["total"]
    for e in r["spendings"]:
        if e["category"] != "investissement":
            months[int(e["exp_date"][5:7]) - 1]["costs"] += e["amount"]
    return months


def nice_ceil(v):
    """Haut de l'axe : premier nombre rond (1, 2, 4, 6, 8 ou 10 × 10ⁿ) qui contient v."""
    if v <= 0:
        return 100
    p = 10 ** (len(str(int(v))) - 1)
    return next(m * p for m in (1, 2, 4, 6, 8, 10) if m * p >= v)


@app.route("/rapport")
def report():
    """Tableau de bord de l'exercice et téléchargement des deux PDF."""
    year = request.args.get("year", type=int) or date.today().year
    if not 2000 <= year <= 2100:
        abort(404)
    r, prev = report_data(year), report_data(year - 1)
    months = monthly(r)
    by_amount = lambda d: sorted(((k, v) for k, v in d.items() if v), key=lambda kv: -kv[1])  # noqa: E731
    return render_template("bilan.html", r=r, months=months, EC=report_cats("fr"),
                           top=nice_ceil(max(max(m["income"], m["costs"]) for m in months)),
                           prev=prev if prev["receipts"] or prev["spendings"] else None,
                           incomes=by_amount(r["income"]), costs=by_amount(r["costs"]),
                           closed=date.today().year > year, closed_year=closed_year(), lang=i18n.lang(request.args.get("lang") or settings().get("doc_lang")),
                           no_receipt=sum(1 for e in r["spendings"] if not e["receipt"] and not e.get("fee_of")),
                           no_statement=sum(1 for d in r["receipts"] if d["statement"] and not d["receipt"]),
                           no_class=sum(1 for a in r["assets"] if not a["cls"] and not a["disposed"]) if year >= r["amort_start"] else 0)


@app.route("/rapport/cloture", methods=["POST"])
def closing():
    """Clôture un exercice terminé (et les précédents), ou rouvre le dernier clôturé."""
    year, a, last = int(request.form["year"]), request.form["action"], closed_year()
    if a == "cloturer" and max(last, 1999) < year < date.today().year:
        new, msg = year, f"Exercice {year} clôturé."
    elif a == "rouvrir" and year == last:
        new, msg = year - 1, f"Exercice {year} rouvert. Clôture-le de nouveau après tes corrections."
    else:
        abort(400)
    db().execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('closed_year', ?)", (str(new),))
    db().commit()
    if a == "rouvrir" and not security.LOCAL:
        security.event(auth_db(), "reopened", session["uid"], str(year))
        auth_db().commit()
        security.notify(auth_db(), session["uid"], f"L'exercice {year}, clôturé, a été rouvert : ses écritures peuvent de nouveau changer.")
    flash(msg)
    return redirect(url_for("report", year=year))


REPORT_PDFS = ("bilan", "resultat")


def report_pdf_name(kind, year, lang="fr"):
    names = {"fr": ("bilan", "compte-de-resultat"), "de": ("bilanz", "erfolgsrechnung")}[i18n.lang(lang)]
    return f"{names[0] if kind == 'bilan' else names[1]}-{year}.pdf"


def report_pdf_bytes(kind, year, lang):
    """Bilan ou compte de résultat en fichier PDF séparé (art. 125 al. 2 LIFD : les deux relevés sont demandés)."""
    lg = i18n.lang(lang)
    r, s, L, printed = report_data(year), settings(), i18n.REPORT[lg], date.today().isoformat()
    if kind == "bilan":
        return reportpdf.balance_sheet(r, s, L, i18n.ASSET_SHORT[lg], i18n.DISPOSALS[lg], printed)
    return reportpdf.income_statement(r, s, L, i18n.LINE_CATS[lg], report_cats(lg), printed)


@app.route("/rapport/<kind>.pdf")
@one_at_a_time
def report_pdf(kind):
    if kind not in REPORT_PDFS:
        abort(404)
    year = request.args.get("year", type=int) or date.today().year
    if not 2000 <= year <= 2100:
        abort(404)
    lg = request.args.get("lang") or settings().get("doc_lang")
    return send_file(io.BytesIO(report_pdf_bytes(kind, year, lg)), mimetype="application/pdf", as_attachment=True,
                     download_name=report_pdf_name(kind, year, lg))


# ---------------------------------------------------------------- Réglages
def iban_key_ok(v):
    """Clé de contrôle (mod 97) d'un IBAN en majuscules et sans espaces."""
    return int("".join(str(int(ch, 36)) for ch in v[4:] + v[:4])) % 97 == 1


# Lettres cyrilliques et grecques qui s'impriment comme des lettres latines
LOOKALIKES = str.maketrans("АВСЕНІЈКМОРЅТХУΑΒΕΖΗΙΚΜΝΟΡΤΥΧ", "ABCEHIJKMOPSTXYABEZHIKMNOPTYX")


def foreign_iban(did):
    """Premier IBAN écrit sur ce document qui n'est pas celui des Réglages, sinon None."""
    d, c, lines = load_doc(did)
    s = settings()
    number = d["number"] or f"{s.get('prefix_invoice', '')}{s['next_invoice']}"  # le préfixe est un texte libre
    return other_iban("\n".join(str(v or "") for v in (number, d["title"], d["event_date"], d["intro"],
                                                       *(l["description"] for l in lines), *(dict(c).values() if c else ()))))


def other_iban(text):
    """Premier IBAN de ce texte qui n'est pas celui des Réglages, sinon None."""
    # Chiffres et lettres pleine chasse, d'autres écritures ou qui ressemblent : ramenés à 0-9 et A-Z
    text = unicodedata.normalize("NFKC", text).upper().translate(LOOKALIKES)
    text = "".join(str(unicodedata.decimal(ch, ch)) for ch in text)
    own = re.sub(r"\W", "", settings()["iban"]).upper()
    # (?=...) : aussi les IBAN qui suivent de près un autre
    for m in re.finditer(r"(?=([A-Z]{2}[\W_]*[0-9][\W_]*[0-9](?:[\W_]*[0-9A-Z]){11,30}))", text):
        v = re.sub(r"[\W_]", "", m[1])
        if own and v.startswith(own):
            continue
        for n in range(15, len(v) + 1):  # la longueur dépend du pays
            if sum(ch.isdigit() for ch in v[:n]) >= 10 and iban_key_ok(v[:n]):
                return v[:n]
    return None


def iban_problem(iban):
    """Message d'erreur si l'IBAN ne peut pas servir sur une QR-facture, sinon None."""
    v = iban.replace(" ", "").upper()
    if not re.fullmatch(r"(CH|LI)\d{7}[0-9A-Z]{12}", v):
        return "IBAN : un IBAN suisse ou liechtensteinois de 21 caractères (CH.. .... .... .... .... .)."
    if not iban_key_ok(v):
        return "IBAN : la clé de contrôle ne correspond pas (faute de frappe ?)."
    if 30000 <= int(v[4:9]) <= 31999:
        return "IBAN : c'est un QR-IBAN (il exige une référence QR) ; utilise l'IBAN normal du compte."
    return None


NUMBER_FIELDS = {"payment_days": "Délai de paiement", "next_invoice": "Prochain n° de facture",
                 "next_quote": "Prochain n° de devis", "next_expense": "Prochain n° de frais",
                 "next_income": "Prochain n° de recette"}


def settings_errors(f):
    """Liste des erreurs de saisie (vide si tout est valable). Rien n'est enregistré s'il y en a."""
    errs = []
    for k, label in NUMBER_FIELDS.items():
        if k in f and not re.fullmatch(r"\d{1,6}", f[k].strip()):
            errs.append(f"{label} : un nombre entier (sans lettres) ; le préfixe se règle à côté.")
    for k in ("prefix_invoice", "prefix_quote"):
        if k in f and not re.fullmatch(r"[A-Za-z0-9._/-]{0,12}", f[k].strip()):
            errs.append("Préfixe : 12 caractères max. (lettres, chiffres, - _ . /).")
    if any(len(f.get(k, "")) > (2000 if k.startswith(("intro_", "closing")) else 200) for k in DEFAULT_SETTINGS):
        errs.append("Texte trop long : 2000 caractères max. pour les introductions et formules, 200 pour les autres champs.")
    # l'IBAN d'exemple reste accepté (compte pas encore configuré : signalé en haut des Réglages)
    if "qr_message" in f and not re.fullmatch(f"[{QR_CHARS}]{{0,140}}", f["qr_message"].strip()):
        errs.append("Message au destinataire : 140 caractères max., sur une seule ligne, sans emoji ni symbole spécial "
                    "(lettres, chiffres et ponctuation courante).")
    if "iban" in f and f["iban"].strip() != DEFAULT_SETTINGS["iban"] and (p := iban_problem(f["iban"])):
        errs.append(p)
    if "amort_start" in f and not re.fullmatch(r"20\d\d", f["amort_start"].strip()):
        errs.append("Premier exercice amorti : une année (ex. 2026).")
    if f.get("bank_mode", "mixte") not in BANK_MODES or f.get("doc_lang", "fr") not in i18n.LANGS:
        errs.append("Choix invalide.")
    # Ces deux réglages recalculent toutes les années, y compris les exercices clôturés
    s, c = settings(), closed_year()
    if c and f.get("bank_mode", s["bank_mode"]) != s["bank_mode"]:
        errs.append(f"Compte bancaire : ce choix changerait les exercices clôturés (jusqu'à {c}). Rouvre-les d'abord dans Bilan.")
    if not errs and "amort_start" in f and int(f["amort_start"]) != amort_start() and min(int(f["amort_start"]), amort_start()) <= c:
        errs.append(f"Premier exercice amorti : ce choix changerait les exercices clôturés (jusqu'à {c}). Rouvre-les d'abord dans Bilan.")
    if f.get("year"):
        try:
            if not 2000 <= int(f["year"]) <= 2100:
                raise ValueError
            money(f.get("opening_bank"))
            money(f.get("closing_bank"))
            if int(f["year"]) <= c:
                errs.append(f"Compte bancaire : l'exercice {int(f['year'])} est clôturé. Rouvre-le d'abord dans Bilan.")
        except ValueError:
            errs.append("Compte bancaire : année (ex. 2026) et soldes en chiffres (ex. 1234.50).")
    return errs


# Champs dont le changement demande une confirmation (passkey ou 2FA) et déclenche un e-mail d'alerte
SENSITIVE = {"iban": "IBAN", "qr_message": "Message au destinataire", "name": "Nom", "street": "Rue", "house_no": "N°",
             "zip": "NPA", "city": "Localité", "email": "E-mail", "phone": "Téléphone",
             # Textes imprimés sur les factures : on pourrait y écrire un autre compte à créditer
             **{i18n.text_key(k, lg): f"{label} ({name})" for lg, name in i18n.LANGS.items() for k, label in
                (("intro_facture", "Intro facture"), ("intro_devis", "Intro devis"), ("closing", "Formule de politesse"))}}
PAYMENT_KEYS = {"iban", "qr_message", *(k for k in SENSITIVE if k.startswith(("intro_", "closing")))}


def mask_iban(v):
    return f"{v[:4]} … {v[-6:]}" if len(v) > 12 else v


@app.route("/reglages", methods=["GET", "POST"])
def settings_page():
    s = settings()
    if request.method == "POST":
        f = request.form
        errs = settings_errors(f)
        if errs:  # on réaffiche ce qui a été saisi, pour corriger sans tout retaper
            for e in errs:
                flash(e)
            s = {**s, **{k: f[k] for k in DEFAULT_SETTINGS if k in f}}
            return settings_render(s), 400
        new = {k: f[k].strip() for k in DEFAULT_SETTINGS if k in f}
        if "iban" in new:  # format lisible : CH93 0076 2011 6238 5295 7
            new["iban"] = " ".join(re.findall(".{1,4}", new["iban"].replace(" ", "").upper()))
        changed = [k for k in SENSITIVE if k in new and new[k] != s.get(k, "")]
        if changed and not security.LOCAL:
            changes = [(SENSITIVE[k], s.get(k, ""), new[k]) for k in changed]
            problem = passkeys.confirm(auth_db(), f, changes)
            if problem is not None:
                return passkeys.confirm_page(url_for("settings_page"), changes, problem, f.items(multi=True))
        if any(k in PAYEE_KEYS for k in changed):
            freeze_payee(s)
        for k, v in new.items():
            if k.startswith("intro_") and s.get(k) != v:
                # Les brouillons qui ont encore l'ancien texte prennent le nouveau (les documents émis gardent le leur)
                kind, _, lg = k[len("intro_"):].partition("_")
                db().execute("""UPDATE documents SET intro=? WHERE kind=? AND status='brouillon'
                                AND COALESCE(lang,'fr')=? AND intro=?""", (v, kind, lg or "fr", s.get(k)))
            db().execute("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (k, v))
        if f.get("year"):
            closing = f.get("closing_bank", "").strip()
            opening = f.get("opening_bank", "").strip()  # vide : repris du 31.12 de l'année précédente
            db().execute("""INSERT INTO years (year, opening_bank, closing_bank) VALUES (?,?,?) ON CONFLICT(year)
                            DO UPDATE SET opening_bank=excluded.opening_bank, closing_bank=excluded.closing_bank""",
                         (int(f["year"]), float(opening) if opening else None, float(closing) if closing else None))
        db().commit()
        alert_changes(s, new, changed)
        flash("Réglages enregistrés." + (" Les factures déjà émises gardent l'ancien IBAN." if "iban" in changed else ""))
        return redirect(url_for("settings_page"))
    return settings_render(s)


def alert_changes(old, new, changed):
    """Journal et e-mail après un changement sensible. Les valeurs ne partent pas par e-mail (IBAN : masqué)."""
    con, uid = auth_db(), session["uid"]
    what = []
    if "iban" in changed:
        what.append(f"L'IBAN de tes prochaines factures a changé : {mask_iban(old['iban'])} → {mask_iban(new['iban'])}.")
    others = [SENSITIVE[k] for k in changed if k != "iban"]
    if others:
        what.append(f"Données modifiées : {', '.join(others)}.")
    if not what:
        return
    if PAYMENT_KEYS & set(changed):
        security.event(con, "iban", uid)
    if set(changed) - PAYMENT_KEYS:
        security.event(con, "personal", uid)
    con.commit()
    security.notify(con, uid, "\n".join(what))


def settings_render(s):
    yrs = db().execute("SELECT * FROM years ORDER BY year DESC").fetchall()
    empty = not any(db().execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("documents", "expenses", "incomes"))
    pks = [] if security.LOCAL else auth_db().execute(
        "SELECT id, name, created, last_used FROM passkeys WHERE user_id=? ORDER BY created", (session["uid"],)).fetchall()
    # Coordonnées encore celles d'exemple : les factures et la QR-facture seraient fausses
    unset = [k for k in UNSET_KEYS if s.get(k) == DEFAULT_SETTINGS[k]]
    sessions = [] if security.LOCAL else account.open_sessions(auth_db(), session["uid"])
    return render_template("settings.html", s=s, years=yrs, can_import=empty, passkeys=pks, unset=unset, sessions=sessions)


@app.route("/reglages/import-clubdesk", methods=["POST"])
def import_clubdesk():
    file = request.files.get("csv")
    if not file or not file.filename:
        flash("Choisis un fichier CSV exporté depuis ClubDesk.")
        return redirect(url_for("settings_page"))
    if closed_year():
        flash("Import ClubDesk : rouvre d'abord les exercices clôturés dans Bilan.")
        return redirect(url_for("settings_page"))
    # Les factures importées sont déjà émises : même confirmation que pour les corriger, et leurs textes sont vérifiés
    if not security.LOCAL:
        problem = passkeys.confirm(auth_db(), request.form)
        if problem is not None:
            flash(problem or "Import : confirme avec ta passkey ou ton code.")
            return redirect(url_for("settings_page"))
    try:
        n = clubdesk.import_csv(db(), clubdesk.decode(file.read()))
    except clubdesk.ImportRefused as e:
        flash(str(e))
        return redirect(url_for("settings_page"))
    if not security.LOCAL:
        other = next(filter(None, (foreign_iban(r["id"]) for r in db().execute("SELECT id FROM documents").fetchall())), None)
        security.event(auth_db(), "import", session["uid"])
        auth_db().commit()
        security.notify(auth_db(), session["uid"], f"{n['factures']} factures et {n['frais']} frais ont été importés dans ton compte."
                        + (f" Attention : un texte contient un autre IBAN que le tien, {mask_iban(other)}." if other else ""))
        if other:
            flash(f"Attention : une facture importée contient un autre IBAN que le tien dans son texte ({mask_iban(other)}).")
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
    security.start_session(auth_db(), uid)
    auth_db().commit()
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
    """Lien à usage unique créé dans /admin ou par « manage.py invite ». 1) nom + mot de passe, 2) vérification du 2FA,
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
        email = f.get("email", "").strip()[:254]
        error = None
        if not mailer.EMAIL_RE.match(email):
            error = "Adresse e-mail invalide."
        elif f.get("terms") != "1":
            error = "Il faut accepter les conditions de traitement des données pour créer un compte."
        elif not USERNAME_RE.match(name):
            error = "Nom d'utilisateur : 3 à 40 caractères (lettres, chiffres, . _ -)."
        elif con.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
            error = "Ce nom d'utilisateur est déjà pris."
        else:
            error = account.password_problem(pw, pw2)
        if error:
            return render_template("invite.html", step="account", error=error, username=name, email=email), 400
        secret = pyotp.random_base32()
        # Le lien a pu être lu par quelqu'un d'autre : la suite n'est possible que dans ce navigateur.
        # Recommencer ailleurs reste permis, mais remplace tout (mot de passe et clé 2FA) et arrête l'inscription d'ici.
        session["enrol"] = secrets.token_urlsafe(32)
        con.execute("UPDATE invites SET p_username=?, p_pw_hash=?, p_secret=?, p_email=?, enrol=? WHERE token_hash=?",
                    (name, generate_password_hash(pw), secret, email, security._h(session["enrol"]), inv["token_hash"]))
        con.commit()
        inv = _valid_invite(con, token)
        step = "show2fa"

    mine = inv["p_secret"] and inv["enrol"] == security._h(session.get("enrol", ""))
    if step in ("2fa", "show2fa") and not mine:
        return render_template("invite.html", step="account", username="", email=inv["email"] or "",
                               error="L'inscription a été recommencée ailleurs, ou ce navigateur a perdu la sienne : reprends ici."), 400

    if step == "2fa":
        code = f.get("code", "").strip().replace(" ", "")[:20]
        totp, now_step = pyotp.TOTP(inv["p_secret"]), int(time.time()) // 30
        step_ok = next((st for st in (now_step, now_step - 1, now_step + 1)
                        if code.isascii() and code.isdigit() and len(code) == 6 and hmac.compare_digest(totp.at(st * 30), code)), None)
        if step_ok is None:
            security.record_failure(con, ip)
            step, error = "show2fa", "Code incorrect : vérifie l'heure du téléphone et réessaie."
        else:
            _, plain, hashed = security.new_user_secrets()
            try:
                create_account(con, inv["p_username"], inv["p_pw_hash"], inv["p_secret"], hashed, inv["token_hash"],
                               used_step=step_ok, email=inv["p_email"], terms=security.TERMS)
            except ValueError as e:
                return render_template("invite.html", step="account", error=str(e), email=inv["p_email"]), 400
            security.log.info("Compte créé par invitation ip=%s", ip)
            return render_template("invite.html", step="done", username=inv["p_username"], codes=plain)
    else:
        error = None

    if step == "show2fa":
        uri = pyotp.TOTP(inv["p_secret"]).provisioning_uri(name=inv["p_username"], issuer_name="ZikosCompta")
        # omitsize : viewBox au lieu d'une taille fixe, pour que le CSS mette tout le code à l'échelle sans le rogner ;
        # border=4 : zone blanche réglementaire autour du code, nécessaire à certaines apps
        qr = Markup(segno.make(uri, error="m").svg_inline(border=4, omitsize=True, dark="#000", light="#fff"))
        return render_template("invite.html", step="2fa", qr=qr, secret=inv["p_secret"],
                               username=inv["p_username"], error=error)
    return render_template("invite.html", step="account", error=None, username="", email=inv["email"] or "")


init_db()

if __name__ == "__main__":
    import webbrowser
    webbrowser.open("http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
