#!/usr/bin/env bash
# Écrit Raspberry Pi OS Lite (32 bits, Pi 2) sur une carte SD, avec SSH par clé uniquement.
# Usage : deploy/flash.sh /dev/diskN [clé_publique]     (diskutil list pour trouver N)
set -euo pipefail
DISK=${1:?usage: flash.sh /dev/diskN [clé.pub]}
KEY=${2:-$HOME/.ssh/id_ed25519.pub}
HOSTNAME_PI=zikos
USER_PI=zikos
[[ $DISK =~ ^/dev/disk[0-9]+$ ]] || { echo "Disque invalide"; exit 1; }
[[ -f $KEY ]] || { echo "Clé publique introuvable : $KEY"; exit 1; }
diskutil info "$DISK" | grep -qE 'Device Location:\s+External' || { echo "REFUS : $DISK n'est pas un disque externe"; exit 1; }
diskutil info "$DISK" | grep -E 'Device / Media Name|Disk Size'
read -rp "Tout sera EFFACÉ sur $DISK. Retape $DISK pour confirmer : " ok
[[ $ok == "$DISK" ]] || { echo "Annulé"; exit 1; }

W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
URL=https://downloads.raspberrypi.com/raspios_lite_armhf_latest
FINAL=$(curl -sIL -o /dev/null -w '%{url_effective}' "$URL")
echo "Image : $FINAL"
curl -fL --progress-bar -o "$W/os.img.xz" "$FINAL"
HASH=$(curl -fsSL "$FINAL.sha256" | cut -d' ' -f1)
echo "$HASH  $W/os.img.xz" | shasum -a 256 -c - || { echo "SHA256 INVALIDE, abandon"; exit 1; }

diskutil unmountDisk "$DISK"
xz -dc "$W/os.img.xz" | sudo dd of="${DISK/disk/rdisk}" bs=4m
sync; sleep 3
diskutil mount "${DISK}s1" >/dev/null
BOOT=$(diskutil info "${DISK}s1" | sed -n 's/.*Mount Point: *//p')
[[ -d $BOOT ]] || { echo "Partition boot non montée"; exit 1; }
# Trixie configure le premier démarrage via cloud-init ; on vérifie que c'est bien le cas
[[ -f $BOOT/user-data ]] || { echo "Pas de user-data dans l'image : format de premier démarrage changé, configure à la main"; exit 1; }

cat > "$BOOT/user-data" <<YAML
#cloud-config
hostname: $HOSTNAME_PI
manage_etc_hosts: true
timezone: Europe/Zurich
enable_ssh: true
ssh_pwauth: false
users:
  - name: $USER_PI
    groups: [sudo]
    shell: /bin/bash
    lock_passwd: true
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $(cat "$KEY")
YAML
diskutil unmountDisk "$DISK" && diskutil eject "$DISK"
echo "OK. Insère la carte, branche l'Ethernet puis l'alimentation, attends ~3 min, puis : ssh $USER_PI@$HOSTNAME_PI.local"
