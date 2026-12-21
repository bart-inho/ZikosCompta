"""Sécurité de ZikosCompta : connexion + 2FA (TOTP), CSRF, limitation de débit,
en-têtes HTTP, sessions, erreurs génériques et validation des justificatifs.

Variables d'environnement :
  ZIKOS_SECRET_KEY  clé de session (sinon générée dans data/secret.key)
  ZIKOS_PROD=1      en ligne en HTTPS : cookie Secure + HSTS
  ZIKOS_PROXIES=n   nombre de proxys de confiance devant l'app (nginx = 1)
  ZIKOS_LOCAL=1     logiciel sur l'ordinateur (zikos.py) : profils sans mot de passe ni 2FA,
                    pas d'invitations ni de passkeys, pas de déconnexion automatique
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime
from logging.handlers import RotatingFileHandler

import pyotp
from flask import (abort, current_app, g, jsonify, redirect, render_template, request,
                   session, url_for)
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

PROD = os.environ.get("ZIKOS_PROD") == "1"
LOCAL = os.environ.get("ZIKOS_LOCAL") == "1" and not PROD
IDLE_TIMEOUT = 30 * 60          # déconnexion après 30 min d'inactivité
ABSOLUTE_TIMEOUT = 12 * 3600    # et au plus 12 h de session
MAX_UPLOAD = 10 * 1024 * 1024   # 10 Mo
LOGIN_FAIL_IP = (5, 15 * 60)    # 5 échecs / 15 min / IP
LOGIN_FAIL_ALL = (20, 3600)     # 20 échecs / h au total (toutes IP)
GLOBAL_RATE = (240, 60)         # 240 requêtes / min / IP
DUMMY_HASH = generate_password_hash("dummy-password-for-timing")

USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  totp_secret TEXT NOT NULL, last_totp_step INTEGER DEFAULT 0, recovery TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS login_attempts (ts INTEGER NOT NULL, ip TEXT NOT NULL);
-- Invitations à usage unique (seul le hash du jeton est stocké) ; p_* = compte en cours de création
CREATE TABLE IF NOT EXISTS invites (
  token_hash TEXT PRIMARY KEY, created INTEGER NOT NULL, expires INTEGER NOT NULL,
  used_at INTEGER, used_by INTEGER, p_username TEXT, p_pw_hash TEXT, p_secret TEXT);
-- Passkeys (WebAuthn) : clé publique seulement ; la clé privée reste dans Bitwarden / l'appareil
CREATE TABLE IF NOT EXISTS passkeys (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, cred_id BLOB UNIQUE NOT NULL, public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL DEFAULT 0, name TEXT, created INTEGER, last_used INTEGER);
"""

log = logging.getLogger("zikos.security")


# ---------------------------------------------------------------- mise en place
def ensure_schema(con):
    con.executescript(USERS_SCHEMA)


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


def init_app(app, data_dir, get_db):
    """Branche toute la sécurité sur l'app Flask. get_db() renvoie la base des comptes (auth.db)."""
    app.secret_key = load_secret_key(data_dir)
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_UPLOAD,
        SESSION_COOKIE_NAME="__Host-zikos" if PROD else "zikos",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=PROD,
        SESSION_COOKIE_SAMESITE="Strict",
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
    hits = defaultdict(deque)

    @app.before_request
    def guard():
        ip = request.remote_addr or "?"
        # 1. débit global par IP
        now = time.time()
        q = hits[ip]
        while q and q[0] < now - GLOBAL_RATE[1]:
            q.popleft()
        q.append(now)
        if len(q) > GLOBAL_RATE[0]:
            abort(429)
        # 2. CSRF sur toute requête qui modifie (login compris)
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
            if not hmac.compare_digest(sent, session.get("csrf", "\0")):
                log.warning("CSRF refusé ip=%s path=%s", ip, request.path)
                abort(400, description="csrf")
        # 3. authentification
        if LOCAL and (request.endpoint == "invite" or (request.endpoint or "").startswith("passkey")):
            abort(404)  # en local : ni invitations ni passkeys
        if LOCAL and request.endpoint == "profile_new":
            return
        if request.endpoint in ("static", "login", "invite", "passkey_login_options", "passkey_login_verify"):
            return
        if not session.get("uid"):
            return redirect(url_for("login", next=request.full_path if request.method == "GET" else None))
        t = int(now)
        if not LOCAL and (t - session.get("last", 0) > IDLE_TIMEOUT or t - session.get("login_at", 0) > ABSOLUTE_TIMEOUT):
            session.clear()
            return redirect(url_for("login"))
        # compte supprimé depuis la connexion : la session ne vaut plus rien
        if not get_db().execute("SELECT 1 FROM users WHERE id=?", (session["uid"],)).fetchone():
            session.clear()
            return redirect(url_for("login"))
        session["last"] = t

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
            log.info("Saisie invalide %s: %r", request.path, e)
        else:
            code = 500
            log.exception("Erreur interne sur %s", request.path)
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
            ip = request.remote_addr or "?"
            con = get_db()
            if throttled(con, ip):
                log.warning("Connexion bloquée (trop d'échecs) ip=%s", ip)
                abort(429)
            username = request.form.get("username", "").strip()[:80]
            password = request.form.get("password", "")[:200]
            code = request.form.get("code", "").strip().replace(" ", "")[:20]
            user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            pw_ok = check_password_hash(user["pw_hash"] if user else DUMMY_HASH, password) and user is not None
            if pw_ok and check_second_factor(con, user, code):
                session.clear()  # nouvelle session (anti fixation)
                session.update(uid=user["id"], login_at=int(time.time()), last=int(time.time()))
                con.execute("DELETE FROM login_attempts WHERE ip=?", (ip,))
                con.commit()
                log.info("Connexion réussie ip=%s", ip)
                return redirect(safe_next(request.args.get("next")) or url_for("index"))
            record_failure(con, ip)
            log.warning("Échec de connexion ip=%s user=%r", ip, username[:40])
            error = "Identifiants ou code invalides."
        return render_template("login.html", error=error, username=request.form.get("username", "")[:80])

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))


# ---------------------------------------------------------------- mode local (profils)
NO_PASSWORD = ""  # pw_hash et totp_secret vides : profil créé en local, ouvert sans mot de passe


def open_profile(uid):
    session.clear()  # nouvelle session (anti fixation)
    session.update(uid=uid, login_at=int(time.time()), last=int(time.time()))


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
            open_profile(user["id"])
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
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return None


def throttled(con, ip):
    now = int(time.time())
    n_ip = con.execute("SELECT COUNT(*) FROM login_attempts WHERE ip=? AND ts>?", (ip, now - LOGIN_FAIL_IP[1])).fetchone()[0]
    n_all = con.execute("SELECT COUNT(*) FROM login_attempts WHERE ts>?", (now - LOGIN_FAIL_ALL[1],)).fetchone()[0]
    return n_ip >= LOGIN_FAIL_IP[0] or n_all >= LOGIN_FAIL_ALL[0]


def record_failure(con, ip):
    """Échec (connexion ou invitation) : compte pour la limitation de throttled()."""
    con.execute("INSERT INTO login_attempts VALUES (?,?)", (int(time.time()), ip))
    con.execute("DELETE FROM login_attempts WHERE ts<?", (int(time.time()) - 86400,))
    con.commit()


def _h(code):
    return hashlib.sha256(code.encode()).hexdigest()


def check_second_factor(con, user, code):
    """Code TOTP (usage unique, tolérance ±30 s) ou code de secours (usage unique)."""
    if not code:
        return False
    if code.isdigit() and len(code) == 6:
        totp = pyotp.TOTP(user["totp_secret"])
        step_now = int(time.time()) // 30
        for off in (0, -1, 1):
            step = step_now + off
            if step > (user["last_totp_step"] or 0) and hmac.compare_digest(totp.at(step * 30), code):
                con.execute("UPDATE users SET last_totp_step=? WHERE id=?", (step, user["id"]))
                return True
        return False
    codes = json.loads(user["recovery"] or "[]")
    h = _h(code.lower())
    for c in codes:
        if hmac.compare_digest(c, h):
            codes.remove(c)
            con.execute("UPDATE users SET recovery=? WHERE id=?", (json.dumps(codes), user["id"]))
            log.warning("Code de secours utilisé (%d restants)", len(codes))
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
