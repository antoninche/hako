#!/usr/bin/env bash
# HakOS : liste des fichiers de /opt/box qui viennent du dépôt (chemins relatifs à /opt/box, triés),
# celle que l'étape stage-box/02 écrit dans /opt/box/maj/fichiers.txt et que chaque version publiée
# porte dans son archive (scripts/versions.py). La mise à jour remplace ces fichiers, retire ceux
# qui ne sont plus dans la liste, et ne touche à rien d'autre (.env, données, images, modèles).
#   scripts/fichiers-boite.sh [RACINE_DU_DEPOT]
# Mêmes règles que stage-box/02 : rootfs/opt/box sans .DS_Store, ._*, *.pyc ni __pycache__, plus
# versions.env, test-sur-boitier.sh, essai-assistant.py, essai-gestion.py et maj/fichiers.txt lui-même.
set -euo pipefail

RACINE="${1:-$(cd -- "$(dirname -- "$0")/.." && pwd)}"
SOURCE="$RACINE/rootfs/opt/box"
[ -d "$SOURCE" ] || { echo "Erreur : $SOURCE introuvable." >&2; exit 1; }
{
	(cd "$SOURCE" && find . -type f ! -name .DS_Store ! -name '._*' ! -name '*.pyc' ! -path '*/__pycache__/*' |
		sed 's|^\./||')
	printf '%s\n' versions.env test-sur-boitier.sh essai-assistant.py essai-gestion.py maj/fichiers.txt
} | LC_ALL=C sort -u
