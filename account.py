"""Sécurité du compte, côté utilisateur : mot de passe, e-mail d'alerte, sessions ouvertes, lien de réinitialisation."""
import time

from flask import abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import mailer
import passkeys
import security


def password_problem(pw, pw2):
    if len(pw) < 12:
        return "Mot de passe : 12 caractères minimum."
    if pw != pw2:
        return "Les mots de passe diffèrent."
    return None


def set_password(con, uid, pw, kind):
    """Nouveau mot de passe : ferme les autres sessions et annule les liens de réinitialisation en attente.
    « password_reset » (lien) : compte peut-être compromis, donc aucune session ni passkey n'est gardée."""
    if kind == "password_reset":
        security.revoke_sessions(con, uid)
        con.execute("DELETE FROM passkeys WHERE user_id=?", (uid,))
        rest = " Les passkeys ont été supprimées : ajoute-les à nouveau dans Réglages."
    else:
        security.renew_session(con, uid)
        names = [f"« {r['name']} »" for r in con.execute("SELECT name FROM passkeys WHERE user_id=? ORDER BY created", (uid,))]
        rest = f" Passkeys toujours valables : {', '.join(names)}. Supprime dans Réglages celles que tu ne reconnais pas." if names else ""
    con.execute("UPDATE users SET pw_hash=?, must_change=0 WHERE id=?", (generate_password_hash(pw), uid))
    con.execute("UPDATE resets SET used_at=? WHERE user_id=? AND used_at IS NULL", (int(time.time()), uid))
    security.event(con, kind, uid)
    con.commit()
    security.notify(con, uid, "Le mot de passe de ton compte a été changé. Toutes les autres sessions ont été fermées." + rest)
    return rest


def open_sessions(con, uid):
    idle = int(time.time()) - security.IDLE_TIMEOUT
    return con.execute("SELECT * FROM sessions WHERE user_id=? AND last>? ORDER BY last DESC", (uid, idle)).fetchall()


def init_app(app, get_db):

    @app.route("/compte/mot-de-passe", methods=["GET", "POST"])
    def account_password():
        con, uid, error = get_db(), session["uid"], None
        if request.method == "POST":
            f, ip = request.form, request.remote_addr or "?"
            user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if security.throttled(con, ip, user["username"]):
                abort(429)
            pw = f.get("password", "")[:200]
            if not check_password_hash(user["pw_hash"], f.get("current", "")[:200]):
                security.event(con, "confirm_failed", uid)
                security.record_failure(con, ip, user["username"])
                error = "Mot de passe actuel incorrect."
            else:
                error = password_problem(pw, f.get("password2", "")[:200])
                if not error and pw == f.get("current"):
                    error = "Choisis un mot de passe différent de l'actuel."
                if not error:
                    problem = passkeys.confirm(con, f)
                    if problem is None:
                        flash("Mot de passe changé. Les autres sessions sont fermées." + set_password(con, uid, pw, "password"))
                        return redirect(url_for("settings_page"))
                    error = problem or "Confirme avec ta passkey ou ton code."
        return render_template("password.html", error=error), 400 if error else 200

    @app.route("/confidentialite")
    def privacy():
        return render_template("privacy.html")

    @app.route("/compte/conditions", methods=["GET", "POST"])
    def account_terms():
        """Comptes d'avant ces conditions, ou nouvelle version (security.TERMS)."""
        con, uid = get_db(), session["uid"]
        if request.method == "POST":
            con.execute("UPDATE users SET terms=?, terms_at=? WHERE id=?", (security.TERMS, int(time.time()), uid))
            security.event(con, "terms", uid)
            con.commit()
            return redirect(url_for("index"))
        return render_template("privacy.html", accept=True)

    @app.route("/compte/email", methods=["POST"])
    def account_email():
        con, uid = get_db(), session["uid"]
        new, old = request.form.get("alert_email", "").strip()[:254], g.sess["email"]
        if not mailer.EMAIL_RE.match(new):
            flash("Adresse e-mail invalide.")
            return redirect(url_for("settings_page"))
        if new == old:
            return redirect(url_for("settings_page"))
        # Chaque changement écrit à une adresse au choix : le site ne doit pas servir à inonder quelqu'un
        if con.execute("SELECT COUNT(*) FROM events WHERE user_id=? AND kind='email' AND ts>?",
                       (uid, int(time.time()) - 86400)).fetchone()[0] >= 5:
            flash("E-mail d'alerte : 5 changements par jour au maximum. Réessaie demain.")
            return redirect(url_for("settings_page"))
        changes = [("E-mail d'alerte", old or "—", new)]
        problem = passkeys.confirm(con, request.form, changes)
        if problem is not None:
            return passkeys.confirm_page(url_for("account_email"), changes, problem,
                                         [("alert_email", new)])
        con.execute("UPDATE users SET email=? WHERE id=?", (new, uid))
        security.event(con, "email", uid)
        con.commit()
        # L'ancienne adresse est prévenue aussi : c'est elle qui alerte le vrai titulaire en cas de vol
        for to in filter(None, (old, new)):
            security.notify(con, uid, "L'adresse qui reçoit les alertes de sécurité de ton compte a changé.", to=to)
        flash("E-mail d'alerte enregistré." + (" Un message de contrôle part à cette adresse." if mailer.configured() else ""))
        return redirect(url_for("settings_page"))

    @app.route("/compte/sessions", methods=["POST"])
    def account_sessions():
        con, uid = get_db(), session["uid"]
        if n := security.renew_session(con, uid):
            security.event(con, "sessions_closed", uid, str(n))
        con.commit()
        flash("Les autres sessions sont fermées.")
        return redirect(url_for("settings_page"))

    @app.route("/nouveau-mot-de-passe/<token>", methods=["GET", "POST"])
    def reset_password(token):
        """Lien créé dans /admin. Il ne suffit pas à lui seul : il faut aussi le code 2FA (ou un code de secours),
        donc ni l'administrateur ni quelqu'un qui lit l'e-mail ne peut prendre le compte."""
        con, ip = get_db(), request.remote_addr or "?"
        if security.throttled(con, ip):
            abort(429)
        user = con.execute("""SELECT u.* FROM resets r JOIN users u ON u.id=r.user_id
                              WHERE r.token_hash=? AND r.used_at IS NULL AND r.expires>? AND u.disabled=0 AND u.role='user'""",
                           (security._h(token[:100]), int(time.time()))).fetchone()
        if not user:
            return render_template("reset.html", step="invalid"), 404
        error, needs_recovery = None, passkeys.has_passkeys(con, user["id"])
        if request.method == "POST":
            if security.throttled(con, ip, user["username"]):
                abort(429)
            pw = request.form.get("password", "")[:200]
            error = password_problem(pw, request.form.get("password2", "")[:200])
            if not error:
                code = request.form.get("code", "").strip().replace(" ", "")[:20]
                # Avec une passkey, seul un code de secours compte, comme pour passkeys.confirm
                if security.check_second_factor(con, user, code, recovery_only=needs_recovery):
                    if check_password_hash(user["pw_hash"], pw):
                        con.rollback()  # le code reste utilisable
                        error = "Choisis un mot de passe différent de l'actuel."
                    # Deux envois simultanés : le code a pris le verrou d'écriture, le second trouve le lien déjà utilisé
                    elif con.execute("SELECT 1 FROM resets WHERE token_hash=? AND used_at IS NULL", (security._h(token[:100]),)).fetchone():
                        set_password(con, user["id"], pw, "password_reset")
                        return render_template("reset.html", step="done")
                    else:
                        return render_template("reset.html", step="invalid"), 404
                else:
                    security.event(con, "confirm_failed", user["id"])
                    security.record_failure(con, ip, user["username"])
                    error = "Code incorrect."
        return render_template("reset.html", step="form", error=error, username=user["username"],
                               needs_recovery=needs_recovery), 400 if error else 200
