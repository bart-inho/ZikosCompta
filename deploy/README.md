# Héberger ZikosCompta (Raspberry Pi ou VPS)

Deux façons de rendre l'app accessible : Cloudflare Tunnel et Access (aucun port web ouvert, à préférer chez soi), ou
directement en HTTPS sur un VPS (étape 5 bis).

Il te faut : un Raspberry Pi ou un VPS sous Debian, un nom de domaine (géré chez Cloudflare, gratuit, pour le tunnel) et une clé SSH.

1. **Système** : Raspberry Pi OS Lite avec SSH par clé. Depuis un Mac, `deploy/flash.sh /dev/diskN` écrit la carte SD
   (Pi 32 bits, utilisateur `zikos`, puis `ssh zikos@zikos.local`). Sinon, Raspberry Pi Imager avec ta clé SSH.
   Sur un VPS : Debian, avec ta clé SSH donnée à la commande.
2. **Code**, sur le serveur :
   `sudo apt-get update && sudo apt-get -y install git && sudo install -d -o $USER -g $USER /opt/zikos && git clone https://github.com/bart-inho/ZikosCompta.git /opt/zikos`
3. **Installation** : `sudo bash /opt/zikos/deploy/setup.sh ton-domaine.ch`, **avec `--vps` à la fin sur un VPS**
   (pare-feu, SSH par clé uniquement, mises à jour automatiques, utilisateur de service, service systemd, sauvegarde quotidienne).
   Le domaine sert aux liens d'invitation et aux passkeys.
   Sans `--vps`, SSH n'est ouvert qu'au réseau local et à Tailscale (le script refuse de continuer si tu es connecté depuis
   Internet). Avec `--vps`, SSH reste ouvert à Internet, par clé uniquement et avec un nombre de connexions limité, et le
   serveur redémarre seul à 4 h quand une mise à jour l'exige. Le port de l'app n'est ouvert dans aucun des deux cas.
   Avant de fermer ta session, vérifie dans un second terminal que tu peux te reconnecter.
4. **Démarrer** : `sudo systemctl enable --now zikos`
5. **Cloudflare Tunnel** : installe le paquet `cloudflared`, puis `sudo cloudflared service install <TOKEN>`.
   Route `ton-domaine.ch` → `http://localhost:8000`, puis une application Access avec une politique par e-mail.
   Un compte de l'app ne sert à rien sans une adresse autorisée dans Access, et inversement.
   **5 bis. Sans Cloudflare, sur un VPS** : fais pointer le domaine vers le VPS (enregistrement A seulement, pas de AAAA),
   ouvre les ports 80 et 443 dans le pare-feu de l'hébergeur, puis `sudo bash /opt/zikos/deploy/https.sh ton-domaine.ch`.
   Le script installe nginx et un certificat Let's Encrypt. La page de connexion devient visible de tout
   Internet : la seule barrière est alors celle de l'app (mot de passe + 2FA ou passkey, limites de tentatives). `/admin`
   reste fermé au public (étape 7). Ne fais
   passer le domaine par aucun autre proxy, l'app ne verrait plus la vraie adresse des visiteurs.
6. **Comptes** (chacun a sa base et ses justificatifs dans `/var/lib/zikos/data/users/<id>/`) :

   ```bash
   cd /opt/zikos && sudo -u zikosapp env ZIKOS_HOME=/var/lib/zikos venv/bin/python manage.py add
   ```

   Aussi : `invite` (lien d'inscription à usage unique ; ajoute `ZIKOS_URL=https://ton-domaine.ch` après `env`), `list`, `reset <nom>`, `delete <nom>`.
7. **Espace admin** (`https://ton-domaine.ch/admin`) : crée un compte administrateur, séparé de ton compte de compta.

   ```bash
   cd /opt/zikos && sudo -u zikosapp env ZIKOS_HOME=/var/lib/zikos venv/bin/python manage.py admin <nom>
   ```

   Installé avec `https.sh`, `/admin` répond 404 en public. Ouvre un tunnel SSH depuis ton ordinateur,
   `ssh -N -L 8000:127.0.0.1:8000 <utilisateur>@<serveur>`, puis `http://localhost:8000/admin` dans Chrome ou Firefox
   (Safari refuse le cookie sécurisé hors HTTPS).

   Il liste les comptes, les sessions et les connexions (90 jours), invite, déconnecte, bloque et demande un nouveau
   mot de passe. Il ne montre aucune donnée comptable.
   **Maintenance** : le bouton « Mettre en maintenance » de `/admin` ferme le site aux utilisateurs, qui voient une page dédiée
   (code 503). Leurs données ne sont plus ni lues ni modifiées, `/admin` reste ouvert, et l'état survit à un redémarrage. Même chose en SSH
   (`off` pour rouvrir) :

   ```bash
   cd /opt/zikos && sudo -u zikosapp env ZIKOS_HOME=/var/lib/zikos venv/bin/python manage.py maintenance on
   ```

   Si l'app est arrêtée, nginx (étape 5 bis) affiche la même page. Avec Cloudflare Tunnel, c'est une erreur Cloudflare qui
   s'affiche : garde donc l'app démarrée, en maintenance.
8. **E-mails** (alertes de sécurité, invitations) : crée `/etc/zikos.env`, puis `sudo chmod 600 /etc/zikos.env`.

   ```
   ZIKOS_SMTP_HOST=mail.infomaniak.com
   ZIKOS_SMTP_PORT=465
   ZIKOS_SMTP_USER=noreply@ton-domaine.ch
   ZIKOS_SMTP_PASSWORD=...
   ZIKOS_ALERT_EMAIL=toi@exemple.ch
   ```

   Test : `sudo bash -c 'set -a; . /etc/zikos.env; set +a; cd /opt/zikos && ZIKOS_HOME=/var/lib/zikos setpriv --reuid=zikosapp --regid=zikosapp --clear-groups venv/bin/python manage.py test-mail toi@exemple.ch'`,
   puis `sudo systemctl restart zikos`. Sans ce fichier, l'app marche mais n'envoie aucune alerte.
   `ZIKOS_ALERT_EMAIL` reçoit un message quand la sauvegarde échoue (sans cette ligne : l'adresse `ZIKOS_SMTP_USER`).
9. **Sauvegarde** : sur ton ordinateur, `age-keygen -pq=false -o ~/zikos.age.key` (la clé privée reste hors du Pi),
   puis copie la ligne `public key` dans `/etc/zikos-backup.pub` sur le Pi. Test : `sudo /etc/cron.daily/zikos-backup`.
   Copie hors du Pi (facultatif) : un remote rclone nommé `kdrive` (`sudo rclone config`, WebDAV ou autre). kDrive garde alors 30 jours de sauvegardes, le Pi seulement 3 (30 sans kDrive).

10. **Données personnelles** : tu héberges la compta d'autres personnes, et les données de leurs clients. Ajoute à `/etc/zikos.env`
   ce que la page publique `/confidentialite` doit dire (obligation d'informer, art. 19 LPD), puis redémarre `zikos` :

   ```
   ZIKOS_OPERATOR="Prénom Nom, adresse postale"
   ZIKOS_CONTACT=toi@exemple.ch
   ZIKOS_HOSTING="Infomaniak Network SA, Genève (Suisse) : serveur, e-mails et sauvegardes"
   ```

   - **Conditions** : `templates/_terms.html` sert de contrat de sous-traitance (art. 9 LPD). Relis-le, c'est toi qu'il engage. Chaque
     compte l'accepte à l'inscription, ou à sa prochaine visite. Après un changement de fond, augmente `TERMS` dans `security.py`.
   - **Durées** : l'app efface seule les journaux (90 jours), les invitations et les comptes supprimés (30 jours). kDrive garde aussi
     les sauvegardes effacées dans sa corbeille, jusqu'à un an selon l'offre : règle-la sur 30 jours (Paramètres de la corbeille),
     sinon la durée de 60 jours annoncée est fausse.
   - **Demande d'une personne** : réponds dans les 30 jours. Tout est dans Réglages → Mes données. Si elle n'a plus accès à son compte,
     vérifie d'abord son identité, puis `manage.py reset` ou `manage.py delete`. Si elle figure dans la compta d'un utilisateur, transmets-lui la demande.
   - **Compte supprimé par erreur** : ses fichiers sont 30 jours dans `/var/lib/zikos/data/deleted/`.
   - **Restauration** : une sauvegarde contient les comptes supprimés depuis. Supprime-les de nouveau.
   - **Fuite ou perte de données** : préviens vite les utilisateurs touchés (ce sont eux les responsables des données de leurs
     clients). Si le risque est élevé pour les personnes, annonce-la aussi au PFPDT dès que possible (art. 24 LPD, formulaire sur edoeb.admin.ch).
   - **Ancien serveur** : après un déménagement, efface sa copie des données dès que le nouveau marche et que ses sauvegardes sont vérifiées.

**Déménager vers un autre serveur** : fais les étapes 1 à 3 sur le nouveau, sans démarrer `zikos`. Les deux serveurs ne
doivent jamais écrire en même temps, ni envoyer leurs sauvegardes dans le même dossier kDrive (même nom de fichier, la
dernière écrase l'autre).

1. Sur l'ancien : mode maintenance (étape 7), une dernière sauvegarde (`sudo /etc/cron.daily/zikos-backup`), puis
   `sudo systemctl stop zikos && sudo mv /etc/cron.daily/zikos-backup /root/`.
2. Copie `/var/lib/zikos` en entier. Une sauvegarde ne suffit pas, elle ne contient pas `secret.key`. Copie aussi
   `/etc/zikos.env` et `/etc/zikos-backup.pub`, et refais le remote rclone `kdrive`. Le dossier de données doit appartenir à
   `zikosapp`, et `/etc/zikos.env` à root en mode 600. Ensuite, relance l'ancien (`sudo systemctl start zikos`) : il ne montre
   plus que la page de maintenance. Ne le rouvre pas.
3. Démarre `zikos` sur le nouveau. La copie est elle aussi en maintenance : `manage.py maintenance off` l'ouvre. Vérifie-le par un tunnel SSH, puis fais pointer la route du tunnel (ou le DNS, étape 5 bis) vers lui. Garde le même domaine, les
   passkeys y sont liées.

Retour en arrière : même chose dans l'autre sens, en rouvrant l'ancien. Dès qu'une saisie est faite sur le nouveau, il faut aussi recopier les données.

**Mise à jour** :

```bash
git -C /opt/zikos pull && sudo /opt/zikos/venv/bin/pip install -q -U --upgrade-strategy eager -r /opt/zikos/requirements.txt 'gunicorn>=22' && sudo install -m 755 /opt/zikos/deploy/zikos-backup /etc/cron.daily/zikos-backup && sudo systemctl restart zikos
```

Installation faite avant l'espace admin : ajoute la ligne `EnvironmentFile=-/etc/zikos.env` sous `Environment=` dans
`/etc/systemd/system/zikos.service`, puis `sudo systemctl daemon-reload`. À la première mise à jour, chacun doit se
reconnecter une fois et saisir son e-mail d'alerte dans Réglages.

Installation faite avant l'argument de domaine : ajoute `ZIKOS_URL=https://ton-domaine.ch` à la ligne `Environment=`
de `/etc/systemd/system/zikos.service`, puis `sudo systemctl daemon-reload && sudo systemctl restart zikos`.

Ancienne version mono-compte (`data/zikos.db` + `justificatifs/`) : migrée automatiquement au démarrage
vers le premier compte (`data/users/<id>/`), les identifiants vers `data/auth.db`.
