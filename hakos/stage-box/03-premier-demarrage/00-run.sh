#!/bin/bash
# stage-box, étape 03 : premier démarrage et assistant de première installation de HakOS.
# L'étape 02 a déjà copié rootfs/opt/box dans l'image (firstboot.sh, lib/, systemd/, assistant/…).
# Celle-ci crée l'utilisateur système hakos-assistant (groupe docker), installe et active les
# unités hakos-parefeu, hakos-premier-demarrage, hakos-assistant, hakos-noms (noms des
# applications), hakos-gestion (« Gérer ma HAKO », qui ne démarre qu'une fois la HAKO installée),
# hakos-etat.timer (page d'état) et hakos-nextcloud-cron.timer (tâches de fond de Nextcloud), et
# les dossiers de l'assistant, de la page d'état et de « Gérer ma HAKO » (tmpfiles.d), puis vérifie que
# l'image contient ce dont le premier démarrage a besoin (dont les modèles d'Immich), et aucun
# secret ni marqueur d'une box déjà initialisée ou installée.
# Le dépôt vient du Mac par virtiofs et garde l'UID 501 : copie avec install -o root -g root.
set -euo pipefail

erreur() {
	echo "Erreur (stage-box/03-premier-demarrage) : $*" >&2
	exit 1
}

[ -n "${ROOTFS_DIR:-}" ] || erreur "ROOTFS_DIR n'est pas défini : cette étape est lancée par pi-gen."
[ -n "${HAKOS_RACINE:-}" ] || erreur "HAKOS_RACINE n'est pas défini : lancer la construction avec scripts/construire.sh."

# on_chroot (fonction de pi-gen) n'est pas écrite pour « set -u » ni « pipefail » : CAPSH_ARG
# peut manquer et « mount | grep -q » peut finir en SIGPIPE. On l'appelle donc sans ces options.
dans_chroot() { (set +u +o pipefail; on_chroot "$@"); }

BOITE="$ROOTFS_DIR/opt/box"
UNITE=hakos-premier-demarrage.service
UNITES=(hakos-parefeu.service "$UNITE" hakos-assistant.service hakos-noms.service hakos-gestion.service
	hakos-disque.service hakos-maj-reprise.service)
# hakos-etat.service n'est pas activé : son minuteur le lance chaque minute. De même pour
# hakos-nextcloud-cron.service, lancé toutes les 5 minutes par hakos-nextcloud-cron.timer.
MINUTEURS=(hakos-etat.timer hakos-nextcloud-cron.timer hakos-maj-chercher.timer)
# Mises à jour (P13) : déclenchées par un fichier que « Gérer ma HAKO » dépose dans /var/lib/hakos-maj.
CHEMINS=(hakos-maj.path hakos-maj-chercher.path)

# hakos-assistant.service va dans /usr/lib/systemd/system : une fois la HAKO installée,
# « systemctl mask » le remplace par un lien vers /dev/null dans /etc/systemd/system, ce qu'il ne
# peut pas faire si le fichier de l'unité y est déjà.
for unite in "${UNITES[@]}"; do
	dossier=/etc/systemd/system
	[ "$unite" != hakos-assistant.service ] || dossier=/usr/lib/systemd/system
	install -o root -g root -m 0644 "$HAKOS_RACINE/rootfs/opt/box/systemd/$unite" "$ROOTFS_DIR$dossier/$unite"
done
for unite in hakos-etat.service hakos-etat.timer hakos-nextcloud-cron.service hakos-nextcloud-cron.timer \
	hakos-maj.service hakos-maj.path hakos-maj-chercher.service hakos-maj-chercher.timer hakos-maj-chercher.path; do
	install -o root -g root -m 0644 "$HAKOS_RACINE/rootfs/opt/box/systemd/$unite" "$ROOTFS_DIR/etc/systemd/system/$unite"
done
# Docker et containerd attendent la partition des données (hakos-disque).
for service in docker containerd; do
	install -d -o root -g root -m 0755 "$ROOTFS_DIR/etc/systemd/system/$service.service.d"
	install -o root -g root -m 0644 "$HAKOS_RACINE/rootfs/opt/box/systemd/hakos-donnees.conf" \
		"$ROOTFS_DIR/etc/systemd/system/$service.service.d/hakos-donnees.conf"
done
install -o root -g root -m 0644 "$HAKOS_RACINE/rootfs/opt/box/systemd/hakos-tmpfiles.conf" "$ROOTFS_DIR/etc/tmpfiles.d/hakos.conf"
install -o root -g root -m 0644 "$HAKOS_RACINE/rootfs/opt/box/systemd/hakos-modules.conf" "$ROOTFS_DIR/etc/modules-load.d/hakos.conf"

# Utilisateur de l'assistant : système, sans connexion ni dossier personnel, dans le groupe
# docker (créé par l'étape 01-docker).
dans_chroot <<-EOF
	set -e
	getent group docker >/dev/null
	id -u hakos-assistant >/dev/null 2>&1 || useradd --system --user-group --no-create-home \\
		--home-dir /nonexistent --shell /usr/sbin/nologin --groups docker hakos-assistant
	systemctl enable ${UNITES[*]} ${MINUTEURS[*]} ${CHEMINS[*]}
EOF

for unite in "${UNITES[@]}"; do
	[ -L "$ROOTFS_DIR/etc/systemd/system/multi-user.target.wants/$unite" ] || erreur "$unite n'est pas activé."
done
for unite in "${MINUTEURS[@]}"; do
	[ -L "$ROOTFS_DIR/etc/systemd/system/timers.target.wants/$unite" ] || erreur "$unite n'est pas activé."
done
for unite in "${CHEMINS[@]}"; do
	[ -L "$ROOTFS_DIR/etc/systemd/system/paths.target.wants/$unite" ] || erreur "$unite n'est pas activé."
done
[ -x "$ROOTFS_DIR/usr/bin/ssh-keygen" ] || erreur "ssh-keygen absent (openssh-client) : la box ne pourrait vérifier aucune version."
for outil in sfdisk partx resize2fs mkfs.vfat mkfs.ext4 blkid findmnt dumpe2fs; do
	[ -x "$ROOTFS_DIR/usr/sbin/$outil" ] || [ -x "$ROOTFS_DIR/sbin/$outil" ] || [ -x "$ROOTFS_DIR/usr/bin/$outil" ] ||
		erreur "$outil absent : le SSD ne pourrait pas être partagé au premier démarrage."
done
[ -x "$ROOTFS_DIR/usr/bin/avahi-publish" ] || erreur "avahi-publish absent (paquet avahi-utils) : hakos-noms n'annoncerait aucun nom."
[ -L "$ROOTFS_DIR/etc/systemd/system/docker.service.requires/hakos-parefeu.service" ] ||
	erreur "docker.service ne requiert pas hakos-parefeu.service : Docker pourrait démarrer sans pare-feu."
grep -q '^hakos-assistant:' "$ROOTFS_DIR/etc/passwd" || erreur "utilisateur hakos-assistant absent."
grep -Eq '^docker:[^:]*:[0-9]+:(.*,)?hakos-assistant(,|$)' "$ROOTFS_DIR/etc/group" ||
	erreur "hakos-assistant n'est pas dans le groupe docker."
[ -e "$ROOTFS_DIR/usr/lib/systemd/system/docker.service" ] || [ -e "$ROOTFS_DIR/lib/systemd/system/docker.service" ] ||
	erreur "docker.service est absent de l'image : l'étape 01-docker doit installer Docker."
[ -x "$BOITE/firstboot.sh" ] || erreur "/opt/box/firstboot.sh est absent ou n'est pas exécutable."

manquants=()
for chemin in lib/commun.sh lib/premier-demarrage.sh lib/phase.sh parefeu/hakos.nft versions.env profil \
	assistant/assistant.py assistant/comptes.py assistant/foyer.py assistant/installation.py \
	assistant/mots.txt home/assistant/index.html home/nginx/defaut.conf home/nginx/accueil.conf \
	home/nginx/assistant.conf home/nginx/photos.conf home/nginx/entetes-page.conf \
	home/nginx/arret.conf home/nginx/noms.conf home/nginx/mandataire-immich.conf home/nginx/compression.conf \
	home/site/index.html home/site/accueil.js home/site/arret.html noms/noms.py etat/etat.py \
	gestion/gestion.py gestion/session.py gestion/travaux.py gestion/reglages.py gestion/contexte.py \
	gestion/disques.py gestion/moteur_copie.py gestion/modules/__init__.py \
	gestion/envoi_photos.py gestion/modules/copie.py gestion/modules/personnes.py gestion/modules/fichiers.py \
	gestion/modules/photos_import.py gestion/modules/photos_export.py gestion/modules/photos_famille.py \
	gestion/exports_photos.py gestion/modules/photos_demenager.py \
	gestion/exports_fichiers.py gestion/modules/fichiers_demenager.py gestion/modules/telephones.py \
	gestion/modules/photos_invites.py gestion/modules/photos_cadre.py gestion/modules/sante.py \
	gestion/modules/boitier.py home/site/cadre/index.html home/site/cadre/cadre.js home/site/cadre/cadre.css \
	home/nginx/cadre.conf \
	home/site/gerer/index.html home/site/gerer/gerer.js home/site/gerer/gerer.css \
	home/site/licences/heroicons-LICENSE.txt \
	home/docker-compose.yml home/env.modele \
	immich/docker-compose.yml immich/env.modele immich/config/hakos.json \
	nextcloud/docker-compose.yml nextcloud/env.modele \
	maj/maj.py maj/signataires maj/fichiers.txt disque/disposer.sh home/site/maj.js gestion/modules/mises_a_jour.py; do
	[ -f "$BOITE/$chemin" ] || manquants+=("/opt/box/$chemin")
done
[ ${#manquants[@]} -eq 0 ] || erreur "fichiers absents de l'image : ${manquants[*]}"

profil=$(tr -d '[:space:]' <"$BOITE/profil")
case $profil in
	dev | prod) ;;
	*) erreur "/opt/box/profil contient « $profil » au lieu de dev ou prod." ;;
esac
if [ -n "${HAKOS_PROFIL:-}" ] && [ "$profil" != "$HAKOS_PROFIL" ]; then
	erreur "/opt/box/profil vaut $profil alors que la construction est en profil $HAKOS_PROFIL."
fi

shopt -s nullglob
archives=("$BOITE"/images/*.tar)
shopt -u nullglob
[ ${#archives[@]} -gt 0 ] || erreur "aucune archive d'image Docker dans /opt/box/images."
(cd "$BOITE/images" && sha256sum --quiet --strict -c SHA256SUMS) ||
	erreur "/opt/box/images/SHA256SUMS manque ou ne correspond pas aux archives."
[ "$(wc -l <"$BOITE/images/SHA256SUMS")" -eq ${#archives[@]} ] ||
	erreur "/opt/box/images/SHA256SUMS ne couvre pas toutes les archives."

# Modèles d'Immich (copiés par l'étape 02) : chaque modèle de modeles.lock a son dossier et au
# moins un model.onnx, chaque fichier est là, à sa taille.
cache="$BOITE/immich/model-cache"
[ -s "$HAKOS_RACINE/modeles.lock" ] || erreur "modeles.lock introuvable dans le conteneur pi-gen."
modeles=0
fichiers=0
while read -r genre chemin octets _; do
	case "$genre" in
		modele)
			if [ -z "$(find "$cache/$chemin" -type f -name model.onnx -print -quit 2>/dev/null)" ]; then
				erreur "modèle d'Immich absent de l'image : /opt/box/immich/model-cache/$chemin"
			fi
			modeles=$((modeles + 1))
			;;
		fichier)
			if [ ! -f "$cache/$chemin" ] || [ "$(stat -c %s "$cache/$chemin")" != "$octets" ]; then
				erreur "fichier d'un modèle d'Immich absent ou incomplet : /opt/box/immich/model-cache/$chemin"
			fi
			fichiers=$((fichiers + 1))
			;;
	esac
done <"$HAKOS_RACINE/modeles.lock"
[ "$modeles" -eq 2 ] || erreur "modeles.lock donne $modeles modèles d'Immich au lieu de 2 (recherche, texte)."

# Secrets, fiche et marqueur naissent sur chaque box au premier démarrage, jamais dans l'image.
[ ! -e "$BOITE/.initialized" ] || erreur "/opt/box/.initialized est dans l'image : le premier démarrage ne tournerait jamais."
envs=$(find "$BOITE" -name .env -print)
[ -z "$envs" ] || erreur "fichier(s) .env dans l'image, alors que les secrets doivent être tirés sur la box : $envs"
[ ! -e "$ROOTFS_DIR/root/fiche-installation.txt" ] || erreur "/root/fiche-installation.txt est dans l'image."
[ ! -e "$ROOTFS_DIR/var/lib/hakos/installee" ] || erreur "/var/lib/hakos/installee est dans l'image : l'assistant ne tournerait jamais."
for chemin in lib/phase.sh assistant/assistant.py noms/noms.py etat/etat.py gestion/gestion.py; do
	[ -x "$BOITE/$chemin" ] || erreur "/opt/box/$chemin n'est pas exécutable."
done

echo "Premier démarrage prêt : ${UNITES[*]} ${MINUTEURS[*]} activés, profil $profil," \
	"${#archives[@]} archive(s) d'image à charger, $modeles modèles d'Immich ($fichiers fichiers)."
