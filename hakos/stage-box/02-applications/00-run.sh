#!/usr/bin/env bash
# Étape 02-applications : dépose les applications de la box dans /opt/box.
#   rootfs/opt/box/             → /opt/box/ (dossiers 0755, fichiers 0644, scripts 0755)
#   versions.env                → /opt/box/versions.env
#   scripts/test-sur-boitier.sh → /opt/box/test-sur-boitier.sh (0755)
#   scripts/essai-assistant.py  → /opt/box/essai-assistant.py (0755), pour test-sur-boitier.sh --assistant
#   scripts/essai-gestion.py    → /opt/box/essai-gestion.py (0755), pour test-sur-boitier.sh --gestion
#   scripts/fichiers-boite.sh   → /opt/box/maj/fichiers.txt : liste des fichiers venus du dépôt (mises à jour)
#   images/*.tar                → /opt/box/images/, chargées puis effacées au premier démarrage
#   modeles/                    → /opt/box/immich/model-cache/ (dossiers 0755, fichiers 0644) :
#                                 modèles d'Immich, vérifiés contre modeles.lock
# Le dépôt est monté en lecture seule depuis le Mac et virtiofs garde l'UID 501 : chaque fichier
# est donc recopié avec « install -o root -g root ».
set -euo pipefail

: "${ROOTFS_DIR:?variable de pi-gen absente}"
: "${HAKOS_RACINE:?variable absente de la config pi-gen (écrite par scripts/construire.sh)}"

SOURCE="$HAKOS_RACINE/rootfs/opt/box"
BOITE="$ROOTFS_DIR/opt/box"
TEST="$HAKOS_RACINE/scripts/test-sur-boitier.sh"
ESSAI_ASSISTANT="$HAKOS_RACINE/scripts/essai-assistant.py"
ESSAI_GESTION="$HAKOS_RACINE/scripts/essai-gestion.py"
MODELES="$HAKOS_RACINE/modeles"
CACHE="$BOITE/immich/model-cache"

for chemin in "$SOURCE" "$HAKOS_RACINE/versions.env" "$TEST" "$ESSAI_ASSISTANT" "$ESSAI_GESTION" "$HAKOS_RACINE/images" \
	"$MODELES" "$HAKOS_RACINE/modeles.lock"; do
	if [ ! -e "$chemin" ]; then
		echo "Erreur : $chemin introuvable dans le conteneur pi-gen (fichier absent ou montage manquant)." >&2
		exit 1
	fi
done

# Les sept archives doivent exister et correspondre à versions.env, sans archive en trop.
bash "$HAKOS_RACINE/scripts/recuperer-images.sh" --verifier
# Chaque fichier des modèles doit avoir la taille et l'empreinte de modeles.lock, sans fichier en trop.
bash "$HAKOS_RACINE/scripts/recuperer-modeles.sh" --verifier

# Rien d'autre que des dossiers et des fichiers ordinaires, et aucun .env : un fichier .env
# laissé par un essai contiendrait des mots de passe.
intrus="$(find "$SOURCE" \( -name .env -o \( ! -type d ! -type f \) \) -print)"
if [ -n "$intrus" ]; then
	echo "Erreur : rootfs/opt/box contient un fichier .env ou un fichier spécial :" >&2
	echo "$intrus" >&2
	exit 1
fi

install -d -o root -g root -m 0755 "$BOITE" "$BOITE/images"
find "$SOURCE" -mindepth 1 -type d ! -name __pycache__ -print0 | while IFS= read -r -d '' dossier; do
	install -d -o root -g root -m 0755 "$BOITE/${dossier#"$SOURCE"/}"
done
# Les fichiers de macOS (.DS_Store, ._*) et les caches de Python restent sur le Mac.
find "$SOURCE" -type f ! -name .DS_Store ! -name '._*' ! -name '*.pyc' ! -path '*/__pycache__/*' -print0 | while IFS= read -r -d '' fichier; do
	relatif="${fichier#"$SOURCE"/}"
	if [[ "$relatif" == *.sh ]] || [ -x "$fichier" ]; then
		mode=0755
	else
		mode=0644
	fi
	install -o root -g root -m "$mode" "$fichier" "$BOITE/$relatif"
done

install -o root -g root -m 0644 "$HAKOS_RACINE/versions.env" "$BOITE/versions.env"
install -o root -g root -m 0755 "$TEST" "$BOITE/test-sur-boitier.sh"
install -o root -g root -m 0755 "$ESSAI_ASSISTANT" "$BOITE/essai-assistant.py"
install -o root -g root -m 0755 "$ESSAI_GESTION" "$BOITE/essai-gestion.py"

# Liste des fichiers venus du dépôt (mises à jour, P13) : chacun doit être là, rien d'autre n'y est.
bash "$HAKOS_RACINE/scripts/fichiers-boite.sh" "$HAKOS_RACINE" >"$BOITE/maj/fichiers.txt"
chmod 0644 "$BOITE/maj/fichiers.txt"
while IFS= read -r relatif; do
	[ -f "$BOITE/$relatif" ] || { echo "Erreur : /opt/box/$relatif de maj/fichiers.txt est absent." >&2; exit 1; }
done <"$BOITE/maj/fichiers.txt"

# SHA256SUMS : empreintes revérifiées par --verifier ci-dessus, relues par le premier démarrage
# avant docker load (premier-demarrage.sh, charger_images).
: >"$BOITE/images/SHA256SUMS"
for archive in "$HAKOS_RACINE"/images/*.tar; do
	install -o root -g root -m 0644 "$archive" "$BOITE/images/"
	printf '%s  %s\n' "$(tr -d '[:space:]' <"$archive.sha256")" "${archive##*/}" >>"$BOITE/images/SHA256SUMS"
done
chmod 0644 "$BOITE/images/SHA256SUMS"

# Modèles d'Immich, rangés comme dans le cache d'immich-machine-learning (./model-cache:/cache) :
# le conteneur les trouve et n'a rien à télécharger. Les fichiers du Finder restent sur le Mac.
install -d -o root -g root -m 0755 "$CACHE"
find "$MODELES" -mindepth 1 -type d -print0 | while IFS= read -r -d '' dossier; do
	install -d -o root -g root -m 0755 "$CACHE/${dossier#"$MODELES"/}"
done
find "$MODELES" -type f ! -name .DS_Store ! -name '._*' -print0 | while IFS= read -r -d '' fichier; do
	install -o root -g root -m 0644 "$fichier" "$CACHE/${fichier#"$MODELES"/}"
done

echo "Applications déposées dans /opt/box :"
find "$BOITE" -mindepth 1 -maxdepth 2 ! -path "$BOITE/images/*" -printf '  /opt/box/%P\n' | sort
echo "Archives des images : $(du -sh "$BOITE/images" | cut -f 1) dans /opt/box/images"
echo "Modèles d'Immich : $(du -sh "$CACHE" | cut -f 1) dans /opt/box/immich/model-cache"
