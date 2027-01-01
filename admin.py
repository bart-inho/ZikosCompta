"""Espace administrateur (/admin) : comptes, sessions, invitations et journal des connexions.
Connexion séparée, avec un compte de rôle « admin » créé par « python manage.py admin <nom> » (jamais depuis le web).
L'administrateur ne voit aucune donnée comptable : ni factures, ni clients, ni IBAN.
"""
import os
import secrets
import time

from flask import abort, flash, redirect, render_template, request, session, url_for

import mailer
import security

RESET_HOURS = 48


def new_invite(con, hours, email=None):
    """Crée une invitation à usage unique ; renvoie le lien (le jeton n'est pas gardé en clair)."""
    token, now = secrets.token_urlsafe(32), int(time.time())
    con.execute("INSERT INTO invites (token_hash, created, expires, email) VALUES (?,?,?,?)",
                (security._h(token), now, now + hours * 3600, email))
    return f"{security.site_url()}/invite/{token}"


def dir_size(path):
    return sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(path) for f in files)


def init_app(app, get_db, user_dir):

    @app.template_filter("tsh")
    def tsh(v):
        """Horodatage Unix -> JJ.MM.AAAA HH:MM"""
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(v)) if v else "—"

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        error = None
        if request.method == "POST":
            if security.password_login(get_db(), "admin"):
                return redirect(url_for("admin_home"))
            error = "Identifiants ou code invalides."
        return render_template("admin_login.html", error=error, username=request.form.get("username", "")[:80])

    @app.route("/admin/logout", methods=["POST"])
    def admin_logout():
        con = get_db()
        security.end_session(con, "admin")
        con.commit()
        return redirect(url_for("admin_login"))

    @app.route("/admin")
    def admin_home():
        con, now = get_db(), int(time.time())
        idle = now - security.IDLE_TIMEOUT
        users = con.execute("""SELECT u.id, u.username, u.email, u.created, u.disabled, u.must_change,
              (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.last>?) AS online,
              (SELECT COUNT(*) FROM passkeys p WHERE p.user_id=u.id) AS passkeys,
              (SELECT MAX(ts) FROM events e WHERE e.user_id=u.id AND e.kind IN ('login', 'login_passkey')) AS last_login
            FROM users u WHERE u.role='user' ORDER BY u.username COLLATE NOCASE""", (idle,)).fetchall()
        kpi = con.execute("""SELECT COUNT(CASE WHEN kind IN ('login', 'login_passkey') THEN 1 END) AS ok,
                                    COUNT(CASE WHEN kind='login_failed' THEN 1 END) AS failed
                             FROM events WHERE ts>?""", (now - 86400,)).fetchone()
        invites = con.execute("SELECT rowid AS id, * FROM invites WHERE used_at IS NULL AND expires>? ORDER BY created DESC",
                              (now,)).fetchall()
        return render_template("admin.html", users=users, kpi=kpi, invites=invites, events=events(con),
                               sizes={u["id"]: dir_size(user_dir(u["id"])) for u in users},
                               link=session.pop("admin_link", None), mail=mailer.configured())

    @app.route("/admin/maintenance", methods=["POST"])
    def admin_maintenance():
        on = request.form["on"] == "1"
        security.set_maintenance(get_db(), on)
        if not on:  # activée : le bandeau de /admin le dit déjà
            flash("Maintenance terminée : le site est de nouveau ouvert.")
        return redirect(url_for("admin_home"))

    def events(con, uid=None):
        return con.execute("""SELECT e.*, u.username, u.role FROM events e LEFT JOIN users u ON u.id=e.user_id
                              WHERE ? IS NULL OR e.user_id=? ORDER BY e.id DESC LIMIT 200""", (uid, uid)).fetchall()

    def get_user(uid):
        # role='user' : un compte administrateur ne se gère qu'en ligne de commande
        return get_db().execute("SELECT * FROM users WHERE id=? AND role='user'", (uid,)).fetchone() or abort(404)

    @app.route("/admin/comptes/<int:uid>")
    def admin_user(uid):
        con, user = get_db(), get_user(uid)
        idle = int(time.time()) - security.IDLE_TIMEOUT
        sessions = con.execute("SELECT * FROM sessions WHERE user_id=? AND last>? ORDER BY last DESC", (uid, idle)).fetchall()
        return render_template("admin_user.html", u=user, sessions=sessions, events=events(con, uid),
                               link=session.pop("admin_link", None), mail=mailer.configured())

    @app.route("/admin/comptes/<int:uid>/action", methods=["POST"])
    def admin_user_action(uid):
        con, user, a = get_db(), get_user(uid), request.form.get("action")
        if a == "kick":
            n = security.revoke_sessions(con, uid)
            security.event(con, "kicked", uid)
            flash(f"{user['username']} : {n} session(s) fermée(s).")
        elif a == "block":
            con.execute("UPDATE users SET disabled=1 WHERE id=?", (uid,))
            security.revoke_sessions(con, uid)
            security.event(con, "blocked", uid)
            flash(f"{user['username']} est bloqué·e et déconnecté·e. Ses données sont conservées.")
        elif a == "unblock":
            con.execute("UPDATE users SET disabled=0 WHERE id=?", (uid,))
            security.event(con, "unblocked", uid)
            flash(f"{user['username']} peut de nouveau se connecter.")
        elif a == "reset" and not user["disabled"]:
            token, now = secrets.token_urlsafe(32), int(time.time())
            con.execute("DELETE FROM resets WHERE user_id=?", (uid,))  # un seul lien valable à la fois
            con.execute("INSERT INTO resets (token_hash, user_id, expires) VALUES (?,?,?)",
                        (security._h(token), uid, now + RESET_HOURS * 3600))
            con.execute("UPDATE users SET must_change=1 WHERE id=?", (uid,))
            security.event(con, "reset_requested", uid)
            link = f"{security.site_url()}/nouveau-mot-de-passe/{token}"
            session["admin_link"] = link
            if user["email"] and mailer.configured():
                security.send_mail(uid, user["email"], "ZikosCompta : choisis un nouveau mot de passe",
                                   f"Bonjour {user['username']},\n\nL'administrateur te demande de choisir un nouveau mot de passe. "
                                   f"Ouvre ce lien (valable {RESET_HOURS} h, une seule fois) et garde ton code 2FA à portée de main :\n\n"
                                   f"{link}\n\nTu peux aussi te connecter normalement : le changement te sera demandé.\n")
                flash("Demande envoyée par e-mail.")
            else:
                flash("Aucun e-mail n'est parti : transmets le lien ci-dessous à la personne.")
        else:
            abort(400)
        con.commit()
        return redirect(url_for("admin_user", uid=uid))

    @app.route("/admin/invitations", methods=["POST"])
    def admin_invite():
        con, email = get_db(), request.form.get("email", "").strip()[:254]
        hours = max(1, min(request.form.get("hours", 48, type=int), 168))
        if email and not mailer.EMAIL_RE.match(email):
            flash("Adresse e-mail invalide.")
            return redirect(url_for("admin_home"))
        session["admin_link"] = link = new_invite(con, hours, email or None)
        security.event(con, "invited", None, email)
        con.commit()
        if email and mailer.configured():
            security.send_mail(None, email, "Invitation à ZikosCompta",
                               f"Bonjour,\n\nTu es invité·e à créer un compte ZikosCompta. Le lien est valable {hours} h "
                               f"et ne sert qu'une fois :\n\n{link}\n\nPrévois une application d'authentification "
                               "(Aegis, 2FAS, Google ou Microsoft Authenticator…).\n\n"
                               f"Ton adresse ne sert qu'à cette invitation. Sans inscription, elle est effacée dans les 90 jours : "
                               f"{security.site_url()}/confidentialite\n")
            flash("Invitation envoyée par e-mail.")
        else:
            flash("Invitation créée : copie le lien ci-dessous et envoie-le à une seule personne.")
        return redirect(url_for("admin_home"))

    @app.route("/admin/invitations/<int:iid>/annuler", methods=["POST"])
    def admin_invite_revoke(iid):
        con = get_db()
        con.execute("UPDATE invites SET expires=0 WHERE rowid=? AND used_at IS NULL", (iid,))
        security.event(con, "invite_revoked")
        con.commit()
        flash("Invitation annulée.")
        return redirect(url_for("admin_home"))
