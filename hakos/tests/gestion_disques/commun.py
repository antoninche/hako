"""Outils communs aux essais des disques USB : chemin du code de la box, faux /sys, commandes d'essai.

Aucun faux objet : /sys, /dev, les points de montage et mountinfo sont de vrais fichiers dans un
dossier temporaire. L'exécuteur d'essai note chaque commande, fait ce que ferait le noyau (montages,
partitions) et rend la sortie prévue.

Sorties reconstituées, pas relevées : blkid d'après son code (util-linux 2.41, misc-utils/blkid.c :
format export, échappements « M- », « ^ » et « \\ »), mountinfo d'après proc(5), chemins de /sys d'un
disque USB d'après la disposition habituelle du noyau. À remplacer par des sorties relevées dans la
VM puis sur le Pi 5 : « blkid -o export -p /dev/sda1 », « cat /proc/self/mountinfo »,
« readlink -f /sys/block/sda/device ».
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

GESTION = Path(__file__).resolve().parents[2] / 'rootfs' / 'opt' / 'box' / 'gestion'
sys.path.insert(0, str(GESTION))

import disques  # noqa: E402 : après le chemin du code de la box

# Contrôleur USB du Pi 5 (chemin reconstitué, non relevé) et disque SATA par PCIe, sans USB.
CONTROLEUR = Path('devices/platform/axi/1000120000.pcie/1f00300000.usb/xhci-hcd.1/usb3')
SATA = Path('devices/platform/axi/1000110000.pcie/0000:01:00.0/ata1')
GUID_DONNEES = 'ebd0a0a2-b9e5-4433-87c0-68b6b72699c7'
GUID_EFI = 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'
MIO = 1024 ** 2
TO = 1000 ** 4
SERIE = 'S6WRNJ0T123456'
CLE = f'usb-04e8-4001-{SERIE}'

MONTAGES_SYSTEME = [
    '22 1 259:2 / / rw,noatime shared:1 - ext4 /dev/nvme0n1p2 rw',
    '23 22 259:1 / /boot/firmware rw,relatime shared:2 - vfat /dev/nvme0n1p1 rw,fmask=0022',
    '24 22 0:22 / /proc rw,nosuid,nodev,noexec,relatime shared:3 - proc proc rw',
    '25 22 0:25 / /run rw,nosuid,nodev shared:4 - tmpfs tmpfs rw,mode=755',
]


def sortie_blkid(systeme, etiquette='', uuid='', type_entree=GUID_DONNEES, appareil='/dev/sda1'):
    """Sortie de « blkid -o export -p » ; etiquette écrite comme blkid l'écrit (« Mes\\ photos »)."""
    lignes = [f'DEVNAME={appareil}']
    if etiquette:
        lignes.append(f'LABEL={etiquette}')
    if uuid:
        lignes.append(f'UUID={uuid}')
    if systeme:
        lignes += ['BLOCK_SIZE=512', f'TYPE={systeme}', 'USAGE=filesystem']
    if type_entree:
        lignes += ['PART_ENTRY_SCHEME=gpt', f'PART_ENTRY_TYPE={type_entree}', 'PART_ENTRY_NUMBER=1']
    return '\n'.join(lignes) + '\n'


def ecrire(chemin, texte):
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(texte)


def lier(lien, cible):
    lien.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(os.path.relpath(cible, lien.parent), lien)


class Box:
    """Une HAKO d'essai : /sys, /dev, points et mountinfo dans un dossier ; s'appelle comme executer."""

    def __init__(self, dossier):
        racine = Path(dossier)
        self.sys = racine / 'sys'
        self.dev = racine / 'dev'
        self.points = racine / 'run' / 'hakos-disques'
        self.mountinfo = racine / 'mountinfo'
        (self.sys / 'block').mkdir(parents=True)
        self.dev.mkdir()
        self.lignes = list(MONTAGES_SYSTEME)
        self.blkid = {}        # chemin dans /dev → sortie de blkid (absent : code 2, rien de reconnu)
        self.codes_blkid = {}  # chemin dans /dev → code de blkid imposé pour ce disque seulement
        self.codes = {}        # programme → code de sortie imposé, ou liste de codes pris dans l'ordre
        self.pendant = {}      # programme → fonction(arguments) lancée au milieu de la commande
        self.appels = []       # (arguments, délai)
        self.numeros = {}      # chemin dans /dev → majeur:mineur
        self.blocs = {}        # nom du disque → son dossier sous /sys/devices
        self.lecture_seule_forcee = False   # ntfs-3g sur un disque laissé en veille par Windows
        self.sans_partition = False         # parted ne fait apparaître aucune partition
        self.temps = [0.0]
        self.suivant = 40
        self.sequence = 11     # diskseq : compteur du noyau, un numéro neuf à chaque branchement
        self.ecrire_montages()

    # --- Le système vu par le service ---

    def disques(self, boucles=False):
        return disques.Disques(executer=self, sysfs=self.sys, dev=self.dev, points=self.points,
                               montages=self.mountinfo, horloge=lambda: self.temps[0],
                               dormir=self.dormir, boucles=boucles)

    def dormir(self, secondes):
        self.temps[0] += secondes

    def ecrire_montages(self):
        self.mountinfo.write_text(''.join(f'{ligne}\n' for ligne in self.lignes))

    def ajouter_montage(self, numero, point, appareil, systeme='exfat', lecture_seule=False):
        mode = 'ro' if lecture_seule else 'rw'
        point = str(point).replace(' ', '\\040')
        self.lignes.append(f'{self.suivant} 25 {numero} / {point} {mode},nosuid,nodev,noexec,noatime '
                           f'shared:9 - {systeme} {appareil} {mode}')
        self.suivant += 1
        self.ecrire_montages()

    def systeme_sur(self, numero, appareil):
        """La HAKO a démarré sur ce périphérique (disque du système branché en USB)."""
        self.lignes[0] = f'22 1 {numero} / / rw,noatime shared:1 - ext4 {appareil} rw'
        self.ecrire_montages()

    def ajouter(self, nom, taille, partitions=(), *, entier=None, usb=True, port='3-1', lun=0, hote=None,
                serie=SERIE, vendeur='Samsung ', modele='PSSD T7         ', mineur=0, sequence=None,
                protege=False):
        """Un disque branché : partitions = [(taille, sortie de blkid ou None)] ; entier : blkid du disque.

        sequence : diskseq (neuf à chaque appel par défaut ; vide : pas de fichier diskseq).
        """
        hote = len(self.blocs) if hote is None else hote
        if nom.startswith('loop'):
            majeur, bloc = 7, self.sys / 'devices' / 'virtual' / 'block' / nom
        else:
            majeur = 8
            if usb:
                usb_peripherique = self.sys / CONTROLEUR / port
                ecrire(self.sys / CONTROLEUR / 'serial', 'xhci-hcd.1\n')   # concentrateur racine : piège
                ecrire(usb_peripherique / 'idVendor', '04e8\n')
                ecrire(usb_peripherique / 'idProduct', '4001\n')
                if serie:
                    ecrire(usb_peripherique / 'serial', f'{serie}\n')
                cible = usb_peripherique / f'{port}:1.0' / f'host{hote}' / f'target{hote}:0:0'
                scsi = cible / f'{hote}:0:0:{lun}'
            else:
                scsi = self.sys / SATA / f'host{hote}' / f'target{hote}:0:0' / f'{hote}:0:0:0'
            ecrire(scsi / 'vendor', f'{vendeur}\n')
            ecrire(scsi / 'model', f'{modele}\n')
            ecrire(scsi / 'delete', '')
            bloc = scsi / 'block' / nom
            lier(bloc / 'device', scsi)
        ecrire(bloc / 'size', f'{taille // 512}\n')
        ecrire(bloc / 'dev', f'{majeur}:{mineur}\n')
        ecrire(bloc / 'ro', '1\n' if protege else '0\n')
        (bloc / 'holders').mkdir(parents=True, exist_ok=True)
        if sequence is None:
            self.sequence += 1
            sequence = str(self.sequence)
        if sequence:
            ecrire(bloc / 'diskseq', f'{sequence}\n')
        lier(self.sys / 'block' / nom, bloc)
        self.blocs[nom] = bloc
        ecrire(self.dev / nom, '')
        self.numeros[str(self.dev / nom)] = f'{majeur}:{mineur}'
        if entier:
            self.blkid[str(self.dev / nom)] = entier
        for numero, (taille_partition, sortie) in enumerate(partitions, 1):
            self.ajouter_partition(nom, numero, taille_partition, sortie)

    def ajouter_partition(self, nom, numero, taille, sortie):
        partition = f'{nom}p{numero}' if nom[-1].isdigit() else f'{nom}{numero}'
        dossier = self.blocs[nom] / partition
        majeur, mineur = self.numeros[str(self.dev / nom)].split(':')
        ecrire(dossier / 'partition', f'{numero}\n')
        ecrire(dossier / 'size', f'{taille // 512}\n')
        ecrire(dossier / 'dev', f'{majeur}:{int(mineur) + numero}\n')
        (dossier / 'holders').mkdir(exist_ok=True)
        ecrire(self.dev / partition, '')
        self.numeros[str(self.dev / partition)] = f'{majeur}:{int(mineur) + numero}'
        if sortie:
            self.blkid[str(self.dev / partition)] = sortie

    def tenir(self, nom, partition=None):
        """Un autre pilote (device-mapper) prend le disque ou l'une de ses partitions."""
        dossier = self.blocs[nom] / partition if partition else self.blocs[nom]
        ecrire(dossier / 'holders' / 'dm-0', '')

    def retirer_partitions(self, nom):
        for dossier in list(self.blocs[nom].iterdir()):
            if (dossier / 'partition').exists():
                shutil.rmtree(dossier)
                (self.dev / dossier.name).unlink(missing_ok=True)
                self.blkid.pop(str(self.dev / dossier.name), None)

    def debrancher(self, nom):
        (self.sys / 'block' / nom).unlink()
        shutil.rmtree(self.blocs.pop(nom))

    def programmes(self):
        return [arguments[0] for arguments, _ in self.appels]

    # --- Les commandes ---

    def __call__(self, arguments, delai):
        arguments = list(arguments)
        self.appels.append((arguments, delai))
        programme = arguments[0]
        if programme in self.pendant:
            self.pendant[programme](arguments)
        if programme == 'blkid' and arguments[-1] in self.codes_blkid:
            return subprocess.CompletedProcess(arguments, self.codes_blkid[arguments[-1]], '', '')
        code = self.codes.get(programme)
        if isinstance(code, list):
            code = code.pop(0) if code else None
        if code is not None and not (programme == 'umount' and '--lazy' in arguments):
            return subprocess.CompletedProcess(arguments, code, '', '')
        sortie = ''
        if programme == 'blkid':
            if arguments[-1] not in self.blkid:
                return subprocess.CompletedProcess(arguments, 2, '', '')
            sortie = self.blkid[arguments[-1]]
        elif programme == 'mount':
            if not Path(arguments[-1]).is_dir():
                return subprocess.CompletedProcess(arguments, 32, '', '')
            self._monter(arguments)
        elif programme == 'umount':
            point = arguments[-1].replace(' ', '\\040')
            self.lignes = [ligne for ligne in self.lignes if ligne.split(' ')[4] != point]
            self.ecrire_montages()
        elif programme == 'wipefs':
            for appareil in arguments[2:]:
                self.blkid.pop(appareil, None)
            self.retirer_partitions(Path(arguments[-1]).name)   # wipefs relit la table (BLKRRPART)
        elif programme == 'parted' and not self.sans_partition:
            nom = Path(arguments[2]).name
            taille = int((self.blocs[nom] / 'size').read_text()) * 512 - 2 * MIO
            self.ajouter_partition(nom, 1, taille, sortie_blkid(''))
        elif programme == 'mkfs.exfat':
            etiquette = arguments[arguments.index('-L') + 1]
            self.blkid[arguments[-1]] = sortie_blkid('exfat', etiquette, '7E1F-0C2A', appareil=arguments[-1])
        return subprocess.CompletedProcess(arguments, 0, sortie, '')

    def _monter(self, arguments):
        systeme = arguments[arguments.index('-t') + 1]
        options = arguments[arguments.index('-o') + 1].split(',')
        appareil, point = arguments[-2], arguments[-1]
        if systeme == 'ntfs-3g':
            numero, systeme = '0:57', 'fuseblk'   # FUSE : numéro anonyme, la source dit le disque
        else:
            numero = self.numeros[appareil]
        self.ajouter_montage(numero, point, appareil, systeme, 'ro' in options or self.lecture_seule_forcee)
