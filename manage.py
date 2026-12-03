"""Gestion des comptes ZikosCompta (en ligne de commande, jamais depuis le web).
Chaque compte a sa propre base et ses propres justificatifs (data/users/<id>/).
  python manage.py add             crée un compte + 2FA (alias : setup)
  python manage.py reset <nom>     nouveau mot de passe + nouveau 2FA + nouveaux codes de secours (révoque les passkeys)
  python manage.py list            liste les comptes
  python manage.py delete <nom>    supprime le compte ; ses données sont mises de côté (data/deleted/)
  python manage.py invite [heures] lien d'invitation à usage unique (48 h par défaut, 168 max)
  python manage.py invites         liste les invitations
  python manage.py revoke-invites  annule toutes les invitations non utilisées
L'adresse du site vient de ZIKOS_URL (défaut https://zikos-compta.ch).
L'invité doit aussi être autorisé dans Cloudflare Access (son e-mail dans la politique).
"""
import getpass
import os
import secrets
import sqlite3
import sys
import time

import pyotp
import segno
from werkzeug.security import generate_password_hash

import app as A
import security as S


def ask_password():
    while True:
        p = getpass.getpass("Mot de passe (12 caractères min) : ")
        if len(p) < 12:
            print("Trop court.")
        elif p != getpass.getpass("Confirmer : "):
            print("Les mots de passe diffèrent.")
        else:
            return p


def show_secrets(name, secret, plain):
    uri = pyotp.TOTP(secret).provisioning_uri(name=name, issuer_name="ZikosCompta")
    print("\nScanne ce QR code avec ton application d'authentification (Aegis, Google/Microsoft Authenticator, 2FAS…) :\n")
    try:
        segno.make(uri).terminal(compact=True)
    except Exception:
        pass
    print(f"Ou saisis la clé à la main : {secret}\n")
    print("CODES DE SECOURS (usage unique, à ranger hors de cet ordinateur, ex. gestionnaire de mots de passe) :")
    for c in plain:
        print("  ", c)
    print("\nCes informations ne seront plus affichées.")


def find(con, name):
    user = con.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
    if not user:
        sys.exit(f"Compte « {name} » introuvable. Voir : python manage.py list")
    return user


def add(con):
    name = input("Nom d'utilisateur : ").strip()[:80]
    if not A.USERNAME_RE.match(name):
        sys.exit("Nom : 3 à 40 caractères (lettres, chiffres, . _ -).")
    if con.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
        sys.exit("Ce nom existe déjà.")
    pw = generate_password_hash(ask_password())
    secret, plain, hashed = S.new_user_secrets()
    try:
        A.create_account(con, name, pw, secret, hashed)
    except ValueError as e:
        sys.exit(str(e))
    show_secrets(name, secret, plain)


def invite(con, hours):
    hours = max(1, min(int(hours), 168))
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    con.execute("INSERT INTO invites (token_hash, created, expires) VALUES (?,?,?)", (S._h(token), now, now + hours * 3600))
    con.commit()
    base = os.environ.get("ZIKOS_URL", "https://zikos-compta.ch").rstrip("/")
    print(f"Lien d'invitation (usage unique, valable {hours} h) :\n\n  {base}/invite/{token}\n")
    print("Envoie-le à une seule personne. Son e-mail doit aussi être autorisé dans Cloudflare Access.")


def list_invites(con):
    now = int(time.time())
    rows = con.execute("""SELECT i.*, u.username FROM invites i LEFT JOIN users u ON u.id=i.used_by
                          ORDER BY created DESC""").fetchall()
    if not rows:
        print("Aucune invitation.")
    fmt = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    for r in rows:
        if r["used_at"]:
            state = f"utilisée {fmt(r['used_at'])} par {r['username'] or '(compte supprimé)'}"
        elif r["expires"] < now:
            state = "expirée"
        else:
            state = f"active jusqu'au {fmt(r['expires'])}"
        print(f"{fmt(r['created'])}  {state}")


def reset(con, name):
    user = find(con, name)
    pw = generate_password_hash(ask_password())
    secret, plain, hashed = S.new_user_secrets()
    con.execute("UPDATE users SET pw_hash=?, totp_secret=?, last_totp_step=0, recovery=? WHERE id=?",
                (pw, secret, hashed, user["id"]))
    # Réinitialisation = appareil perdu ou compte compromis : les passkeys sont révoquées aussi
    n = con.execute("DELETE FROM passkeys WHERE user_id=?", (user["id"],)).rowcount
    con.commit()
    if n:
        print(f"{n} passkey(s) révoquée(s) : ajoute-les à nouveau dans Réglages.")
    show_secrets(name, secret, plain)


def delete(con, name):
    user = find(con, name)
    if input(f"Supprimer le compte « {name} » ? Retape son nom pour confirmer : ").strip() != name:
        sys.exit("Annulé.")
    src = A.user_dir(user["id"])
    if os.path.exists(src):
        dest_root = os.path.join(A.DATA_DIR, "deleted")
        os.makedirs(dest_root, exist_ok=True)
        dest = os.path.join(dest_root, f"{user['id']}-{name}-{time.strftime('%Y%m%d-%H%M%S')}")
        os.replace(src, dest)
        print(f"Données mises de côté dans {dest}")
    con.execute("DELETE FROM passkeys WHERE user_id=?", (user["id"],))
    con.execute("DELETE FROM users WHERE id=?", (user["id"],))
    con.commit()
    print("Compte supprimé.")


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    con = sqlite3.connect(A.AUTH_DB)
    con.row_factory = sqlite3.Row
    S.ensure_schema(con)
    if cmd in ("add", "setup") and len(argv) == 2:
        add(con)
    elif cmd == "reset" and len(argv) == 3:
        reset(con, argv[2])
    elif cmd == "delete" and len(argv) == 3:
        delete(con, argv[2])
    elif cmd == "invite" and len(argv) in (2, 3):
        invite(con, argv[2] if len(argv) == 3 else 48)
    elif cmd == "invites" and len(argv) == 2:
        list_invites(con)
    elif cmd == "revoke-invites" and len(argv) == 2:
        n = con.execute("UPDATE invites SET expires=0 WHERE used_at IS NULL AND expires>?", (int(time.time()),)).rowcount
        con.commit()
        print(f"{n} invitation(s) annulée(s).")
    elif cmd == "list" and len(argv) == 2:
        for u in con.execute("SELECT id, username FROM users ORDER BY id"):
            print(f"{u['id']:>4}  {u['username']}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
