#!/usr/bin/env bash
# Prépare les modèles de l'apprentissage automatique d'Immich livrés dans HakOS, dans modeles/.
#
# Deux modèles, nommés et figés dans versions.env : recherche (tâche clip) et texte des photos
# (ocr). La reconnaissance des visages est coupée (licence : voir versions.env). Ils viennent des dépôts
# immich-app/<modèle> de
# Hugging Face, à la révision v2 figée par son commit, sans les fichiers *.armnn et *.rknn (formats
# d'autres puces, que le conteneur n'utilise pas avec ONNX). Ils sont rangés comme dans le cache
# d'immich-machine-learning, modeles/<tâche>/<modèle>/v2/…, puis copiés par
# stage-box/02-applications dans /opt/box/immich/model-cache/ : la box n'a rien à télécharger.
#
# modeles.lock (versionné) donne chaque fichier avec sa taille et son empreinte : SHA-256 pour les
# fichiers rangés par Git LFS, empreinte git « blob » (SHA-1) pour les autres. Un fichier déjà
# conforme n'est pas retéléchargé.
#
# Usage :
#   scripts/recuperer-modeles.sh             télécharge ce qui manque, vérifie chaque fichier
#   scripts/recuperer-modeles.sh --verifier  vérifie seulement, sans réseau, que modeles/ suit
#                                            modeles.lock et versions.env (lancé par construire.sh
#                                            et par l'étape stage-box/02-applications de pi-gen)
#   scripts/recuperer-modeles.sh --relever   réécrit modeles.lock depuis l'API publique de
#                                            Hugging Face, aux commits de versions.env (sur le Mac,
#                                            demande python3)
set -euo pipefail

RACINE="$(cd -- "$(dirname -- "$0")/.." && pwd)"
DOSSIER="$RACINE/modeles"
VERROU="$RACINE/modeles.lock"
REGLAGES="$RACINE/rootfs/opt/box/immich/config/hakos.json"
COMPOSE="$RACINE/rootfs/opt/box/immich/docker-compose.yml"
SITE=https://huggingface.co
DEPOT=immich-app

MODE=preparer
case "${1:-}" in
	"") ;;
	--verifier) MODE=verifier ;;
	--relever) MODE=relever ;;
	*)
		echo "Usage : $0 [--verifier | --relever]" >&2
		exit 2
		;;
esac

# shellcheck source=../versions.env
. "$RACINE/versions.env"
for cle in IMMICH_MODELES_REVISION IMMICH_MODELE_RECHERCHE IMMICH_MODELE_RECHERCHE_COMMIT \
	IMMICH_MODELE_TEXTE IMMICH_MODELE_TEXTE_COMMIT; do
	if [ -z "${!cle:-}" ]; then
		echo "Erreur : $cle absent de versions.env." >&2
		exit 1
	fi
done
REVISION="$IMMICH_MODELES_REVISION"

# Une ligne par modèle : tâche (dossier du cache d'Immich), nom du modèle, commit figé.
MODELES="
clip $IMMICH_MODELE_RECHERCHE $IMMICH_MODELE_RECHERCHE_COMMIT
ocr $IMMICH_MODELE_TEXTE $IMMICH_MODELE_TEXTE_COMMIT
"

erreur() {
	echo "Erreur : $*" >&2
	exit 1
}

# Contrôle la forme des valeurs de versions.env avant tout usage.
[[ "$REVISION" =~ ^[A-Za-z0-9._-]+$ ]] || erreur "révision invalide dans versions.env : $REVISION"
while read -r tache nom commit <&3; do
	[ -n "$tache" ] || continue
	[[ "$nom" =~ ^[A-Za-z0-9._-]+$ ]] || erreur "nom de modèle invalide dans versions.env : $nom"
	[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || erreur "commit invalide pour $nom dans versions.env : $commit"
done 3<<<"$MODELES"

# Taille lisible d'un nombre d'octets.
taille() {
	awk -v o="$1" 'BEGIN {
		if (o >= 1073741824) printf "%.2f Gio", o / 1073741824
		else if (o >= 1048576) printf "%.0f Mio", o / 1048576
		else printf "%.0f Kio", o / 1024
	}'
}

octets() {
	wc -c <"$1" | tr -d '[:space:]'
}

# Empreintes d'un fichier : sha256sum et sha1sum dans le conteneur de pi-gen, shasum sur le Mac.
empreinte_sha256() {
	local sortie
	if command -v sha256sum >/dev/null 2>&1; then
		sortie="$(sha256sum <"$1")"
	else
		sortie="$(shasum -a 256 <"$1")"
	fi
	printf '%s\n' "${sortie%% *}"
}

# Empreinte git « blob » : SHA-1 de « blob <taille> », d'un octet nul, puis du contenu.
empreinte_blob() {
	local sortie n
	n="$(octets "$1")"
	if command -v sha1sum >/dev/null 2>&1; then
		sortie="$({ printf 'blob %d\0' "$n"; cat -- "$1"; } | sha1sum)"
	else
		sortie="$({ printf 'blob %d\0' "$n"; cat -- "$1"; } | shasum -a 1)"
	fi
	printf '%s\n' "${sortie%% *}"
}

# Code 0 si le fichier est un fichier ordinaire de la taille et de l'empreinte attendues.
conforme() {
	local fichier="$1" attendu="$2" genre="$3" empreinte="$4" calculee
	if [ ! -f "$fichier" ] || [ -L "$fichier" ]; then
		return 1
	fi
	[ "$(octets "$fichier")" = "$attendu" ] || return 1
	case "$genre" in
		sha256) calculee="$(empreinte_sha256 "$fichier")" ;;
		blob) calculee="$(empreinte_blob "$fichier")" ;;
		*) return 1 ;;
	esac
	[ "$calculee" = "$empreinte" ]
}

# Les noms des modèles doivent être ceux du réglage d'Immich, et la révision celle du conteneur.
verifier_reglages() {
	local tache nom commit
	while read -r tache nom commit <&3; do
		[ -n "$tache" ] || continue
		grep -qF "\"modelName\": \"$nom\"" "$REGLAGES" ||
			erreur "le modèle $nom de versions.env n'est pas dans rootfs/opt/box/immich/config/hakos.json."
	done 3<<<"$MODELES"
	grep -qE "^[[:space:]]+MACHINE_LEARNING_MODEL_REVISION: $REVISION\$" "$COMPOSE" ||
		erreur "rootfs/opt/box/immich/docker-compose.yml ne donne pas MACHINE_LEARNING_MODEL_REVISION: $REVISION."
}

# Lit modeles.lock (ou le fichier donné) et le contrôle contre versions.env. Remplit LISTE (une
# ligne par fichier : chemin, octets, genre, empreinte, nom du modèle, commit, chemin dans le
# dépôt) et ATTENDUS (chemins séparés par des espaces, pour repérer les fichiers en trop).
RELEVER="Le relever : scripts/recuperer-modeles.sh --relever"
LISTE=""
ATTENDUS=" "
lire_verrou() {
	local verrou="${1:-$VERROU}" genre chemin a b c reste tache nom commit dossier trouve vus=" " onnx=" "
	[ -s "$verrou" ] || erreur "modeles.lock manque. $RELEVER"
	while read -r genre chemin a b c reste <&4; do
		case "$genre" in
			"" | "#"*) continue ;;
			modele)
				trouve=0
				while read -r tache nom commit <&3; do
					[ -n "$tache" ] || continue
					[ "$chemin" = "$tache/$nom/$REVISION" ] || continue
					trouve=1
					if [ "$a" != "$commit" ] || [ -n "$b" ]; then
						erreur "modeles.lock ne suit pas versions.env pour $nom. $RELEVER"
					fi
				done 3<<<"$MODELES"
				[ "$trouve" -eq 1 ] || erreur "modèle inattendu dans modeles.lock : $chemin"
				case "$vus" in
					*" $chemin "*) erreur "modèle en double dans modeles.lock : $chemin" ;;
				esac
				vus="$vus$chemin "
				;;
			fichier)
				if [[ ! "$chemin" =~ ^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+$ ]] || [[ "/$chemin/" == */../* ]]; then
					erreur "chemin refusé dans modeles.lock : $chemin"
				fi
				[[ "$a" =~ ^[0-9]+$ ]] || erreur "taille invalide dans modeles.lock : $chemin"
				case "$b" in
					sha256) [[ "$c" =~ ^[0-9a-f]{64}$ ]] || erreur "empreinte invalide dans modeles.lock : $chemin" ;;
					blob) [[ "$c" =~ ^[0-9a-f]{40}$ ]] || erreur "empreinte invalide dans modeles.lock : $chemin" ;;
					*) erreur "genre d'empreinte inconnu dans modeles.lock : $chemin" ;;
				esac
				[ -z "$reste" ] || erreur "ligne trop longue dans modeles.lock : $chemin"
				case "$chemin" in
					*.armnn | *.rknn) erreur "fichier d'une autre puce dans modeles.lock : $chemin" ;;
				esac
				case "$ATTENDUS" in
					*" $chemin "*) erreur "fichier en double dans modeles.lock : $chemin" ;;
				esac
				trouve=0
				while read -r tache nom commit <&3; do
					[ -n "$tache" ] || continue
					dossier="$tache/$nom/$REVISION"
					case "$chemin" in
						"$dossier"/*)
							trouve=1
							LISTE="$LISTE$chemin $a $b $c $nom $commit ${chemin#"$dossier"/}"$'\n'
							case "$chemin" in
								*/model.onnx) onnx="$onnx$dossier " ;;
							esac
							;;
					esac
				done 3<<<"$MODELES"
				[ "$trouve" -eq 1 ] || erreur "fichier hors des modèles de versions.env dans modeles.lock : $chemin"
				ATTENDUS="$ATTENDUS$chemin "
				;;
			*) erreur "ligne inconnue dans modeles.lock : $genre" ;;
		esac
	done 4<"$verrou"
	while read -r tache nom commit <&3; do
		[ -n "$tache" ] || continue
		dossier="$tache/$nom/$REVISION"
		case "$vus" in
			*" $dossier "*) ;;
			*) erreur "modèle absent de modeles.lock : $dossier. $RELEVER" ;;
		esac
		case "$onnx" in
			*" $dossier "*) ;;
			*) erreur "aucun fichier model.onnx pour $dossier dans modeles.lock." ;;
		esac
	done 3<<<"$MODELES"
}

# Compte les fichiers de modeles/ absents de modeles.lock (liens et fichiers spéciaux compris),
# et les dossiers qui ne mènent à aucun fichier de modeles.lock : stage-box/02-applications copie
# chaque dossier, même vide, et test-sur-boitier.sh refuse un dossier de modèle en trop.
# Les fichiers du Finder (.DS_Store, ._*) sont tolérés : ils ne sont pas copiés dans l'image.
fichiers_en_trop() {
	local fichier relatif nombre=0
	while IFS= read -r -d '' fichier; do
		relatif="${fichier#"$DOSSIER"/}"
		if [ -d "$fichier" ] && [ ! -L "$fichier" ]; then
			case "$ATTENDUS" in
				*" $relatif/"*) continue ;;
			esac
			echo "Erreur : dossier inattendu : modeles/$relatif. Le retirer du dossier modeles/." >&2
			nombre=$((nombre + 1))
			continue
		fi
		case "${fichier##*/}" in
			.DS_Store | ._*) [ -f "$fichier" ] && [ ! -L "$fichier" ] && continue ;;
		esac
		case "$ATTENDUS" in
			*" $relatif "*) [ -f "$fichier" ] && [ ! -L "$fichier" ] && continue ;;
		esac
		echo "Erreur : fichier inattendu : modeles/$relatif. Le retirer du dossier modeles/." >&2
		nombre=$((nombre + 1))
	done < <(find "$DOSSIER" -mindepth 1 -print0)
	printf '%s\n' "$nombre"
}

# Taille totale par modèle, d'après modeles.lock.
resumer() {
	local tache nom commit dossier chemin n somme
	while read -r tache nom commit <&3; do
		[ -n "$tache" ] || continue
		dossier="$tache/$nom/$REVISION"
		somme=0
		while read -r chemin n _; do
			case "$chemin" in
				"$dossier"/*) somme=$((somme + n)) ;;
			esac
		done <<<"$LISTE"
		printf '  %-40s %10s\n' "$dossier" "$(taille "$somme")"
	done 3<<<"$MODELES"
}

# --- Mode --relever : liste des fichiers depuis l'API de Hugging Face ---
if [ "$MODE" = relever ]; then
	command -v curl >/dev/null 2>&1 || erreur "curl manque."
	command -v python3 >/dev/null 2>&1 || erreur "python3 manque."
	TRAVAIL="$(mktemp -d)"
	trap 'rm -rf -- "$TRAVAIL"' EXIT
	{
		echo "# Fichiers des modèles d'Immich livrés dans l'image : modeles/ sur le Mac, puis"
		echo "# /opt/box/immich/model-cache/ sur la box. Écrit par scripts/recuperer-modeles.sh --relever"
		echo "# depuis l'API publique de Hugging Face, aux commits de versions.env : ne pas modifier à la main."
		echo "# « modele <dossier> <commit> », puis « fichier <chemin> <octets> <genre> <empreinte> » :"
		echo "# genre sha256 pour les fichiers rangés par Git LFS, blob (empreinte git) pour les autres."
		echo "# Sans les fichiers *.armnn et *.rknn."
	} >"$TRAVAIL/verrou"
	while read -r tache nom commit <&3; do
		[ -n "$tache" ] || continue
		dossier="$tache/$nom/$REVISION"
		# Pour information : le commit que la révision désigne aujourd'hui.
		curl -fsS --proto '=https' --retry 3 -o "$TRAVAIL/revision.json" \
			"$SITE/api/models/$DEPOT/$nom/revision/$REVISION"
		python3 -I - "$TRAVAIL/revision.json" >"$TRAVAIL/actuel" <<'FIN'
import json
import sys

with open(sys.argv[1], encoding='utf-8') as fichier:
    print(json.load(fichier).get('sha', ''))
FIN
		actuel="$(cat "$TRAVAIL/actuel")"
		if [ "$actuel" != "$commit" ]; then
			echo "Note : la révision $REVISION de $nom désigne aujourd'hui ${actuel:-un commit inconnu} ;" \
				"versions.env garde $commit."
		fi
		curl -fsS --proto '=https' --retry 3 -D "$TRAVAIL/entetes" -o "$TRAVAIL/arbre.json" \
			"$SITE/api/models/$DEPOT/$nom/tree/$commit?recursive=1"
		if grep -qi '^link:.*rel="next"' "$TRAVAIL/entetes"; then
			erreur "la liste des fichiers de $nom est découpée en pages : ce script ne lit que la première."
		fi
		printf 'modele %s %s\n' "$dossier" "$commit" >>"$TRAVAIL/verrou"
		python3 -I - "$TRAVAIL/arbre.json" "$dossier" >>"$TRAVAIL/verrou" <<'FIN'
import json
import re
import sys

with open(sys.argv[1], encoding='utf-8') as fichier:
    entrees = json.load(fichier)
if not isinstance(entrees, list):
    sys.exit('réponse inattendue de Hugging Face')
lignes = []
for entree in entrees:
    if entree.get('type') != 'file':
        continue
    chemin = entree['path']
    if chemin.endswith(('.armnn', '.rknn')):
        continue
    if not re.fullmatch(r'[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*', chemin) or '..' in chemin.split('/'):
        sys.exit(f'chemin refusé : {chemin}')
    lfs = entree.get('lfs')
    if lfs:
        taille, genre, empreinte = lfs['size'], 'sha256', lfs['oid']
    else:
        taille, genre, empreinte = entree['size'], 'blob', entree['oid']
    lignes.append(f'fichier {sys.argv[2]}/{chemin} {int(taille)} {genre} {empreinte}')
for ligne in sorted(lignes):
    print(ligne)
FIN
	done 3<<<"$MODELES"
	lire_verrou "$TRAVAIL/verrou"
	mv -f "$TRAVAIL/verrou" "$VERROU"
	echo "modeles.lock relevé :"
	resumer
	exit 0
fi

verifier_reglages
lire_verrou

# --- Mode --verifier : sans réseau, avant la construction et avant la copie dans l'image ---
if [ "$MODE" = verifier ]; then
	if [ ! -d "$DOSSIER" ]; then
		erreur "dossier modeles/ absent. Le préparer sur le Mac : scripts/recuperer-modeles.sh"
	fi
	erreurs=0
	while read -r chemin n genre empreinte _; do
		[ -n "$chemin" ] || continue
		if [ ! -e "$DOSSIER/$chemin" ]; then
			echo "Erreur : fichier manquant : modeles/$chemin." >&2
			erreurs=$((erreurs + 1))
		elif ! conforme "$DOSSIER/$chemin" "$n" "$genre" "$empreinte"; then
			echo "Erreur : modeles/$chemin ne correspond pas à modeles.lock (taille ou empreinte)." >&2
			erreurs=$((erreurs + 1))
		fi
	done <<<"$LISTE"
	erreurs=$((erreurs + $(fichiers_en_trop)))
	if [ "$erreurs" -gt 0 ]; then
		echo "Préparer les modèles sur le Mac : scripts/recuperer-modeles.sh" >&2
		exit 1
	fi
	echo "Modèles conformes à modeles.lock et à versions.env."
	exit 0
fi

# --- Mode normal : téléchargement de ce qui manque ---
command -v curl >/dev/null 2>&1 || erreur "curl manque."
mkdir -p "$DOSSIER"
nettoyer() { find "$DOSSIER" -type f -name '*.partiel' -exec rm -f -- {} +; }
# Un téléchargement tué net (kill -9, Mac éteint) laisse son .partiel : il est retiré dès le début,
# sinon le contrôle final le compterait comme un fichier en trop.
nettoyer
trap nettoyer EXIT

while read -r chemin n genre empreinte nom commit dans_depot; do
	[ -n "$chemin" ] || continue
	fichier="$DOSSIER/$chemin"
	conforme "$fichier" "$n" "$genre" "$empreinte" && continue
	echo "Téléchargement de $chemin ($(taille "$n"))..."
	mkdir -p "$(dirname -- "$fichier")"
	rm -f -- "$fichier" "$fichier.partiel"
	curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 -o "$fichier.partiel" \
		"$SITE/$DEPOT/$nom/resolve/$commit/$dans_depot"
	if ! conforme "$fichier.partiel" "$n" "$genre" "$empreinte"; then
		rm -f -- "$fichier.partiel"
		erreur "$chemin téléchargé ne correspond pas à modeles.lock (taille ou empreinte)."
	fi
	mv -f -- "$fichier.partiel" "$fichier"
done <<<"$LISTE"

if [ "$(fichiers_en_trop)" -gt 0 ]; then
	echo "Ces fichiers ou dossiers ne sont pas dans modeles.lock :" \
		"la vérification de la construction les refusera." >&2
	exit 1
fi
resumer
echo "Modèles prêts dans $DOSSIER"
