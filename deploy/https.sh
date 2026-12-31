#!/usr/bin/env bash
# Accès direct en HTTPS, sans Cloudflare : nginx devant l'app, certificat Let's Encrypt renouvelé automatiquement.
# À lancer SUR un VPS déjà installé avec setup.sh --vps, en root, quand le domaine pointe déjà vers lui :
#   sudo bash /opt/zikos/deploy/https.sh ton-domaine.ch
# Ouvre les ports 80 et 443. Pour revenir en arrière : systemctl disable --now nginx ; ufw delete allow 80,443/tcp
set -euo pipefail
DOMAIN=${1:-}
[[ $DOMAIN =~ ^[a-z0-9.-]+\.[a-z]+$ ]] || { echo "usage : https.sh ton-domaine.ch"; exit 1; }
[[ $EUID -eq 0 && -f /etc/systemd/system/zikos.service ]] || { echo "root + setup.sh déjà lancé requis"; exit 1; }
# Les liens et les passkeys viennent de ZIKOS_URL. Un autre nombre de proxys fausserait l'adresse IP des visiteurs,
# donc les limites de connexion.
grep -q "ZIKOS_PROXIES=1 ZIKOS_URL=https://$DOMAIN\$" /etc/systemd/system/zikos.service || { echo "zikos.service n'est pas réglé pour https://$DOMAIN avec ZIKOS_PROXIES=1"; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update && apt-get -y install nginx certbot
rm -f /etc/nginx/sites-enabled/default
install -d /var/www/acme

SITE=/etc/nginx/conf.d/zikos.conf
CERT=/etc/letsencrypt/live/$DOMAIN
http() { cat <<N
# Écrit par deploy/https.sh
# Pas de journal d'accès : les liens d'invitation contiennent leur jeton. Les connexions sont journalisées par l'app.
access_log off;
limit_req_zone \$binary_remote_addr zone=zikos_req:10m rate=10r/s;
limit_conn_zone \$binary_remote_addr zone=zikos_conn:10m;

# IPv4 seulement : en IPv6, un attaquant change d'adresse à volonté et échappe aux limites par adresse
server {
  listen 80 default_server;
  server_tokens off;  # ici et pas plus haut : déjà dans le nginx.conf de Debian 13, un doublon serait refusé
  server_name _;
  location /.well-known/acme-challenge/ { root /var/www/acme; }
  location / { return 301 https://$DOMAIN\$request_uri; }
}
N
}
https() { cat <<N

# Autre nom de domaine, ou adresse IP seule : pas de réponse
server {
  listen 443 ssl default_server;
  server_name _;
  ssl_reject_handshake on;
}

server {
  listen 443 ssl;
  server_name $DOMAIN;
  server_tokens off;
  ssl_certificate $CERT/fullchain.pem;
  ssl_certificate_key $CERT/privkey.pem;
  ssl_protocols TLSv1.2 TLSv1.3;
  ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;
  ssl_prefer_server_ciphers off;
  ssl_session_cache shared:zikos_ssl:10m;
  ssl_session_tickets off;

  # L'app n'a que 4 fils d'exécution : nginx reçoit la requête en entier avant de la lui passer
  client_max_body_size 11m;  # l'app refuse elle-même au-delà de 10 Mo
  client_header_timeout 15s;
  client_body_timeout 15s;
  limit_conn zikos_conn 20;
  limit_req zone=zikos_req burst=40 nodelay;
  limit_req_status 429;
  limit_conn_status 429;
  limit_req_log_level info;
  limit_conn_log_level info;

  # Espace administrateur : seulement par un tunnel SSH vers le port 8000 (deploy/README.md, étape 7)
  location ^~ /admin { return 404; }

  # App arrêtée : même page que le mode maintenance
  error_page 502 =503 /maintenance.html;
  location = /maintenance.html {
    internal;
    root /opt/zikos/static;
    add_header Cache-Control no-store always;
  }

  location / {
    proxy_pass http://127.0.0.1:8000;
    # Remplacés, jamais complétés : le visiteur ne peut pas les falsifier
    proxy_set_header Host $DOMAIN;
    proxy_set_header X-Forwarded-Host $DOMAIN;
    proxy_set_header X-Forwarded-For \$remote_addr;
    proxy_set_header X-Forwarded-Proto https;
  }
}
N
}

if [[ ! -s $CERT/fullchain.pem ]]; then
  http > $SITE
  nginx -t  # seul sur sa ligne : dans « a && b », un échec n'arrêterait pas le script
  systemctl enable nginx
  systemctl restart nginx
fi
ufw allow 80,443/tcp
[[ -s $CERT/fullchain.pem ]] || certbot certonly --non-interactive --agree-tos --register-unsafely-without-email \
  --webroot -w /var/www/acme -d "$DOMAIN" \
  || { echo "Pas de certificat : $DOMAIN doit pointer vers ce serveur, et le port 80 être ouvert aussi dans le pare-feu de l'hébergeur."; exit 1; }
install -d /etc/letsencrypt/renewal-hooks/deploy
printf '#!/bin/sh\nsystemctl reload nginx\n' > /etc/letsencrypt/renewal-hooks/deploy/nginx
chmod 755 /etc/letsencrypt/renewal-hooks/deploy/nginx
{ http; https; } > $SITE
nginx -t
systemctl enable nginx
systemctl reload-or-restart nginx
echo "Fait : https://$DOMAIN. Vérifie le renouvellement avec : sudo certbot renew --dry-run"
