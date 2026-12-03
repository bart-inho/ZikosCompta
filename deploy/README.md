# Déploiement sur Raspberry Pi (Cloudflare Tunnel + Access, aucun port ouvert)

1. Ordinateur : `ssh-copy-id <admin>@raspberrypi.local` (`<admin>` = ton utilisateur sur le Pi) (clé SSH obligatoire : setup.sh coupe les mots de passe SSH)
2. Pi : clé de déploiement GitHub en lecture seule, puis
   `sudo install -d -o $USER -g $USER /opt/zikos && git clone git@github.com:bart-inho/ZikosCompta.git /opt/zikos`
3. Pi : `sudo bash /opt/zikos/deploy/setup.sh`
4. Comptes (chacun a sa base et ses justificatifs dans `/var/lib/zikos/data/users/<id>/`) :
   `cd /opt/zikos && sudo -u zikosapp env ZIKOS_HOME=/var/lib/zikos venv/bin/python manage.py add`
   (aussi : `list`, `reset <nom>`, `delete <nom>`)
5. `sudo systemctl enable --now zikos`
6. Cloudflare Tunnel (paquet `cloudflared`, `sudo cloudflared service install <TOKEN>`),
   route `<ton-domaine>` → `http://localhost:8000`, puis application Access avec une politique par e-mail.
   Un compte de l'app ne sert à rien sans une adresse autorisée dans Access, et inversement.
7. Sauvegarde : Mac `age-keygen -pq=false -o ~/zikos.age.key` (clé hors du Pi), la ligne `public key` dans
   `/etc/zikos-backup.pub` sur le Pi. Copie sur kDrive : `sudo rclone config` (WebDAV, remote nommé `kdrive`).
   Test : `sudo /etc/cron.daily/zikos-backup`

Mise à jour : `git -C /opt/zikos pull && sudo /opt/zikos/venv/bin/pip install -q -r /opt/zikos/requirements.txt && sudo install -m 755 /opt/zikos/deploy/zikos-backup /etc/cron.daily/zikos-backup && sudo systemctl restart zikos`

Passkeys et liens d'invitation : liés au domaine de `ZIKOS_URL` (défaut https://zikos-compta.ch, l'instance du projet).
Sur ton propre domaine, ajoute `Environment=ZIKOS_URL=https://ton-domaine` dans le service systemd.

Ancienne version mono-compte (`data/zikos.db` + `justificatifs/`) : migrée automatiquement au démarrage
vers le premier compte (`data/users/<id>/`), les identifiants vers `data/auth.db`.
