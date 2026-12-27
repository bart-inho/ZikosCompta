#!/usr/bin/env bash
# À lancer SUR le Pi, en root, depuis le dossier de l'app copié dans /opt/zikos :
#   sudo bash /opt/zikos/deploy/setup.sh ton-domaine.ch
# Le domaine sert aux liens d'invitation et aux passkeys (sans lui : zikos-compta.ch, l'instance du projet).
set -euo pipefail
APP=/opt/zikos; DATA=/var/lib/zikos; SVC=zikosapp
DOMAIN=${1:-zikos-compta.ch}
[[ $EUID -eq 0 && -f $APP/app.py ]] || { echo "root + app dans $APP requis"; exit 1; }
# Utilisateur SSH autorisé = celui qui lance sudo ; il doit déjà avoir une clé, sinon on se verrouille dehors
ADMIN=${SUDO_USER:?lancer avec sudo depuis ton compte}
[[ -s $(getent passwd "$ADMIN" | cut -d: -f6)/.ssh/authorized_keys ]] || { echo "Pas de clé SSH pour $ADMIN : fais ssh-copy-id d'abord"; exit 1; }

apt-get update && apt-get -y full-upgrade
apt-get -y install ufw unattended-upgrades python3-venv sqlite3 age
dpkg-reconfigure -f noninteractive unattended-upgrades

# SSH : clé uniquement, pas de root
cat > /etc/ssh/sshd_config.d/99-hardening.conf <<C
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers $ADMIN
MaxAuthTries 3
C
systemctl reload ssh

# Pare-feu : rien d'ouvert sur Internet. SSH seulement depuis le LAN et Tailscale.
ufw default deny incoming; ufw default allow outgoing
for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 fe80::/10 fd00::/8; do ufw allow from $n to any port 22 proto tcp; done
# mDNS, sinon raspberrypi.local ne se résout plus
ufw allow 5353/udp
ufw allow in on tailscale0
ufw --force enable

# Utilisateur de service sans shell ; code en lecture seule, données dans $DATA
id $SVC &>/dev/null || useradd --system --home $DATA --shell /usr/sbin/nologin $SVC
install -d -m 700 -o $SVC -g $SVC $DATA
python3 -m venv $APP/venv
$APP/venv/bin/pip install -q -r $APP/requirements.txt 'gunicorn>=22'

cat > /etc/systemd/system/zikos.service <<U
[Unit]
Description=ZikosCompta
After=network-online.target
[Service]
User=$SVC
WorkingDirectory=$APP
Environment=ZIKOS_HOME=$DATA ZIKOS_PROD=1 ZIKOS_PROXIES=1 ZIKOS_URL=https://$DOMAIN
# Envoi d'e-mails (ZIKOS_SMTP_*), facultatif : lisible par root seulement, voir deploy/README.md
EnvironmentFile=-/etc/zikos.env
# 1 seul worker : la limitation de débit est en mémoire
ExecStart=$APP/venv/bin/gunicorn -w 1 --threads 4 -b 127.0.0.1:8000 app:app
Restart=always
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$DATA
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
UMask=0077
[Install]
WantedBy=multi-user.target
U

# Sauvegarde quotidienne chiffrée (age) de tous les comptes, copiée sur kDrive si le remote rclone « kdrive » existe.
# Mets ta clé PUBLIQUE age (age-keygen -pq=false) dans /etc/zikos-backup.pub
apt-get -y install rclone cron
install -m 755 $APP/deploy/zikos-backup /etc/cron.daily/zikos-backup

systemctl daemon-reload
echo "Fait. Reste : créer un compte, démarrer le service, installer cloudflared (voir deploy/README.md)."
