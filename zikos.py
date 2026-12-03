"""ZikosCompta en local : démarre le serveur sur cet ordinateur et ouvre le navigateur.
  python zikos.py              petite fenêtre (Ouvrir / Dossier des données / Quitter)
  python zikos.py --console    sans fenêtre, Ctrl+C pour arrêter
C'est aussi le point d'entrée de l'exécutable (voir build.py).

Données : dans le dossier du code quand on lance depuis les sources (comme avant),
dans le dossier de l'utilisateur pour l'exécutable (ZIKOS_HOME pour choisir un autre dossier) :
  macOS    ~/Library/Application Support/ZikosCompta
  Windows  %APPDATA%\\ZikosCompta
  Linux    ~/.local/share/ZikosCompta
Le serveur n'écoute que sur 127.0.0.1 : rien n'est accessible depuis le réseau.
Mode local (ZIKOS_LOCAL=1) : profils sans mot de passe ni 2FA, un par band ou activité.
"""
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

PORT = 8765  # fixe : favoris et passkeys restent valables d'un lancement à l'autre
FROZEN = getattr(sys, "frozen", False)
RES = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def data_home():
    if os.environ.get("ZIKOS_HOME"):
        return os.environ["ZIKOS_HOME"]
    if not FROZEN:
        return os.path.dirname(os.path.abspath(__file__))
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/ZikosCompta")
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "ZikosCompta")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "ZikosCompta")


def already_running(port):
    """Une autre instance tourne déjà sur ce port ? (on vérifie que c'est bien ZikosCompta)"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/login", timeout=2) as r:
            return b"ZikosCompta" in r.read(20000)
    except Exception:
        return False


def port_free(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def open_folder(path):
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
    elif sys.platform == "win32":
        os.startfile(path)  # noqa: S606 (dossier local de l'utilisateur)
    else:
        subprocess.Popen(["xdg-open", path])


def window(url, home, stop):
    """Petite fenêtre de contrôle. Renvoie False si tkinter manque (on reste alors en console)."""
    try:
        import tkinter as tk
    except ImportError:
        return False
    root = tk.Tk()
    root.title("ZikosCompta")
    root.resizable(False, False)
    root.configure(bg="#161a2e", padx=28, pady=22)
    try:
        logo = tk.PhotoImage(file=os.path.join(RES, "static", "icon.png")).subsample(3)
        root.iconphoto(True, logo)
        tk.Label(root, image=logo, bg="#161a2e").pack()
    except tk.TclError:
        pass
    tk.Label(root, text="ZikosCompta est lancé", fg="white", bg="#161a2e",
             font=("Helvetica", 16, "bold")).pack(pady=(10, 2))
    tk.Label(root, text=url, fg="#b7bdd6", bg="#161a2e", font=("Helvetica", 12)).pack()
    tk.Label(root, text="Garde cette fenêtre ouverte pendant que tu travailles.",
             fg="#b7bdd6", bg="#161a2e", font=("Helvetica", 11)).pack(pady=(10, 14))
    row = tk.Frame(root, bg="#161a2e")
    row.pack()

    def quit_app():
        stop()
        root.destroy()

    tk.Button(row, text="Ouvrir dans le navigateur", command=lambda: webbrowser.open(url)).pack(side="left", padx=4)
    tk.Button(row, text="Dossier des données", command=lambda: open_folder(home)).pack(side="left", padx=4)
    tk.Button(row, text="Quitter", command=quit_app).pack(side="left", padx=4)
    root.protocol("WM_DELETE_WINDOW", quit_app)
    root.mainloop()
    return True


def main():
    console = "--console" in sys.argv
    port = PORT
    if not port_free(port):
        if already_running(port):
            webbrowser.open(f"http://localhost:{port}/")
            return
        with socket.socket() as s:  # port pris par un autre logiciel : n'importe quel port libre
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    base_url = f"http://localhost:{port}"  # « localhost » (pas l'IP) : obligatoire pour les passkeys

    home = data_home()
    os.makedirs(home, exist_ok=True)
    os.environ["ZIKOS_HOME"] = home
    os.environ.setdefault("ZIKOS_URL", base_url)
    os.environ["ZIKOS_LOCAL"] = "1"         # profils sans mot de passe (voir security.py)
    os.environ.pop("ZIKOS_PROD", None)     # HTTP local : pas de cookie Secure
    os.environ.pop("ZIKOS_PROXIES", None)  # aucun proxy devant
    import app as A

    def local_only(environ, start_response):
        """Refuse tout autre nom d'hôte (protège contre le « DNS rebinding » depuis une page web)."""
        host = environ.get("HTTP_HOST", "").rsplit(":", 1)[0]
        if host not in ("localhost", "127.0.0.1"):
            start_response("400 Bad Request", [("Content-Type", "text/plain; charset=utf-8")])
            return [b"Hote non autorise."]
        return A.app(environ, start_response)

    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", port, local_only, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    print(f"ZikosCompta : {base_url}  (données : {home})")
    threading.Timer(0.5, webbrowser.open, (f"{base_url}/",)).start()

    if console or not window(base_url, home, server.shutdown):
        print("Ctrl+C pour arrêter.")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        server.shutdown()


if __name__ == "__main__":
    main()
