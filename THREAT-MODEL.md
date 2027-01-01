# Threat model: ZikosCompta
<!-- threat-model-format: 1 -->

Brouillon écrit à partir du code et de `deploy/`. Les énoncés marqués `(assumed)` ne sont écrits nulle part dans le
dépôt : le propriétaire doit les confirmer ou les corriger. Les titres et identifiants restent en anglais et stables,
car des outils de revue les lisent.

## System
Application web Flask + SQLite de comptabilité simple pour musicien·ne·s indépendant·e·s en Suisse (factures avec
QR-facture, frais, bilan). Deux modes : **en ligne** (plusieurs comptes, sur invitation) et **local** (`zikos.py` ou
l'exécutable, sur `127.0.0.1`). Une seule personne exploite l'instance en ligne et en est l'administratrice.
Ne sont pas livrés : `tests/`, `assets/make_icon.py`.

Déploiement en ligne :
- **Actuel** (`deploy/README.md`) : Raspberry Pi, gunicorn sur `127.0.0.1:8000`, un seul worker, derrière Cloudflare
  Tunnel et une application Cloudflare Access (liste d'e-mails). Aucun port ouvert sur Internet.
- **Envisagé** (assumed) : petit VPS partageant le même code. Le tunnel peut y être conservé. Sinon, `deploy/https.sh` place
  nginx devant l'app : il termine TLS, met en tampon le corps des requêtes et fixe lui-même `X-Forwarded-For`, avec
  `ZIKOS_PROXIES=1`. P1 atteint alors directement les pages publiques, sauf `/admin`, joignable
  seulement par un tunnel SSH. Le port 8000 reste sur la boucle locale. `deploy/setup.sh` n'autorise SSH que depuis
  les réseaux privés et Tailscale. Avec `--vps`, SSH est ouvert à Internet, par clé uniquement et limité par `ufw limit`.

## Principals
- P1 Inconnu sur Internet : personne sans compte. Controls : requêtes HTTP vers les pages publiques, liens envoyés aux
  utilisateurs. Aujourd'hui arrêté par Cloudflare Access avant l'app. L'app doit tenir sans cette barrière (assumed).
  Trusted for : nothing.
- P2 Détenteur d'un lien : personne qui a reçu ou intercepté une invitation ou un lien de nouveau mot de passe.
  Controls : le jeton et le formulaire associé. Trusted for : créer un seul compte (invitation).
- P3 Voleur de session : personne qui a copié le cookie d'un utilisateur ou utilise son appareil déverrouillé, sans sa
  passkey, son mot de passe ni son code 2FA. Controls : toutes les requêtes de ce compte. Trusted for : nothing.
- P4 Utilisateur invité : titulaire d'un compte. Controls : ses données, ses fichiers et tous les paramètres de ses
  requêtes. Trusted for : ses propres données seulement, ni celles des autres ni la disponibilité du service (assumed).
- P5 Administrateur de `/admin` : compte séparé, sans comptabilité. Trusted for : inviter, bloquer, déconnecter,
  demander un nouveau mot de passe. Pas pour lire la comptabilité ni entrer dans un compte par le web.
- P6 Exploitant : root et SSH sur le serveur, `manage.py`, comptes GitHub, Cloudflare et kDrive. Trusted for : tout.
- P7 Page web ouverte dans le navigateur d'un utilisateur du mode local. Controls : requêtes du navigateur vers
  `localhost`. Trusted for : nothing.
- P8 Fournisseur en amont : paquets PyPI, actions GitHub, image Raspberry Pi OS. Controls : le code installé ou
  exécuté pendant le build. Trusted for : le code qu'il publie, dans les versions autorisées.

## Assets
- A1 IBAN et référence de paiement des factures : un attaquant qui les remplace détourne les paiements des clients.
- A2 Comptabilité et justificatifs : revenus, clients, adresses. À conserver 10 ans, donc aussi à ne pas perdre.
- A3 Identifiants (`auth.db`) : hachages de mots de passe, secrets TOTP, codes de secours, sessions, passkeys.
- A4 Journaux de connexion : adresses IP et appareils, données personnelles (nLPD), et preuve en cas d'incident.
- A5 Disponibilité du service pour tous les comptes.
- A6 Sauvegardes : dernier recours si le serveur est perdu ou chiffré par un attaquant.
- A7 Secrets du serveur : `secret.key`, mot de passe SMTP, accès rclone à kDrive.

## Wanted
- W1 Détourner un paiement : changer l'IBAN, le titulaire, la référence ou les consignes de paiement d'une facture sans
  confirmation du titulaire. Where: S3, S4. Why: perte d'argent directe, difficile à remarquer (assumed).
- W2 Lire ou modifier les données d'un autre compte. Where: S4, S5. Why: données financières de tiers (assumed).
- W3 Entrer dans un compte, garder un accès après déconnexion, blocage ou changement de mot de passe, ou contourner le
  second facteur. Where: S1, S2, S3, S6. Why: ouvre l'accès à A1 et A2 (assumed).
- W4 Arrêter le service pour tous avec un seul compte ou sans compte. Where: S1, S4, S5. Why: un seul worker
  sert tout le monde (assumed).
- W5 Perdre ou falsifier la comptabilité ou ses sauvegardes sans que personne ne le remarque. Where: S4, S8.
  Why: obligation de conservation de 10 ans (assumed).
- W6 Exécuter du code sur le serveur ou lire ses secrets. Where: S5, S8, S9. Why: compromet tous les comptes (assumed).
- W7 Lire la comptabilité du mode local depuis une page web. Where: S7. Why: ce mode n'a pas de mot de passe (assumed).

## Not wanted
- N1 Accès aux profils du mode local par quelqu'un qui utilise déjà la session de l'ordinateur.
  Reason: l'ordinateur (session, chiffrement du disque) protège les données. Source: `app.py` `profile_new`.

## Validation
- V1 Un constat nomme la requête, le principal qui l'envoie et le chemin jusqu'à l'opération (assumed).
- V2 Un constat sur une session volée (P3) dit ce qu'il apporte de plus que lire et modifier les données ordinaires du
  compte, ce que permet toute session ouverte (assumed).
- V3 Un déni de service compte s'il touche les autres comptes avec quelques requêtes, pas s'il demande un flux continu (assumed).
- V4 Vérifier avec des comptes fictifs et un `ZIKOS_HOME` temporaire, jamais avec `data/` ni l'instance en ligne :
  `python tests/test_securite.py`.

## Surfaces
### S1 Connexion et sessions
- paths: `security.py`, `templates/login.html`, `templates/admin_login.html`
- reached by: P1, P3, P4
- input: identifiants, code, paramètre `next`, cookie, adresse IP transmise par le proxy, User-Agent
- invariants:
  - I1 Tout endpoint absent de `PUBLIC` exige une session valable du bon rôle. Enforced: `security.py` `guard`.
  - I2 Une session n'est valable que si le hash de son jeton est dans la table `sessions`, le compte actif et les
    délais d'inactivité et de durée respectés. Enforced: `security.py` `current_session`.
  - I3 Toute requête qui modifie porte le jeton CSRF de la session. Enforced: `security.py` `guard`.
  - I4 Mot de passe et second facteur sont tous deux exigés, et l'échec ne dit pas lequel est faux.
    Enforced: `security.py` `password_login`.
  - I5 Un code TOTP ou de secours ne sert qu'une fois, même avec deux requêtes simultanées.
    Enforced: `security.py` `check_second_factor`.
  - I6 Les échecs sont limités par adresse et par compte, sans bloquer tout le site. Enforced: `security.py` `throttled`.
  - I44 Ouvrir une session, après mot de passe ou passkey, relit l'état du compte une fois le verrou d'écriture pris.
    Enforced: `security.py` `password_login`, `passkeys.py` `_verify`.
  - I45 Le journal ne reçoit une valeur du visiteur qu'échappée et tronquée. Enforced: `security.py` `guard`, `handle`, `passkeys.py`.
  - I39 La redirection après connexion reste sur le site. Enforced: `security.py` `safe_next`.
- sinks: ouverture de session, redirection après connexion, écriture du journal

### S2 Invitations et liens de réinitialisation
- paths: `account.py`, `admin.py`, `templates/invite.html`, `templates/reset.html`
- reached by: P1, P2
- input: jeton de l'URL, nom, mot de passe, e-mail, code
- invariants:
  - I7 Seul le hash du jeton est stocké. Il expire et sert une fois. Enforced: `app.py` `create_account`, `account.py` `reset_password`.
  - I8 Un lien de réinitialisation ne suffit pas : le second facteur du compte est exigé. Enforced: `account.py` `reset_password`.
    Si le compte a une passkey, seul un code de secours est accepté, et la réinitialisation supprime les passkeys.
  - I46 La clé 2FA d'une inscription en cours ne s'affiche et ne se valide que dans le navigateur qui l'a commencée.
    Recommencer ailleurs remplace le mot de passe et la clé. Enforced: `app.py` `invite`.
  - I9 L'adresse des liens ne vient jamais de l'en-tête Host en production. Enforced: `security.py` `site_url`.
  - I10 Un nouveau compte ne reprend jamais le dossier de données d'un autre. Enforced: `app.py` `create_account`.
- sinks: création de compte, changement de mot de passe, envoi d'e-mail

### S3 Changements sensibles et passkeys
- paths: `passkeys.py`, `account.py`, `static/passkeys.js`, `templates/confirm.html`, `templates/_confirm.html`, `templates/password.html`
- reached by: P3, P4
- input: réponse WebAuthn, code, valeurs à changer
- invariants:
  - I11 Changer un champ de `SENSITIVE`, l'e-mail d'alerte, le mot de passe ou une passkey exige `passkeys.confirm`.
    Enforced: `app.py` `settings_page`, `account.py` `account_email` et `account_password`, `passkeys.py`.
  - I12 Si le compte a une passkey, le code TOTP est refusé pour confirmer. Enforced: `passkeys.py` `confirm`.
  - I13 Le défi de confirmation est gardé côté serveur, lié à la session, et sert une fois. Enforced: `passkeys.py` `confirm`.
  - I14 Une réponse de passkey est vérifiée avec le domaine, l'origine, la vérification de l'utilisateur et, pour une
    confirmation, l'appartenance au compte. Enforced: `passkeys.py` `_verify`.
  - I15 Changer le mot de passe, supprimer une passkey ou fermer les autres sessions change aussi le jeton de la session
    en cours : une copie de son cookie ne sert plus. Enforced: `security.py` `renew_session`.
  - I47 L'ajout d'une passkey est gardé côté serveur, sert une fois et exige une session encore ouverte à l'enregistrement.
    Enforced: `passkeys.py` `passkey_register_verify`.
  - I48 Une confirmation n'est acceptée que pour les changements affichés. Enforced: `passkeys.py` `confirm`, `confirm_page`.
  - I16 Un changement sensible est journalisé et signalé par e-mail, aussi à l'ancienne adresse si l'adresse change.
    Enforced: `app.py` `alert_changes`, `account.py` `account_email`.
- sinks: réglages de paiement, identifiants, passkeys

### S4 Comptabilité
- paths: `app.py`, `pdfdoc.py`, `reportpdf.py`, `i18n.py`, `templates/**`, `static/app.js`
- reached by: P3, P4
- input: tous les champs des formulaires, paramètres d'URL (dont `year`), textes repris sur les factures
- invariants:
  - I17 La base ouverte dépend seulement de l'identifiant de la session, jamais d'une valeur de la requête.
    Enforced: `app.py` `db`, `user_dir`.
  - I18 Une facture émise garde l'IBAN, le titulaire, la référence et la formule de politesse de son émission. Enforced: `app.py` `freeze_payee`, `doc_settings`.
  - I40 En ligne, le contenu d'une facture émise ne change qu'avec `passkeys.confirm`, et une facture payée ne change pas.
    Aucune action ne la ramène à l'état de brouillon ni ne contourne l'émission. Enforced: `app.py` `doc_edit`, `doc_action`.
  - I41 Émettre une facture dont un texte contient un autre IBAN que celui des Réglages exige `passkeys.confirm`.
    Pareil pour l'adresse d'un client déjà facturé. D'autres consignes de paiement (numéro TWINT, lien) ne sont pas
    détectées. Enforced: `app.py` `doc_action`, `client_edit`, `other_iban`.
  - I49 En ligne, supprimer une facture émise ou en importer exige `passkeys.confirm` et envoie une alerte ; une facture
    payée ne s'annule pas. Enforced: `app.py` `doc_action`, `import_clubdesk`.
  - I50 Les écritures d'un même compte passent l'une après l'autre. Enforced: `app.py` `db`.
  - I51 Dates, montants et longueurs sont bornés, l'import aussi, et un compte ne prépare qu'un PDF ou une archive à la fois.
    Enforced: `app.py` `iso_day`, `money`, `short`, `one_at_a_time`, `import_clubdesk.py` `MAX_ROWS`.
  - I42 Une facture émise garde le nom et l'adresse du client de son émission ; seuls les champs vides d'une adresse incomplète
    peuvent encore être complétés, sauf le contact. Enforced: `app.py` `freeze_client`, `load_doc`.
  - I19 Les valeurs passent en paramètres SQL. Seuls des noms fixés dans le code entrent dans le texte des requêtes.
    Enforced: `app.py` (toutes les requêtes `execute`).
  - I20 Les gabarits échappent les saisies ; `Markup` ne sert qu'aux QR codes générés. Enforced: `app.py` `qr_svg`, `invite`.
  - I21 La CSP interdit les scripts en ligne et externes. Enforced: `security.py` `headers`.
  - I38 Les pages qui calculent un exercice refusent une année hors de 2000 à 2100. Enforced: `app.py` `index`, `report`, `report_pdf`, `export_year`.
  - I55 Supprimer son compte exige `passkeys.confirm` et envoie un message ; les données restent récupérables 30 jours.
    Enforced: `app.py` `account_delete`, `delete_account`.
  - I56 L'archive de toutes ses données ne contient ni hachage, ni clé 2FA, ni code de secours, ni jeton. Enforced: `app.py` `ACCOUNT_EXPORT`.
- sinks: SQL, HTML, PDF, QR-facture, archive ZIP

### S5 Fichiers envoyés
- paths: `security.py`, `import_clubdesk.py`, `app.py`
- reached by: P3, P4
- input: justificatifs (PDF, JPG, PNG, WEBP), export CSV ClubDesk
- invariants:
  - I22 Une requête fait 10 Mo au plus. Enforced: `security.py` `MAX_UPLOAD`.
  - I23 L'extension vient du contenu réel, jamais du nom envoyé. Enforced: `security.py` `save_receipt`, `_sniff`.
  - I24 Un justificatif est écrit et lu seulement dans le dossier du compte, sans écrasement.
    Enforced: `security.py` `save_receipt`, `app.py` `receipt`, `export_year`.
  - I57 Seul un fichier du dossier du compte peut être effacé avec sa pièce. Enforced: `app.py` `drop_receipt`.
  - I52 Un compte garde au plus 1 Go de justificatifs. Enforced: `security.py` `save_receipt`.
- sinks: système de fichiers, réponse servie au navigateur

### S6 Espace administrateur et ligne de commande
- paths: `admin.py`, `manage.py`, `templates/admin*.html`
- reached by: P5, P6 ; pages de connexion : P1
- input: actions sur les comptes, e-mail d'invitation
- invariants:
  - I25 Les endpoints `admin*` exigent une session de rôle `admin`, distincte de celle d'un utilisateur.
    Enforced: `security.py` `guard`, `current_session`.
  - I26 Un compte administrateur ne se crée et ne se modifie qu'en ligne de commande. Enforced: `manage.py` `add_admin`, `admin.py` `get_user`.
  - I27 Bloquer un compte ferme ses sessions et refuse toute nouvelle connexion, passkey comprise.
    Enforced: `admin.py` `admin_user_action`, `security.py` `password_login`, `passkeys.py` `passkey_login_verify`.
  - I54 En maintenance, seuls `/admin` et les fichiers statiques répondent ; seul un administrateur ou l'exploitant change cet état.
    Enforced: `security.py` `guard`, `set_maintenance`, `admin.py` `admin_maintenance`.
  - I28 `/admin` n'affiche ni facture, ni client, ni IBAN. Enforced: `admin.py` `admin_home`, `admin_user`.
- sinks: sessions, droits d'accès, envoi d'e-mail

### S7 Mode local
- paths: `zikos.py`, `build.py`, `templates/profiles.html`
- reached by: P7
- input: requêtes du navigateur vers `localhost`
- invariants:
  - I29 Le serveur écoute sur `127.0.0.1` et refuse tout autre nom d'hôte (« DNS rebinding »). Enforced: `zikos.py` `local_only`.
  - I30 Le mode local ne peut pas être actif avec `ZIKOS_PROD=1`. Enforced: `security.py` `LOCAL`.
- sinks: ouverture d'un profil sans mot de passe

### S8 Serveur et sauvegardes
- paths: `deploy/**`, `mailer.py`
- reached by: P1 (réseau), P6 ; fichiers de l'app lus par la sauvegarde qui tourne en root
- input: configuration, contenu de `/var/lib/zikos`
- invariants:
  - I31 gunicorn n'écoute que sur la boucle locale. Enforced: `deploy/setup.sh` `ExecStart`.
  - I32 Le service tourne sans privilège et n'écrit que dans son dossier de données. Enforced: `deploy/setup.sh` `zikos.service`.
  - I33 SSH refuse les mots de passe et root. Enforced: `deploy/setup.sh` `00-hardening.conf`.
  - I34 La sauvegarde est chiffrée avec une clé publique ; la clé privée n'est pas sur le serveur. Enforced: `deploy/zikos-backup` `age`.
  - I37 Les anciennes sauvegardes ne sont effacées qu'après une sauvegarde du jour réussie, et tout échec est signalé.
    Enforced: `deploy/zikos-backup` `set -euo pipefail`, `finish`.
  - I58 Journaux, invitations et comptes supprimés sont effacés à la fin de leur durée de conservation. Enforced: `security.py` `purge`.
  - I35 Le SMTP est toujours chiffré avec un certificat vérifié. Enforced: `mailer.py` `send`.
  - I43 Sans Cloudflare, nginx remplace les en-têtes `X-Forwarded-*` du visiteur, ne répond qu'au nom de domaine
    et refuse `/admin`. Enforced: `deploy/https.sh`.
- sinks: commandes root, kDrive, réseau

### S9 Dépendances et publication
- paths: `.github/workflows/build.yml`, `requirements.txt`, `requirements-build.txt`
- reached by: P8
- input: versions résolues à l'installation, actions GitHub, tag `v*`
- invariants:
  - I36 Une version n'est publiée que depuis un tag `v*`. Enforced: `.github/workflows/build.yml` `on.push.tags`.
  - I53 Les actions GitHub sont fixées par leur hash, et la compilation n'a pas de droit d'écriture sur le dépôt.
    Enforced: `.github/workflows/build.yml` `permissions`.
- sinks: exécutables téléchargés par les utilisateurs, code exécuté sur le serveur

## Global invariants
- G1 Aucune donnée comptable, clé, base ou justificatif n'entre dans le dépôt, qui est public. Enforced: `.gitignore`.
- G2 L'app ne dépend pas de Cloudflare Access pour authentifier. Enforced: `security.py` `guard`.
- G3 Une erreur ne montre jamais de détail interne à l'utilisateur. Enforced: `security.py` `handle`.
