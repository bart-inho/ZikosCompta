"""Envoi d'e-mails (alertes de sécurité, invitations) par SMTP chiffré, avec la bibliothèque standard.

Variables d'environnement (sur le serveur : /etc/zikos.env, jamais dans le dépôt) :
  ZIKOS_SMTP_HOST      ex. mail.infomaniak.com ; absent = aucun e-mail envoyé
  ZIKOS_SMTP_PORT      465 (TLS, défaut) ou 587 (STARTTLS) ; jamais en clair
  ZIKOS_SMTP_USER      identifiant (l'adresse e-mail)
  ZIKOS_SMTP_PASSWORD  mot de passe de l'adresse
  ZIKOS_SMTP_FROM      expéditeur affiché (défaut : ZIKOS_SMTP_USER)
"""
import os
import re
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage

EMAIL_RE = re.compile(r"^[^@\s,;<>\"]{1,64}@[A-Za-z0-9.-]{1,185}\.[A-Za-z]{2,24}$")
RETRIES = (0, 10, 60)  # secondes d'attente avant chaque essai


def configured():
    return bool(os.environ.get("ZIKOS_SMTP_HOST"))


def send(to, subject, body):
    """Envoie tout de suite ; lève une exception en cas d'échec."""
    host, port = os.environ["ZIKOS_SMTP_HOST"], int(os.environ.get("ZIKOS_SMTP_PORT") or 465)
    user = os.environ.get("ZIKOS_SMTP_USER", "")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = os.environ.get("ZIKOS_SMTP_FROM") or user, to, subject
    m["Auto-Submitted"] = "auto-generated"
    m.set_content(body)
    ctx = ssl.create_default_context()
    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
    else:
        smtp = smtplib.SMTP(host, port, timeout=20)
    with smtp:
        if port != 465:
            smtp.starttls(context=ctx)
        if user:
            smtp.login(user, os.environ.get("ZIKOS_SMTP_PASSWORD", ""))
        smtp.send_message(m)


def send_later(to, subject, body, on_failure):
    """Envoie sans faire attendre la page. on_failure(erreur) après le dernier essai raté."""
    if not configured():
        return

    def run():
        for i, wait in enumerate(RETRIES):
            time.sleep(wait)
            try:
                return send(to, subject, body)
            except Exception as e:
                if i == len(RETRIES) - 1:
                    on_failure(e)
    threading.Thread(target=run).start()
