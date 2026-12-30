#!/usr/bin/env bash
# HakOS : essai du partage du SSD (rootfs/opt/box/disque/disposer.sh, P13) dans la VM Colima, sur
# des disques en boucle (fichiers creux dans un dossier provisoire, effacés à la fin). En root :
#   colima ssh -- sudo ~/Code/hako/hakos/scripts/essai-disque.sh
# Ne touche à aucun vrai disque : disposer.sh reçoit --essai /dev/loopN et un dossier racine.
#
# Ce qui est vérifié :
#  1. une image comme celle de pi-gen (GPT, 1 FAT, 2 ext4 de 3 Gio, fin de la GPT au milieu) copiée
#     sur un disque de 80 Gio : 5 partitions (2 à 16 Gio, 3 de 512 Mio, 4 de 16 Gio, 5 le reste),
#     étiquettes, système A agrandi, fstab (UUID de la 5 et 9 montages, tous nofail), ce qui était
#     déjà dans /var/lib/docker, /var/lib/hakos et les photos passé sur la 5, marque posée ;
#  2. relancé : rien refait ;
#  3. coupures : reprise depuis un système A agrandi seul, depuis les partitions 3 et 4 créées sans
#     la 5, depuis une copie « .copie » à moitié faite, puis disposer.sh tué à 7 moments (il finit en moins d’une demi-seconde) ;
#     chaque fois, la forme finale est la même et le fichier d'essai est intact ;
#  4. refus sans rien toucher : table MBR, disque de 32 Gio, disque à 6 partitions.
set -euo pipefail
shopt -s inherit_errexit

DEPOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
DISPOSER="$DEPOT/rootfs/opt/box/disque/disposer.sh"
GIO=$((1024 * 1024 * 1024))
reussis=0
echecs=0

[ "$(id -u)" -eq 0 ] || {
	echo "Erreur : lancer en root, dans la VM." >&2
	exit 1
}
for outil in sfdisk partx losetup mkfs.vfat mkfs.ext4 resize2fs dumpe2fs blkid findmnt blockdev; do
	command -v "$outil" >/dev/null || {
		echo "Erreur : $outil manque dans la VM (apt install fdisk dosfstools e2fsprogs util-linux)." >&2
		exit 1
	}
done

TRAVAIL=$(mktemp -d /var/tmp/hakos-essai-disque-XXXXXX)
# Les disques en boucle ouverts, un par ligne (fabriquer tourne dans un sous-shell).
BOUCLES="$TRAVAIL/boucles"
: >"$BOUCLES"
nettoyer() {
	local boucle racine
	for racine in "$TRAVAIL"/racine-*; do
		if [ -d "$racine" ]; then umount -R "$racine" 2>/dev/null || true; fi
	done
	while read -r boucle; do
		losetup -d "$boucle" 2>/dev/null || true
	done <"$BOUCLES"
	rm -rf "$TRAVAIL"
}
trap nettoyer EXIT

verifier() { # condition (code de retour de la commande) libellé
	local libelle=$1
	shift
	if "$@"; then
		reussis=$((reussis + 1))
		echo "OK     $libelle"
	else
		echecs=$((echecs + 1))
		echo "ÉCHEC  $libelle"
	fi
}

# losetup -P demande les partitions au noyau ; udev crée /dev/loopNpM un peu après.
attendre_partitions() {
	local essai
	for essai in $(seq 1 50); do
		[ -b "${1}p2" ] && return 0
		partx -a "$1" 2>/dev/null || true
		udevadm settle 2>/dev/null || true
		sleep 0.1
	done
	echo "Erreur : partitions de $1 absentes ($essai essais)" >&2
	return 1
}

# Une « image » comme celle de construire.sh (GPT), copiée sur un disque plus grand : la table est
# écrite sur un fichier de 4 Gio, puis le fichier est agrandi (la fin de la GPT reste au milieu).
fabriquer() { # nom taille_finale_gio [table]
	local nom=$1 taille=$2 table=${3:-gpt} fichier boucle racine
	fichier="$TRAVAIL/$nom.img"
	truncate -s 4G "$fichier"
	if [ "$table" = gpt ]; then
		printf 'label: gpt\nstart=8192, size=1048576, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\nsize=6291456, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4\n' |
			sfdisk -q "$fichier"
	else
		printf 'label: dos\nstart=8192, size=1048576, type=c\nsize=6291456, type=83\n' | sfdisk -q "$fichier"
	fi
	boucle=$(losetup -fP --show "$fichier")
	echo "$boucle" >>"$BOUCLES"
	attendre_partitions "$boucle"
	mkfs.vfat -F 32 -n bootfs "${boucle}p1" >/dev/null
	mkfs.ext4 -q -F -L rootfs "${boucle}p2"
	racine="$TRAVAIL/racine-$nom"
	mkdir -p "$racine"
	mount "${boucle}p2" "$racine"
	mkdir -p "$racine/etc" "$racine/var/lib/docker/volumes" "$racine/var/lib/containerd" "$racine/var/lib/hakos" \
		"$racine/var/lib/hakos-maj/public" \
		"$racine/opt/box/immich/library" "$racine/opt/box/immich/postgres" "$racine/opt/box/immich/cache" \
		"$racine/opt/box/nextcloud/db" "$racine/opt/box/nextcloud/html"
	printf 'proc /proc proc defaults 0 0\nPARTUUID=essai-02 / ext4 defaults,noatime 0 1\n' >"$racine/etc/fstab"
	head -c 1048576 /dev/urandom >"$racine/var/lib/docker/volumes/essai.bin"
	sha256sum "$racine/var/lib/docker/volumes/essai.bin" | cut -d' ' -f1 >"$TRAVAIL/$nom.sha"
	echo installee >"$racine/var/lib/hakos/installee"
	chmod 0710 "$racine/var/lib/docker"
	umount "$racine"
	losetup -d "$boucle"
	truncate -s "${taille}G" "$fichier"
	boucle=$(losetup -fP --show "$fichier")
	echo "$boucle" >>"$BOUCLES"
	attendre_partitions "$boucle"
	mount "${boucle}p2" "$racine"
	echo "$boucle"
}

disposer() { # boucle racine
	bash "$DISPOSER" --essai "$1" "$2"
}

nb_partitions() { sfdisk -d "$1" 2>/dev/null | grep -c '^/dev/' || true; }

forme_finale() { # boucle racine nom
	local boucle=$1 racine=$2 nom=$3 uuid
	[ "$(nb_partitions "$boucle")" -eq 5 ] || return 1
	[ "$(blockdev --getsize64 "${boucle}p2")" -eq $((16 * GIO)) ] || return 1
	[ "$(blockdev --getsize64 "${boucle}p3")" -eq $((512 * 1024 * 1024)) ] || return 1
	[ "$(blockdev --getsize64 "${boucle}p4")" -eq $((16 * GIO)) ] || return 1
	[ "$(blockdev --getsize64 "${boucle}p5")" -gt $((40 * GIO)) ] || return 1
	[ "$(blkid -p -s LABEL -o value "${boucle}p3")" = HAKOBOOTB ] || return 1
	[ "$(blkid -p -s LABEL -o value "${boucle}p4")" = hakos-b ] || return 1
	[ "$(blkid -p -s LABEL -o value "${boucle}p5")" = hako-donnees ] || return 1
	uuid=$(blkid -p -s UUID -o value "${boucle}p5")
	[ "$(grep -c "^UUID=$uuid /srv/hako ext4 .*nofail" "$racine/etc/fstab")" -eq 1 ] || return 1
	[ "$(grep -c 'bind,nofail,.*x-hakos-donnees' "$racine/etc/fstab")" -eq 9 ] || return 1
	grep -q '^PARTUUID=essai-02 / ' "$racine/etc/fstab" || return 1
	[ -e "$racine/etc/hakos/disque-dispose" ] || return 1
	mountpoint -q "$racine/srv/hako" || return 1
	mountpoint -q "$racine/var/lib/docker" || return 1
	[ -f "$racine/srv/hako/docker/volumes/essai.bin" ] || return 1
	[ "$(sha256sum "$racine/var/lib/docker/volumes/essai.bin" | cut -d' ' -f1)" = "$(cat "$TRAVAIL/$nom.sha")" ] || return 1
	[ -f "$racine/srv/hako/hakos/installee" ] || return 1
	[ "$(stat -c %a "$racine/srv/hako/docker")" = 710 ] || return 1
	! ls -d "$racine"/srv/hako/*.copie "$racine"/srv/hako/*/*.copie "$racine"/srv/hako/*/*/*.copie >/dev/null 2>&1 || return 1
	sfdisk --verify "$boucle" >/dev/null 2>&1 || return 1
	return 0
}

systeme_agrandi() {
	local blocs bloc
	blocs=$(dumpe2fs -h "${1}p2" 2>/dev/null | sed -n 's/^Block count: *//p')
	bloc=$(dumpe2fs -h "${1}p2" 2>/dev/null | sed -n 's/^Block size: *//p')
	[ $((blocs * bloc)) -ge $((16 * GIO - 16 * 1024 * 1024)) ]
}

echo "== 1. Premier démarrage sur un disque de 80 Gio"
b=$(fabriquer a 80)
debut=$(date +%s%N)
disposer "$b" "$TRAVAIL/racine-a" >"$TRAVAIL/a.log" 2>&1 || true
echo "NOTE   durée : $((($(date +%s%N) - debut) / 1000000)) ms (disque en boucle, VM)"
verifier "forme finale : 5 partitions, étiquettes, fstab, montages, fichier d'essai intact" forme_finale "$b" "$TRAVAIL/racine-a" a
verifier "système de fichiers A agrandi à 16 Gio" systeme_agrandi "$b"

echo "== 2. Relancé"
disposer "$b" "$TRAVAIL/racine-a" >"$TRAVAIL/a2.log" 2>&1 || true
verifier "relancé : « disque déjà partagé », rien refait" grep -q 'disque déjà partagé' "$TRAVAIL/a2.log"

echo "== 3. Coupures"
# 3a. Coupure juste après l'agrandissement de la partition 2.
b=$(fabriquer c1 80)
echo ", $((16 * GIO / 512))" | sfdisk --no-reread --no-tell-kernel -q -N 2 "$b"
partx -u "$b"
disposer "$b" "$TRAVAIL/racine-c1" >"$TRAVAIL/c1.log" 2>&1 || true
verifier "reprise après le seul agrandissement de la partition 2" forme_finale "$b" "$TRAVAIL/racine-c1" c1
# 3b. Coupure après la création des partitions 3 et 4, avant la 5.
b=$(fabriquer c2 80)
echo ", $((16 * GIO / 512))" | sfdisk --no-reread --no-tell-kernel -q -N 2 "$b"
printf 'size=512MiB, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name="hakos-boot-b"\n' | sfdisk --no-reread --no-tell-kernel -q --append "$b"
printf 'size=16384MiB, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name="hakos-systeme-b"\n' | sfdisk --no-reread --no-tell-kernel -q --append "$b"
partx -u "$b" 2>/dev/null || true
partx -a "$b" 2>/dev/null || true
disposer "$b" "$TRAVAIL/racine-c2" >"$TRAVAIL/c2.log" 2>&1 || true
verifier "reprise avec les partitions 3 et 4 déjà créées, sans la 5" forme_finale "$b" "$TRAVAIL/racine-c2" c2
# 3c. Coupure pendant la copie de /var/lib/docker sur les données : un « docker.copie » à moitié.
b=$(fabriquer c3 80)
disposer "$b" "$TRAVAIL/racine-c3" >/dev/null 2>&1 || true
umount -R "$TRAVAIL/racine-c3/srv/hako" 2>/dev/null || true
for cible in var/lib/docker var/lib/containerd var/lib/hakos var/lib/hakos-maj opt/box/immich/library opt/box/immich/postgres \
	opt/box/immich/cache opt/box/nextcloud/db opt/box/nextcloud/html; do
	umount "$TRAVAIL/racine-c3/$cible" 2>/dev/null || true
done
mount "${b}p5" "$TRAVAIL/racine-c3/srv/hako"
rm -rf "$TRAVAIL/racine-c3/srv/hako/docker"
mkdir -p "$TRAVAIL/racine-c3/srv/hako/docker.copie/volumes"
head -c 1000 /dev/urandom >"$TRAVAIL/racine-c3/srv/hako/docker.copie/volumes/essai.bin"
rm -f "$TRAVAIL/racine-c3/etc/hakos/disque-dispose"
disposer "$b" "$TRAVAIL/racine-c3" >"$TRAVAIL/c3.log" 2>&1 || true
verifier "reprise après une copie « .copie » à moitié faite" forme_finale "$b" "$TRAVAIL/racine-c3" c3
# 3d. disposer.sh tué d'un coup à différents moments, puis relancé jusqu'au bout.
for delai in 0.03 0.08 0.12 0.18 0.25 0.32 0.4; do
	nom="k${delai/./}"
	b=$(fabriquer "$nom" 80)
	timeout -s KILL "$delai" bash "$DISPOSER" --essai "$b" "$TRAVAIL/racine-$nom" >/dev/null 2>&1 || true
	sync
	partx -u "$b" 2>/dev/null || true
	partx -a "$b" 2>/dev/null || true
	disposer "$b" "$TRAVAIL/racine-$nom" >"$TRAVAIL/$nom.log" 2>&1 || true
	verifier "tué après ${delai} s, puis relancé : même forme finale" forme_finale "$b" "$TRAVAIL/racine-$nom" "$nom"
done

echo "== 4. Refus"
b=$(fabriquer m 80 mbr)
avant=$(sfdisk -d "$b")
verifier "table MBR : refusée" bash -c "! bash '$DISPOSER' --essai '$b' '$TRAVAIL/racine-m' >/dev/null 2>&1"
verifier "table MBR : disque inchangé" test "$(sfdisk -d "$b")" = "$avant"
b=$(fabriquer p 32)
avant=$(sfdisk -d "$b")
verifier "disque de 32 Gio : refusé" bash -c "! bash '$DISPOSER' --essai '$b' '$TRAVAIL/racine-p' >/dev/null 2>&1"
verifier "disque de 32 Gio : disque inchangé" test "$(sfdisk -d "$b")" = "$avant"
b=$(fabriquer s 80)
for _ in 3 4 5 6; do
	printf 'size=64MiB, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4\n' | sfdisk --no-reread --no-tell-kernel -q --append "$b"
done
partx -a "$b" 2>/dev/null || true
avant=$(sfdisk -d "$b")
verifier "disque à 6 partitions : refusé" bash -c "! bash '$DISPOSER' --essai '$b' '$TRAVAIL/racine-s' >/dev/null 2>&1"
verifier "disque à 6 partitions : disque inchangé" test "$(sfdisk -d "$b")" = "$avant"

echo
echo "$reussis vérifications réussies, $echecs en échec."
[ "$echecs" -eq 0 ]
