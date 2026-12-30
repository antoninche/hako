#!/usr/bin/env bash
# Étape 01-docker : Docker Engine et le greffon compose, depuis le dépôt apt officiel de Docker
# pour Debian, comme le décrit https://docs.docker.com/engine/install/debian/ (Debian 13 trixie,
# arm64), aux versions figées dans versions.env (DOCKER_CE_VERSION, CONTAINERD_VERSION,
# DOCKER_COMPOSE_VERSION, DOCKER_BUILDX_VERSION). Les services docker et containerd sont activés
# pour le démarrage de la box ; dockerd n'est jamais lancé dans le chroot.
#
# files/docker.asc : clé du dépôt, téléchargée depuis https://download.docker.com/linux/debian/gpg
# le 13 novembre 2026, empreinte vérifiée 9DC8 5822 9FC7 DD38 854A  E2D8 8D81 803C 0EBF CD88.
# files/daemon.json : rotation des journaux des conteneurs (3 fichiers de 10 Mo au plus).
set -euo pipefail

: "${ROOTFS_DIR:?variable de pi-gen absente}" "${RELEASE:?variable de pi-gen absente}" "${ARCH:?variable de pi-gen absente}"
: "${HAKOS_RACINE:?variable absente de la config pi-gen (écrite par scripts/construire.sh)}"

# shellcheck source=../../versions.env
. "$HAKOS_RACINE/versions.env"
for cle in DOCKER_CE_VERSION CONTAINERD_VERSION DOCKER_COMPOSE_VERSION DOCKER_BUILDX_VERSION; do
	valeur="${!cle:-}"
	if [[ ! "$valeur" =~ ^[0-9A-Za-z.:~+-]+$ ]]; then
		echo "Erreur : $cle absent de versions.env ou mal formé : « $valeur »." >&2
		exit 1
	fi
done

# on_chroot (fonction de pi-gen) n'est pas écrite pour « set -u » ni « pipefail » : CAPSH_ARG
# peut manquer et « mount | grep -q » peut finir en SIGPIPE. On l'appelle donc sans ces options.
dans_chroot() { (set +u +o pipefail; on_chroot "$@"); }

install -d -o root -g root -m 0755 "${ROOTFS_DIR}/etc/apt/keyrings"
install -o root -g root -m 0644 files/docker.asc "${ROOTFS_DIR}/etc/apt/keyrings/docker.asc"

# Source apt au format deb822, avec la clé désignée par Signed-By.
SOURCE_APT="${ROOTFS_DIR}/etc/apt/sources.list.d/docker.sources"
cat >"$SOURCE_APT" <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${RELEASE}
Components: stable
Architectures: ${ARCH}
Signed-By: /etc/apt/keyrings/docker.asc
EOF
chown root:root "$SOURCE_APT"
chmod 0644 "$SOURCE_APT"

# Paquets officiels, avec leurs recommandations comme dans la documentation de Docker
# (apparmor, pigz…), dont les deux paquets de Docker recommandés (docker-ce-rootless-extras,
# docker-buildx-plugin), nommés ici pour figer aussi leur version. Dans le chroot, systemd ne
# tourne pas : les scripts des paquets activent les services sans les démarrer. Les versions sont
# vérifiées plus haut : elles ne contiennent ni espace ni caractère spécial du shell.
dans_chroot <<EOF
apt-get -o Acquire::Retries=3 update
apt-get -o Acquire::Retries=3 install -y "docker-ce=${DOCKER_CE_VERSION}" "docker-ce-cli=${DOCKER_CE_VERSION}" \
	"docker-ce-rootless-extras=${DOCKER_CE_VERSION}" "containerd.io=${CONTAINERD_VERSION}" \
	"docker-compose-plugin=${DOCKER_COMPOSE_VERSION}" "docker-buildx-plugin=${DOCKER_BUILDX_VERSION}"
EOF

if grep -qsxE 'dockerd|containerd' /proc/[0-9]*/comm; then
	echo "Erreur : dockerd ou containerd tourne pendant la construction, ce qui ne doit jamais arriver." >&2
	exit 1
fi

install -d -o root -g root -m 0755 "${ROOTFS_DIR}/etc/docker"
install -o root -g root -m 0644 files/daemon.json "${ROOTFS_DIR}/etc/docker/daemon.json"

# Activation explicite, puis versions installées pour le journal de construction.
dans_chroot <<'EOF'
systemctl enable docker.service containerd.service
systemctl is-enabled docker.service containerd.service >/dev/null
docker --version
docker compose version
dpkg-query -W -f='${Package} ${Version}\n' docker-ce docker-ce-cli containerd.io docker-compose-plugin
EOF
installee="$(dans_chroot <<'EOF'
dpkg-query -W -f='${Version}' docker-ce
EOF
)"
if [ "$installee" != "$DOCKER_CE_VERSION" ]; then
	echo "Erreur : docker-ce $installee installé au lieu de $DOCKER_CE_VERSION (versions.env)." >&2
	exit 1
fi

# Versions tenues : la mise à niveau finale de pi-gen (export-image, apt-get dist-upgrade) ne doit
# pas remplacer la version figée par une plus récente du dépôt de Docker.
dans_chroot <<'EOF'
apt-mark hold docker-ce docker-ce-cli docker-ce-rootless-extras containerd.io docker-compose-plugin \
	docker-buildx-plugin >/dev/null
EOF
