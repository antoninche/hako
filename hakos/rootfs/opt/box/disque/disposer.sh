#!/usr/bin/env bash
# HakOS : partage du SSD au premier démarrage (décision 1 des mises à jour, P13).
#
# L'image arrive avec une table GPT (scripts/pigen/) et deux partitions : 1 démarrage (FAT, 512 Mio),
# 2 système A (ext4, juste la taille de l'image). Raspberry Pi OS agrandirait la 2 à tout le disque :
# HakOS le lui interdit (stage-box/00-systeme) et fait ici, une seule fois :
#   1 démarrage A      FAT 512 Mio      inchangée
#   2 système A        ext4 16 Gio      agrandie, système en service
#   3 démarrage B      FAT 512 Mio      créée vide (étiquette HAKOBOOTB), pour un futur système B
#   4 système B        ext4 16 Gio      créée vide (étiquette hakos-b), réservée aux mises à jour du
#                                       système entier (Debian 14), avec tryboot du Pi 5 : plus tard
#   5 données          ext4, le reste   étiquette hako-donnees, montée sur /srv/hako
# Puis les données changeantes passent sur la 5, par des montages « bind » écrits dans /etc/fstab :
# Docker (/var/lib/docker, /var/lib/containerd), l'état de HakOS (/var/lib/hakos, /var/lib/hakos-maj), les photos, les
# fichiers, les bases et les caches (/opt/box/immich/…, /opt/box/nextcloud/…). Un système B pourra
# ainsi démarrer sur les mêmes données. Restent sur le système A : /opt/box (code, .env), /etc.
#
# Ajouter ces partitions plus tard obligerait à effacer le SSD du client : c'est maintenant ou jamais.
# Chaque étape regarde l'état du disque et ne refait que ce qui manque : une coupure de courant au
# milieu se reprend au démarrage suivant. Jamais de mkfs sur une partition qui porte déjà un système
# de fichiers ; jamais rien sur un disque qui n'a pas exactement la forme attendue.
#
# Usage, en root :
#   disposer.sh                      le disque de / (service hakos-disque, au démarrage)
#   disposer.sh --essai DISQUE RACINE  essai dans la VM sur un disque en boucle (scripts/essai-disque.sh) :
#                                    DISQUE /dev/loopN, RACINE dossier où sa partition 2 est montée ;
#                                    fstab, montages et copies se font sous RACINE.
set -euo pipefail

SYSTEME=$((16 * 1024 * 1024 * 1024))       # octets d'un système (A ou B)
DEMARRAGE_MIO=512
MINIMUM=$((64 * 1024 * 1024 * 1024))       # disque plus petit : refus (la box a 1 ou 2 To)
TYPE_FAT=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7   # données de base Microsoft (FAT)
TYPE_LINUX=0FC63DAF-8483-4772-8E79-3D69D8477DE4 # système de fichiers Linux
DONNEES=/srv/hako
# dossier de la partition des données → point de montage, dans l'ordre (Docker avant ses conteneurs).
LIENS=(
	"docker:/var/lib/docker"
	"containerd:/var/lib/containerd"
	"hakos:/var/lib/hakos"
	"hakos-maj:/var/lib/hakos-maj"
	"box/immich/library:/opt/box/immich/library"
	"box/immich/postgres:/opt/box/immich/postgres"
	"box/immich/cache:/opt/box/immich/cache"
	"box/nextcloud/db:/opt/box/nextcloud/db"
	"box/nextcloud/html:/opt/box/nextcloud/html"
)
MARQUE=/etc/hakos/disque-dispose

journal() { echo "hakos-disque : $*"; }
echec() {
	echo "hakos-disque : erreur : $*" >&2
	exit 1
}

RACINE=/
DISQUE=
if [ "${1:-}" = --essai ]; then
	[ $# -eq 3 ] || echec "usage : disposer.sh --essai DISQUE RACINE"
	DISQUE=$2
	RACINE=$3
fi
racine() { printf '%s%s' "${RACINE%/}" "$1"; }

[ -e "$(racine "$MARQUE")" ] && { journal "disque déjà partagé"; exit 0; }

# --- Le disque et ses partitions ---
if [ -z "$DISQUE" ]; then
	source_racine=$(findmnt -no SOURCE /) || echec "partition de / introuvable"
	DISQUE=/dev/$(lsblk -no PKNAME "$source_racine" | head -n 1)
fi
[ -b "$DISQUE" ] || echec "$DISQUE n'est pas un disque"
nom=${DISQUE##*/}
case $nom in
	nvme* | mmcblk* | loop*) partition() { printf '%sp%s' "$DISQUE" "$1"; } ;;
	*) partition() { printf '%s%s' "$DISQUE" "$1"; } ;;
esac
[ "$(blkid -p -s PTTYPE -o value "$DISQUE" 2>/dev/null)" = gpt ] ||
	echec "$DISQUE n'a pas de table GPT : image trop ancienne, rien n'est touché"
taille_disque=$(blockdev --getsize64 "$DISQUE")
[ "$taille_disque" -ge "$MINIMUM" ] || echec "disque trop petit ($((taille_disque / 1024 ** 3)) Gio)"
secteur=$(blockdev --getss "$DISQUE")

nombre_partitions() { sfdisk -d "$DISQUE" 2>/dev/null | grep -c '^/dev/' || true; }
taille_partition() { blockdev --getsize64 "$(partition "$1")"; }
monte() { findmnt -rno TARGET "$(partition "$1")" 2>/dev/null | head -n 1; }
noyau_a_jour() {
	# Le noyau apprend la nouvelle table sans relire tout le disque (/ y est monté) : partx (BLKPG).
	partx -u "$DISQUE" 2>/dev/null || true
	partx -a "$DISQUE" 2>/dev/null || true
	udevadm settle 2>/dev/null || true
}

n=$(nombre_partitions)
case $n in
	2 | 3 | 4 | 5) ;;
	*) echec "$DISQUE a $n partition(s) : forme inattendue, rien n'est touché" ;;
esac
[ "$(blkid -p -s TYPE -o value "$(partition 1)")" = vfat ] || echec "partition 1 : FAT attendu"
[ "$(blkid -p -s TYPE -o value "$(partition 2)")" = ext4 ] || echec "partition 2 : ext4 attendu"

# La copie de l'image laisse la fin de la GPT au milieu du disque : on la remet tout au bout.
sfdisk --relocate gpt-bak-std "$DISQUE" >/dev/null 2>&1 || true

# --- 1. Système A agrandi à 16 Gio ---
if [ "$n" -eq 2 ]; then
	if [ "$(taille_partition 2)" -lt "$SYSTEME" ]; then
		journal "système A agrandi à $((SYSTEME / 1024 ** 3)) Gio"
		echo ", $((SYSTEME / secteur))" | sfdisk --no-reread --no-tell-kernel -q -N 2 "$DISQUE"
		noyau_a_jour
	fi
fi
# Le système de fichiers suit sa partition (en ligne si elle est montée).
if [ "$(taille_partition 2)" -ge "$SYSTEME" ]; then
	blocs=$(dumpe2fs -h "$(partition 2)" 2>/dev/null | sed -n 's/^Block count: *//p')
	bloc=$(dumpe2fs -h "$(partition 2)" 2>/dev/null | sed -n 's/^Block size: *//p')
	if [ -n "$blocs" ] && [ $((blocs * bloc)) -lt $((SYSTEME - 16 * 1024 * 1024)) ]; then
		journal "système de fichiers A agrandi"
		if [ -z "$(monte 2)" ]; then
			e2fsck -fy "$(partition 2)" >/dev/null || [ $? -le 1 ] || echec "e2fsck de la partition 2"
		fi
		resize2fs "$(partition 2)" >/dev/null 2>&1 || echec "resize2fs de la partition 2"
	fi
fi

# --- 2. Démarrage B, système B, données ---
ajouter() { # numéro taille type nom
	local numero=$1 taille=$2 type=$3 nom_partition=$4 ligne
	[ "$(nombre_partitions)" -lt "$numero" ] || return 0
	[ "$(nombre_partitions)" -eq $((numero - 1)) ] || echec "partitions dans le désordre"
	ligne="type=$type, name=\"$nom_partition\""
	[ "$taille" = reste ] || ligne="size=$taille, $ligne"
	journal "partition $numero ($nom_partition) créée"
	echo "$ligne" | sfdisk --no-reread --no-tell-kernel -q --append "$DISQUE"
	noyau_a_jour
	[ -b "$(partition "$numero")" ] || echec "partition $numero absente après sa création"
}
ajouter 3 "${DEMARRAGE_MIO}MiB" "$TYPE_FAT" hakos-boot-b
ajouter 4 "$((SYSTEME / 1024 / 1024))MiB" "$TYPE_LINUX" hakos-systeme-b
ajouter 5 reste "$TYPE_LINUX" hakos-donnees

formater() { # numéro commande…
	local numero=$1
	shift
	if [ -z "$(blkid -p -s TYPE -o value "$(partition "$numero")" 2>/dev/null)" ]; then
		journal "partition $numero formatée"
		"$@" "$(partition "$numero")" >/dev/null
	fi
}
formater 3 mkfs.vfat -F 32 -n HAKOBOOTB
formater 4 mkfs.ext4 -q -F -L hakos-b
formater 5 mkfs.ext4 -q -F -L hako-donnees -m 1 -E lazy_itable_init=1,lazy_journal_init=1
[ "$(blkid -p -s TYPE -o value "$(partition 5)")" = ext4 ] || echec "partition 5 : ext4 attendu"
uuid=$(blkid -p -s UUID -o value "$(partition 5)")
[ -n "$uuid" ] || echec "partition 5 sans UUID"

# --- 3. Montages : fstab écrit en une fois (fichier provisoire puis renommé) ---
fstab=$(racine /etc/fstab)
nouveau=$(mktemp "$fstab.XXXXXX")
grep -v -e ' /srv/hako ' -e 'x-hakos-donnees' "$fstab" >"$nouveau" || true
{
	# nofail : un disque abîmé ne bloque pas le démarrage (réseau et avahi restent) ; Docker et les
	# services de HakOS, eux, ne démarrent pas sans ces montages (hakos-donnees.conf).
	echo "UUID=$uuid $DONNEES ext4 defaults,noatime,commit=30,nofail 0 2"
	for lien in "${LIENS[@]}"; do
		echo "$DONNEES/${lien%%:*} ${lien#*:} none bind,nofail,x-systemd.requires-mounts-for=$DONNEES,x-hakos-donnees 0 0"
	done
} >>"$nouveau"
chmod 644 "$nouveau"
sync -f "$nouveau"
mv -f "$nouveau" "$fstab"
sync -f "$fstab"

point=$(racine "$DONNEES")
mkdir -p "$point"
if ! mountpoint -q "$point"; then
	mount -t ext4 -o noatime "UUID=$uuid" "$point" || echec "montage de la partition des données"
fi
for lien in "${LIENS[@]}"; do
	source="$point/${lien%%:*}"
	cible=$(racine "${lien#*:}")
	mkdir -p "$cible"
	if [ ! -d "$source" ]; then
		# Ce que le système A avait déjà (dossiers de tmpfiles, Docker installé) part sur les données :
		# copié sous un nom provisoire, puis renommé, pour qu'une coupure ne laisse pas une copie à moitié.
		rm -rf "$source.copie"
		mkdir -p "$source.copie"
		cp -a "$cible/." "$source.copie/"
		chown --reference="$cible" "$source.copie"
		chmod --reference="$cible" "$source.copie"
		sync -f "$source.copie"
		mv "$source.copie" "$source"
	fi
	if ! mountpoint -q "$cible"; then
		mount --bind "$source" "$cible" || echec "montage de ${lien#*:}"
	fi
done

if [ "$RACINE" = / ]; then
	systemctl daemon-reload || true
fi
mkdir -p "$(dirname "$(racine "$MARQUE")")"
date -u +%Y-%m-%dT%H:%M:%SZ >"$(racine "$MARQUE")"
sync
journal "disque partagé : système A, système B (vide), données sur $DONNEES ($(( $(taille_partition 5) / 1024 ** 3 )) Gio)"
