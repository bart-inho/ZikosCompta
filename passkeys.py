"""Passkeys (WebAuthn) : connexion sans mot de passe ni code, via Bitwarden, iCloud, Google, une clé USB…
Une passkey vérifie l'appareil ET l'utilisateur (déverrouillage, biométrie) : elle remplace mot de passe + 2FA.
Le mot de passe + code 2FA restent disponibles en secours.

confirm() : confirmation d'un changement sensible (IBAN, mot de passe, données personnelles, passkeys).

Le domaine est figé par ZIKOS_URL (défaut en production : https://zikos-compta.ch) :
une passkey créée pour un domaine ne fonctionne que sur ce domaine (protection anti-hameçonnage).
"""
import json
import os
import time
from urllib.parse import urlparse

from flask import abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

import security

CHALLENGE_TTL = 300  # 5 min pour répondre au navigateur


def relying_party():
    """(rp_id, origin) : le domaine auquel les passkeys sont liées."""
    url = os.environ.get("ZIKOS_URL") or ("https://zikos-compta.ch" if security.PROD else request.host_url)
    u = urlparse(url)
    return u.hostname, f"{u.scheme}://{u.netloc}"


def _fail(msg, code=400):
    return jsonify(ok=False, error=msg), code


def _take_challenge(key):
    """Défi à usage unique, retiré de la session dès qu'on le lit."""
    data = session.pop(key, None)
    if not data or data.get("ts", 0) < time.time() - CHALLENGE_TTL:
        return None
    return data


def _verify(con, raw, challenge, uid=None):
    """Vérifie une réponse de passkey (JSON) et renvoie sa ligne ; lève une exception sinon.
    uid : la passkey doit appartenir à ce compte."""
    pk = con.execute("SELECT * FROM passkeys WHERE cred_id=?", (base64url_to_bytes(json.loads(raw)["rawId"]),)).fetchone()
    if not pk or (uid is not None and pk["user_id"] != uid):
        raise ValueError("passkey inconnue")
    rp_id, origin = relying_party()
    v = verify_authentication_response(
        credential=raw, expected_challenge=base64url_to_bytes(challenge),
        expected_rp_id=rp_id, expected_origin=origin, credential_public_key=pk["public_key"],
        credential_current_sign_count=pk["sign_count"], require_user_verification=True)
    con.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?", (v.new_sign_count, int(time.time()), pk["id"]))
    return pk


def has_passkeys(con, uid):
    return con.execute("SELECT 1 FROM passkeys WHERE user_id=? LIMIT 1", (uid,)).fetchone() is not None


def confirm(con, form):
    """Confirme un changement sensible du compte connecté. Une session volée ne suffit donc pas.
    Avec une passkey : la passkey, ou un code de secours si elle est perdue. Le code 2FA est alors refusé :
    un faux site peut le relayer en direct, pas une passkey. Sans passkey : code 2FA ou code de secours.
    Renvoie None si c'est confirmé, sinon le message à afficher ("" : rien n'a encore été fourni)."""
    uid, ip = session["uid"], request.remote_addr or "?"
    raw = form.get("confirm_pk") or ""
    code = str(form.get("confirm_code") or "").strip().replace(" ", "")[:20]
    if not raw and not code:
        return ""
    user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if security.throttled(con, ip, user["username"]):
        abort(429)
    if raw:
        # Défi gardé côté serveur et effacé avant la vérification : une réponse ne sert qu'une fois
        challenge = g.sess["challenge"] if (g.sess["challenge_ts"] or 0) > time.time() - CHALLENGE_TTL else None
        used = con.execute("UPDATE sessions SET challenge=NULL WHERE token_hash=? AND challenge=?",
                           (g.sess["token_hash"], challenge)).rowcount
        con.commit()
        if not used:
            return "Délai dépassé : recommence."
        try:
            _verify(con, raw, challenge, uid)
            con.commit()
            return None
        except Exception as e:
            security.log.warning("Confirmation passkey refusée uid=%s: %s", uid, e)
    else:
        only_recovery = has_passkeys(con, uid)
        if security.check_second_factor(con, user, code, recovery_only=only_recovery):
            con.commit()
            return None
    security.event(con, "confirm_failed", uid)
    security.record_failure(con, ip, user["username"])
    return ("Passkey non reconnue." if raw else
            "Code de secours incorrect (le code à 6 chiffres ne suffit pas : ton compte a une passkey)." if only_recovery
            else "Code 2FA incorrect.")


def confirm_page(action, changes, error="", fields=(), cancel=None):
    """Page « confirme ces changements ». changes : [(libellé, avant, après)] ; fields : [(nom, valeur)] à renvoyer."""
    return render_template("confirm.html", action=action, changes=changes, error=error, cancel=cancel,
                           fields=[(k, v) for k, v in fields if k not in ("csrf_token", "confirm_pk", "confirm_code")])


def init_app(app, get_db):
    """get_db() renvoie la base des comptes (auth.db)."""
    app.jinja_env.globals["has_passkeys"] = lambda: has_passkeys(get_db(), session["uid"])

    @app.route("/confirmer/options", methods=["POST"])
    def confirm_options():
        con = get_db()
        rp_id, _ = relying_party()
        opts = generate_authentication_options(
            rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED,
            allow_credentials=[PublicKeyCredentialDescriptor(id=r["cred_id"])
                               for r in con.execute("SELECT cred_id FROM passkeys WHERE user_id=?", (session["uid"],))])
        con.execute("UPDATE sessions SET challenge=?, challenge_ts=? WHERE token_hash=?",
                    (bytes_to_base64url(opts.challenge), int(time.time()), g.sess["token_hash"]))
        con.commit()
        return app.response_class(options_to_json(opts), mimetype="application/json")

    @app.route("/passkeys/register/options", methods=["POST"])
    def passkey_register_options():
        con, uid = get_db(), session["uid"]
        body = request.get_json(silent=True) or {}
        name = str(body.get("name", "")).strip()[:60] or "Passkey"
        user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        # Une session volée ne suffit pas à ajouter une passkey
        problem = confirm(con, body)
        if problem is not None:
            return _fail(problem or "Confirmation requise.", 403)
        rp_id, _ = relying_party()
        existing = [PublicKeyCredentialDescriptor(id=r["cred_id"])
                    for r in con.execute("SELECT cred_id FROM passkeys WHERE user_id=?", (uid,))]
        opts = generate_registration_options(
            rp_id=rp_id, rp_name="ZikosCompta", user_id=str(uid).encode(), user_name=user["username"],
            exclude_credentials=existing,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED))
        session["pk_reg"] = {"challenge": bytes_to_base64url(opts.challenge), "name": name, "ts": int(time.time())}
        return app.response_class(options_to_json(opts), mimetype="application/json")

    @app.route("/passkeys/register/verify", methods=["POST"])
    def passkey_register_verify():
        con, uid = get_db(), session["uid"]
        pending = _take_challenge("pk_reg")
        if not pending:
            return _fail("Délai dépassé : recommence.")
        rp_id, origin = relying_party()
        try:
            v = verify_registration_response(
                credential=request.get_data(as_text=True), expected_challenge=base64url_to_bytes(pending["challenge"]),
                expected_rp_id=rp_id, expected_origin=origin, require_user_verification=True)
        except Exception as e:
            security.log.warning("Passkey refusée à l'enregistrement uid=%s: %s", uid, e)
            return _fail("Passkey refusée par le serveur.")
        try:
            con.execute("""INSERT INTO passkeys (user_id, cred_id, public_key, sign_count, name, created)
                           VALUES (?,?,?,?,?,?)""",
                        (uid, v.credential_id, v.credential_public_key, v.sign_count, pending["name"], int(time.time())))
            security.event(con, "passkey_added", uid)
            con.commit()
        except Exception:
            con.rollback()
            return _fail("Cette passkey est déjà enregistrée.")
        security.log.info("Passkey ajoutée uid=%s nom=%r", uid, pending["name"])
        security.notify(con, uid, f"Une passkey (« {pending['name']} ») a été ajoutée à ton compte.")
        return jsonify(ok=True)

    @app.route("/passkeys/<int:pid>/delete", methods=["POST"])
    def passkey_delete(pid):
        con, uid = get_db(), session["uid"]
        pk = con.execute("SELECT name FROM passkeys WHERE id=? AND user_id=?", (pid, uid)).fetchone() or abort(404)
        problem = confirm(con, request.form)
        if problem is not None:
            return confirm_page(url_for("passkey_delete", pid=pid), [("Passkey", pk["name"], "supprimée")], problem)
        con.execute("DELETE FROM passkeys WHERE id=? AND user_id=?", (pid, uid))
        security.event(con, "passkey_deleted", uid)
        con.commit()
        security.log.info("Passkey supprimée uid=%s id=%s", uid, pid)
        security.notify(con, uid, f"La passkey « {pk['name']} » a été supprimée de ton compte.")
        flash("Passkey supprimée.")
        return redirect(url_for("settings_page"))

    @app.route("/login/passkey/options", methods=["POST"])
    def passkey_login_options():
        if security.throttled(get_db(), request.remote_addr or "?"):
            abort(429)
        rp_id, _ = relying_party()
        # Liste vide : le navigateur propose les passkeys enregistrées pour ce domaine (aucun nom à saisir)
        opts = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
        session["pk_auth"] = {"challenge": bytes_to_base64url(opts.challenge), "ts": int(time.time())}
        return app.response_class(options_to_json(opts), mimetype="application/json")

    @app.route("/login/passkey/verify", methods=["POST"])
    def passkey_login_verify():
        con = get_db()
        ip = request.remote_addr or "?"
        if security.throttled(con, ip):
            abort(429)
        pending = _take_challenge("pk_auth")
        if not pending:
            return _fail("Délai dépassé : recommence.")
        try:
            pk = _verify(con, request.get_data(as_text=True), pending["challenge"])
            if not con.execute("SELECT 1 FROM users WHERE id=? AND role='user' AND disabled=0", (pk["user_id"],)).fetchone():
                raise ValueError("compte bloqué")
        except Exception as e:
            con.rollback()
            security.event(con, "login_failed", None, "passkey")
            security.record_failure(con, ip)
            security.log.warning("Connexion passkey refusée ip=%s: %s", ip, e)
            return _fail("Passkey non reconnue. Utilise le mot de passe et le code 2FA.", 403)
        nxt = security.safe_next((request.args.get("next") or "")) or url_for("index")
        security.start_session(con, pk["user_id"], "passkey")
        security.event(con, "login_passkey", pk["user_id"])
        con.commit()
        security.log.info("Connexion par passkey ip=%s uid=%s", ip, pk["user_id"])
        return jsonify(ok=True, next=nxt)
