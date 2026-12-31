"""Script de sauvegarde : un échec se voit et n'efface rien. age, rclone, sqlite3 et systemd-run sont simulés.
Lancer depuis la racine du dépôt : python tests/test_sauvegarde.py   (Linux ; dossier temporaire)"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(**fail):
    """Lance le script dans un dossier temporaire ; fail : outils en panne. Renvoie (code, sauvegardes, appels)."""
    d = tempfile.mkdtemp()
    for p in ("bin", "lib/data", "bk"):
        os.makedirs(f"{d}/{p}")
    script = open(f"{ROOT}/deploy/zikos-backup", encoding="utf-8").read()
    for a, b in (("/var/lib/zikos", "lib"), ("/var/backups/zikos", "bk"), ("/etc/zikos-backup.pub", "pub")):
        script = script.replace(a, f"{d}/{b}")
    tools = {"age": "cat", "sqlite3": "true", "systemd-run": f"echo mail >> {d}/calls",
             "rclone": f'case $1 in listremotes) echo kdrive:;; *) echo "$1" >> {d}/calls; [ "$1" != "{fail.get("rclone")}" ];; esac'}
    for name, body in tools.items():
        with open(f"{d}/bin/{name}", "w") as f:
            f.write(f"#!/bin/sh\n{'exit 1' if fail.get(name) is True else body}\n")
        os.chmod(f"{d}/bin/{name}", 0o755)
    for name, text in (("run", script), ("pub", "" if fail.get("key") else "age1test"), ("lib/data/auth.db", "x"),
                       ("lib/data/recu.pdf", "x"), ("bk/old.tar.age", "x"), ("calls", "")):
        with open(f"{d}/{name}", "w", encoding="utf-8") as f:
            f.write(text)
    old = time.time() - 10 * 86400
    os.utime(f"{d}/bk/old.tar.age", (old, old))
    r = subprocess.run(["bash", f"{d}/run"], env={**os.environ, "PATH": f"{d}/bin:{os.environ['PATH']}"}, capture_output=True)
    return r.returncode, sorted(os.listdir(f"{d}/bk")), open(f"{d}/calls").read().split()


def check(cond, what):
    cond or sys.exit(f"ÉCHEC : {what}")


today = time.strftime("%Y-%m-%d") + ".tar.age"
check(run() == (0, [today], ["copyto", "copy", "delete"]), "sauvegarde réussie : copiée, puis anciennes effacées, pas d'alerte")
for tool in ("age", "sqlite3", "key"):
    code, files, calls = run(**{tool: True})
    check(code != 0 and files == ["old.tar.age"] and calls == ["mail"], f"panne ({tool}) : alerte, ancienne sauvegarde gardée")
code, files, calls = run(rclone="copyto")
check(code != 0 and files == [today, "old.tar.age"] and calls == ["copyto", "mail"], "copie kDrive en panne : alerte, rien d'effacé")
print("OK : sauvegarde")
