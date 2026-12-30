#!/usr/bin/env bash
# Signe le SHA256SUMS d'un dossier d'images avec la clé SSH qui signe les commits (git config
# user.signingkey) : SHA256SUMS.sig, à publier avec les images. flasher-ssd.sh et verifier-image.sh
# le vérifient avec le fichier signataires du dépôt ; une image prod sans signature valable est refusée.
# Chaque construction réécrit SHA256SUMS et retire l'ancienne signature : signer après la dernière.
#
# Usage : scripts/signer-images.sh [dossier]   (deploy/ par défaut)
set -euo pipefail

RACINE="$(cd -- "$(dirname -- "$0")/.." && pwd)"
SIGNATAIRE='171429095+antoninche@users.noreply.github.com'

erreur() {
	echo "Erreur : $*" >&2
	exit 1
}

dossier="${1:-$RACINE/deploy}"
[ -f "$dossier/SHA256SUMS" ] || erreur "SHA256SUMS absent de $dossier."
cle="$(git -C "$RACINE" config user.signingkey || true)"
cle="${cle/#\~/$HOME}"
[ -n "$cle" ] && [ -f "$cle" ] || erreur "clé de signature des commits introuvable (git config user.signingkey)."
grep -qF "$(awk '{print $2}' "$cle")" "$RACINE/signataires" ||
	erreur "cette clé n'est pas dans le fichier signataires du dépôt."

echo "Images signées :"
sed 's/^[0-9a-f]*  */  /' "$dossier/SHA256SUMS"
rm -f "$dossier/SHA256SUMS.sig"
ssh-keygen -q -Y sign -f "$cle" -n hakos-images "$dossier/SHA256SUMS"
ssh-keygen -Y verify -f "$RACINE/signataires" -I "$SIGNATAIRE" -n hakos-images \
	-s "$dossier/SHA256SUMS.sig" <"$dossier/SHA256SUMS" >/dev/null ||
	erreur "la signature produite ne se vérifie pas."
echo "Signature : $dossier/SHA256SUMS.sig"
