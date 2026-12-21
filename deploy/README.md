# Héberger ZikosCompta (Raspberry Pi + Cloudflare Tunnel et Access, aucun port ouvert)

Il te faut : un Raspberry Pi (ou tout Debian), un nom de domaine géré chez Cloudflare (gratuit) et une clé SSH.

1. **Système** : Raspberry Pi OS Lite avec SSH par clé. Depuis un Mac, `deploy/flash.sh /dev/diskN` écrit la carte SD
   (Pi 32 bits, utilisateur `zikos`, puis `ssh zikos@zikos.local`). Sinon, Raspberry Pi Imager avec ta clé SSH.
2. **Code**, sur le Pi :
   `sudo install -d -o $USER -g $USER /opt/zikos && git clone https://github.com/bart-inho/ZikosCompta.git /opt/zikos`
3. **Installation** : `sudo bash /opt/zikos/deploy/setup.sh ton-domaine.ch`
   (pare-feu, SSH par clé uniquement, mises à jour automatiques, utilisateur de service, service systemd, sauvegarde quotidienne).
   Le domaine sert aux liens d'invitation et aux passkeys.
4. **Démarrer** : `sudo systemctl enable --now zikos`
5. **Cloudflare Tunnel** : installe le paquet `cloudflared`, puis `sudo cloudflared service install <TOKEN>`.
   Route `ton-domaine.ch` → `http://localhost:8000`, puis une application Access avec une politique par e-mail.
   Un compte de l'app ne sert à rien sans une adresse autorisée dans Access, et inversement.
6. **Comptes** (chacun a sa base et ses justificatifs dans `/var/lib/zikos/data/users/<id>/`) :

   ```bash
   cd /opt/zikos && sudo -u zikosapp env ZIKOS_HOME=/var/lib/zikos venv/bin/python manage.py add
   ```

   Aussi : `invite` (lien d'inscription à usage unique), `list`, `reset <nom>`, `delete <nom>`.
7. **Sauvegarde** : sur ton ordinateur, `age-keygen -pq=false -o ~/zikos.age.key` (la clé privée reste hors du Pi),
   puis copie la ligne `public key` dans `/etc/zikos-backup.pub` sur le Pi. Test : `sudo /etc/cron.daily/zikos-backup`.
   Copie hors du Pi (facultatif) : un remote rclone nommé `kdrive` (`sudo rclone config`, WebDAV ou autre). kDrive garde alors 30 jours de sauvegardes, le Pi seulement 3 (30 sans kDrive).

**Mise à jour** :

```bash
git -C /opt/zikos pull && sudo /opt/zikos/venv/bin/pip install -q -r /opt/zikos/requirements.txt && sudo install -m 755 /opt/zikos/deploy/zikos-backup /etc/cron.daily/zikos-backup && sudo systemctl restart zikos
```

Installation faite avant l'argument de domaine : ajoute `ZIKOS_URL=https://ton-domaine.ch` à la ligne `Environment=`
de `/etc/systemd/system/zikos.service`, puis `sudo systemctl daemon-reload && sudo systemctl restart zikos`.

Ancienne version mono-compte (`data/zikos.db` + `justificatifs/`) : migrée automatiquement au démarrage
vers le premier compte (`data/users/<id>/`), les identifiants vers `data/auth.db`.
