"""Gestion des comptes ZikosCompta en ligne de commande (l'espace /admin couvre l'usage courant).
Chaque compte a sa propre base et ses propres justificatifs (data/users/<id>/).
  python manage.py admin <nom>     crée un compte administrateur pour /admin (sans comptabilité)
  python manage.py test-mail <adresse>  vérifie la configuration SMTP (ZIKOS_SMTP_*)
  python manage.py add             crée un compte + 2FA (alias : setup)
  python manage.py reset <nom>     (compte ou administrateur) nouveau mot de passe + nouveau 2FA + nouveaux codes de secours (révoque les passkeys)
  python manage.py list            liste les comptes
  python manage.py delete <nom>    supprime le compte ; ses données sont mises de côté (data/deleted/)
  python manage.py invite [heures] lien d'invitation à usage unique (48 h par défaut, 168 max)
  python manage.py invites         liste les invitations
  python manage.py revoke-invites  annule toutes les invitations non utilisées
  python manage.py maintenance on|off  ferme le site aux utilisateurs (page de maintenance) ou le rouvre ; /admin reste ouvert
L'adresse du site vient de ZIKOS_URL (défaut https://zikos-compta.ch).
Si le site est derrière Cloudflare Access, l'invité doit aussi y être autorisé (son e-mail dans la politique).
"""
import getpass
import os
import sqlite3
import sys
import time

import pyotp
import segno
from werkzeug.security import generate_password_hash

import admin
import app as A
import mailer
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


def add_admin(con, name):
    """Compte de rôle « admin » : ouvre /admin seulement, n'a ni base comptable ni justificatifs."""
    if not A.USERNAME_RE.match(name):
        sys.exit("Nom : 3 à 40 caractères (lettres, chiffres, . _ -).")
    if con.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
        sys.exit("Ce nom existe déjà : choisis un nom différent de ton compte de compta.")
    pw = generate_password_hash(ask_password())
    secret, plain, hashed = S.new_user_secrets()
    con.execute("INSERT INTO users (username, pw_hash, totp_secret, recovery, role, created) VALUES (?,?,?,?,'admin',?)",
                (name, pw, secret, hashed, int(time.time())))
    con.commit()
    show_secrets(name, secret, plain)


def test_mail(to):
    if not mailer.configured():
        sys.exit("ZIKOS_SMTP_HOST n'est pas défini : aucun e-mail ne partira.")
    mailer.send(to, "ZikosCompta : test", "La configuration e-mail de ZikosCompta fonctionne.")
    print(f"Envoyé à {to}. Vérifie aussi le dossier des indésirables.")


def invite(con, hours):
    hours = max(1, min(int(hours), 168))
    link = admin.new_invite(con, hours)
    con.commit()
    print(f"Lien d'invitation (usage unique, valable {hours} h) :\n\n  {link}\n")
    if not os.environ.get("ZIKOS_URL"):
        print("ZIKOS_URL n'est pas défini : si ton site a une autre adresse, relance avec ZIKOS_URL=https://ton-domaine.ch.\n")
    print("Envoie-le à une seule personne. Derrière Cloudflare Access, son e-mail doit aussi y être autorisé.")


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


def revoke_admin_links(con, user):
    """Administrateur réinitialisé ou supprimé : les liens qu'il a pu créer (ou un voleur à sa place) ne valent plus."""
    if user["role"] == "admin":
        con.execute("UPDATE invites SET expires=0 WHERE used_at IS NULL")
        con.execute("DELETE FROM resets")
        print("Invitations et liens de nouveau mot de passe en attente annulés.")


def reset(con, name):
    user = find(con, name)
    pw = generate_password_hash(ask_password())
    secret, plain, hashed = S.new_user_secrets()
    # Une personne qui a pris le compte a pu y mettre son adresse
    email = input(f"E-mail d'alerte [{user['email'] or 'aucun'}] (Entrée : inchangé) : ").strip()[:254] or user["email"]
    if email and not mailer.EMAIL_RE.match(email):
        sys.exit("Adresse e-mail invalide. Rien n'a été changé.")
    con.execute("UPDATE users SET pw_hash=?, totp_secret=?, last_totp_step=0, recovery=?, must_change=0, email=? WHERE id=?",
                (pw, secret, hashed, email, user["id"]))
    # Réinitialisation = appareil perdu ou compte compromis : les passkeys sont révoquées aussi
    n = con.execute("DELETE FROM passkeys WHERE user_id=?", (user["id"],)).rowcount
    con.execute("DELETE FROM resets WHERE user_id=?", (user["id"],))
    revoke_admin_links(con, user)
    S.revoke_sessions(con, user["id"])
    S.event(con, "password_reset", user["id"], "en ligne de commande")
    con.commit()
    S.notify(con, user["id"], "Le mot de passe et le 2FA de ton compte ont été réinitialisés par l'administrateur.")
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
    for t in ("passkeys", "sessions", "events", "resets"):
        con.execute(f"DELETE FROM {t} WHERE user_id=?", (user["id"],))
    revoke_admin_links(con, user)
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
    elif cmd == "admin" and len(argv) == 3:
        add_admin(con, argv[2])
    elif cmd == "test-mail" and len(argv) == 3:
        test_mail(argv[2])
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
    elif cmd == "maintenance" and argv[2:] in (["on"], ["off"]):
        S.set_maintenance(con, argv[2] == "on")
        print("Site en maintenance." if S.maintenance() else "Site ouvert.")
    elif cmd == "list" and len(argv) == 2:
        for u in con.execute("SELECT id, username, role, disabled FROM users ORDER BY id"):
            print(f"{u['id']:>4}  {u['username']}{'  (admin)' if u['role'] == 'admin' else ''}{'  (bloqué)' if u['disabled'] else ''}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
