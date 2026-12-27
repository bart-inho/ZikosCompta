"""Essayer la version en ligne sur son ordinateur, avec des comptes fictifs : connexion + 2FA, passkeys, /admin.
Lancer depuis la racine du dépôt : python tests/demo_en_ligne.py   (Ctrl+C pour arrêter)

Les données sont dans un dossier temporaire effacé à la fin : data/ n'est ni lu ni modifié.
Les e-mails s'affichent ici au lieu de partir. N'écoute que sur 127.0.0.1 (mots de passe connus : jamais en ligne).
"""
import logging
import os
import sys
import tempfile
import threading
import time

PORT = 5055
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
home = tempfile.TemporaryDirectory(prefix="zikos-demo-", ignore_cleanup_errors=True)
for k in [k for k in os.environ if k.startswith("ZIKOS_")]:
    del os.environ[k]
os.environ.update(ZIKOS_HOME=home.name, ZIKOS_URL=f"http://localhost:{PORT}", ZIKOS_SMTP_HOST="demo")

import app as A  # noqa: E402
import mailer  # noqa: E402
import pyotp  # noqa: E402
import security as S  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

logging.getLogger("werkzeug").setLevel(logging.ERROR)  # sinon les codes 2FA défilent hors de vue
PW = "demo-zikos-2026"
SECRETS = {}
mailer.send_later = lambda to, subject, body, on_failure: print(f"\n--- E-mail pour {to} : {subject}\n{body}\n---\n")


def add_user(username, **settings):
    SECRETS[username], _, hashed = S.new_user_secrets()
    uid = A.create_account(A.auth_db(), username, generate_password_hash(PW), SECRETS[username], hashed, email=f"{username}@exemple.ch")
    con = A.sqlite3.connect(A.user_db_path(uid))
    con.executemany("UPDATE settings SET value=? WHERE key=?", [(v, k) for k, v in settings.items()])
    con.execute("INSERT INTO clients (id, name, street, house_no, zip, city) VALUES (1, 'Festival Exemple', 'Quai', '3', '1200', 'Genève')")
    today = A.date.today().isoformat()
    for i, (number, status) in enumerate((("1", "envoyee"), (None, "brouillon")), 1):
        con.execute("""INSERT INTO documents (id, kind, number, client_id, title, doc_date, due_date, status)
                       VALUES (?, 'facture', ?, 1, 'Concert', ?, ?, ?)""", (i, number, today, today, status))
        con.execute("INSERT INTO lines (doc_id, pos, description, qty, unit_price) VALUES (?, 1, 'Concert', 1, 800)", (i,))
    con.execute("UPDATE settings SET value='2' WHERE key='next_invoice'")
    con.commit()
    con.close()


with A.app.test_request_context():
    add_user("test", name="Test Zikos", street="Rue du Lac", house_no="5", zip="1201", city="Genève", iban="CH93 0076 2011 6238 5295 7")
    add_user("lea", name="Léa Exemple", street="Rue Haute", house_no="2", zip="1003", city="Lausanne", iban="CH56 0483 5012 3456 7800 9")
    SECRETS["chef"], _, hashed = S.new_user_secrets()
    A.auth_db().execute("INSERT INTO users (username, pw_hash, totp_secret, recovery, role, created) VALUES ('chef',?,?,?,'admin',?)",
                        (generate_password_hash(PW), SECRETS["chef"], hashed, int(time.time())))
    A.auth_db().commit()

server = make_server("127.0.0.1", PORT, A.app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
print(f"""
Compta : http://localhost:{PORT}/        comptes « test » et « lea »
Admin  : http://localhost:{PORT}/admin   compte « chef »
Mot de passe des trois : {PW}
Autre IBAN valable pour essayer : CH56 0483 5012 3456 7800 9
Chaque code 2FA ne sert qu'une fois : attends le suivant (30 s) pour confirmer un changement juste après la connexion.
""")
try:
    while True:
        left = 30 - int(time.time()) % 30
        print("Codes 2FA : " + "   ".join(f"{n} {pyotp.TOTP(s).now()}" for n, s in SECRETS.items()) + f"   (encore {left} s)")
        input("Entrée pour afficher les codes actuels, Ctrl+C pour arrêter\n")
except (KeyboardInterrupt, EOFError):
    server.shutdown()
    home.cleanup()
    print("\nDémo arrêtée, données effacées.")
