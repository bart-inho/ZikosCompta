"""Compile ZikosCompta en application autonome (pas besoin d'installer Python pour l'utiliser).
  python -m pip install -r requirements.txt -r requirements-build.txt
  python build.py
Résultat dans dist/ :
  macOS    ZikosCompta.app   (glisser dans Applications)
  Windows  ZikosCompta.exe
  Linux    ZikosCompta
PyInstaller ne compile que pour le système sur lequel il tourne : un build par OS
(la GitHub Action .github/workflows/build.yml le fait pour les trois).
Aucune donnée n'est incluse : seulement le code, templates/ et static/.
"""
import os
import shutil
import sys

import PyInstaller.__main__

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)

ICON = {"darwin": "assets/icon.icns", "win32": "assets/icon.ico"}.get(sys.platform, "assets/icon.png")
args = [
    "zikos.py",
    "--name", "ZikosCompta",
    "--noconfirm", "--clean",
    "--icon", ICON,
    "--add-data", f"templates{os.pathsep}templates",
    "--add-data", f"static{os.pathsep}static",
    "--collect-submodules", "webauthn",
    "--windowed",  # pas de terminal : la petite fenêtre de zikos.py sert de contrôle
]
if sys.platform == "darwin":
    args += ["--osx-bundle-identifier", "ch.zikoscompta.app"]  # .app = dossier (onedir)
else:
    args += ["--onefile"]

for d in ("build", "dist"):
    shutil.rmtree(d, ignore_errors=True)
PyInstaller.__main__.run(args)
print("\nTerminé : voir le dossier dist/")
