#!/usr/bin/env bash
# À lancer SUR le serveur, en root, depuis le dossier de l'app copié dans /opt/zikos :
#   sudo bash /opt/zikos/deploy/setup.sh ton-domaine.ch          Raspberry Pi : SSH depuis le réseau local seulement
#   sudo bash /opt/zikos/deploy/setup.sh ton-domaine.ch --vps    VPS : SSH par clé depuis Internet
# Le domaine sert aux liens d'invitation et aux passkeys (sans lui : zikos-compta.ch, l'instance du projet).
set -euo pipefail
APP=/opt/zikos; DATA=/var/lib/zikos; SVC=zikosapp
DOMAIN=${1:-zikos-compta.ch}; MODE=${2:-}
[[ $DOMAIN != -* && ( -z $MODE || $MODE == --vps ) ]] || { echo "usage : setup.sh ton-domaine.ch [--vps]"; exit 1; }
[[ $EUID -eq 0 && -f $APP/app.py ]] || { echo "root + app dans $APP requis"; exit 1; }
# Utilisateur SSH autorisé = celui qui lance sudo ; il doit déjà avoir une clé, sinon on se verrouille dehors
ADMIN=${SUDO_USER:?lancer avec sudo depuis ton compte}
[[ -s $(getent passwd "$ADMIN" | cut -d: -f6)/.ssh/authorized_keys ]] || { echo "Pas de clé SSH pour $ADMIN : fais ssh-copy-id d'abord"; exit 1; }
# Sans --vps, le pare-feu couperait une session SSH venue d'Internet, et tout accès au serveur avec
LAN='^\[?(::ffff:)?(127\.|10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.|::1\]|fe80:|f[cd])'
if [[ -z $MODE ]] && ss -Htn state established '( sport = :22 )' | awk '{print $4}' | grep -vE "$LAN" >/dev/null; then
  echo "Tu es connecté depuis Internet : relance avec --vps, sinon tu perds l'accès SSH."; exit 1
fi

export DEBIAN_FRONTEND=noninteractive  # garde les fichiers de configuration en place, sans question
apt-get update && apt-get -y full-upgrade
apt-get -y install ufw unattended-upgrades python3-venv sqlite3 age
dpkg-reconfigure -f noninteractive unattended-upgrades
# L'app date les factures et choisit l'exercice à l'heure du serveur (UTC par défaut sur un VPS)
timedatectl set-timezone Europe/Zurich

# SSH : clé uniquement, pas de root
# 00- : sshd garde la première valeur lue, 50-cloud-init.conf passerait avant un 99-
rm -f /etc/ssh/sshd_config.d/99-hardening.conf
cat > /etc/ssh/sshd_config.d/00-hardening.conf <<C
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers $ADMIN
MaxAuthTries 3
C
sshd -t
sshd -T -C user="$ADMIN",host=x,addr=203.0.113.1 | grep -x 'passwordauthentication no' >/dev/null || { echo "SSH accepte encore les mots de passe : vérifie /etc/ssh/sshd_config*"; exit 1; }
systemctl reload ssh

# Pare-feu : l'app n'est jamais ouverte sur Internet, elle passe par le tunnel Cloudflare.
ufw default deny incoming; ufw default allow outgoing
if [[ $MODE == --vps ]]; then
  ufw limit 22/tcp  # clé obligatoire, et 6 connexions par 30 s au plus par adresse
  # Exposé à Internet : redémarre la nuit quand une mise à jour du noyau l'exige
  printf 'Unattended-Upgrade::Automatic-Reboot "true";\nUnattended-Upgrade::Automatic-Reboot-Time "04:00";\n' > /etc/apt/apt.conf.d/52zikos-reboot
else  # SSH seulement depuis le LAN et Tailscale
  for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 fe80::/10 fd00::/8; do ufw allow from $n to any port 22 proto tcp; done
  # mDNS, sinon raspberrypi.local ne se résout plus
  ufw allow 5353/udp
  ufw allow in on tailscale0
fi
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
