#!/usr/bin/env bash
# HakOS : essai d'une box neuve dans la VM Colima, sans démarrer de Raspberry Pi. En root, dans la VM :
#   colima ssh -- sudo ~/Code/hako/hakos/scripts/essai-vm.sh installer [IMAGE]
#   colima ssh -- sudo ~/Code/hako/hakos/scripts/essai-vm.sh defaire
#
# installer : fait dans la VM ce que font stage-box/02-applications et 03-premier-demarrage
#             (/opt/box, utilisateur hakos-assistant, unités hakos-parefeu,
#             hakos-premier-demarrage, hakos-assistant, hakos-noms, hakos-gestion, hakos-etat.timer
#             et hakos-nextcloud-cron.timer, tmpfiles),
#             puis lance le vrai premier démarrage par systemd et en mesure la durée, en essai
#             (HAKOS_ESSAI=1 : machine-id et SSH intacts, fiche dans /opt/box) comme sur un Pi 5
#             de 4 Go (HAKOS_MEMOIRE_KIO=4000000). HAKOS_MEMOIRE_KIO=8000000 dans l'environnement
#             fait un Pi de 8 Go : l'apprentissage automatique d'Immich est alors allumé.
#             Sans IMAGE : /opt/box vient du dépôt, en profil prod ; les images Docker figées
#             doivent déjà être dans Docker (aucune archive n'est copiée) ; les modèles d'Immich
#             viennent de modeles/ (make modeles), copiés comme par stage-box/02.
#             Avec IMAGE (deploy/image_…-hakos-prod.img.xz, chemin vu de la VM) : /opt/box, ses
#             archives d'images et les unités systemd viennent de l'image construite, montée en
#             lecture seule ; le premier démarrage charge alors les archives, comme sur la box.
#             avahi-daemon et avahi-utils doivent être installés dans la VM : le temps de l'essai,
#             avahi y annonce le nom hako (hako.local, hako-photos.local, hako-fichiers.local).
#             vcgencmd n'existe pas dans la VM : la page d'état reçoit une température et un état
#             d'alimentation d'exemple (48,3 °C, aucun ralentissement).
#             HAKOS_PAGE_OCTETS=16384 dans l'environnement simule le noyau à pages de 16 Kio : le
#             premier démarrage doit s'arrêter et servir la page d'arrêt.
# defaire   : arrête et retire tout ce qu'« installer » a mis (conteneurs et données compris), et
#             rend à avahi le nom de la VM.
# Ensuite : sudo env HAKOS_ESSAI=1 HAKOS_MEMOIRE_KIO=4000000 /opt/box/test-sur-boitier.sh \
#           [--assistant N [--coupure]]
set -euo pipefail

DEPOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
UNITES=(hakos-parefeu.service hakos-premier-demarrage.service hakos-assistant.service hakos-noms.service
	hakos-gestion.service hakos-maj-reprise.service)
# Minuteurs, et les services qu'ils lancent (non activés).
MINUTEURS=(hakos-etat.timer hakos-nextcloud-cron.timer hakos-maj-chercher.timer)
LANCES=(hakos-etat.service hakos-nextcloud-cron.service hakos-maj-chercher.service hakos-maj.service)
# Mises à jour (P13) : demandes déposées par « Gérer ma HAKO ». hakos-disque (partage du SSD) n'est
# jamais installé dans la VM : scripts/essai-disque.sh l'essaie sur un disque en boucle.
CHEMINS=(hakos-maj.path hakos-maj-chercher.path)
# Index des versions servi dans la VM par scripts/essai-maj.py (clés d'essai, jamais celles des fondateurs).
INDEX_ESSAI=http://127.0.0.1:8765/index.json
ESSAI_OUTILS=/usr/local/lib/hakos-essai

echec() {
	echo "Erreur : $*" >&2
	exit 1
}

defaire() {
	local service
	systemctl unmask hakos-assistant.service >/dev/null 2>&1 || true
	systemctl disable --now "${UNITES[@]}" "${MINUTEURS[@]}" "${CHEMINS[@]}" >/dev/null 2>&1 || true
	systemctl stop "${LANCES[@]}" >/dev/null 2>&1 || true
	for service in nextcloud immich home; do
		if [ -f "/opt/box/$service/docker-compose.yml" ]; then
			(cd "/opt/box/$service" && docker compose down -v --remove-orphans >/dev/null 2>&1) || true
		fi
	done
	nft delete table inet hakos 2>/dev/null || true
	ip netns del hakos-voisin 2>/dev/null || true
	ip link del hv0 2>/dev/null || true
	for unite in "${UNITES[@]}" "${MINUTEURS[@]}" "${LANCES[@]}" "${CHEMINS[@]}"; do
		rm -f "/etc/systemd/system/$unite" "/usr/lib/systemd/system/$unite"
		rm -rf "/etc/systemd/system/$unite.d"
	done
	rm -rf /etc/systemd/system/hakos-premier-demarrage.service.d /etc/systemd/system/hakos-etat.service.d \
		/etc/systemd/system/hakos-gestion.service.d
	rm -f /etc/tmpfiles.d/hakos.conf /etc/modules-load.d/hakos.conf
	rm -rf /opt/box /var/lib/hakos /var/lib/hakos-maj /run/hakos-assistant /run/hakos-etat /run/hakos-gestion "$ESSAI_OUTILS"
	# Les disques ouverts par hakos-gestion l'étaient dans son propre espace de montage, fermé avec
	# lui : /run/hakos-disques n'a plus que des dossiers vides.
	rm -rf /run/hakos-disques
	if id -u hakos-assistant >/dev/null 2>&1; then
		userdel hakos-assistant
	fi
	if command -v avahi-set-host-name >/dev/null 2>&1 && systemctl is-active -q avahi-daemon; then
		avahi-set-host-name "$(hostname -s)" >/dev/null 2>&1 || true
	fi
	systemctl daemon-reload
	systemctl reset-failed >/dev/null 2>&1 || true
	echo "Essai défait : unités, conteneurs, /opt/box et /var/lib/hakos retirés."
}

# copier_depot : /opt/box et les unités depuis le dépôt (comme stage-box/02 et 03), profil prod.
copier_depot() {
	local source="$DEPOT/rootfs/opt/box" fichier relatif mode
	[ -s "$source/assistant/mots.txt" ] && [ -s "$source/home/assistant/index.html" ] ||
		echec "liste de mots ou page de la HAKO absente du dépôt."
	install -d -m 0755 /opt/box /opt/box/images
	find "$source" -mindepth 1 -type d ! -name __pycache__ -print0 | while IFS= read -r -d '' dossier; do
		install -d -m 0755 "/opt/box/${dossier#"$source"/}"
	done
	find "$source" -type f ! -name .DS_Store ! -name '._*' ! -name '*.pyc' -print0 | while IFS= read -r -d '' fichier; do
		relatif="${fichier#"$source"/}"
		mode=0644
		if [[ "$relatif" == *.sh ]] || [ -x "$fichier" ]; then
			mode=0755
		fi
		install -o root -g root -m "$mode" "$fichier" "/opt/box/$relatif"
	done
	install -m 0644 "$DEPOT/versions.env" /opt/box/versions.env
	install -m 0755 "$DEPOT/scripts/test-sur-boitier.sh" /opt/box/test-sur-boitier.sh
	install -m 0755 "$DEPOT/scripts/essai-assistant.py" /opt/box/essai-assistant.py
	install -m 0755 "$DEPOT/scripts/essai-gestion.py" /opt/box/essai-gestion.py
	printf 'prod\n' >/opt/box/profil
	# Comme dans l'image : hakos-assistant dans /usr/lib/systemd/system, pour pouvoir le masquer.
	install -m 0644 "$source/systemd/hakos-parefeu.service" "$source/systemd/hakos-premier-demarrage.service" \
		"$source/systemd/hakos-noms.service" "$source/systemd/hakos-gestion.service" \
		"$source/systemd/hakos-etat.service" "$source/systemd/hakos-etat.timer" \
		"$source/systemd/hakos-nextcloud-cron.service" "$source/systemd/hakos-nextcloud-cron.timer" \
		"$source/systemd/hakos-maj.service" "$source/systemd/hakos-maj.path" "$source/systemd/hakos-maj-reprise.service" \
		"$source/systemd/hakos-maj-chercher.service" "$source/systemd/hakos-maj-chercher.timer" \
		"$source/systemd/hakos-maj-chercher.path" /etc/systemd/system/
	bash "$DEPOT/scripts/fichiers-boite.sh" "$DEPOT" >/opt/box/maj/fichiers.txt
	install -m 0644 "$source/systemd/hakos-assistant.service" /usr/lib/systemd/system/
	install -m 0644 "$source/systemd/hakos-tmpfiles.conf" /etc/tmpfiles.d/hakos.conf
	install -m 0644 "$source/systemd/hakos-modules.conf" /etc/modules-load.d/hakos.conf
	# Modèles d'Immich, comme stage-box/02 : vérifiés contre modeles.lock, puis copiés.
	bash "$DEPOT/scripts/recuperer-modeles.sh" --verifier ||
		echec "modeles/ absent ou différent de modeles.lock : lancer make modeles sur le Mac."
	find "$DEPOT/modeles" -mindepth 1 -type d -print0 | while IFS= read -r -d '' dossier; do
		install -d -m 0755 "/opt/box/immich/model-cache/${dossier#"$DEPOT/modeles"/}"
	done
	find "$DEPOT/modeles" -type f ! -name .DS_Store ! -name '._*' -print0 | while IFS= read -r -d '' fichier; do
		install -o root -g root -m 0644 "$fichier" "/opt/box/immich/model-cache/${fichier#"$DEPOT/modeles"/}"
	done
}

# copier_image IMAGE : /opt/box (archives comprises) et les unités depuis l'image construite.
# Sous-shell : le nettoyage (démontage, losetup -d, image décompressée) se fait à sa sortie.
copier_image() (
	local image=$1 unite R
	travail=""
	boucle=""
	# shellcheck disable=SC2329 # appelée par le piège EXIT
	nettoyer() {
		[ -n "$travail" ] || return 0
		umount "$travail/racine" 2>/dev/null || true
		[ -z "$boucle" ] || losetup -d "$boucle" || true
		rm -rf "$travail"
		fstrim -a >/dev/null 2>&1 || true
	}
	trap nettoyer EXIT
	[ -f "$image" ] || echec "image introuvable dans la VM : $image"
	travail=$(mktemp -d /var/tmp/hakos-essai.XXXXXX)
	echo "Décompression de $(basename "$image")…"
	python3 -I -c 'import lzma, shutil, sys
with lzma.open(sys.argv[1]) as e, open(sys.argv[2], "xb") as s:
    shutil.copyfileobj(e, s, 8 << 20)' "$image" "$travail/image.img"
	boucle=$(losetup -r -P --show -f "$travail/image.img")
	udevadm settle 2>/dev/null || true
	mkdir "$travail/racine"
	mount -t ext4 -o ro,noload "${boucle}p2" "$travail/racine"
	R="$travail/racine"
	[ -x "$R/opt/box/firstboot.sh" ] || echec "/opt/box/firstboot.sh absent de l'image."
	cp -a "$R/opt/box" /opt/box
	for unite in hakos-parefeu.service hakos-premier-demarrage.service hakos-noms.service hakos-gestion.service \
		hakos-maj-reprise.service "${MINUTEURS[@]}" "${LANCES[@]}" "${CHEMINS[@]}"; do
		install -m 0644 "$R/etc/systemd/system/$unite" /etc/systemd/system/
	done
	install -m 0644 "$R/usr/lib/systemd/system/hakos-assistant.service" /usr/lib/systemd/system/
	install -m 0644 "$R/etc/tmpfiles.d/hakos.conf" /etc/tmpfiles.d/hakos.conf
	install -m 0644 "$R/etc/modules-load.d/hakos.conf" /etc/modules-load.d/hakos.conf
	echo "/opt/box et unités copiés depuis l'image (profil $(cat /opt/box/profil), $(find /opt/box/images -name '*.tar' | wc -l) archive(s))."
)

installer() {
	local debut
	[ ! -e /opt/box ] || echec "/opt/box existe déjà : lancer d'abord « $0 defaire »."
	if ! command -v avahi-publish >/dev/null 2>&1 || ! systemctl is-active -q avahi-daemon; then
		echec "avahi absent de la VM : sudo apt-get install -y avahi-daemon avahi-utils"
	fi
	if [ -n "${1:-}" ]; then
		copier_image "$1"
	else
		copier_depot
	fi
	install -d -m 0755 /etc/systemd/system/hakos-premier-demarrage.service.d
	printf '[Service]\nEnvironment=HAKOS_ESSAI=1 HAKOS_MEMOIRE_KIO=%s%s\n' "${HAKOS_MEMOIRE_KIO:-4000000}" \
		"${HAKOS_PAGE_OCTETS:+ HAKOS_PAGE_OCTETS=$HAKOS_PAGE_OCTETS}" \
		>/etc/systemd/system/hakos-premier-demarrage.service.d/essai.conf
	# vcgencmd d'exemple pour la page d'état (la VM n'est pas un Raspberry Pi).
	install -d -m 0755 "$ESSAI_OUTILS"
	cat >"$ESSAI_OUTILS/vcgencmd" <<-'FIN'
		#!/bin/sh
		# Essai dans la VM : valeurs d'exemple, comme un Pi 5 au repos avec son ventilateur.
		case "$1" in
			measure_temp) echo "temp=48.3'C" ;;
			get_throttled) echo "throttled=0x0" ;;
			*) exit 1 ;;
		esac
	FIN
	chmod 0755 "$ESSAI_OUTILS/vcgencmd"
	install -d -m 0755 /etc/systemd/system/hakos-etat.service.d
	printf '[Service]\nEnvironment=HAKOS_VCGENCMD=%s/vcgencmd\n' "$ESSAI_OUTILS" \
		>/etc/systemd/system/hakos-etat.service.d/essai.conf
	# « Gérer ma HAKO » : le même vcgencmd (cherché dans PATH) et les disques d'essai en boucle
	# (images exFAT, FAT ou NTFS attachées par losetup), vus comme des disques USB.
	install -d -m 0755 /etc/systemd/system/hakos-gestion.service.d
	printf '[Service]\nEnvironment=HAKOS_DISQUES_BOUCLE=1 PATH=%s:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n' \
		"$ESSAI_OUTILS" >/etc/systemd/system/hakos-gestion.service.d/essai.conf
	avahi-set-host-name hako >/dev/null || echec "avahi refuse le nom hako."
	id -u hakos-assistant >/dev/null 2>&1 || useradd --system --user-group --no-create-home \
		--home-dir /nonexistent --shell /usr/sbin/nologin --groups docker hakos-assistant
	systemd-tmpfiles --create /etc/tmpfiles.d/hakos.conf
	# Pilotes des disques, comme au démarrage de la box (le noyau de la VM les a dans
	# linux-modules-extra, à installer pour essayer « Gérer ma HAKO » avec des disques).
	systemctl restart systemd-modules-load.service || echo "Pilotes des disques : pas tous chargés (linux-modules-extra ?)." >&2
	for unite in hakos-maj.service hakos-maj-chercher.service hakos-maj-reprise.service; do
		install -d -m 0755 "/etc/systemd/system/$unite.d"
		printf '[Service]\nEnvironment=HAKOS_ESSAI=1 HAKOS_MAJ_INDEX=%s\n' "$INDEX_ESSAI" \
			>"/etc/systemd/system/$unite.d/essai.conf"
	done
	systemctl daemon-reload
	systemctl enable "${UNITES[@]}" "${MINUTEURS[@]}" "${CHEMINS[@]}" >/dev/null 2>&1
	systemctl start hakos-parefeu.service hakos-assistant.service hakos-noms.service "${MINUTEURS[@]}" "${CHEMINS[@]}"
	echo "Premier démarrage (systemctl start hakos-premier-demarrage)…"
	debut=$SECONDS
	systemctl start hakos-premier-demarrage.service || {
		journalctl -u hakos-premier-demarrage -o cat --no-pager | tail -20
		echec "premier démarrage en échec."
	}
	echo "Premier démarrage réussi en $((SECONDS - debut)) s."
}

[ "$(id -u)" -eq 0 ] || echec "à lancer en root, dans la VM Colima."
case ${1:-} in
	installer) installer "${2:-}" ;;
	defaire) defaire ;;
	*) echec "usage : $0 installer [IMAGE]|defaire" ;;
esac
