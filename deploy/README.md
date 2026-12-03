# Déploiement Pi 2 (accès par Tailscale, aucun port ouvert)

1. Mac : `diskutil list`, insère la SD, puis `bash deploy/flash.sh /dev/diskN`
2. Pi booté : `ssh zikos@zikos.local`
3. Mac : `rsync -a --exclude data --exclude justificatifs --exclude .git --exclude __pycache__ --exclude .claude ./ zikos@zikos.local:/tmp/zikos/`
   Pi : `sudo mv /tmp/zikos /opt/zikos && sudo bash /opt/zikos/deploy/setup.sh`
4. Compte 2FA : `cd /opt/zikos && sudo -u zikosapp env ZIKOS_HOME=/var/lib/zikos venv/bin/python manage.py setup`
5. Données existantes (optionnel) : copier `data/zikos.db` et `justificatifs/` du Mac vers `/var/lib/zikos/` (pas `secret.key`), `chown -R zikosapp:zikosapp /var/lib/zikos`, puis `sudo systemctl restart zikos`
6. VPN : `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`, puis `sudo tailscale serve --bg 8000` (HTTPS activé dans la console Tailscale)
7. `sudo systemctl enable --now zikos`
8. Sauvegarde : `age-keygen -o ~/zikos.age.key` sur le Mac (garde la clé hors du Pi), mets la ligne `# public key:` dans `/etc/zikos-backup.pub` sur le Pi.
