"""Passkeys (WebAuthn) : connexion sans mot de passe ni code, via Bitwarden, iCloud, Google, une clé USB…
Une passkey vérifie l'appareil ET l'utilisateur (déverrouillage, biométrie) : elle remplace mot de passe + 2FA.
Le mot de passe + code 2FA restent disponibles en secours.

Le domaine est figé par ZIKOS_URL (défaut en production : https://zikos-compta.ch) :
une passkey créée pour un domaine ne fonctionne que sur ce domaine (protection anti-hameçonnage).
"""
import json
import os
import time
from urllib.parse import urlparse

from flask import abort, jsonify, redirect, request, session, url_for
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


def init_app(app, get_db):
    """get_db() renvoie la base des comptes (auth.db)."""

    @app.route("/passkeys/register/options", methods=["POST"])
    def passkey_register_options():
        con, uid = get_db(), session["uid"]
        ip = request.remote_addr or "?"
        if security.throttled(con, ip):
            abort(429)
        body = request.get_json(silent=True) or {}
        name = str(body.get("name", "")).strip()[:60] or "Passkey"
        user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        # Confirmer avec le 2FA : une session volée ne suffit pas à ajouter une passkey
        if not security.check_second_factor(con, user, str(body.get("code", "")).strip().replace(" ", "")[:20]):
            con.commit()
            security.record_failure(con, ip)
            return _fail("Code 2FA incorrect.", 403)
        con.commit()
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
            con.commit()
        except Exception:
            return _fail("Cette passkey est déjà enregistrée.")
        security.log.info("Passkey ajoutée uid=%s nom=%r", uid, pending["name"])
        return jsonify(ok=True)

    @app.route("/passkeys/<int:pid>/delete", methods=["POST"])
    def passkey_delete(pid):
        con = get_db()
        con.execute("DELETE FROM passkeys WHERE id=? AND user_id=?", (pid, session["uid"]))
        con.commit()
        security.log.info("Passkey supprimée uid=%s id=%s", session["uid"], pid)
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
        raw = request.get_data(as_text=True)
        try:
            cred_id = base64url_to_bytes(json.loads(raw)["rawId"])
        except Exception:
            return _fail("Réponse invalide.")
        pk = con.execute("SELECT * FROM passkeys WHERE cred_id=?", (cred_id,)).fetchone()
        rp_id, origin = relying_party()
        try:
            if not pk:
                raise ValueError("passkey inconnue")
            v = verify_authentication_response(
                credential=raw, expected_challenge=base64url_to_bytes(pending["challenge"]),
                expected_rp_id=rp_id, expected_origin=origin, credential_public_key=pk["public_key"],
                credential_current_sign_count=pk["sign_count"], require_user_verification=True)
        except Exception as e:
            security.record_failure(con, ip)
            security.log.warning("Connexion passkey refusée ip=%s: %s", ip, e)
            return _fail("Passkey non reconnue. Utilise le mot de passe et le code 2FA.", 403)
        con.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?", (v.new_sign_count, int(time.time()), pk["id"]))
        con.execute("DELETE FROM login_attempts WHERE ip=?", (ip,))
        con.commit()
        nxt = security.safe_next((request.args.get("next") or "")) or url_for("index")
        session.clear()  # nouvelle session (anti fixation)
        session.update(uid=pk["user_id"], login_at=int(time.time()), last=int(time.time()))
        security.log.info("Connexion par passkey ip=%s uid=%s", ip, pk["user_id"])
        return jsonify(ok=True, next=nxt)
