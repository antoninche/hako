"""Disques USB branchés sur la HAKO : les voir, les ouvrir, les rendre, les préparer, les contrôler.

Utilisé par le service hakos-gestion (root) : copie de secours, photos d'une carte, clé souvenir.
Bibliothèque standard de Python seulement.

  Disques(executer, sysfs, dev, points, montages, horloge, dormir, boucles)
    .liste()                      disques USB branchés, jamais celui du système
    .liste_sure()                 la même, ou None quand mountinfo ne se lit pas (liste() rend alors [])
    .monter(disque, ecriture)     ouvre la partition principale sous points/<clé> ; lecture seule par défaut
    .point(disque)                dossier où le disque s'ouvre
    .demonter(disque)             écrit ce qui reste, puis ferme
    .ejecter(disque)              ferme, puis coupe le disque (/sys/block/<nom>/device/delete)
    .preparer(disque, etiquette)  efface tout : une partition, exFAT
    .place(point)                 (total, libre) en octets
    .reparer(disque)              contrôle léger après un débranchement

Règles :
- Détection par /sys seulement (ni udev ni lsblk) : /sys/block/sd* dont le lien « device » passe par
  un contrôleur USB. Système de fichiers, étiquette et uuid par « blkid -o export -p ».
- Jamais le disque qui porte / ou /boot/firmware, ni un disque déjà ouvert hors de nos points ou tenu
  par un autre pilote (numéros majeur:mineur et sources de /proc/self/mountinfo, dossiers holders).
  Sans mountinfo lisible : aucun disque.
- Ouverture par « mount -t <type> » pour exFAT, FAT et NTFS seulement (liste blanche) : un disque
  fabriqué ne doit atteindre aucun autre pilote du noyau.
- Chaque commande passe par executer(arguments, delai), sans shell et avec un délai.
- Un disque sur lequel un fil travaille (ouverture, préparation, contrôle) n'est pas relu par les autres
  fils : liste() rend pour lui la vue d'avant.
- Un disque dont blkid n'a rien tiré (rien reconnu, pas lu, trop long) est relu au bout d'une minute :
  un disque qui ne répond pas ne bloque ni chaque tour de veille ni les gestes sur les autres disques.
- preparer() relit le disque lui-même juste avant d'effacer, et refuse s'il ne contient plus ce que
  la famille a vu (lecture ratée gardée en mémoire, disques échangés).
- Sans mountinfo lisible, rien n'est fermé ni contrôlé, et la HAKO ne dit jamais « débranchez ».
- ErreurDisque.message est pour la famille. ErreurDisque.detail, pour le journal, ne contient que
  des mots fixes et des codes : jamais d'étiquette, de numéro de série ni de nom de fichier.

Variable d'essai : HAKOS_DISQUES_BOUCLE (vide). « 1 » fait aussi voir les périphériques boucle
/dev/loop* (disque d'essai fait d'un fichier, dans la VM). Jamais sur une box.

Lu dans le code source (28/12/2026), pas essayé : format de « blkid -o export » (util-linux 2.41,
misc-utils/blkid.c) ; codes de sortie de fsck.exfat (exfatprogs 1.2.9, fsck/fsck.c), de fsck.fat
(dosfstools 4.2, src/fsck.fat.c et src/common.c) et de ntfsfix (ntfs-3g 2022.10.3, ntfsprogs/ntfsfix.c) ;
wipefs (util-linux 2.41, misc-utils/wipefs.c) : sans --force, ouverture exclusive, donc code 1 sur un
disque encore ouvert ; ntfs-3g (src/ntfs-3g_common.c, branche edge, pas comparée à 2022.10.3) : nodev,
nosuid et noexec, qu'il ne connaît pas, passent tels quels à FUSE.
Rien n'a tourné sur un vrai Pi 5 ni dans la VM (non vérifié) : chemins de /sys d'un disque USB,
sorties réelles de blkid, options de montage acceptées dans le service durci, chargement des modules
exfat et fuse depuis le service, type de partition posé par parted, effet de « delete » sur le disque.
"""

import hashlib
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

# Systèmes de fichiers lisibles sur tout ordinateur : les seuls que la HAKO ouvre.
SYSTEMES = ('exfat', 'vfat', 'ntfs')
TYPES_MONTAGE = {'exfat': 'exfat', 'vfat': 'vfat', 'ntfs': 'ntfs-3g'}
OPTIONS_COMMUNES = ('nosuid', 'nodev', 'noexec', 'noatime')
_MASQUES = ('uid=0', 'gid=0', 'fmask=0177', 'dmask=0077')
# vfat, tz=UTC : les dates des fichiers sont lues et écrites en temps universel. Sans cette option, le
# noyau applique le décalage horaire connu au démarrage, qui ne suit pas le changement d'heure : l'heure
# des fichiers bougerait d'une heure et la copie de secours les croirait changés. D'après la
# documentation du noyau (filesystems/vfat.rst) ; non vérifié sur la box. Un ordinateur Windows lit
# les dates FAT en heure locale : l'heure d'un fichier copié par la HAKO peut y paraître décalée d'une
# ou deux heures (non vérifié).
OPTIONS = {
    'exfat': _MASQUES + ('iocharset=utf8', 'errors=remount-ro'),
    'vfat': _MASQUES + ('utf8=1', 'shortname=mixed', 'flush', 'tz=UTC', 'errors=remount-ro'),
    'ntfs': _MASQUES + ('windows_names',),
}
# Contrôle après un débranchement : réparation sûre et sans question (exFAT, FAT) ; NTFS en lecture.
CONTROLES = {'exfat': ('fsck.exfat', '-p'), 'vfat': ('fsck.vfat', '-a'), 'ntfs': ('ntfsfix', '-n')}
RELECTURE_FAT = ('fsck.vfat', '-n')
# Partition système EFI (GPT, puis MBR), que macOS et Windows mettent en tête d'un disque : jamais la
# partition principale (sinon la copie irait dans 200 Mo cachés d'un disque de Mac).
TYPES_RESERVES = frozenset({'c12a7328-f81f-11d2-ba4b-00a0c93ec93b', '0xef'})
POINTS_SYSTEME = ('/', '/boot/firmware')
NOM_PARTITION = 'HAKO'

DISQUE_USB = re.compile(r'sd[a-z]+')
DISQUE_BOUCLE = re.compile(r'loop[0-9]+')
RACINE_USB = re.compile(r'usb[0-9]+')                    # contrôleur USB (concentrateur racine)
PORT_USB = re.compile(r'[0-9]+-[0-9]+(\.[0-9]+)*')       # périphérique USB : 3-1, 1-1.2…
SCSI = re.compile(r'[0-9]+:[0-9]+:[0-9]+:([0-9]+)')      # hôte:canal:cible:LUN
ETIQUETTE = re.compile(r'[A-Za-z0-9_-](?:[A-Za-z0-9 _-]{0,9}[A-Za-z0-9_-])?')   # 11 caractères au plus
CLE_BLKID = re.compile(r'[A-Z][A-Z0-9_]*')
OCTAL = re.compile(r'\\([0-7]{3})')
NOM_SUR = re.compile(r'[^A-Za-z0-9._-]')

DELAI_LECTURE = 30
DELAI_MONTAGE = 120
DELAI_ECRITURE = 900       # sync et umount : un disque dur lent peut avoir beaucoup à écrire
DELAI_EFFACEMENT = 120     # wipefs
DELAI_PARTITIONS = 120     # parted
DELAI_ATTENTE = 30         # apparition de la nouvelle partition dans /sys et /dev
DELAI_PREPARATION = 900    # mkfs.exfat
DELAI_CONTROLE = 3600      # fsck d'un grand disque
DELAI_RELECTURE = 60       # blkid qui n'a rien reconnu : relu au bout d'une minute
CODE_DELAI, CODE_ABSENTE = 124, 127   # comme timeout(1) et le shell

# Textes pour la famille (page-et-ton.md, parties 2 et 3).
ILLISIBLE = 'La HAKO ne sait pas lire ce disque.'
DEBRANCHE = 'Ce disque n’est plus branché. Rebranchez-le, puis recommencez.'
SYSTEME = 'Ce disque est celui de la HAKO. Elle ne peut pas l’effacer.'
PROTEGE = ('Ce disque est protégé contre l’écriture. Si c’est une carte mémoire, poussez le petit '
           'loquet sur son côté, puis rebranchez-la.')
OCCUPE = 'La HAKO utilise encore ce disque. Attendez la fin du travail en cours, puis recommencez.'
OUVERTURE = ('La HAKO n’a pas pu ouvrir ce disque. Débranchez-le, attendez 10 secondes, puis '
             'rebranchez-le. Si cela revient, ce disque est peut-être abîmé\u00a0: essayez-en un autre.')
ECRITURE = 'La HAKO peut lire ce disque, mais pas écrire dessus.'
ECRITURE_WINDOWS = (ECRITURE + ' S’il vient d’un ordinateur Windows, branchez-le sur cet ordinateur, '
                    'retirez-le proprement, puis rebranchez-le sur la HAKO.')
PREPARATION_AVANT = ('La HAKO n’a pas pu préparer ce disque. Rien n’a été effacé. Débranchez-le, '
                     'rebranchez-le, puis recommencez.')
PREPARATION = ('La HAKO n’a pas pu finir de préparer ce disque. Ce qu’il contenait est peut-être déjà '
               'effacé. Débranchez-le, rebranchez-le, puis recommencez. Si cela revient, ce disque est '
               'peut-être abîmé\u00a0: essayez-en un autre.')
ABIME = ('Ce disque a un problème que la HAKO ne sait pas réparer. Rien n’est perdu sur la HAKO. '
         'Essayez un autre disque, ou écrivez-nous.')
A_VERIFIER = ('Ce disque a peut-être un problème que la HAKO ne sait pas réparer. Faites-le vérifier '
              'par un ordinateur Windows, puis rebranchez-le sur la HAKO.')
CONTROLE_IMPOSSIBLE = ('La HAKO n’a pas pu vérifier ce disque. Débranchez-le, attendez 10 secondes, '
                       'puis rebranchez-le.')
FERMETURE = ('La HAKO n’a pas pu fermer ce disque. Ne le débranchez pas encore. Attendez une minute, puis '
             'recommencez. Si cela revient, écrivez-nous.')
CHANGE = ('Ce disque a changé depuis tout à l’heure. Rien n’a été effacé. Regardez de nouveau ce qu’il '
          'contient, puis recommencez.')
EJECTE = 'Vous pouvez débrancher le disque.'


class ErreurDisque(Exception):
    """Le disque n'a pas pu servir. message : pour la famille ; detail : pour le journal."""

    def __init__(self, message, detail=''):
        super().__init__(message)
        self.message = message
        self.detail = detail


@dataclass
class Partition:
    nom: str                 # sda1 ; sda si le système de fichiers occupe le disque entier
    systeme: str             # exfat, vfat, ntfs, ext4, apfs… ; '' si rien n'est reconnu
    etiquette: str
    uuid: str
    taille: int              # octets
    type_entree: str = ''    # type dans la table de partitions (GUID en GPT, 0x.. en MBR), minuscules
    numero: str = ''         # majeur:mineur, « 8:1 »


def contenu(disque):
    """Ce que la famille a vu d'un disque : ses partitions sans leur numéro majeur:mineur.

    Le noyau peut donner un autre numéro au même disque rebranché (partitions d'un disque en boucle,
    ou d'un disque USB branché après un autre) : ce numéro ne dit rien de ce qui est écrit dessus.
    """
    return [(p.nom, p.systeme, p.etiquette, p.uuid, p.taille, p.type_entree) for p in disque.partitions]


@dataclass
class Disque:
    nom: str                 # sda
    cle: str                 # stable : numéro de série USB, sinon uuid de la partition principale
    modele: str
    taille: int              # octets
    partitions: list[Partition]
    principale: Partition | None
    protege: bool = False    # protégé contre l'écriture (loquet d'une carte mémoire)
    numero: str = ''         # majeur:mineur du disque entier

    @property
    def lisible(self):
        return self.principale is not None and self.principale.systeme in SYSTEMES


@dataclass(frozen=True)
class Montage:
    numero: str
    point: str
    lecture_seule: bool
    systeme: str
    source: str


def liste_ou_rien(disques):
    """Les disques branchés, ou None quand on ne le sait pas : liste_sure() de Disques (ou liste() d'un
    objet qui n'a qu'elle, comme ceux des essais) ; une erreur en la lisant, None aussi."""
    try:
        sure = getattr(disques, 'liste_sure', None)
        trouves = sure() if sure is not None else disques.liste()
        return None if trouves is None else list(trouves)
    except Exception:  # noqa: BLE001 : on ne sait pas ce qui est branché
        return None


def sans_debranchez(message):
    """La phrase sans son conseil « Débranchez-le, … » : quand le disque n'a pas pu être fermé, la fin dit
    « Ne le débranchez pas encore », et les deux se contrediraient."""
    debut = message.find(' Débranchez-le,')
    return message if debut < 0 else message[:debut]


def lancer(arguments, delai):
    """Lance une commande sans shell ; rend un subprocess.CompletedProcess (sortie standard en texte).

    Commande introuvable : code 127 ; trop longue : arrêtée, code 124. La sortie va dans un fichier et
    non dans un tube : un programme resté en fond (ntfs-3g après « mount ») qui garderait le tube ouvert
    ferait attendre jusqu'au délai. La sortie d'erreur est jetée (elle peut citer des noms de fichiers).
    """
    arguments = list(arguments)
    with tempfile.TemporaryFile() as sortie:
        try:
            resultat = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=sortie,
                                      stderr=subprocess.DEVNULL, timeout=delai, check=False)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(arguments, CODE_DELAI, '', '')
        except OSError:
            return subprocess.CompletedProcess(arguments, CODE_ABSENTE, '', '')
        sortie.seek(0)
        texte = sortie.read().decode('utf-8', errors='replace')
    return subprocess.CompletedProcess(arguments, resultat.returncode, texte, '')


def _controle(caractere):
    """« ^x » de blkid : x vaut @ à _ (codes 0 à 31) ou ? (code 127)."""
    return caractere == '?' or '@' <= caractere <= '_'


def decoder_blkid(texte):
    """Valeur de « blkid -o export » → texte.

    blkid (util-linux 2.41, misc-utils/blkid.c, safe_print) écrit un octet de 128 ou plus « M-x », un
    caractère de contrôle « ^x », et met « \\ » devant espace, \\, ", ', $, `, < et >. Une étiquette
    peut aussi contenir « M- » tel quel (« CAM-01 ») : une suite de « M-x » n'est décodée que si elle
    forme un caractère UTF-8 valide. Un « ^ » seul reste tel quel (aucun caractère de contrôle montré).
    """
    morceaux = []   # (octet de 128 ou plus, ou None ; texte à montrer s'il ne se décode pas)
    i = 0
    while i < len(texte):
        if texte.startswith('M-', i) and i + 2 < len(texte):
            signe, suivant = texte[i + 2], texte[i + 3:i + 4]
            if signe == '^' and suivant and _controle(suivant):
                bas, lu, fin = ord(suivant) ^ 0x40, texte[i:i + 4], i + 4
            elif signe == '\\' and suivant:
                bas, lu, fin = ord(suivant), 'M-' + suivant, i + 4
            else:
                bas, lu, fin = ord(signe), texte[i:i + 3], i + 3
            if bas < 0x80:
                morceaux.append((0x80 | bas, lu))
                i = fin
                continue
        if texte[i] == '\\' and i + 1 < len(texte):
            morceaux.append((None, texte[i + 1]))
            i += 2
            continue
        morceaux.append((None, texte[i]))
        i += 1
    resultat = []
    k = 0
    while k < len(morceaux):
        octet, lu = morceaux[k]
        longueur = 0   # octets du caractère UTF-8 que commence cet octet
        if octet is not None and 0xc2 <= octet <= 0xf4:
            longueur = 2 if octet <= 0xdf else 3 if octet <= 0xef else 4
        suite = morceaux[k:k + longueur]
        if longueur and len(suite) == longueur and all(o is not None for o, _ in suite):
            try:
                resultat.append(bytes(o for o, _ in suite).decode('utf-8'))
                k += longueur
                continue
            except UnicodeDecodeError:
                pass
        resultat.append(lu)
        k += 1
    return ''.join(resultat)


def lire_blkid(sortie):
    """Sortie de « blkid -o export -p /dev/<part> » → {'TYPE': 'exfat', 'LABEL': …}, valeurs décodées.

    Une valeur ne contient jamais de fin de ligne (blkid l'écrit « ^J ») : une ligne, une clé.
    """
    valeurs = {}
    for ligne in (sortie or '').splitlines():
        nom, egal, valeur = ligne.partition('=')
        if egal and CLE_BLKID.fullmatch(nom) and nom not in valeurs:
            valeurs[nom] = decoder_blkid(valeur)
    valeurs.pop('DEVNAME', None)
    return valeurs


def _octal(texte):
    return OCTAL.sub(lambda trouve: chr(int(trouve.group(1), 8)), texte)


def lire_montages(texte):
    """Texte de /proc/self/mountinfo → liste de Montage.

    proc(5) : champ 3 majeur:mineur, 5 point de montage, 6 options du montage, puis champs facultatifs,
    « - », type, source et options du système de fichiers. Espaces et barres obliques inverses sont
    écrits en octal (\\040, \\134). Lecture seule si l'un des deux jeux d'options le dit : après une
    erreur, « errors=remount-ro » ne change que le second.
    """
    montages = []
    for ligne in (texte or '').splitlines():
        champs = ligne.split(' ')
        try:
            separateur = champs.index('-', 6)
            numero, point, options = champs[2], champs[4], champs[5]
            systeme, source = champs[separateur + 1], champs[separateur + 2]
        except (ValueError, IndexError):
            continue
        options_systeme = champs[separateur + 3] if len(champs) > separateur + 3 else ''
        lecture_seule = 'ro' in options.split(',') or 'ro' in options_systeme.split(',')
        montages.append(Montage(numero, _octal(point), lecture_seule, systeme, _octal(source)))
    return montages


def options_montage(systeme, ecriture=False):
    """Options de « mount -o » pour exfat, vfat ou ntfs ; « ro » en tête pour la lecture seule."""
    options = OPTIONS_COMMUNES + OPTIONS[systeme]
    return ','.join(options if ecriture else ('ro',) + options)


def lire_modele(vendeur, modele):
    """vendor et model de /sys (SCSI, complétés d'espaces) → texte lisible.

    « ATA » est ce qu'écrit un boîtier USB pour un disque SATA : il ne dit rien à la famille.
    """
    vendeur, modele = ' '.join(vendeur.split()), ' '.join(modele.split())
    if vendeur in ('', 'ATA') or modele.lower().startswith(vendeur.lower()):
        return modele
    return f'{vendeur} {modele}'.strip()


def choisir_principale(partitions):
    """La partition à utiliser : la plus grande qui soit lisible, hors partition EFI.

    Sans partition lisible : la plus grande qui porte un système de fichiers (le disque sera dit
    illisible) ; sans aucune : None.
    """
    candidates = [p for p in partitions if p.type_entree not in TYPES_RESERVES and p.taille > 0]
    choix = [p for p in candidates if p.systeme in SYSTEMES] or [p for p in candidates if p.systeme]
    return max(choix, key=lambda p: p.taille) if choix else None


def calculer_cle(nom, usb, lun, principale):
    """Clé stable : numéro de série USB (avec fabricant, produit, LUN) ; sinon uuid ; sinon nom."""
    if usb and usb['serie']:
        vendeur, produit, serie = usb['vendeur'], usb['produit'], usb['serie']
        cle = f'usb-{vendeur}-{produit}-{serie}'
        return f'{cle}-{lun}' if lun else cle
    if principale is not None and principale.uuid:
        return f'uuid-{principale.uuid}'
    return f'nom-{nom}'


def nettoyer_cle(cle):
    """Clé → nom de dossier sûr : lettres, chiffres, « . », « _ », « - » ; 80 caractères au plus.

    Une clé changée pour cela reçoit la fin de son empreinte : deux clés distinctes ne donnent jamais
    le même dossier.
    """
    propre = NOM_SUR.sub('_', cle).lstrip('.')
    if propre == cle and 0 < len(propre) <= 80:
        return propre
    empreinte = hashlib.sha256(cle.encode('utf-8', errors='replace')).hexdigest()[:16]
    debut = propre[:63] or 'disque'
    return f'{debut}-{empreinte}'


def departager(disques):
    """Deux disques de même clé (numéro de série recopié d'un boîtier à l'autre) : le nom s'y ajoute."""
    compte = Counter(d.cle for d in disques)
    return [replace(d, cle=f'{d.cle}-{d.nom}') if compte[d.cle] > 1 else d for d in disques]


def _impossible(code):
    return code in (CODE_DELAI, CODE_ABSENTE) or code < 0


def lire_controle(systeme, code, relecture=None):
    """Code de sortie du contrôle → 'propre', 'repare', 'abime', 'a_verifier' ou 'impossible'.

    relecture : code de « fsck.vfat -n » lancé après un « fsck.vfat -a » qui a rendu 1.
    """
    if _impossible(code):
        return 'impossible'
    if systeme == 'exfat':
        # exfatprogs 1.2.9 (fsck/fsck.c) : 0 rien, 1 corrigé, 4 erreurs restantes, 8 disque pas ouvert.
        if code >= 8:
            return 'impossible'
        if code & 4:
            return 'abime'
        return 'repare' if code else 'propre'
    if systeme == 'vfat':
        # dosfstools 4.2 : 0 rien ; 1 changements écrits, mais aussi tout arrêt sur une erreur (die) ;
        # 2 mauvais arguments. D'où la relecture sans rien écrire : 0 veut dire réparé pour de bon.
        if code == 0:
            return 'propre'
        if code != 1 or relecture is None or _impossible(relecture):
            return 'impossible'
        return 'repare' if relecture == 0 else 'abime'
    # ntfsfix -n (ntfs-3g 2022.10.3, ntfsprogs/ntfsfix.c) ne répare rien : 0 rien vu, 1 problème ou
    # disque pas lu. Que Windows regarde le disque.
    return 'propre' if code == 0 else 'a_verifier'


def _retirer_dossier(dossier):
    try:
        Path(dossier).rmdir()
    except OSError:
        pass


def _tout(disque):
    """Les partitions du disque et le disque entier (un montage peut venir de l'un ou de l'autre)."""
    return [*disque.partitions, Partition(disque.nom, '', '', '', 0, numero=disque.numero)]


class Disques:
    """Disques USB vus par /sys. Sûr entre fils : un verrou par disque, un pour la mémoire de blkid."""

    def __init__(self, executer=None, sysfs=Path('/sys'), dev=Path('/dev'), points=Path('/run/hakos-disques'),
                 montages=Path('/proc/self/mountinfo'), horloge=time.monotonic, dormir=time.sleep,
                 boucles=None):
        self._lancer = executer or lancer
        self.sysfs = Path(sysfs)
        self.dev = Path(dev)
        self.points = Path(points)
        self.montages = Path(montages)
        self._horloge = horloge
        self._dormir = dormir
        self._boucles = os.environ.get('HAKOS_DISQUES_BOUCLE') == '1' if boucles is None else boucles
        # (disque, diskseq, génération, partition, taille) → (valeurs, sûr, heure)
        self._memoire = {}
        self._generations = Counter()   # par disque : une lecture commencée avant _oublier ne sert plus
        self._vus = {}                # nom → dernier Disque lu, rendu quand un autre fil y travaille
        self._verrou_memoire = threading.Lock()
        self._verrous = {}
        self._verrou_verrous = threading.Lock()

    # --- Lecture de /sys et de mountinfo ---

    def _lire(self, chemin):
        try:
            return Path(chemin).read_text(encoding='utf-8', errors='replace').strip()
        except OSError:
            return ''

    def _octets(self, chemin):
        secteurs = self._lire(chemin)
        return int(secteurs) * 512 if secteurs.isdigit() else 0

    def _noms_block(self):
        try:
            return sorted(entree.name for entree in (self.sysfs / 'block').iterdir())
        except OSError:
            return []

    def _noms_partitions(self, nom):
        """Partitions d'après /sys (sda1, sda2… ; loop0p1…), dans l'ordre de la table."""
        trouvees = []
        try:
            entrees = list((self.sysfs / 'block' / nom).iterdir())
        except OSError:
            return []
        for entree in entrees:
            numero = self._lire(entree / 'partition')
            if entree.name.startswith(nom) and numero.isdigit():
                trouvees.append((int(numero), entree.name))
        return [nom_partition for _, nom_partition in sorted(trouvees)]

    def _identites(self, nom):
        """(numéros, noms) du disque et de ses partitions, d'après /sys."""
        noms = {nom, *self._noms_partitions(nom)}
        base = self.sysfs / 'block' / nom
        numeros = {self._lire(base / 'dev')} | {self._lire(base / p / 'dev') for p in noms - {nom}}
        numeros.discard('')
        return numeros, noms

    def _tenu(self, nom):
        """Vrai si un autre pilote (device-mapper, md…) tient le disque ou l'une de ses partitions."""
        base = self.sysfs / 'block' / nom
        for dossier in (base, *(base / p for p in self._noms_partitions(nom))):
            try:
                if any((dossier / 'holders').iterdir()):
                    return True
            except OSError:
                pass
        return False

    def _presents(self):
        """(numéros, noms) de tous les périphériques bloc présents."""
        numeros, noms = set(), set()
        for nom in self._noms_block():
            autres_numeros, autres_noms = self._identites(nom)
            numeros |= autres_numeros
            noms |= autres_noms
        return numeros, noms

    def _lire_montages(self):
        try:
            return lire_montages(self.montages.read_text(encoding='utf-8', errors='replace'))
        except OSError:
            return None

    def _a_nous(self, montage):
        return Path(montage.point).is_relative_to(self.points)

    def _source(self, montage):
        prefixe = f'{self.dev}/'
        return montage.source[len(prefixe):] if montage.source.startswith(prefixe) else None

    def _peripheriques(self, montages):
        """(numéros, noms) des périphériques d'une liste de montages (ntfs-3g : numéro 0:N, source)."""
        numeros, noms = set(), set()
        for montage in montages:
            numeros.add(montage.numero)
            nom = self._source(montage)
            if nom:
                noms.add(nom)
        return numeros, noms

    def _de(self, montage, partitions):
        nom = self._source(montage)
        return any(montage.numero == p.numero or nom == p.nom for p in partitions)

    def _present(self, montage, presents):
        return montage.numero in presents[0] or self._source(montage) in presents[1]

    # --- blkid, avec mémoire tant que le disque ne change pas (diskseq : un numéro par branchement) ---

    def _blkid(self, nom, memoire):
        if memoire is not None:
            with self._verrou_memoire:
                connu = self._memoire.get(memoire)
            if connu is not None and (connu[1] or self._horloge() - connu[2] < DELAI_RELECTURE):
                return connu[0]
        resultat = self._lancer(['blkid', '-o', 'export', '-p', str(self.dev / nom)], DELAI_LECTURE)
        valeurs = lire_blkid(resultat.stdout) if resultat.returncode == 0 else {}
        # 0 : lu, gardé ; 2 : rien de reconnu, ou disque pas ouvert ; 8 : plusieurs systèmes à la fois ;
        # délai dépassé : disque qui ne répond pas. 2, 8 et le délai sont relus au bout d'une minute
        # (sinon chaque liste() attendrait de nouveau 30 s par partition). Une autre erreur n'est pas gardée.
        if memoire is not None and resultat.returncode in (0, 2, 8, CODE_DELAI):
            with self._verrou_memoire:
                self._memoire[memoire] = (valeurs, resultat.returncode == 0, self._horloge())
        return valeurs

    def _oublier(self, nom):
        with self._verrou_memoire:
            self._generations[nom] += 1
            for cle in [c for c in self._memoire if c[0] == nom]:
                del self._memoire[cle]

    def _ranger_memoire(self, noms):
        sequences = {nom: self._lire(self.sysfs / 'block' / nom / 'diskseq') for nom in noms}
        with self._verrou_memoire:
            for cle in [c for c in self._memoire
                        if sequences.get(c[0]) != c[1] or self._generations[c[0]] != c[2]]:
                del self._memoire[cle]
            for nom in [n for n in self._vus if n not in sequences]:
                del self._vus[nom]

    def _partition(self, disque, nom, dossier, sequence):
        taille = self._octets(dossier / 'size')
        memoire = None
        if sequence:
            with self._verrou_memoire:
                memoire = (disque, sequence, self._generations[disque], nom, taille)
        infos = self._blkid(nom, memoire)
        return Partition(nom, infos.get('TYPE', ''), infos.get('LABEL', ''), infos.get('UUID', ''), taille,
                         infos.get('PART_ENTRY_TYPE', '').lower(), self._lire(dossier / 'dev'))

    # --- Les disques ---

    def _passe_par_usb(self, chemin):
        try:
            relatif = chemin.relative_to(self.sysfs.resolve())
        except ValueError:
            return False
        return any(RACINE_USB.fullmatch(partie) for partie in relatif.parts)

    def _usb(self, chemin):
        """Fabricant, produit et numéro de série du périphérique USB parent.

        Le concentrateur racine (usb3) a aussi un fichier serial, le même pour tous les disques : on
        s'arrête au premier dossier « 3-1 », qu'il ait un numéro de série ou non.
        """
        racine = self.sysfs.resolve()
        for dossier in (chemin, *chemin.parents):
            if dossier == racine:
                break
            if PORT_USB.fullmatch(dossier.name):
                return {'serie': self._lire(dossier / 'serial'), 'vendeur': self._lire(dossier / 'idVendor'),
                        'produit': self._lire(dossier / 'idProduct')}
        return None

    def _lire_disque(self, nom, occupes):
        """Le disque s'il est à montrer ; None sinon (pas USB, vide, disque du système, pris ailleurs)."""
        base = self.sysfs / 'block' / nom
        taille = self._octets(base / 'size')
        if not taille:
            return None   # lecteur de cartes vide, disque qui disparaît
        numeros, noms = self._identites(nom)
        if numeros & occupes[0] or noms & occupes[1] or self._tenu(nom):
            return None
        usb, lun, modele = None, 0, 'Disque d’essai'
        if DISQUE_USB.fullmatch(nom):
            try:
                peripherique = (base / 'device').resolve(strict=True)
            except OSError:
                return None
            if not self._passe_par_usb(peripherique):
                return None
            usb = self._usb(peripherique)
            trouve = SCSI.fullmatch(peripherique.name)
            lun = int(trouve.group(1)) if trouve else 0
            modele = lire_modele(self._lire(peripherique / 'vendor'), self._lire(peripherique / 'model'))
        sequence = self._lire(base / 'diskseq')
        partitions = [self._partition(nom, p, base / p, sequence) for p in self._noms_partitions(nom)]
        if not partitions:
            entier = self._partition(nom, nom, base, sequence)   # clé sans table de partitions
            if entier.systeme:
                partitions = [entier]
        principale = choisir_principale(partitions)
        return Disque(nom, calculer_cle(nom, usb, lun, principale), modele, taille, partitions, principale,
                      self._lire(base / 'ro') == '1', self._lire(base / 'dev'))

    def liste(self):
        """Disques USB branchés, triés par nom. Jamais le disque du système ni un disque pris ailleurs."""
        trouves = self.liste_sure()
        return [] if trouves is None else trouves   # sans savoir quel est le disque du système, rien

    def liste_sure(self):
        """Comme liste(), mais None quand les montages ne se lisent pas (ou sans celui de /) : alors on ne
        sait pas ce qui est branché, et « aucun disque » ne doit pas passer pour « disque débranché »
        (consigne « Ne débranchez pas encore », liste_ou_rien)."""
        montages = self._lire_montages()
        if montages is None or not any(m.point == '/' for m in montages):
            return None
        occupes = self._peripheriques([m for m in montages if not self._a_nous(m)])
        noms = self._noms_block()
        trouves = []
        for nom in noms:
            if not (DISQUE_USB.fullmatch(nom) or (self._boucles and DISQUE_BOUCLE.fullmatch(nom))):
                continue
            verrou = self._verrou(nom)
            if verrou.acquire(blocking=False):   # libre, ou tenu par ce fil-ci
                try:
                    disque = self._lire_disque(nom, occupes)
                    with self._verrou_memoire:
                        self._vus[nom] = disque
                finally:
                    verrou.release()
            else:
                # Un autre fil l'ouvre, le prépare ou le contrôle : la vue d'avant, sans relire un disque
                # qui change (une lecture faite au milieu d'un effacement ne doit pas rester en mémoire).
                with self._verrou_memoire:
                    disque = self._vus.get(nom)
            if disque is not None:
                trouves.append(disque)
        self._ranger_memoire(noms)
        return departager(trouves)

    def _relire(self, disque):
        """Le même disque, relu : None s'il est parti ou si un autre a pris son nom."""
        return next((d for d in self.liste() if d.nom == disque.nom and d.cle == disque.cle), None)

    def _verrou(self, nom):
        with self._verrou_verrous:
            return self._verrous.setdefault(nom, threading.RLock())

    def point(self, disque):
        return self.points / nettoyer_cle(disque.cle)

    # --- Ouvrir et fermer ---

    def _fermer(self, montage, presents):
        """Écrit puis ferme ; un disque arraché (plus dans /sys) est détaché sans attendre."""
        if self._present(montage, presents):
            self._lancer(['sync', '--file-system', montage.point], DELAI_ECRITURE)
            resultat = self._lancer(['umount', montage.point], DELAI_ECRITURE)
            if resultat.returncode != 0:
                raise ErreurDisque(OCCUPE, f'umount : code {resultat.returncode}')
        else:
            self._lancer(['umount', '--lazy', montage.point], DELAI_LECTURE)
        if self._a_nous(montage):
            _retirer_dossier(montage.point)

    def monter(self, disque, ecriture=False):
        """Ouvre la partition principale ; rend son point.

        Déjà ouverte au bon endroit : rien ne change. Ouverte en écriture alors que la lecture seule est
        demandée : elle reste ouverte en écriture (ne jamais couper une copie en cours pour regarder).
        """
        with self._verrou(disque.nom):
            actuel = self._relire(disque)
            if actuel is None:
                raise ErreurDisque(DEBRANCHE, 'ouverture : disque absent')
            if not actuel.lisible:
                raise ErreurDisque(ILLISIBLE, 'ouverture : système de fichiers refusé')
            if ecriture and actuel.protege:
                raise ErreurDisque(PROTEGE, 'ouverture : disque protégé')
            partition = actuel.principale
            point = self.point(actuel)
            montages = self._lire_montages() or []
            if any(m.point == str(point) and self._de(m, [partition]) and not (ecriture and m.lecture_seule)
                   for m in montages):
                return point
            presents = self._presents()
            for montage in reversed(montages):
                # Ouverte autrement, ailleurs sous nos points, ou point pris par un disque arraché.
                if self._de(montage, [partition]) or montage.point == str(point):
                    self._fermer(montage, presents)
            self.points.mkdir(mode=0o700, parents=True, exist_ok=True)
            point.mkdir(mode=0o700, exist_ok=True)
            commande = ['mount', '-t', TYPES_MONTAGE[partition.systeme], '-o',
                        options_montage(partition.systeme, ecriture),
                        str(self.dev / partition.nom), str(point)]
            if ecriture:
                commande.insert(1, '-w')   # jamais de repli en lecture seule sans le dire
            resultat = self._lancer(commande, DELAI_MONTAGE)
            if resultat.returncode != 0:
                _retirer_dossier(point)
                raise ErreurDisque(OUVERTURE, f'mount : code {resultat.returncode}')
            ouverts = [m for m in self._lire_montages() or [] if m.point == str(point)]
            if not ouverts:
                _retirer_dossier(point)
                raise ErreurDisque(OUVERTURE, 'mount : point absent après ouverture')
            if ecriture and ouverts[-1].lecture_seule:
                # ntfs-3g ouvre en lecture seule un disque que Windows a laissé en veille prolongée
                # (page de ntfs-3g ; non vérifié avec « mount -w »).
                self._fermer(ouverts[-1], self._presents())
                message = ECRITURE_WINDOWS if partition.systeme == 'ntfs' else ECRITURE
                raise ErreurDisque(message, 'mount : ouvert en lecture seule')
            return point

    def _demonter(self, disque, actuel):
        montages = self._lire_montages()
        if montages is None:
            # Sans savoir ce qui est ouvert, rien n'est fermé : ejecter() ne doit pas dire « débranchez ».
            raise ErreurDisque(FERMETURE, 'fermeture : montages illisibles')
        points = {str(self.point(disque))}
        partitions = []
        if actuel is not None:
            points.add(str(self.point(actuel)))
            partitions = _tout(actuel)
        presents = self._presents()
        for montage in reversed(montages):
            if montage.point in points or self._de(montage, partitions):
                self._fermer(montage, presents)

    def demonter(self, disque):
        """Écrit ce qui reste puis ferme tout ce qui est ouvert de ce disque (ou sous son point)."""
        with self._verrou(disque.nom):
            self._demonter(disque, self._relire(disque))

    def ejecter(self, disque):
        """Écrit, ferme, puis coupe le disque ; rend la phrase pour la famille."""
        with self._verrou(disque.nom):
            actuel = self._relire(disque)
            self._demonter(disque, actuel)
            if actuel is not None:
                coupure = self.sysfs / 'block' / actuel.nom / 'device' / 'delete'
                if coupure.exists():   # pas pour un périphérique boucle
                    try:
                        coupure.write_text('1')
                    except OSError:
                        pass   # déjà fermé et écrit : le débrancher ne perd rien
            self._oublier(disque.nom)
            return EJECTE

    def place(self, point):
        """(total, libre) en octets, sur un disque ouvert."""
        point = str(point)
        if not any(m.point == point for m in self._lire_montages() or []):
            raise ErreurDisque(DEBRANCHE, 'place : disque pas ouvert')
        try:
            mesure = os.statvfs(point)
        except OSError as erreur:
            raise ErreurDisque(DEBRANCHE, f'place : code {erreur.errno}') from erreur
        return mesure.f_blocks * mesure.f_frsize, mesure.f_bavail * mesure.f_frsize

    # --- Préparer et contrôler ---

    def _etape(self, commande, delai):
        resultat = self._lancer(commande, delai)
        if resultat.returncode != 0:
            raise ErreurDisque(PREPARATION, f'{commande[0]} : code {resultat.returncode}')

    def _attendre_partition(self, nom):
        echeance = self._horloge() + DELAI_ATTENTE
        while True:
            partitions = self._noms_partitions(nom)
            if len(partitions) == 1 and (self.dev / partitions[0]).exists():
                return partitions[0]
            if self._horloge() >= echeance:
                raise ErreurDisque(PREPARATION, 'préparation : nouvelle partition absente')
            self._dormir(0.5)

    def preparer(self, disque, etiquette='HAKO'):
        """Efface tout le disque : une table GPT, une partition, exFAT. Rend le disque relu.

        disque : celui que la famille a vu et dont elle a confirmé l'effacement. Il est relu sur le disque
        lui-même (pas en mémoire) ; s'il ne contient plus les mêmes partitions, rien n'est effacé.
        La clé peut changer (disque sans numéro de série : clé tirée de l'uuid, nouveau après).
        """
        if not ETIQUETTE.fullmatch(etiquette):
            raise ValueError('étiquette refusée : 11 lettres, chiffres, espaces, - ou _')
        with self._verrou(disque.nom):
            montages = self._lire_montages()
            if montages is None or not any(m.point == '/' for m in montages):
                raise ErreurDisque(PREPARATION_AVANT, 'préparation : montages illisibles')
            systeme = self._peripheriques([m for m in montages if m.point in POINTS_SYSTEME])
            numeros, noms = self._identites(disque.nom)
            if numeros & systeme[0] or noms & systeme[1]:
                raise ErreurDisque(SYSTEME, 'préparation : disque du système refusé')
            self._oublier(disque.nom)   # relu sur le disque : une lecture ratée gardée ne compte pas
            actuel = self._relire(disque)
            if actuel is None:
                raise ErreurDisque(DEBRANCHE, 'préparation : disque absent ou changé')
            if contenu(actuel) != contenu(disque):
                # Ce n'est plus ce que la famille a vu : disque qui répond enfin, ou deux disques au même
                # numéro de série rebranchés dans l'autre ordre (même nom, même clé, autre contenu).
                raise ErreurDisque(CHANGE, 'préparation : contenu différent de celui montré')
            if actuel.protege:
                raise ErreurDisque(PROTEGE, 'préparation : disque protégé')
            self._demonter(disque, actuel)
            try:
                return self._effacer(actuel, etiquette)
            finally:
                self._oublier(actuel.nom)

    def _effacer(self, actuel, etiquette):
        nom = actuel.nom
        entier = str(self.dev / nom)
        # Les partitions d'abord, puis le disque : wipefs sur le disque n'efface que la table, et une
        # ancienne signature restée dans une partition rendrait la suivante ambiguë pour blkid.
        anciennes = [str(self.dev / p.nom) for p in actuel.partitions if p.nom != nom]
        self._etape(['wipefs', '--all', *anciennes, entier], DELAI_EFFACEMENT)
        # Sans type, parted pose le type « Linux » (GPT) : Windows cache alors la partition. msftdata
        # pose « Microsoft basic data », que Windows, macOS et Linux lisent (non vérifié sur la box :
        # relever PART_ENTRY_TYPE=ebd0a0a2-b9e5-4433-87c0-68b6b72699c7).
        self._etape(['parted', '--script', entier, 'mklabel', 'gpt', 'mkpart', NOM_PARTITION, '1MiB', '100%',
                     'set', '1', 'msftdata', 'on'], DELAI_PARTITIONS)
        self._lancer(['udevadm', 'settle', '--timeout=30'], DELAI_LECTURE)
        partition = self._attendre_partition(nom)
        self._etape(['mkfs.exfat', '-L', etiquette, str(self.dev / partition)], DELAI_PREPARATION)
        self._oublier(nom)
        nouveau = next((d for d in self.liste() if d.nom == nom), None)
        if nouveau is None or nouveau.principale is None or nouveau.principale.systeme != 'exfat':
            raise ErreurDisque(PREPARATION, 'préparation : disque illisible ensuite')
        return nouveau

    def reparer(self, disque):
        """Contrôle léger après un débranchement ; rend 'propre' ou 'repare'. Jamais sur un disque ouvert."""
        with self._verrou(disque.nom):
            actuel = self._relire(disque)
            if actuel is None:
                raise ErreurDisque(DEBRANCHE, 'contrôle : disque absent')
            if not actuel.lisible:
                raise ErreurDisque(ILLISIBLE, 'contrôle : système de fichiers refusé')
            partition = actuel.principale
            presents = self._presents()
            for montage in reversed(self._lire_montages() or []):
                if montage.point == str(self.point(actuel)) and not self._present(montage, presents):
                    self._fermer(montage, presents)   # reste d'un débranchement en pleine copie
            restants = self._lire_montages()
            if restants is None:   # sans savoir s'il est ouvert, jamais de contrôle
                raise ErreurDisque(CONTROLE_IMPOSSIBLE, 'contrôle : montages illisibles')
            if any(self._de(m, _tout(actuel)) for m in restants):
                raise ErreurDisque(OCCUPE, 'contrôle : disque ouvert')
            if actuel.protege and partition.systeme != 'ntfs':
                raise ErreurDisque(PROTEGE, 'contrôle : disque protégé')
            base = self.sysfs / 'block' / actuel.nom
            sequence = self._lire(base / 'diskseq')
            chemin = str(self.dev / partition.nom)
            programme, option = CONTROLES[partition.systeme]
            resultat = self._lancer([programme, option, chemin], DELAI_CONTROLE)
            relecture = None
            if partition.systeme == 'vfat' and resultat.returncode == 1:
                relecture = self._lancer([*RELECTURE_FAT, chemin], DELAI_CONTROLE).returncode
            self._oublier(actuel.nom)
            if not base.exists() or self._lire(base / 'diskseq') != sequence:
                # Débranché pendant le contrôle : le code dit seulement que le disque a disparu.
                raise ErreurDisque(DEBRANCHE, 'contrôle : disque parti pendant le contrôle')
            verdict = lire_controle(partition.systeme, resultat.returncode, relecture)
            if verdict in ('propre', 'repare'):
                return verdict
            message = {'abime': ABIME, 'a_verifier': A_VERIFIER}.get(verdict, CONTROLE_IMPOSSIBLE)
            detail = f'{programme} : code {resultat.returncode}'
            raise ErreurDisque(message, detail if relecture is None else f'{detail}, relecture {relecture}')
