"""Sécurité de ZikosCompta : connexion + 2FA (TOTP), CSRF, limitation de débit,
en-têtes HTTP, sessions, erreurs génériques et validation des justificatifs.

Variables d'environnement :
  ZIKOS_SECRET_KEY  clé de session (sinon générée dans data/secret.key)
  ZIKOS_PROD=1      en ligne en HTTPS : cookie Secure + HSTS
  ZIKOS_PROXIES=n   nombre de proxys de confiance devant l'app (nginx = 1)
  ZIKOS_LOCAL=1     logiciel sur l'ordinateur (zikos.py) : profils sans mot de passe ni 2FA,
                    pas d'invitations ni de passkeys, pas de déconnexion automatique
  ZIKOS_OPERATOR, ZIKOS_CONTACT, ZIKOS_HOSTING  page de confidentialité : qui exploite le site, son adresse
                    e-mail, son hébergeur (voir deploy/README.md, étape 10)
  ZIKOS_SMTP_*      envoi des alertes de sécurité par e-mail (voir mailer.py)

Sessions : le cookie ne contient qu'un jeton ; la table `sessions` dit s'il est encore valable. On peut donc
fermer une session à distance (déconnexion, changement de mot de passe, blocage par l'administrateur).
"""
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime
from logging.handlers import RotatingFileHandler

import pyotp
from flask import (abort, flash, g, has_request_context, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import mailer

PROD = os.environ.get("ZIKOS_PROD") == "1"
LOCAL = os.environ.get("ZIKOS_LOCAL") == "1" and not PROD
IDLE_TIMEOUT = 30 * 60          # déconnexion après 30 min d'inactivité
ABSOLUTE_TIMEOUT = 12 * 3600    # et au plus 12 h de session
ADMIN_IDLE_TIMEOUT = 15 * 60    # espace admin : 15 min d'inactivité
MAX_UPLOAD = 10 * 1024 * 1024   # 10 Mo
RECEIPTS_MAX = 1024 ** 3        # 1 Go de justificatifs par compte
LOGIN_FAIL_IP = (5, 15 * 60)    # 5 échecs / 15 min / IP
LOGIN_FAIL_USER = (20, 3600)    # 20 échecs / h / compte (toutes IP) : jamais de blocage de tout le site
EVENTS_KEEP = 90 * 86400        # journal des connexions (IP, appareil) : 90 jours
DELETED_KEEP = 30 * 86400       # compte supprimé : récupérable 30 jours, puis effacé (les sauvegardes expirent aussi)
TERMS = 1                       # version de templates/_terms.html : l'augmenter redemande l'accord de chaque compte
GLOBAL_RATE = (240, 60)         # 240 requêtes / min / IP
DUMMY_HASH = generate_password_hash("dummy-password-for-timing")

USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  totp_secret TEXT NOT NULL, last_totp_step INTEGER DEFAULT 0, recovery TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS login_attempts (ts INTEGER NOT NULL, ip TEXT NOT NULL);
-- Sessions ouvertes (seul le hash du jeton est stocké) ; challenge : défi passkey d'une confirmation en cours
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created INTEGER NOT NULL, last INTEGER NOT NULL,
  ip TEXT, ua TEXT, method TEXT, challenge TEXT, challenge_ts INTEGER);
-- Journal affiché dans /admin : connexions et changements sensibles (jamais les valeurs), gardé EVENTS_KEEP
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, user_id INTEGER, kind TEXT NOT NULL, ip TEXT, ua TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS events_user ON events (user_id, ts);
-- Liens « nouveau mot de passe » envoyés par l'administrateur (usage unique, hash seulement)
CREATE TABLE IF NOT EXISTS resets (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires INTEGER NOT NULL, used_at INTEGER);
-- Invitations à usage unique (seul le hash du jeton est stocké) ; p_* = compte en cours de création
CREATE TABLE IF NOT EXISTS invites (
  token_hash TEXT PRIMARY KEY, created INTEGER NOT NULL, expires INTEGER NOT NULL,
  used_at INTEGER, used_by INTEGER, p_username TEXT, p_pw_hash TEXT, p_secret TEXT);
-- Passkeys (WebAuthn) : clé publique seulement ; la clé privée reste dans Bitwarden / l'appareil
CREATE TABLE IF NOT EXISTS passkeys (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, cred_id BLOB UNIQUE NOT NULL, public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL DEFAULT 0, name TEXT, created INTEGER, last_used INTEGER);
"""

# Colonnes ajoutées après coup (bases existantes). role « admin » : compte de /admin, sans comptabilité ;
# email : adresse des alertes ; must_change : nouveau mot de passe exigé avant de continuer
ADDED_COLUMNS = {
    "users": {"role": "TEXT NOT NULL DEFAULT 'user'", "email": "TEXT", "created": "INTEGER",
              "disabled": "INTEGER NOT NULL DEFAULT 0", "must_change": "INTEGER NOT NULL DEFAULT 0",
              # version des conditions acceptées (TERMS), et quand
              "terms": "INTEGER NOT NULL DEFAULT 0", "terms_at": "INTEGER"},
    "login_attempts": {"username": "TEXT"},
    # enrol : hash du jeton du navigateur qui a commencé l'inscription (lui seul voit la clé 2FA)
    "invites": {"email": "TEXT", "p_email": "TEXT", "enrol": "TEXT"},
    # pk_reg : ajout de passkey en cours (défi et nom, JSON)
    "sessions": {"pk_reg": "TEXT"},
}

EVENT_LABELS = {
    "login": "Connexion", "login_passkey": "Connexion par passkey", "login_failed": "Échec de connexion",
    "logout": "Déconnexion", "kicked": "Déconnecté par l'administrateur", "sessions_closed": "Autres sessions fermées",
    "account_created": "Compte créé", "password": "Mot de passe modifié", "password_reset": "Mot de passe réinitialisé",
    "reset_requested": "Nouveau mot de passe demandé", "email": "E-mail d'alerte modifié",
    "iban": "IBAN, données de paiement ou textes des factures modifiés", "personal": "Données personnelles modifiées",
    "invoice": "Facture émise corrigée ou supprimée, ou autre IBAN dans son texte",
    "reopened": "Exercice clôturé rouvert", "import": "Factures et frais importés",
    "passkey_added": "Passkey ajoutée", "passkey_deleted": "Passkey supprimée",
    "recovery": "Code de secours utilisé", "confirm_failed": "Confirmation refusée",
    "blocked": "Compte bloqué", "unblocked": "Compte débloqué",
    "invited": "Invitation créée", "invite_revoked": "Invitation annulée",
    "mail_failed": "E-mail non envoyé",
    "terms": "Conditions acceptées", "export": "Toutes les données téléchargées", "account_deleted": "Compte supprimé",
    "maintenance_on": "Maintenance activée", "maintenance_off": "Maintenance terminée",
}

log = logging.getLogger("zikos.security")
auth_path = None  # chemin d'auth.db, fixé par init_app (sert au fil d'envoi des e-mails)


# ---------------------------------------------------------------- mise en place
def ensure_schema(con):
    con.executescript(USERS_SCHEMA)
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def load_secret_key(data_dir):
    env = os.environ.get("ZIKOS_SECRET_KEY")
    if env:
        return env
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "secret.key")
    if not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(secrets.token_bytes(48))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    with open(path, "rb") as f:
        return f.read()


def maintenance_path():
    """Ce fichier existe = site en maintenance. Un fichier : l'état survit au redémarrage et suit une copie des données."""
    return os.path.join(os.path.dirname(auth_path), "maintenance")


def maintenance():
    return not LOCAL and os.path.exists(maintenance_path())


def set_maintenance(con, on):
    if on == maintenance():
        return
    if on:
        open(maintenance_path(), "w").close()
    else:
        os.remove(maintenance_path())
    event(con, "maintenance_on" if on else "maintenance_off")
    con.commit()


def purge(con):
    """Efface ce qui a dépassé sa durée de conservation : journaux, sessions, invitations, comptes supprimés."""
    now, data_dir = time.time(), os.path.dirname(auth_path)
    for sql, age in (("DELETE FROM events WHERE ts<?", EVENTS_KEEP), ("DELETE FROM login_attempts WHERE ts<?", 86400),
                     ("DELETE FROM sessions WHERE last<?", ABSOLUTE_TIMEOUT), ("DELETE FROM resets WHERE expires<?", 0),
                     ("DELETE FROM invites WHERE COALESCE(used_at, NULLIF(expires, 0), created)<?", DELETED_KEEP)):
        con.execute(sql, (int(now - age),))
    con.commit()
    root = os.path.join(data_dir, "deleted")
    for name in os.listdir(root) if os.path.isdir(root) else ():
        # La date est dans le nom (delete_account) : celle du dossier est la dernière écriture, pas la suppression
        m = re.search(r"-(\d{8}-\d{6})$", name)
        if m and time.mktime(time.strptime(m[1], "%Y%m%d-%H%M%S")) < now - DELETED_KEEP:
            shutil.rmtree(os.path.join(root, name))
            log.info("Données d'un compte supprimé effacées définitivement")
    # security.log ne tourne que selon sa taille : sans ceci, ses adresses IP resteraient des années
    limit = time.strftime("%Y-%m-%d", time.localtime(now - EVENTS_KEEP))
    for h in log.handlers:
        h.acquire()
        try:
            h.close()  # rouvert à la prochaine ligne
            for path in (h.baseFilename, *(f"{h.baseFilename}.{i}" for i in range(1, h.backupCount + 1))):
                if not os.path.exists(path):
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
                # Ordre chronologique : tout ce qui suit la première ligne assez récente est gardé (traces d'erreur comprises)
                first = next((i for i, x in enumerate(lines) if re.match(r"\d{4}-\d\d-\d\d ", x) and x[:10] >= limit), len(lines))
                if first:
                    with open(path, "w", encoding="utf-8") as f:
                        f.writelines(lines[first:])
        finally:
            h.release()


def init_app(app, data_dir, get_db):
    """Branche toute la sécurité sur l'app Flask. get_db() renvoie la base des comptes (auth.db)."""
    global auth_path
    auth_path = os.path.join(data_dir, "auth.db")
    app.secret_key = load_secret_key(data_dir)
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_UPLOAD,
        SESSION_COOKIE_NAME="__Host-zikos" if PROD else "zikos",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=PROD,
        # Pas Strict : en venant d'un lien externe, la page de connexion remplacerait le cookie et fermerait la session.
        # Le jeton CSRF protège tout ce qui modifie.
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_PATH="/",
        TRAP_HTTP_EXCEPTIONS=False,
        PROPAGATE_EXCEPTIONS=False,
    )
    app.debug = False
    proxies = int(os.environ.get("ZIKOS_PROXIES", "0") or 0)
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies, x_host=proxies)

    handler = RotatingFileHandler(os.path.join(data_dir, "security.log"), maxBytes=500_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["local"] = LOCAL
    for k in ("operator", "contact", "hosting"):
        app.jinja_env.globals[k] = os.environ.get(f"ZIKOS_{k.upper()}", "").strip()
    app.jinja_env.globals["maintenance"] = maintenance
    app.jinja_env.globals["terms_version"] = TERMS
    app.jinja_env.globals["EVENT_LABELS"] = EVENT_LABELS
    app.jinja_env.filters["device"] = lambda ua: device(ua)[0]
    app.jinja_env.filters["device_type"] = lambda ua: device(ua)[1]
    hits = defaultdict(deque)
    purged = {"day": None}

    @app.before_request
    def guard():
        ip = request.remote_addr or "?"
        # 1. débit global par IP
        now = time.time()
        if len(hits) > 10_000:  # la mémoire ne grandit pas avec le nombre d'adresses vues
            for k in [k for k, v in hits.items() if not v or v[-1] < now - GLOBAL_RATE[1]]:
                del hits[k]
        q = hits[rate_key(ip)]
        while q and q[0] < now - GLOBAL_RATE[1]:
            q.popleft()
        q.append(now)
        if len(q) > GLOBAL_RATE[0]:
            abort(429)
        # Maintenance : seuls /admin et les fichiers statiques répondent, aucune donnée de compte n'est lue ni écrite
        ep = request.endpoint or ""
        admin = ep.startswith("admin")
        if ep != "static" and not admin and maintenance():
            # conditional=False : jamais de 304, le corps part toujours avec le code 503
            return send_from_directory(app.static_folder, "maintenance.html", conditional=False), 503
        today = time.strftime("%Y-%m-%d")
        if not LOCAL and ep != "static" and purged["day"] != today:  # une fois par jour, à la première visite
            purged["day"] = today
            try:
                purge(get_db())
            except Exception:  # le ménage ne doit jamais fermer le site
                get_db().rollback()
                log.exception("Effacement des données périmées impossible")
        # 2. CSRF sur toute requête qui modifie (login compris)
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
            token = session.get("csrf")
            if not token or not hmac.compare_digest(sent.encode(), token.encode()):
                log.warning("CSRF refusé ip=%s path=%.200r", ip, request.path)
                abort(400, description="csrf")
        # 3. authentification
        if LOCAL and (admin or ep in ONLINE_ONLY or ep.startswith("passkey")):
            abort(404)  # en local : ni invitations, ni passkeys, ni espace admin
        if LOCAL and ep == "profile_new":
            return
        if ep in PUBLIC:
            return
        login_page = "admin_login" if admin else "login"
        row = current_session("admin" if admin else "user")
        if not row:
            return redirect(url_for(login_page, next=request.full_path if request.method == "GET" else None))
        if row["must_change"] and ep not in ("account_password", "confirm_options", "logout"):
            flash("L'administrateur demande un nouveau mot de passe avant de continuer.")
            return redirect(url_for("account_password"))
        # GET seulement : un formulaire déjà ouvert s'enregistre encore. Reprendre ou effacer ses données reste possible.
        if not LOCAL and not admin and not row["must_change"] and row["terms"] < TERMS and request.method == "GET" and ep not in (
                "account_terms", "export_all", "account_delete"):
            return redirect(url_for("account_terms"))

    def current_session(role):
        """Session valable de ce rôle (ligne de la base), sinon None et le cookie est nettoyé."""
        con, token = get_db(), session.get(SESSION_KEYS[role])
        row = token and con.execute(
            """SELECT s.*, u.username, u.email, u.must_change, u.terms FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND u.role=? AND u.disabled=0""", (_h(token), role)).fetchone()
        now = int(time.time())
        idle = ADMIN_IDLE_TIMEOUT if role == "admin" else IDLE_TIMEOUT
        if row and not LOCAL and (now - row["last"] > idle or now - row["created"] > ABSOLUTE_TIMEOUT):
            con.execute("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
            con.commit()
            row = None
        if not row or (role == "user" and session.get("uid") != row["user_id"]):
            session.pop(SESSION_KEYS[role], None)
            if role == "user":
                session.pop("uid", None)
            return None
        ip = request.remote_addr or "?"
        if now - row["last"] > 30 or ip != row["ip"]:  # pas une écriture à chaque requête
            con.execute("UPDATE sessions SET last=?, ip=? WHERE token_hash=?", (now, ip, row["token_hash"]))
            con.commit()
        g.sess = row
        return row

    @app.after_request
    def headers(resp):
        h = resp.headers
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "no-referrer"
        h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["Server"] = "zikos"
        if request.endpoint in ("receipt", "doc_pdf", "report_pdf"):
            # PDF/images : pas de CSP restrictive (le lecteur PDF de Chrome en souffre) ; types validés à l'envoi
            h["Content-Security-Policy"] = "frame-ancestors 'none'"
        else:
            h["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                            "img-src 'self' data:; connect-src 'self'; form-action 'self'; "
                                            "base-uri 'none'; frame-ancestors 'none'")
        if request.endpoint != "static":
            h["Cache-Control"] = "no-store"
            h["Pragma"] = "no-cache"
        if PROD:
            h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return resp

    @app.errorhandler(Exception)
    def handle(e):
        if isinstance(e, HTTPException):
            code = e.code or 500
        elif isinstance(e, (ValueError, KeyError, TypeError)):
            code = 400  # saisie invalide (nombre, date, champ manquant…)
            log.info("Saisie invalide %.200r: %.200r", request.path, e)
        else:
            code = 500
            log.exception("Erreur interne sur %.200r", request.path)
        msgs = {400: "Requête invalide.", 403: "Accès refusé.", 404: "Page introuvable.",
                405: "Action non autorisée.", 413: "Fichier trop volumineux (10 Mo max).",
                429: "Trop de requêtes. Réessaie dans quelques minutes."}
        return render_template("error.html", code=code, msg=msgs.get(code, "Une erreur est survenue.")), code

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("uid"):
            return redirect(url_for("index"))
        if LOCAL:
            r = local_login(get_db())
            if r is not None:
                return r
        error = None
        if request.method == "POST":
            con = get_db()
            if password_login(con, "user"):
                return redirect(safe_next(request.args.get("next")) or url_for("index"))
            error = "Identifiants ou code invalides."
        return render_template("login.html", error=error, username=request.form.get("username", "")[:80])

    @app.route("/logout", methods=["POST"])
    def logout():
        con = get_db()
        event(con, "logout", session["uid"])
        end_session(con, "user")
        con.commit()
        return redirect(url_for("login"))


# ---------------------------------------------------------------- connexion et sessions
PUBLIC = ("static", "login", "privacy", "invite", "reset_password", "passkey_login_options", "passkey_login_verify", "admin_login")
ONLINE_ONLY = ("invite", "reset_password", "confirm_options", "account_password", "account_email", "account_sessions",
               "privacy", "account_terms", "account_delete")
SESSION_KEYS = {"user": "sid", "admin": "asid"}  # deux connexions indépendantes dans le même navigateur


def password_login(con, role):
    """Mot de passe + 2FA du formulaire, pour un compte de ce rôle. True : session ouverte."""
    ip = request.remote_addr or "?"
    username = request.form.get("username", "").strip()[:80]
    password = request.form.get("password", "")[:200]
    code = request.form.get("code", "").strip().replace(" ", "")[:20]
    if throttled(con, ip, username):
        log.warning("Connexion bloquée (trop d'échecs) ip=%s", ip)
        abort(429)
    user = con.execute("SELECT * FROM users WHERE username=? AND role=? AND disabled=0", (username, role)).fetchone()
    pw_ok = check_password_hash(user["pw_hash"] if user else DUMMY_HASH, password) and user is not None
    # Le code accepté a pris le verrou d'écriture : un changement de mot de passe ou un blocage fait entre-temps se voit ici
    if pw_ok and check_second_factor(con, user, code) and con.execute(
            "SELECT 1 FROM users WHERE id=? AND pw_hash=? AND disabled=0", (user["id"], user["pw_hash"])).fetchone():
        # Seulement ses propres échecs : se connecter à son compte n'efface pas ceux faits sur un autre
        con.execute("DELETE FROM login_attempts WHERE ip=? AND username=?", (rate_key(ip), username))
        start_session(con, user["id"], "mot de passe + 2FA", role)
        event(con, "login", user["id"])
        con.commit()
        log.info("Connexion réussie ip=%s", ip)
        return True
    record_failure(con, ip, username)
    # Nom inconnu : pas recopié dans le journal (c'est parfois un mot de passe tapé dans le mauvais champ)
    known = con.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    event(con, "login_failed", known["id"] if known else None, "" if known else "nom inconnu")
    con.commit()
    log.warning("Échec de connexion ip=%s uid=%s", ip, known["id"] if known else None)
    return False


def start_session(con, uid, method="", role="user"):
    """Nouvelle session (anti fixation) ; l'éventuelle session de l'autre rôle reste ouverte."""
    end_session(con, role)
    other = "admin" if role == "user" else "user"
    keep = {k: session[k] for k in (SESSION_KEYS[other], *(("uid",) if other == "user" else ())) if k in session}
    session.clear()
    session.update(keep)
    token, now = secrets.token_urlsafe(32), int(time.time())
    con.execute("DELETE FROM sessions WHERE last<?", (now - (30 * 86400 if LOCAL else ABSOLUTE_TIMEOUT),))
    con.execute("INSERT INTO sessions (token_hash, user_id, created, last, ip, ua, method) VALUES (?,?,?,?,?,?,?)",
                (_h(token), uid, now, now, request.remote_addr or "?", request.user_agent.string[:300], method))
    session[SESSION_KEYS[role]] = token
    if role == "user":
        session["uid"] = uid


def end_session(con, role):
    token = session.pop(SESSION_KEYS[role], None)
    if role == "user":
        session.pop("uid", None)
    if token:
        con.execute("DELETE FROM sessions WHERE token_hash=?", (_h(token),))


def revoke_sessions(con, uid, keep=None):
    """Ferme les sessions d'un compte (sauf keep, un token_hash). Renvoie leur nombre."""
    return con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash IS NOT ?", (uid, keep)).rowcount


def renew_session(con, uid):
    """Ferme toutes les sessions du compte sauf celle-ci, qui change de jeton : une copie de son cookie ne sert plus.
    Garde l'heure d'ouverture (ABSOLUTE_TIMEOUT). Renvoie le nombre de sessions fermées."""
    token = secrets.token_urlsafe(32)
    if not con.execute("UPDATE sessions SET token_hash=?, challenge=NULL, pk_reg=NULL WHERE token_hash=?",
                       (_h(token), g.sess["token_hash"])).rowcount:
        abort(403)  # fermée entre-temps depuis un autre appareil
    session[SESSION_KEYS["user"]] = token
    return revoke_sessions(con, uid, keep=_h(token))


# ---------------------------------------------------------------- journal et alertes
def event(con, kind, uid=None, detail=""):
    """Ajoute une ligne au journal (sans commit)."""
    if LOCAL:
        return
    now = int(time.time())
    web = has_request_context()
    con.execute("INSERT INTO events (ts, user_id, kind, ip, ua, detail) VALUES (?,?,?,?,?,?)",
                (now, uid, kind, (request.remote_addr or "?") if web else "serveur",
                 request.user_agent.string[:300] if web else "", detail[:200]))
    con.execute("DELETE FROM events WHERE ts<?", (now - EVENTS_KEEP,))


def notify(con, uid, what, to=None):
    """Alerte de sécurité par e-mail au titulaire du compte. what : phrase(s) sans donnée confidentielle."""
    user = con.execute("SELECT username, email FROM users WHERE id=?", (uid,)).fetchone()
    to = to or (user and user["email"])
    if LOCAL or not to:
        return
    lines = [f"Bonjour {user['username']},", "", what, "", f"Date : {time.strftime('%d.%m.%Y à %H:%M')}"]
    if has_request_context():
        lines += [f"Appareil : {device(request.user_agent.string)[0]}", f"Adresse IP : {request.remote_addr or '?'}"]
    lines += ["", "Si c'est toi, il n'y a rien à faire.",
              "Sinon, change tout de suite ton mot de passe dans Réglages (cela ferme toutes les autres sessions) "
              "et préviens l'administrateur.", "", site_url()]
    send_mail(uid, to, "ZikosCompta : changement sur ton compte", "\n".join(lines))


def send_mail(uid, to, subject, body):
    """Envoi en arrière-plan ; un échec définitif apparaît dans le journal de /admin."""
    def failed(err):
        log.error("E-mail non envoyé uid=%s : %s", uid, err)
        con = sqlite3.connect(auth_path)
        con.execute("INSERT INTO events (ts, user_id, kind, detail) VALUES (?,?,?,?)",
                    (int(time.time()), uid, "mail_failed", f"{subject} ({type(err).__name__})"[:200]))
        con.commit()
        con.close()
    mailer.send_later(to, subject, body, failed)


def site_url():
    """Adresse publique du site. Jamais tirée de la requête en production (en-tête Host falsifiable)."""
    url = os.environ.get("ZIKOS_URL") or ("https://zikos-compta.ch" if PROD or not has_request_context() else request.host_url)
    return url.rstrip("/")


_OS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("CrOS", "ChromeOS"),
       ("Macintosh", "Mac"), ("Linux", "Linux"))
_BROWSERS = (("Edg", "Edge"), ("OPR", "Opera"), ("SamsungBrowser", "Samsung Internet"), ("FxiOS", "Firefox"),
             ("Firefox", "Firefox"), ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Version", "Safari"))


def device(ua):
    """User-Agent -> (« Firefox 128 · Windows », « ordinateur »). Déclaratif : un client peut mentir,
    et un iPad se présente en général comme un Mac."""
    ua = ua or ""
    os_ = next((n for k, n in _OS if k in ua), "")
    br = next((f"{n} {m[1]}" for k, n in _BROWSERS if (m := re.search(rf"\b{k}[a-zA-Z]*/(\d+)", ua))), "")
    kind = ("téléphone" if "iPhone" in ua or ("Android" in ua and "Mobile" in ua) else
            "tablette" if os_ in ("iPad", "Android") else "ordinateur" if os_ else "inconnu")
    return " · ".join(x for x in (br, os_) if x) or "Appareil inconnu", kind


# ---------------------------------------------------------------- mode local (profils)
NO_PASSWORD = ""  # pw_hash et totp_secret vides : profil créé en local, ouvert sans mot de passe


def local_login(con):
    """Mode local : liste des profils. Un profil sans mot de passe s'ouvre d'un clic ;
    un compte avec mot de passe + 2FA (créé en ligne ou avec manage.py) garde son formulaire.
    Renvoie None pour laisser le formulaire classique traiter la requête."""
    if request.method == "POST" and "username" in request.form:
        return None
    if request.method == "POST":
        user = con.execute("SELECT * FROM users WHERE id=?", (request.form.get("profile", type=int),)).fetchone()
        if not user:
            abort(404)
        if user["pw_hash"] == NO_PASSWORD:
            start_session(con, user["id"])
            con.commit()
            return redirect(url_for("index"))
        return render_template("login.html", error=None, username=user["username"])
    profiles = con.execute("SELECT id, username, pw_hash != '' AS locked FROM users ORDER BY username COLLATE NOCASE").fetchall()
    return render_template("profiles.html", profiles=profiles)


# ---------------------------------------------------------------- helpers
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def safe_next(url):
    """N'accepte que des chemins relatifs du site (anti open-redirect)."""
    # isprintable : le navigateur ignore tabulations et retours à la ligne, « /<tab>/site » deviendrait « //site »
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url and url.isprintable():
        return url
    return None


def rate_key(ip):
    """Clé de limitation : l'adresse, ou le réseau /64 en IPv6 (un seul abonné en a des milliards)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    return str(ipaddress.ip_network((a, 64), strict=False)) if a.version == 6 else ip


def throttled(con, ip, username=None):
    now = int(time.time())
    n_ip = con.execute("SELECT COUNT(*) FROM login_attempts WHERE ip=? AND ts>?",
                       (rate_key(ip), now - LOGIN_FAIL_IP[1])).fetchone()[0]
    if n_ip >= LOGIN_FAIL_IP[0]:
        return True
    n_user = con.execute("SELECT COUNT(*) FROM login_attempts WHERE username=? AND ts>?",
                         (username, now - LOGIN_FAIL_USER[1])).fetchone()[0] if username else 0
    if n_user < LOGIN_FAIL_USER[0]:
        return False
    # Compte attaqué : son titulaire peut encore se connecter depuis une adresse où il a déjà réussi (ou par passkey)
    known = con.execute("""SELECT DISTINCT e.ip FROM events e JOIN users u ON u.id=e.user_id WHERE u.username=?
                           AND e.kind IN ('login', 'login_passkey')""", (username,))
    return rate_key(ip) not in {rate_key(r[0]) for r in known}


def record_failure(con, ip, username=None):
    """Échec (connexion, confirmation ou invitation) : compte pour la limitation de throttled()."""
    con.execute("INSERT INTO login_attempts (ts, ip, username) VALUES (?,?,?)", (int(time.time()), rate_key(ip), username))
    con.execute("DELETE FROM login_attempts WHERE ts<?", (int(time.time()) - 86400,))
    con.commit()


def _h(code):
    return hashlib.sha256(code.encode()).hexdigest()


def check_second_factor(con, user, code, recovery_only=False):
    """Code TOTP (usage unique, tolérance ±30 s) ou code de secours (usage unique)."""
    if not code:
        return False
    if code.isascii() and code.isdigit() and len(code) == 6:
        # Profil créé en mode local : pas de clé 2FA, et un code calculé sur une clé vide serait connu de tous
        if recovery_only or not user["totp_secret"]:
            return False
        totp = pyotp.TOTP(user["totp_secret"])
        step_now = int(time.time()) // 30
        for off in (0, -1, 1):
            step = step_now + off
            if step > (user["last_totp_step"] or 0) and hmac.compare_digest(totp.at(step * 30), code):
                # condition dans l'UPDATE : deux requêtes simultanées ne peuvent pas utiliser le même code
                return con.execute("UPDATE users SET last_totp_step=? WHERE id=? AND last_totp_step<?",
                                   (step, user["id"], step)).rowcount == 1
        return False
    codes = json.loads(user["recovery"] or "[]")
    h = _h(code.lower())
    for c in codes:
        if hmac.compare_digest(c, h):
            codes.remove(c)
            if not con.execute("UPDATE users SET recovery=? WHERE id=? AND recovery=?",
                               (json.dumps(codes), user["id"], user["recovery"])).rowcount:
                return False
            log.warning("Code de secours utilisé (%d restants)", len(codes))
            event(con, "recovery", user["id"], f"{len(codes)} restants")
            notify(con, user["id"], f"Un code de secours a été utilisé sur ton compte ({len(codes)} restants).")
            return True
    return False


def new_user_secrets():
    """Renvoie (secret TOTP, codes de secours en clair, codes hachés à stocker)."""
    plain = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(8)]
    return pyotp.random_base32(), plain, json.dumps([_h(c) for c in plain])


# ---------------------------------------------------------------- justificatifs
def _sniff(head):
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def save_receipt(file, exp_date, number, description, receipts_dir):
    """Valide (type réel du contenu, date) et enregistre. Renvoie le chemin relatif."""
    day = datetime.strptime(exp_date, "%Y-%m-%d")  # lève ValueError si invalide (évite ../ dans le chemin)
    head = file.stream.read(16)
    file.stream.seek(0)
    ext = _sniff(head)
    if not LOCAL and sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(receipts_dir) for f in fs) > RECEIPTS_MAX:
        raise ValueError("Espace des justificatifs plein (1 Go) : contacte l'administrateur.")
    if not ext:
        raise ValueError("Type de fichier non autorisé (PDF, JPG, PNG ou WEBP uniquement).")
    y, m = f"{day.year:04d}", f"{day.month:02d}"
    folder = os.path.join(receipts_dir, y, m)
    os.makedirs(folder, exist_ok=True)
    base = secure_filename(f"{exp_date}_{number}_{description[:40]}") or secure_filename(number) or "recu"
    name, n = base + ext, 1
    while os.path.exists(os.path.join(folder, name)):  # jamais d'écrasement
        n += 1
        name = f"{base}-{n}{ext}"
    root = os.path.realpath(receipts_dir)
    dest = os.path.realpath(os.path.join(folder, name))
    if os.path.commonpath([root, dest]) != root:
        raise ValueError("Chemin invalide.")
    file.save(dest)
    return f"{y}/{m}/{name}"
