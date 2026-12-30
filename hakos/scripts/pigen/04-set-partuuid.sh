#!/bin/bash -e
# HakOS : remplace export-image/04-set-partuuid/00-run.sh de pi-gen (copié par scripts/construire.sh,
# remis d'origine à la fin). L'image a une table GPT (export-image/prerun.sh, « mklabel gpt ») : les
# PARTUUID sont ceux des partitions GPT, lus par partx dans le fichier de l'image, et non plus
# l'identifiant du disque MBR suivi de -01 et -02. En minuscules, comme /dev/disk/by-partuuid.

IMG_FILE="${STAGE_WORK_DIR}/${IMG_FILENAME}${IMG_SUFFIX}.img"

BOOT_PARTUUID="$(partx --show --noheadings -o UUID --nr 1 "${IMG_FILE}" | tr '[:upper:]' '[:lower:]')"
ROOT_PARTUUID="$(partx --show --noheadings -o UUID --nr 2 "${IMG_FILE}" | tr '[:upper:]' '[:lower:]')"
[[ "${BOOT_PARTUUID}" =~ ^[0-9a-f-]{36}$ ]] || { echo "HakOS : PARTUUID de bootfs illisible" >&2; exit 1; }
[[ "${ROOT_PARTUUID}" =~ ^[0-9a-f-]{36}$ ]] || { echo "HakOS : PARTUUID de rootfs illisible" >&2; exit 1; }

sed -i "s/BOOTDEV/PARTUUID=${BOOT_PARTUUID}/" "${ROOTFS_DIR}/etc/fstab"
sed -i "s/ROOTDEV/PARTUUID=${ROOT_PARTUUID}/" "${ROOTFS_DIR}/etc/fstab"

sed -i "s/ROOTDEV/PARTUUID=${ROOT_PARTUUID}/" "${ROOTFS_DIR}/boot/firmware/cmdline.txt"
