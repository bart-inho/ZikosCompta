"""Gestion du compte ZikosCompta (en ligne de commande, jamais depuis le web).
  python manage.py setup   crée l'utilisateur + 2FA (refuse s'il existe déjà)
  python manage.py reset   nouveau mot de passe + nouveau 2FA + nouveaux codes de secours
"""
import getpass
import sqlite3
import sys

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


def main(cmd):
    con = sqlite3.connect(A.DB_PATH)
    con.row_factory = sqlite3.Row
    S.ensure_schema(con)
    user = con.execute("SELECT * FROM users LIMIT 1").fetchone()
    if cmd == "setup" and user:
        sys.exit("Un utilisateur existe déjà. Utilise « reset » pour le réinitialiser.")
    if cmd == "reset" and not user:
        sys.exit("Aucun utilisateur. Utilise « setup ».")
    name = user["username"] if user else input("Nom d'utilisateur : ").strip()
    if not name:
        sys.exit("Nom vide.")
    pw = generate_password_hash(ask_password())
    secret, plain, hashed = S.new_user_secrets()
    if user:
        con.execute("UPDATE users SET pw_hash=?, totp_secret=?, last_totp_step=0, recovery=? WHERE id=?",
                    (pw, secret, hashed, user["id"]))
    else:
        con.execute("INSERT INTO users (username,pw_hash,totp_secret,recovery) VALUES (?,?,?,?)", (name, pw, secret, hashed))
    con.commit()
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


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("setup", "reset"):
        sys.exit(__doc__)
    main(sys.argv[1])
