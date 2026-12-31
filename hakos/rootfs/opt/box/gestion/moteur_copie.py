"""Moteur de la copie de secours de « Gérer ma HAKO », et de la remise de fichiers dans la HAKO.

Le module de la copie de secours (conception, § 7.2) lui donne des sources, le disque monté et les deux
fonctions d'un travail long (avancement, arret) ; le moteur ne connaît ni Docker, ni Immich, ni
Nextcloud, ni le service. Bibliothèque standard de Python seulement. Aucune variable HAKOS_* : tout
passe en paramètre, et les essais (tests/gestion_moteur) lui donnent des dossiers provisoires.

Ce qu'il écrit sous HAKO/, à la racine du disque :
  Photos/<Prénom>/…, Fichiers/<Prénom>/…  sources de sorte « photos » et « fichiers »
  .hako/immich/…                          sources de sorte « technique »
  Anciennes versions/<AAAA-MM-JJ>/…       fichiers remplacés ou disparus de la HAKO, même chemin
  LISEZ-MOI.txt                           ce qu'est ce disque, pour la famille
  .hako/copie.json                        « en cours », puis « complete » (ou « a refaire »)
  .hako/empreintes.json                   chemin → taille, date, sha256, chemin source
  .hako/empreintes-en-cours.jsonl         fichiers copiés par une copie pas encore finie (reprise)
  .hako/noms-modifies.txt                 noms changés pour le disque
Il ne touche jamais à .hako/disque.json ni aux bases (écrits par le module).

Les étapes (copie_de_secours les enchaîne) :
  lire_manifeste(racine)                               empreintes d'avant, journal compris
  planifier(sources, racine, systeme, manifeste)       ce qu'il faut copier et mettre de côté
  liberer_place(racine, besoin)                        efface les plus vieilles « Anciennes versions »
  copier(plan, date, avancement, arret)                copie, relecture, fichiers de .hako
  verifier_echantillon(racine, manifeste, part, alea)  relecture d'une part de la copie (chaque mois)
  copier_vers_hako(source, destination, …)             sens inverse, sans rien écraser

Règles :
- Noms adaptés au disque (exFAT, FAT32, NTFS en windows_names) par nom_pour_disque ; deux noms
  qui ne diffèrent que par la casse reçoivent « (2) », « (3) »…, de façon stable d'une copie à
  l'autre : le manifeste dit quel nom avait chaque fichier et chaque dossier.
- Un fichier est recopié s'il manque, ou si sa taille ou sa date (à 2 s près) a changé. L'ancienne
  version part dans « Anciennes versions » avant toute écriture ; un fichier disparu de la HAKO
  aussi. Rien d'autre n'est effacé sur le disque que les plus vieilles « Anciennes versions » quand
  la place manque, les restes « .hako-partiel » d'une copie coupée et les dossiers vidés par la mise
  de côté.
- Chaque copie passe par « <nom>.hako-partiel » (SHA-256 au passage, date posée, fsync, renommage),
  puis est relue sur le disque (posix_fadvise DONTNEED avant) ; un écart est recopié une fois et
  rendu dans le bilan.
- Lecture par blocs de 1 Mio ; en mémoire, une ligne courte par fichier, jamais leur contenu.
- Liens symboliques jamais suivis : ignorés sur la HAKO, mis de côté sur le disque. Le dossier d'une
  source qui manque ou qui est un lien laisse sa copie d'avant telle quelle (rien n'est mis de côté).
- Remise dans la HAKO (copier_dossier) : chaque écriture se fait dans un dossier déjà ouvert, jamais
  par un chemin, car Nextcloud écrit dans les mêmes dossiers. Pour la lecture des dossiers de la HAKO
  (copie de secours), seul le dernier élément de chaque chemin est ouvert sans suivre de lien : un
  dossier intermédiaire remplacé par un lien pendant la copie n'est pas détecté (limite connue).
- ErreurCopie.message est pour la famille ; ErreurCopie.detail, pour le journal, n'a que des mots
  fixes et des codes. Le moteur n'écrit rien dans le journal du service.

Non vérifié (rien n'a tourné sur un vrai Pi 5 ni dans la VM) : ce que fait le pilote exfat du noyau de
deux noms qui ne diffèrent que par la casse ou par la forme Unicode (la clé de comparaison est
volontairement large) ; f_frsize de statvfs égal à la taille d'un bloc d'exFAT ; fsync d'un dossier
par ntfs-3g ; fsync d'un fichier d'exFAT qui écrit aussi son entrée de dossier ; heure des fichiers
sur FAT32 après un changement d'heure (montage sans tz=UTC) ; effet de posix_fadvise sur un disque
FUSE (ntfs-3g) ; erreur rendue par os.link sur exFAT ou FAT32 (copier_dossier vers un disque).
"""

import contextlib
import errno
import hashlib
import json
import math
import os
import posixpath
import re
import secrets
import shutil
import stat
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from itertools import groupby
from pathlib import Path
from typing import NamedTuple

SYSTEMES = ('exfat', 'vfat', 'ntfs')
SORTES = ('photos', 'fichiers', 'technique')
DOSSIER = 'HAKO'
TECHNIQUE = '.hako'
ANCIENNES = 'Anciennes versions'
LISEZ_MOI = 'LISEZ-MOI.txt'
EMPREINTES = 'empreintes.json'
JOURNAL = 'empreintes-en-cours.jsonl'
ETAT = 'copie.json'
NOMS = 'noms-modifies.txt'
IDENTITE = 'disque.json'        # écrit par le module ; jamais touché ici
# Plafonds des fichiers de .hako lus en entier : un disque abîmé ou piégé ne doit pas remplir la mémoire
# de hakos-gestion (MemoryMax=1G). Une ligne d'empreinte fait 150 à 300 octets : 128 Mio, c'est plus de
# 400 000 fichiers ; au-delà, la copie relit les deux côtés au lieu de se fier au manifeste.
MANIFESTE_MAX = 128 * 1024 * 1024
ETAT_MAX = 1024 * 1024
# .hako/copie.json n'a que trois niveaux (état, nombres, vérification) : au-delà, il est abîmé ou piégé.
ETAT_PROFONDEUR_MAX = 8
# Remise et copie de dossiers : un système de fichiers abîmé (FAT) peut montrer un dossier dans lui-même.
# Un dossier déjà vu (même disque, même numéro) n'est pas relu, et rien n'est lu au-delà de 64 niveaux.
PROFONDEUR_MAX = 64
METADONNEES = (EMPREINTES, JOURNAL, ETAT, NOMS, IDENTITE)
PARTIEL = '.hako-partiel'
PROVISOIRE = re.compile(r'\.[0-9a-f]{16}\.hako-partiel')
JOUR = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
NUMERO = re.compile(r' \(([1-9][0-9]{0,8})\)')
A_REMPLACER = re.compile('["*/:<>?\\\\|\x00-\x1f\x7f-\x9f\ud800-\udfff]')
SURROGAT = re.compile('[\ud800-\udfff]')

BLOC = 1024 * 1024                  # lecture et écriture par blocs de 1 Mio
TRANCHE = 256 * BLOC                # dans un gros fichier : avancement et arrêt toutes les 256 Mio
LIMITE_FAT32 = 4 * 1024 ** 3 - 1    # plus grande taille d'un fichier en FAT32 (4 Gio moins un octet)
TOLERANCE = 2.0                     # secondes : FAT garde l'heure à 2 s près
LONGUEUR = 255                      # unités UTF-16 (exFAT, FAT32, NTFS) et octets UTF-8 (ext4 de la HAKO)
EXTENSION_MAX = 16                  # au-delà, ce qui suit le dernier point n'est pas une extension
FSYNC_JOURNAL = 32                  # fichiers copiés entre deux fsync du journal
MARGE = 64 * BLOC                   # place gardée en plus : fichiers de .hako, dossiers
MARGE_PAR_FICHIER = 1024            # empreintes.json, journal et entrée de dossier, par fichier
CONSEIL = 1.2                       # disque conseillé : au moins 1,2 fois ce que la copie demande
TAILLES_DISQUES = (500 * 10 ** 9, *(n * 10 ** 12 for n in (1, 2, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 24)))

# Noms réservés de Windows, avec ou sans extension. COM0, LPT0 et les chiffres en exposant en plus,
# par prudence : la page de Microsoft « Naming Files » les cite aussi (non relu pour ce fichier).
RESERVES = frozenset({'CON', 'PRN', 'AUX', 'NUL'}
                     | {f'{port}{chiffre}' for port in ('COM', 'LPT') for chiffre in '0123456789¹²³'})
ESPACE = '\u00a0'                   # espace insécable : avant « : », entre un nombre et son unité
MILLIER = '\u202f'                  # espace fine insécable entre les milliers, comme la page d'accueil
O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
O_DOSSIER = os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW     # un vrai dossier, jamais un lien

ETAPE_PREPARATION = 'Préparation'
ETAPES = {'photos': 'Copie des photos et des vidéos', 'fichiers': 'Copie des fichiers',
          'technique': 'Copie de ce qu’il faut pour tout remettre'}
ETAPE_VERIFICATION = 'Vérification'
ETAPE_COPIE = 'Copie des fichiers'
ETAPE_REMISE = 'Remise des fichiers'
MOTS = {'photos': ('photo copiée', 'photos copiées'), 'fichiers': ('fichier copié', 'fichiers copiés'),
        'technique': ('élément copié', 'éléments copiés'), 'relus': ('fichier relu', 'fichiers relus'),
        'remis': ('fichier remis', 'fichiers remis'), 'recopies': ('fichier recopié', 'fichiers recopiés')}
MOIS = ('janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre',
        'novembre', 'décembre')

# Textes pour la famille (page-et-ton.md, parties 2 et 4.1).
ARRET = 'Copie arrêtée à votre demande. La prochaine copie reprendra là où elle s’est arrêtée.'
ARRET_VERIFICATION = ('Vérification arrêtée à votre demande. Les photos et les fichiers du disque n’ont pas '
                      'été touchés.')
ARRET_REMISE = 'Arrêté à votre demande. Les fichiers déjà remis restent dans la HAKO.'
PLEIN = (f'Le disque de secours est plein{ESPACE}: la copie n’a pas pu aller au bout. Rien n’est perdu '
         'sur la HAKO. Prenez un disque plus grand.')
PROBLEME = ('Le disque de secours a eu un problème pendant la copie. Rien n’est perdu sur la HAKO. '
            f'Débranchez-le, rebranchez-le, puis appuyez sur «{ESPACE}Recommencer la copie{ESPACE}». '
            f'Si cela revient, ce disque est peut-être abîmé{ESPACE}: essayez-en un autre.')
PLEIN_VERIFICATION = (f'Le disque de secours est plein{ESPACE}: la vérification n’a pas pu aller au bout. '
                      'Rien n’est perdu sur la HAKO.')
PROBLEME_VERIFICATION = ('Le disque de secours a eu un problème pendant la vérification. Rien n’est perdu '
                         'sur la HAKO. Débranchez-le, rebranchez-le, puis appuyez sur '
                         f'«{ESPACE}Vérifier la copie maintenant{ESPACE}». Si cela revient, ce disque est '
                         f'peut-être abîmé{ESPACE}: essayez-en un autre.')
INUTILISABLE = ('La HAKO ne peut pas ranger sa copie sur ce disque. Préparez-le pour la HAKO, '
                'ou essayez un autre disque.')
PLEIN_HAKO = 'La HAKO n’a plus assez de place pour ces fichiers. Rien n’a été effacé.'
PROBLEME_HAKO = 'La HAKO n’a pas pu ranger ces fichiers. Rien n’a été effacé. Si cela revient, écrivez-nous.'
PLEIN_DISQUE = (f'Le disque est plein{ESPACE}: la copie n’a pas pu aller au bout. Rien n’est perdu '
                'sur la HAKO.')
PROBLEME_DISQUE = ('Le disque a eu un problème pendant la copie. Rien n’est perdu sur la HAKO. '
                   'Débranchez-le, rebranchez-le, puis recommencez.')


class Interruption(Exception):
    """Arrêt demandé (arret() vrai) ; message pour la famille. Le service peut donner la sienne."""


class ErreurCopie(Exception):
    """La copie n'a pas pu aller au bout. cause : mot fixe ; message : pour la famille ; detail : journal."""

    def __init__(self, cause, message, detail=''):
        super().__init__(cause)
        self.cause = cause
        self.message = message
        self.detail = detail or cause


class PlaceInsuffisante(ErreurCopie):
    """Le disque est trop petit, même sans « Anciennes versions » ; rien n'a été effacé ni commencé."""

    def __init__(self, manque, total):
        self.manque = manque
        self.conseil = conseil_disque(total + manque)
        message = f'Le disque est trop petit{ESPACE}: il manque {taille_lisible(manque, vers_le_haut=True)}.'
        if self.conseil:
            message += f' Prenez un disque d’au moins {taille_lisible(self.conseil)}.'
        super().__init__('trop_petit', message, f'place : il manque {manque} octets')


class _SourceIllisible(Exception):
    """Le fichier de la HAKO n'a pas pu être lu jusqu'au bout."""


class _SourceChangee(Exception):
    """Le fichier de la HAKO a changé pendant sa copie."""


class _Arret(Exception):
    """Arrêt demandé au milieu d'un gros fichier."""


class Empreinte(NamedTuple):
    """Une ligne de empreintes.json : ce qu'est la copie d'un fichier sur le disque."""

    taille: int
    date: float                 # secondes depuis 1970 : date de modification du fichier de la HAKO
    sha256: str
    source: str                 # chemin du fichier sur la HAKO
    a_refaire: bool = False     # relecture fausse : la prochaine copie le recopie


@dataclass(frozen=True)
class Source:
    """Un dossier de la HAKO, copié sous HAKO/<chemin> sur le disque."""

    dossier: Path               # sur la HAKO
    chemin: str                 # sous HAKO/, « / » entre dossiers : « Photos/Léa », « .hako/immich/upload »
    sorte: str                  # « photos », « fichiers » ou « technique » (sous .hako/)


class Tache(NamedTuple):
    """Un fichier à copier (ou à contrôler) ; chemins sous HAKO/."""

    sorte: str
    source: str
    chemin: str
    taille: int
    date: float
    ecarter: str | None         # ce qui occupe la place sur le disque, à mettre de côté avant d'écrire
    controler: bool             # déjà là, sans empreinte sûre : relu des deux côtés, recopié s'il diffère


class _Existant(NamedTuple):
    nom: str
    genre: str                  # « fichier », « dossier » ou « autre » (lien, fichier spécial)
    taille: int
    date: float


@dataclass
class Plan:
    """Ce que fera la copie ; rendu par planifier, exécuté par copier."""

    racine: Path
    systeme: str
    sources: tuple
    manifeste: dict
    taches: list = field(default_factory=list)          # Tache, dans l'ordre de la copie
    garder: set = field(default_factory=set)            # chemins dont l'empreinte d'avant reste juste
    de_cote: dict = field(default_factory=dict)         # chemins à mettre de côté d'abord (clé seule)
    partiels: list = field(default_factory=list)        # restes d'une copie coupée, à effacer
    dossiers: set = field(default_factory=set)          # clés des dossiers du disque remplis par la copie
    proteges: list = field(default_factory=list)        # clés des dossiers dont la source était illisible
    noms_changes: list = field(default_factory=list)    # (chemin d'origine, chemin sur le disque)
    trop_gros: dict = field(default_factory=dict)       # sorte → fichiers de plus de 4 Gio (FAT32)
    fichiers: int = 0                                   # fichiers vus sur la HAKO
    octets: int = 0                                     # octets à écrire
    octets_disque: int = 0                              # place qu'ils prendront (blocs du disque)
    disparus: int = 0
    illisibles: int = 0                                 # dossiers de la HAKO qui n'ont pas pu être lus
    absentes: int = 0                                   # sources dont le dossier manque sur la HAKO
    absentes_copiees: int = 0                           # … dont une copie d'avant est sur le disque

    @property
    def hako(self):
        return self.racine / DOSSIER

    @property
    def place_necessaire(self):
        return self.octets_disque + MARGE + MARGE_PAR_FICHIER * self.fichiers

    def resume(self):
        """Les nombres du plan, pour la page (aucun nom de fichier)."""
        a_copier = [t for t in self.taches if not t.controler]
        return {'fichiers': self.fichiers, 'a_copier': len(a_copier),
                'a_controler': len(self.taches) - len(a_copier), 'octets': self.octets,
                'place_necessaire': self.place_necessaire,
                'remplaces': sum(1 for t in a_copier if t.ecarter), 'disparus': self.disparus,
                'de_cote': len(self.de_cote), 'trop_gros': sum(self.trop_gros.values()),
                'noms_changes': len(self.noms_changes), 'illisibles': self.illisibles,
                'sources_absentes': self.absentes, 'sources_perdues': self.absentes_copiees}


# Textes ----------------------------------------------------------------------------------------------

def nombre(valeur):
    """12431 → « 12 431 » (espace fine insécable entre les milliers)."""
    return f'{valeur:,}'.replace(',', MILLIER)


def _arrondi(valeur):
    return math.floor(valeur + 0.5)


def taille_lisible(octets, vers_le_haut=False):
    """Octets en Mo, Go ou To décimaux, comme sur l'emballage des disques et sur la page d'accueil."""
    arrondir = math.ceil if vers_le_haut else _arrondi
    octets = max(0, int(octets))
    if octets < 10 ** 9:
        mega = arrondir(octets / 10 ** 6)
        if mega < 1000:
            return f'{max(mega, 1 if octets else 0)}{ESPACE}Mo'
    giga = arrondir(octets / 10 ** 9)
    if giga < 1000:
        return f'{giga}{ESPACE}Go'
    entier, dixieme = divmod(arrondir(octets / 10 ** 11), 10)
    return f'{nombre(entier)}{f",{dixieme}" if dixieme else ""}{ESPACE}To'


def conseil_disque(minimum):
    """La plus petite taille de disque du commerce qui laisse de la marge (CONSEIL) ; None au-delà."""
    for taille in TAILLES_DISQUES:
        if taille >= minimum * CONSEIL:
            return taille
    return None


def date_lisible(quand):
    """« 28 décembre 2026 », « 1er janvier 2027 »."""
    jour = '1er' if quand.day == 1 else str(quand.day)
    return f'{jour} {MOIS[quand.month - 1]} {quand.year}'


def phrase_avancement(mots, fait, total, octets=None):
    """« 2 140 photos copiées sur 12 431. » ; octets = (faits, total) ajoute « (35 Go sur 120 Go) ».

    Les octets ne sont dits qu'à partir de 1 Go à copier : en dessous, le nombre de fichiers suffit.
    """
    un, plusieurs = MOTS[mots]
    texte = f'{nombre(fait)} {un if fait <= 1 else plusieurs} sur {nombre(total)}'
    if octets and octets[1] >= 10 ** 9:
        texte += f' ({taille_lisible(octets[0])} sur {taille_lisible(octets[1])})'
    return texte + '.'


def _lisible(texte):
    """Un chemin tel qu'il peut s'écrire dans un fichier texte : sans caractère de contrôle ni surrogat."""
    return ''.join('\ufffd' if unicodedata.category(c) in ('Cc', 'Cs') else c for c in texte)


def texte_lisez_moi(date=None, noms_changes=False):
    """LISEZ-MOI.txt : ce qu'est ce disque, pour la famille (lignes Windows, pour le Bloc-notes)."""
    lignes = [
        'Ce disque est le disque de secours de votre HAKO.',
        '',
        'Il garde une deuxième copie de vos photos, de vos vidéos et de vos fichiers.',
        'Si la HAKO tombe en panne, ils sont aussi ici.',
        '',
        'Ce que contient le dossier HAKO',
        '',
        f'- Photos{ESPACE}: les photos et les vidéos de chaque personne, dans un dossier à son prénom.',
        f'- Fichiers{ESPACE}: les fichiers de chaque personne, rangés comme dans la HAKO.',
        f'- Anciennes versions{ESPACE}: les fichiers changés ou effacés depuis, rangés par date de copie.',
        '  La HAKO les garde tant qu’il reste de la place sur ce disque.',
        '  Quand la place manque, elle efface d’abord les plus anciens.',
        f'- .hako{ESPACE}: ce dont la HAKO a besoin pour vérifier la copie et pour tout remettre en place.',
        '  Ce dossier est parfois caché. Ne changez rien dedans.',
        '',
        'Retrouver une photo ou un fichier sans la HAKO',
        '',
        'Branchez ce disque sur un ordinateur Windows ou Mac, puis ouvrez le dossier HAKO.',
        f'Ce sont des fichiers ordinaires{ESPACE}: ils s’ouvrent sans la HAKO, sans internet et sans '
        'mot de passe.',
        '',
        'Quelques conseils',
        '',
        '- Ajoutez ou effacez vos photos dans la HAKO, pas sur ce disque.',
        '  À chaque copie, la HAKO remet sur ce disque ce qu’elle contient.',
    ]
    if noms_changes:
        lignes += ['- Certains noms de fichiers sont un peu changés sur ce disque, car il n’accepte pas tous '
                   'les caractères.', f'  La liste est dans .hako/{NOMS}.']
    lignes += [f'- Ce disque n’a pas de mot de passe{ESPACE}: une personne qui l’emporte peut voir '
               'vos photos.', '  Rangez-le dans un endroit sûr, pas à côté de la HAKO.']
    if date is not None:
        lignes += ['', f'Dernière copie complète{ESPACE}: le {date_lisible(date)}.']
    return '\r\n'.join(lignes) + '\r\n'


def texte_noms(noms_changes):
    """noms-modifies.txt : chaque nom changé pour le disque, et son nom dans la HAKO."""
    lignes = ['Noms de fichiers changés pour ce disque', '']
    if not noms_changes:
        lignes.append('Aucun nom n’a été changé pour ce disque.')
    else:
        lignes += ['Ce disque n’accepte pas tous les noms. Il refuse certains caractères (" * : < > ? \\ |),',
                   'quelques noms comme CON ou AUX, les noms très longs, et deux noms qui ne diffèrent',
                   'que par les majuscules. Ces fichiers et ces dossiers ont donc un autre nom sur ce',
                   'disque. Dans la HAKO, ils gardent leur nom.']
        for avant, apres in noms_changes:
            lignes += ['', f'Dans la HAKO{ESPACE}: {_lisible(avant)}', f'Sur ce disque{ESPACE}: {apres}']
    return '\r\n'.join(lignes) + '\r\n'


# Noms --------------------------------------------------------------------------------------------------

def verifier_systeme(systeme):
    if systeme not in SYSTEMES:
        raise ValueError('système de fichiers du disque inconnu (exfat, vfat ou ntfs)')


def cle(nom):
    """Clé de comparaison de deux noms sur le disque : sans casse ni forme Unicode (large exprès)."""
    return unicodedata.normalize('NFC', nom).casefold()


def _unites(texte):
    return len(texte.encode('utf-16-le', 'surrogatepass')) // 2


def _octets(texte):
    return len(texte.encode('utf-8', 'surrogatepass'))


def _tient(texte):
    return _octets(texte) <= LONGUEUR and _unites(texte) <= LONGUEUR


def _couper(texte, unites_max, octets_max):
    """Le début de texte qui tient en unites_max unités UTF-16 et octets_max octets UTF-8."""
    unites = octets = 0
    for position, caractere in enumerate(texte):
        unites += 2 if ord(caractere) > 0xFFFF else 1
        octets += _octets(caractere)
        if unites > unites_max or octets > octets_max:
            return texte[:position]
    return texte


def _separer(nom):
    """(base, extension) ; « .jpg » compris dans l'extension, vide si le nom n'en a pas."""
    base, point, extension = nom.rpartition('.')
    if not point or not base or ' ' in extension or _unites(extension) >= EXTENSION_MAX:
        return nom, ''
    return base, '.' + extension


def _raccourcir(nom):
    if _tient(nom):
        return nom
    base, extension = _separer(nom)
    return _couper(base, LONGUEUR - _unites(extension), LONGUEUR - _octets(extension)) + extension


def nom_pour_disque(nom, systeme):
    """Un nom de fichier ou de dossier accepté par le disque (exFAT, FAT32, NTFS en windows_names).

    Caractères " * / : < > ? \\ | et de contrôle (et octets qui ne sont pas de l'UTF-8) remplacés par
    « _ » ; espaces et points de fin retirés ; noms réservés de Windows suffixés « _ » (« CON.txt »
    → « CON_.txt ») ; 255 unités UTF-16 et 255 octets UTF-8 au plus, extension gardée. Les trois
    systèmes suivent les mêmes règles.
    """
    verifier_systeme(systeme)
    propre = A_REMPLACER.sub('_', nom).rstrip(' .') or '_'
    tete, point, reste = propre.partition('.')
    if tete.rstrip(' ').upper() in RESERVES:
        propre = f'{tete}_{point}{reste}'
    return _raccourcir(propre).rstrip(' .') or '_'


def _nom_de_copie(nom, systeme):
    """nom_pour_disque, et jamais un nom qui finit comme un reste de copie coupée (effacé sinon)."""
    propre = nom_pour_disque(nom, systeme)
    if cle(propre).endswith(PARTIEL):
        propre = _raccourcir(propre + '_')
    return propre


def avec_numero(nom, numero, dossier=False):
    """« IMG.jpg » → « IMG (2).jpg » ; un dossier reçoit le numéro à la fin ; 255 au plus."""
    base, extension = (nom, '') if dossier else _separer(nom)
    suffixe = f' ({numero}){extension}'
    return _couper(base, LONGUEUR - _unites(suffixe), LONGUEUR - _octets(suffixe)) + suffixe


def _est_variante(avant, propose, dossier):
    if avant == propose:
        return True
    return any(avec_numero(propose, int(trouve.group(1)), dossier) == avant
               for trouve in NUMERO.finditer(avant))


def attribuer_noms(entrees, precedents, systeme):
    """Noms sur le disque des entrées d'un même dossier, sans deux noms de même clé.

    entrees : [(nom sur la HAKO, est_dossier)] ; precedents : {nom sur la HAKO : nom sur le disque à la
    copie d'avant}. Un nom d'avant est repris s'il est encore libre et dérive du même nom : les numéros
    ne bougent pas d'une copie à l'autre. Les autres, dans l'ordre (les noms gardés tels quels
    d'abord), reçoivent le premier numéro libre. Rend {nom sur la HAKO : nom sur le disque}.
    """
    genres = dict(entrees)
    proposes = {nom: _nom_de_copie(nom, systeme) for nom in genres}
    ordre = sorted(proposes)
    noms, pris, suivants = {}, set(), {}
    for nom in ordre:
        avant = precedents.get(nom)
        if avant is not None and cle(avant) not in pris and _est_variante(avant, proposes[nom], genres[nom]):
            noms[nom] = avant
            pris.add(cle(avant))
    for nom in sorted(ordre, key=lambda n: proposes[n] != n):
        if nom in noms:
            continue
        propose = candidat = proposes[nom]
        numero = suivants.get(cle(propose), 1)
        while cle(candidat) in pris:
            numero += 1
            candidat = avec_numero(propose, numero, genres[nom])
        suivants[cle(propose)] = numero
        noms[nom] = candidat
        pris.add(cle(candidat))
    return noms


def noms_distincts(noms, systeme):
    """Pour les dossiers des personnes (« Photos/<Prénom> ») : noms du disque, distincts, dans l'ordre."""
    rendus, pris = [], set()
    for nom in noms:
        propose = candidat = nom_pour_disque(nom, systeme)
        numero = 1
        while cle(candidat) in pris:
            numero += 1
            candidat = avec_numero(propose, numero, dossier=True)
        rendus.append(candidat)
        pris.add(cle(candidat))
    return rendus


# Fichiers du disque ---------------------------------------------------------------------------------------

def _json(valeur, **options):
    """JSON lisible (accents tels quels), échappé seulement si un nom n'est pas de l'UTF-8."""
    texte = json.dumps(valeur, ensure_ascii=False, **options)
    return json.dumps(valeur, **options) if SURROGAT.search(texte) else texte


def _fsync_dossier(dossier):
    descripteur = os.open(dossier, os.O_RDONLY | O_DIRECTORY)
    try:
        os.fsync(descripteur)
    except OSError as erreur:
        # Un dossier sur un disque FUSE (ntfs-3g) peut refuser fsync : le renommage a quand même eu lieu.
        if erreur.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise
    finally:
        os.close(descripteur)


def ecrire_atomique(chemin, morceaux, encodage='utf-8'):
    """Écrit un fichier entier ou pas du tout : provisoire voisin, fsync, renommage et fsync du dossier.

    morceaux : un texte, ou des textes à écrire l'un après l'autre (empreintes.json n'est jamais
    entier en mémoire). Le provisoire « .<16 chiffres>.hako-partiel » est effacé par la copie suivante
    s'il reste après une coupure.
    """
    chemin = Path(chemin)
    if isinstance(morceaux, str):
        morceaux = (morceaux,)
    provisoire = chemin.with_name(f'.{secrets.token_hex(8)}{PARTIEL}')
    descripteur = os.open(provisoire, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o644)
    try:
        with open(descripteur, 'w', encoding=encodage, newline='') as fichier:
            for morceau in morceaux:
                fichier.write(morceau)
            fichier.flush()
            os.fsync(fichier.fileno())
        os.replace(provisoire, chemin)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(provisoire)
        raise
    _fsync_dossier(chemin.parent)


def _ouvrir_texte(chemin, plafond):
    """Lecture d'un fichier ordinaire de .hako d'au plus plafond octets, sans suivre de lien ; OSError sinon.

    O_NONBLOCK : un tube nommé (possible sur NTFS) ne bloque pas l'ouverture ; il est refusé ensuite.
    """
    descripteur = os.open(chemin, os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK)
    try:
        mesure = os.fstat(descripteur)
        if not stat.S_ISREG(mesure.st_mode):
            raise OSError(errno.EINVAL, 'pas un fichier ordinaire')
        if mesure.st_size > plafond:
            raise OSError(errno.EFBIG, 'fichier trop gros')
    except BaseException:
        os.close(descripteur)
        raise
    return open(descripteur, encoding='utf-8')


def _chemin_valide(chemin):
    """Un chemin de fichier copié, venu du disque : relatif, sans « .. », jamais dans « Anciennes versions ».

    Jamais non plus un fichier de la copie elle-même : un fichier copié est au moins dans un dossier
    (« Photos/x.jpg »), et sous .hako au moins dans un sous-dossier (« .hako/immich/upload/… ») ;
    LISEZ-MOI.txt, .hako/disque.json ou .hako/copie.json, cités par un manifeste abîmé, seraient sinon
    mis de côté comme des fichiers disparus de la HAKO.
    """
    if not isinstance(chemin, str) or not chemin or chemin.startswith('/') or '\x00' in chemin:
        return False
    parties = chemin.split('/')
    if len(parties) < 2 or any(p in ('', '.', '..') for p in parties) or cle(parties[0]) == cle(ANCIENNES):
        return False
    return cle(parties[0]) != cle(TECHNIQUE) or len(parties) >= 3


def _empreinte_lue(valeur):
    if isinstance(valeur, Empreinte):
        return valeur
    if not isinstance(valeur, dict):
        return None
    taille, date, sha, source = (valeur.get(c) for c in ('taille', 'date', 'sha256', 'source'))
    a_refaire = valeur.get('a_refaire', False)
    if (not isinstance(taille, int) or isinstance(taille, bool) or taille < 0
            or not isinstance(date, (int, float)) or isinstance(date, bool)
            or not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha)
            or not isinstance(source, str) or not source or not isinstance(a_refaire, bool)):
        return None
    return Empreinte(taille, float(date), sha, source, a_refaire)


def _transformer(objet):
    """object_hook de json : chaque ligne d'empreinte devient une Empreinte dès la lecture."""
    if 'sha256' in objet:
        return _empreinte_lue(objet) or objet
    return objet


def lire_manifeste(racine):
    """{chemin sous HAKO/ : Empreinte} de la dernière copie, plus ceux du journal d'une copie pas finie.

    Un fichier absent ou illisible compte pour vide : les fichiers déjà sur le disque sont alors relus
    des deux côtés (contrôle) au lieu d'être recopiés.
    """
    dossier = Path(racine) / DOSSIER / TECHNIQUE
    manifeste = {}
    try:
        with _ouvrir_texte(dossier / EMPREINTES, MANIFESTE_MAX) as fichier:
            donnees = json.load(fichier, object_hook=_transformer)
        fichiers = donnees.get('fichiers') if isinstance(donnees, dict) else None
        if isinstance(fichiers, dict):
            manifeste = {chemin: entree for chemin, entree in fichiers.items()
                         if isinstance(entree, Empreinte) and _chemin_valide(chemin)}
    except (OSError, ValueError, RecursionError):
        manifeste = {}
    try:
        with _ouvrir_texte(dossier / JOURNAL, MANIFESTE_MAX) as fichier:
            for ligne in fichier:
                try:
                    valeur = json.loads(ligne)
                except (ValueError, RecursionError):
                    continue            # dernière ligne coupée par un débranchement
                entree = _empreinte_lue(valeur) if isinstance(valeur, dict) else None
                if entree is not None and _chemin_valide(valeur.get('chemin')):
                    manifeste[valeur['chemin']] = entree
    except (OSError, ValueError):
        pass
    return manifeste


def _lignes_manifeste(manifeste):
    yield '{"version": 1, "fichiers": {'
    separateur = '\n'
    for chemin in sorted(manifeste):
        entree = manifeste[chemin]
        valeur = {'taille': entree.taille, 'date': entree.date, 'sha256': entree.sha256,
                  'source': entree.source}
        if entree.a_refaire:
            valeur['a_refaire'] = True
        yield f'{separateur}{_json(chemin)}: {_json(valeur)}'
        separateur = ',\n'
    yield '\n}}\n'


def ecrire_manifeste(racine, manifeste):
    """.hako/empreintes.json (une ligne par fichier), puis retrait du journal qu'il remplace."""
    dossier = Path(racine) / DOSSIER / TECHNIQUE
    ecrire_atomique(dossier / EMPREINTES, _lignes_manifeste(manifeste))
    with contextlib.suppress(FileNotFoundError):
        os.unlink(dossier / JOURNAL)


def _trop_profond(valeur, limite):
    """Vrai si dictionnaires et listes s'emboîtent sur plus de `limite` niveaux (parcours sans récursion)."""
    pile = [(valeur, 1)]
    while pile:
        courant, niveau = pile.pop()
        enfants = courant.values() if isinstance(courant, dict) else courant if isinstance(courant, list) else ()
        for enfant in enfants:
            if isinstance(enfant, (dict, list)):
                if niveau >= limite:
                    return True
                pile.append((enfant, niveau + 1))
    return False


def lire_etat(racine):
    """Contenu de .hako/copie.json ; {} s'il manque ou ne se lit pas (copie coupée en pleine écriture).

    Un fichier emboîté trop profond compte aussi pour vide. json ne le refuse pas toujours : selon la
    pile du processus, il le lit en entier ou lève RecursionError.
    """
    try:
        with _ouvrir_texte(Path(racine) / DOSSIER / TECHNIQUE / ETAT, ETAT_MAX) as fichier:
            donnees = json.load(fichier)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(donnees, dict) or _trop_profond(donnees, ETAT_PROFONDEUR_MAX):
        return {}
    return donnees


def ecrire_etat(racine, etat):
    ecrire_atomique(Path(racine) / DOSSIER / TECHNIQUE / ETAT, _json(etat, indent=1, sort_keys=True) + '\n')


def _dossier_reel(chemin, message=INUTILISABLE):
    """Crée le dossier s'il manque ; refuse un lien symbolique ou un fichier à sa place."""
    try:
        mesure = os.lstat(chemin)
    except FileNotFoundError:
        os.mkdir(chemin)
        return
    if not stat.S_ISDIR(mesure.st_mode):
        raise ErreurCopie('disque', message, 'un dossier attendu est occupé sur le disque')


MARGE_HAKO = 2 * 10 ** 9            # octets gardés libres sur la HAKO (bases, journaux)
MESURE_PLACE = 1024 ** 3            # octets envoyés entre deux mesures de la place libre


def libre(chemin):
    """Octets libres du disque qui porte chemin ; None s'ils ne se mesurent pas."""
    try:
        mesure = os.statvfs(chemin)
    except OSError:
        return None
    return mesure.f_bavail * mesure.f_frsize


def garde_place(mesurer, marge=MARGE_HAKO):
    """tient(taille) : vrai si un fichier de cette taille tient encore sur le disque, marge gardée.

    mesurer() rend les octets libres, ou None s'ils ne se mesurent pas (rien n'est alors refusé).
    La place est mesurée de nouveau quand l'estimation ne suffit plus, ou après MESURE_PLACE octets.
    """
    place = {'libre': mesurer(), 'depuis': 0}

    def tient(taille):
        if place['libre'] is None:
            return True
        if place['libre'] - place['depuis'] - taille >= marge and place['depuis'] < MESURE_PLACE:
            place['depuis'] += taille
            return True
        place['libre'], place['depuis'] = mesurer(), taille
        return place['libre'] is None or place['libre'] - taille >= marge

    return tient


def _erreur_disque(erreur, plein=PLEIN, probleme=PROBLEME):
    nom = errno.errorcode.get(erreur.errno, 'inconnu') if isinstance(erreur.errno, int) else 'inconnu'
    if erreur.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)):
        return ErreurCopie('plein', plein, f'disque plein ({nom})')
    return ErreurCopie('disque', probleme, f'écriture ou lecture du disque ({nom})')


# Lecture et écriture des fichiers ------------------------------------------------------------------------

def _oublier(descripteur):
    """Retire un fichier de la mémoire du noyau (posix_fadvise DONTNEED), s'il le sait faire."""
    if hasattr(os, 'posix_fadvise'):
        with contextlib.suppress(OSError):
            os.posix_fadvise(descripteur, 0, 0, os.POSIX_FADV_DONTNEED)


def empreinte(chemin, tampon=None):
    """(SHA-256, taille) d'un fichier relu sur le disque, pas dans la mémoire du noyau ; blocs de 1 Mio."""
    tampon = tampon if tampon is not None else bytearray(BLOC)
    vue = memoryview(tampon)
    descripteur = os.open(chemin, os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK)
    try:
        _oublier(descripteur)
        calcul, taille = hashlib.sha256(), 0
        with open(descripteur, 'rb', buffering=0, closefd=False) as lecture:
            while lu := lecture.readinto(tampon):
                calcul.update(vue[:lu])
                taille += lu
        _oublier(descripteur)
        return calcul.hexdigest(), taille
    finally:
        os.close(descripteur)


def _empreinte_source(descripteur, tampon):
    """SHA-256 d'un fichier de la HAKO déjà ouvert, depuis le début ; _SourceIllisible s'il ne se lit pas."""
    vue = memoryview(tampon)
    calcul, taille = hashlib.sha256(), 0
    try:
        os.lseek(descripteur, 0, os.SEEK_SET)
        with open(descripteur, 'rb', buffering=0, closefd=False) as lecture:
            while lu := lecture.readinto(tampon):
                calcul.update(vue[:lu])
                taille += lu
        os.lseek(descripteur, 0, os.SEEK_SET)
    except OSError as erreur:
        raise _SourceIllisible from erreur
    return calcul.hexdigest(), taille


def _ecrire_tout(descripteur, vue):
    while vue:
        ecrits = os.write(descripteur, vue)
        vue = vue[ecrits:]


def _transferer(source, avant, cible, options, tampon, arret, avancer, dossier=None, proprietaire=None):
    """Copie le fichier ouvert source dans cible (créé), par blocs de 1 Mio ; rend son SHA-256.

    La date de source est posée sur cible (et proprietaire, (uid, gid), s'il est donné), puis fsync.
    dossier : dossier ouvert où cible est créé (dir_fd), ou None. Lève _SourceIllisible, _SourceChangee
    (taille ou date de la source changées pendant la copie) ou _Arret : cible est alors effacé.
    OSError : disque.
    """
    vue = memoryview(tampon)
    descripteur = os.open(cible, os.O_WRONLY | O_NOFOLLOW | options, 0o644, dir_fd=dossier)
    termine = False
    try:
        calcul, ecrits, depuis = hashlib.sha256(), 0, 0
        with open(source, 'rb', buffering=0, closefd=False) as lecture:
            while True:
                try:
                    lu = lecture.readinto(tampon)
                except OSError as erreur:
                    raise _SourceIllisible from erreur
                if not lu:
                    break
                morceau = vue[:lu]
                calcul.update(morceau)
                _ecrire_tout(descripteur, morceau)
                ecrits += lu
                depuis += lu
                if depuis >= TRANCHE:
                    depuis = 0
                    if arret():
                        raise _Arret
                    avancer(ecrits)
        try:
            apres = os.fstat(source)
        except OSError as erreur:
            raise _SourceIllisible from erreur
        if ecrits != avant.st_size or (apres.st_size, apres.st_mtime_ns) != (avant.st_size,
                                                                               avant.st_mtime_ns):
            raise _SourceChangee
        os.utime(descripteur, ns=(avant.st_mtime_ns, avant.st_mtime_ns))
        if proprietaire:
            os.fchown(descripteur, *proprietaire)
        os.fsync(descripteur)
        _oublier(descripteur)
        _oublier(source)
        termine = True
    finally:
        os.close(descripteur)
        if not termine:
            with contextlib.suppress(OSError):
                os.unlink(cible, dir_fd=dossier)
    return calcul.hexdigest()


def _ouvrir_sous(racine, chemin):
    """Ouvre chemin, qui est sous racine, dossier par dossier depuis racine, sans suivre aucun lien.

    Une copie dure des heures, dans des dossiers où les applications (Immich, Nextcloud) écrivent aussi :
    un dossier remplacé entre-temps par un lien (vers /etc, par exemple) ne mène donc jamais la lecture
    ailleurs ; l'ouverture échoue (ELOOP ou ENOTDIR) et le fichier est sauté.
    """
    relatif = os.path.relpath(chemin, racine)
    parties = relatif.split(os.sep)
    if any(partie in ('', '.', '..') for partie in parties):
        raise OSError(errno.EINVAL, 'chemin hors de sa source')
    dossier = os.open(racine, O_DOSSIER)
    try:
        for partie in parties[:-1]:
            suivant = os.open(partie, O_DOSSIER, dir_fd=dossier)
            os.close(dossier)
            dossier = suivant
        return os.open(parties[-1], os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dossier)
    finally:
        os.close(dossier)


def _ouvrir_source(chemin, racine=None):
    """Ouvre un fichier ordinaire de la HAKO : (descripteur, stat), ou (None, compteur) s'il est à sauter.

    racine : le dossier de la source, d'où le chemin est ouvert dossier par dossier (_ouvrir_sous).
    """
    try:
        if racine is None:
            descripteur = os.open(chemin, os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK)
        else:
            descripteur = _ouvrir_sous(racine, chemin)
    except (FileNotFoundError, NotADirectoryError):
        return None, 'sautes'
    except OSError as erreur:
        return None, ('sautes' if erreur.errno == errno.ELOOP else 'illisibles')
    try:
        mesure = os.fstat(descripteur)
    except OSError:
        os.close(descripteur)
        return None, 'illisibles'
    if not stat.S_ISREG(mesure.st_mode):
        os.close(descripteur)
        return None, 'sautes'
    return descripteur, mesure


def _nom_partiel(nom):
    return _couper(nom, LONGUEUR - len(PARTIEL), LONGUEUR - len(PARTIEL)) + PARTIEL


def meme_version(taille, date, autre_taille, autre_date):
    """Même taille et même date à 2 s près (FAT garde l'heure à 2 s près)."""
    return taille == autre_taille and abs(date - autre_date) <= TOLERANCE


def _rien(**_):
    pass


def _jamais():
    return False


def _maintenant():
    return datetime.now().astimezone()


# Place ---------------------------------------------------------------------------------------------------

def place(racine):
    """(total, libre) en octets du disque monté sous racine (os.statvfs)."""
    mesure = os.statvfs(racine)
    return mesure.f_blocks * mesure.f_frsize, mesure.f_bavail * mesure.f_frsize


def _bloc(racine):
    """Taille d'un bloc du disque (statvfs) : un fichier en prend un nombre entier."""
    try:
        mesure = os.statvfs(racine)
    except OSError:
        return 4096
    return max(512, mesure.f_frsize or mesure.f_bsize)


def _taille_arbre(dossier):
    """Place prise sur le disque par un dossier (blocs réservés), sans suivre de lien."""
    total = 0
    for parent, _, fichiers in os.walk(dossier, followlinks=False):
        for nom in fichiers:
            with contextlib.suppress(OSError):
                mesure = os.lstat(os.path.join(parent, nom))
                total += getattr(mesure, 'st_blocks', 0) * 512 or mesure.st_size
    return total


def _dossiers_dates(anciennes):
    """Les dossiers « AAAA-MM-JJ » de « Anciennes versions », du plus vieux au plus récent."""
    try:
        with os.scandir(anciennes) as lecture:
            return sorted(entree.name for entree in lecture
                          if JOUR.fullmatch(entree.name) and entree.is_dir(follow_symlinks=False))
    except (FileNotFoundError, NotADirectoryError):
        return []


def liberer_place(racine, besoin, mesurer=place):
    """Fait de la place pour besoin octets ; rend le nombre de dossiers de « Anciennes versions » effacés.

    Seuls les dossiers datés « AAAA-MM-JJ » de « Anciennes versions » sont effacés, un par un, le plus
    vieux d'abord, jamais autre chose. Si même tous les effacer ne suffirait pas, rien n'est effacé :
    PlaceInsuffisante (« Le disque est trop petit : il manque 120 Go. »). mesurer(racine) rend
    (total, libre) : place par défaut ; les essais en donnent un autre.
    """
    total, libre = mesurer(racine)
    if libre >= besoin:
        return 0
    anciennes = Path(racine) / DOSSIER / ANCIENNES
    jours = _dossiers_dates(anciennes)
    effacable = sum(_taille_arbre(anciennes / jour) for jour in jours)
    if libre + effacable < besoin:
        raise PlaceInsuffisante(besoin - libre - effacable, total)
    for numero, jour in enumerate(jours, 1):
        try:
            shutil.rmtree(anciennes / jour)
        except OSError as erreur:
            raise _erreur_disque(erreur) from erreur
        total, libre = mesurer(racine)
        if libre >= besoin:
            return numero
    raise PlaceInsuffisante(besoin - libre, total)


# Plan ----------------------------------------------------------------------------------------------------

def verifier_sources(sources, systeme):
    """Sources dans l'ordre de la copie (photos, fichiers, technique) ; ValueError si l'une est fausse.

    Le chemin de chaque source doit déjà être un nom accepté par le disque (noms_distincts pour les
    prénoms) ; deux sources ne vont jamais dans le même dossier ni l'une dans l'autre.
    """
    rangees = []
    for source in sources:
        if not isinstance(source, Source):
            source = Source(*source)
        if source.sorte not in SORTES:
            raise ValueError('sorte de source inconnue')
        parties = source.chemin.split('/') if isinstance(source.chemin, str) else ['']
        if any(p in ('', '.', '..') or nom_pour_disque(p, systeme) != p for p in parties):
            raise ValueError('chemin de source hors format pour le disque')
        technique = cle(parties[0]) == cle(TECHNIQUE)
        if source.sorte == 'technique':
            if not technique or len(parties) < 2 or cle(parties[1]) in {cle(n) for n in METADONNEES}:
                raise ValueError('une source technique va sous .hako/, à côté des fichiers de la copie')
        elif cle(parties[0]) in {cle(n) for n in (TECHNIQUE, ANCIENNES, LISEZ_MOI)}:
            raise ValueError('ce chemin est réservé à la copie')
        rangees.append(Source(Path(source.dossier), source.chemin, source.sorte))
    if not rangees:
        # Sans aucune source, tout ce que la copie d'avant a mis sur le disque partirait de côté.
        raise ValueError('aucune source à copier')
    cles = [tuple(cle(p) for p in s.chemin.split('/')) for s in rangees]
    for numero, une in enumerate(cles):
        for autre in cles[numero + 1:]:
            commun = min(len(une), len(autre))
            if une[:commun] == autre[:commun]:
                raise ValueError('deux sources vont dans le même dossier du disque')
    return tuple(sorted(rangees, key=lambda s: SORTES.index(s.sorte)))


def _lire_source(dossier):
    """[(nom, genre, taille, date)] d'un dossier de la HAKO, triés ; [] s'il manque ; None s'il ne se lit pas.

    Liens symboliques et fichiers spéciaux ignorés.
    """
    entrees = []
    try:
        with os.scandir(dossier) as lecture:
            for entree in lecture:
                try:
                    if entree.is_symlink():
                        continue
                    if entree.is_dir(follow_symlinks=False):
                        entrees.append((entree.name, 'dossier', 0, 0.0))
                    elif entree.is_file(follow_symlinks=False):
                        mesure = entree.stat(follow_symlinks=False)
                        entrees.append((entree.name, 'fichier', mesure.st_size, mesure.st_mtime))
                except FileNotFoundError:
                    continue
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return None
    entrees.sort()
    return entrees


def _etat_source(dossier):
    """« ok » si le dossier d'une source est un vrai dossier de la HAKO ; « absente » s'il manque ;
    « illisible » sinon (lien symbolique, fichier, dossier qui ne se lit pas)."""
    try:
        mesure = os.lstat(dossier)
    except FileNotFoundError:
        return 'absente'
    except OSError:
        return 'illisible'
    return 'ok' if stat.S_ISDIR(mesure.st_mode) else 'illisible'


def _partiels_sous(plan, chemin):
    """Restes « .hako-partiel » d'une copie coupée sous HAKO/<chemin>, dossier que la HAKO n'a plus."""
    pile = [chemin]
    while pile:
        dossier = pile.pop()
        try:
            with os.scandir(plan.hako / dossier) as lecture:
                entrees = list(lecture)
        except (FileNotFoundError, NotADirectoryError):
            continue
        for entree in entrees:
            if entree.is_dir(follow_symlinks=False):
                pile.append(f'{dossier}/{entree.name}')
            elif entree.is_file(follow_symlinks=False) and cle(entree.name).endswith(PARTIEL):
                plan.partiels.append(f'{dossier}/{entree.name}')


def _lister_disque(plan, dossier, relatif):
    """Ce que contient un dossier du disque : ({clé : _Existant}, doublons) ; partiels notés dans le plan."""
    existants, doublons = {}, []
    try:
        with os.scandir(dossier) as lecture:
            for entree in lecture:
                try:
                    if entree.is_symlink():
                        existant = _Existant(entree.name, 'autre', 0, 0.0)
                    elif entree.is_dir(follow_symlinks=False):
                        existant = _Existant(entree.name, 'dossier', 0, 0.0)
                    elif entree.is_file(follow_symlinks=False):
                        mesure = entree.stat(follow_symlinks=False)
                        existant = _Existant(entree.name, 'fichier', mesure.st_size, mesure.st_mtime)
                    else:
                        existant = _Existant(entree.name, 'autre', 0, 0.0)
                except FileNotFoundError:
                    continue
                if existant.genre == 'fichier' and cle(entree.name).endswith(PARTIEL):
                    plan.partiels.append(f'{relatif}/{entree.name}')
                elif existants.setdefault(cle(entree.name), existant) is not existant:
                    doublons.append(existant)      # disque sensible à la casse (ntfs-3g) : même clé
    except (FileNotFoundError, NotADirectoryError):
        pass
    return existants, doublons


def _dossiers_precedents(manifeste, sources):
    """{dossier de la HAKO : dossier du disque} à la copie d'avant, déduit des chemins des fichiers."""
    racines = [(str(s.dossier).rstrip('/') + '/', s.chemin + '/') for s in sources]
    dossiers = {}
    for chemin, entree in manifeste.items():
        for racine_source, prefixe in racines:
            if not (entree.source.startswith(racine_source) and chemin.startswith(prefixe)):
                continue
            parties_source = entree.source[len(racine_source):].split('/')[:-1]
            parties_disque = chemin[len(prefixe):].split('/')[:-1]
            if len(parties_source) == len(parties_disque):
                for profondeur in range(len(parties_source), 0, -1):
                    dossier_source = racine_source + '/'.join(parties_source[:profondeur])
                    if dossier_source in dossiers:
                        break
                    dossiers[dossier_source] = prefixe + '/'.join(parties_disque[:profondeur])
            break
    return dossiers


def _preparer_prefixe(plan, chemin):
    """Vrai si HAKO/<chemin> est un vrai dossier ; un fichier ou un lien à sa place est mis de côté."""
    courant = ''
    for partie in chemin.split('/'):
        courant = f'{courant}/{partie}' if courant else partie
        try:
            mesure = os.lstat(plan.hako / courant)
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(mesure.st_mode):
            plan.de_cote[courant] = None
            return False
    return True


def _verifier_racine(racine):
    try:
        mesure = os.lstat(racine)
    except FileNotFoundError as erreur:
        raise ErreurCopie('disque', PROBLEME, 'disque absent') from erreur
    if not stat.S_ISDIR(mesure.st_mode):
        raise ErreurCopie('disque', PROBLEME, 'disque absent')
    for chemin in (racine / DOSSIER, racine / DOSSIER / TECHNIQUE, racine / DOSSIER / ANCIENNES):
        try:
            mesure = os.lstat(chemin)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mesure.st_mode):
            raise ErreurCopie('disque', INUTILISABLE, 'un dossier de la copie est occupé sur le disque')


def _sous(cle_chemin, proteges):
    return any(cle_chemin.startswith(protege + '/') for protege in proteges)


class _VerifChemins:
    """Vérifie qu'un chemin du disque ne passe que par de vrais dossiers (jamais par un lien)."""

    def __init__(self, hako):
        self.hako = hako
        self.reels = {'': True}

    def fichier_reel(self, chemin):
        parent = posixpath.dirname(chemin)
        if not self._dossier(parent):
            return False
        try:
            return stat.S_ISREG(os.lstat(self.hako / chemin).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return False

    def dossier_reel(self, chemin):
        return self._dossier(chemin)

    def _dossier(self, chemin):
        if chemin not in self.reels:
            reel = self._dossier(posixpath.dirname(chemin))
            if reel:
                try:
                    reel = stat.S_ISDIR(os.lstat(self.hako / chemin).st_mode)
                except (FileNotFoundError, NotADirectoryError):
                    reel = False
            self.reels[chemin] = reel
        return self.reels[chemin]


def planifier(sources, racine, systeme, manifeste_precedent):
    """Ce que fera la copie ; ne change rien, ni sur la HAKO ni sur le disque.

    sources : Source (ou triplets) ; racine : point de montage du disque ; systeme : exfat, vfat ou
    ntfs ; manifeste_precedent : lire_manifeste(racine). Un dossier de la HAKO qui ne se lit pas est
    compté (illisibles) et sa copie d'avant reste telle quelle sur le disque : rien n'est mis de côté.
    De même pour le dossier d'une source qui manque (absentes) ou qui est un lien (illisibles).
    """
    verifier_systeme(systeme)
    sources = verifier_sources(sources, systeme)
    racine = Path(racine)
    plan = Plan(racine=racine, systeme=systeme, sources=sources, manifeste=dict(manifeste_precedent or {}))
    try:
        _verifier_racine(racine)
        _planifier(plan, _bloc(racine))
    except OSError as erreur:
        raise _erreur_disque(erreur) from erreur
    return plan


def _deja_copiee(plan, source):
    """Vrai si la copie d'avant a des fichiers de cette source (sans copie d'avant, un dossier absent est
    celui d'une personne qui n'a encore rien mis, ou d'un dossier qu'Immich n'a pas encore créé)."""
    racine = str(source.dossier).rstrip('/') + '/'
    prefixe = cle(source.chemin) + '/'
    return any(entree.source.startswith(racine) or cle(chemin).startswith(prefixe)
               for chemin, entree in plan.manifeste.items())


def _planifier(plan, bloc):
    par_source = {}
    for chemin, entree in plan.manifeste.items():
        par_source.setdefault(entree.source, chemin)
    dossiers_avant = _dossiers_precedents(plan.manifeste, plan.sources)
    for source in plan.sources:
        etat = _etat_source(source.dossier)
        if etat != 'ok':
            # Dossier d'une source absent ou remplacé par un lien : signe d'un problème sur la HAKO, pas
            # d'un effacement voulu. Sa copie d'avant reste telle quelle (une personne retirée, elle, n'est
            # plus dans les sources). Un lien n'est jamais suivi : il mènerait hors du dossier prévu.
            plan.proteges.append(cle(source.chemin))
            if etat == 'absente':
                plan.absentes += 1
                if _deja_copiee(plan, source):
                    plan.absentes_copiees += 1
            else:
                plan.illisibles += 1
            continue
        pile = [(str(source.dossier), source.chemin, '', _preparer_prefixe(plan, source.chemin))]
        while pile:
            dossier_source, dossier_disque, relatif, reel = pile.pop()
            entrees = _lire_source(dossier_source)
            if entrees is None:
                plan.illisibles += 1
                plan.proteges.append(cle(dossier_disque))
                continue
            plan.dossiers.add(cle(dossier_disque))
            existants, doublons = ({}, [])
            if reel:
                existants, doublons = _lister_disque(plan, plan.hako / dossier_disque, dossier_disque)
            precedents = {}
            for nom, genre, _, _ in entrees:
                connus = dossiers_avant if genre == 'dossier' else par_source
                avant = connus.get(os.path.join(dossier_source, nom))
                if avant is not None and posixpath.dirname(avant) == dossier_disque:
                    precedents[nom] = posixpath.basename(avant)
            noms = attribuer_noms([(nom, genre == 'dossier') for nom, genre, _, _ in entrees], precedents,
                                  plan.systeme)
            suivants = []
            for nom, genre, taille, date in entrees:
                nom_disque = noms[nom]
                chemin = f'{dossier_disque}/{nom_disque}'
                if nom_disque != nom:
                    plan.noms_changes.append((f'{source.chemin}/{relatif}{nom}', chemin))
                existant = existants.pop(cle(nom_disque), None)
                if existant is not None and existant.nom != nom_disque:
                    # Disque sensible à la casse : le nom exact, s'il est là, passe avant l'autre.
                    for numero, doublon in enumerate(doublons):
                        if doublon.nom == nom_disque:
                            doublons[numero], existant = existant, doublon
                            break
                if genre == 'dossier':
                    if existant is not None and existant.genre != 'dossier':
                        plan.de_cote[f'{dossier_disque}/{existant.nom}'] = None
                    suivants.append((os.path.join(dossier_source, nom), chemin, f'{relatif}{nom}/',
                                     existant is not None and existant.genre == 'dossier'))
                else:
                    _decider(plan, source, os.path.join(dossier_source, nom), chemin, taille, date, existant,
                             bloc)
            for existant in [*existants.values(), *doublons]:
                chemin = f'{dossier_disque}/{existant.nom}'
                if existant.genre == 'fichier' and chemin in plan.manifeste:
                    plan.de_cote[chemin] = None
                    plan.disparus += 1
                elif existant.genre == 'dossier':
                    _partiels_sous(plan, chemin)    # dossier parti de la HAKO pendant une copie coupée
            pile.extend(reversed(suivants))
    # Fichiers de la copie d'avant dans des dossiers que cette copie ne remplit plus (personne retirée,
    # dossier effacé sur la HAKO) : mis de côté, sauf sous un dossier de la HAKO qui ne s'est pas lu ou
    # qui manque. Ceux-là restent, et restent connus : sans leur empreinte, ils seraient tous relus à
    # la copie suivante, et ceux effacés entre-temps de la HAKO ne seraient jamais mis de côté.
    chemins = _VerifChemins(plan.hako)
    for chemin in plan.manifeste:
        if chemin in plan.de_cote or cle(posixpath.dirname(chemin)) in plan.dossiers:
            continue
        if not chemins.fichier_reel(chemin):
            continue
        if _sous(cle(chemin), plan.proteges):
            plan.garder.add(chemin)
        else:
            plan.de_cote[chemin] = None
            plan.disparus += 1


def _decider(plan, source, chemin_source, chemin, taille, date, existant, bloc):
    """Un fichier de la HAKO : rien à faire, à copier, à remplacer, ou à contrôler."""
    plan.fichiers += 1
    if plan.systeme == 'vfat' and taille > LIMITE_FAT32:
        plan.trop_gros[source.sorte] = plan.trop_gros.get(source.sorte, 0) + 1
        # Sa copie d'avant (plus petite) reste sur le disque : elle reste connue, comme quand le fichier
        # grossit pendant la copie (_Copie._sauter), pour être mise de côté s'il quitte la HAKO.
        entree = plan.manifeste.get(chemin)
        if (entree is not None and existant is not None and existant.genre == 'fichier'
                and existant.nom == posixpath.basename(chemin)
                and meme_version(entree.taille, entree.date, existant.taille, existant.date)):
            plan.garder.add(chemin)
        return
    dossier_disque = posixpath.dirname(chemin)
    ecarter = None if existant is None else f'{dossier_disque}/{existant.nom}'
    controler = False
    if (existant is not None and existant.genre == 'fichier' and existant.nom == posixpath.basename(chemin)
            and meme_version(taille, date, existant.taille, existant.date)):
        entree = plan.manifeste.get(chemin)
        if entree is not None and entree.source != chemin_source:
            pass                                # la copie d'un autre fichier : mise de côté, puis copie
        elif entree is not None and entree.a_refaire:
            ecarter = None                      # même version, mais relue fausse : recopiée par-dessus
        elif entree is not None and meme_version(entree.taille, entree.date, existant.taille, existant.date):
            plan.garder.add(chemin)
            return
        else:
            ecarter, controler = None, True     # copiée par une copie coupée, ou empreinte perdue
    plan.taches.append(Tache(source.sorte, chemin_source, chemin, taille, date, ecarter, controler))
    if not controler:
        plan.octets += taille
        plan.octets_disque += -(-taille // bloc) * bloc


# Copie ---------------------------------------------------------------------------------------------------

class _Rangement:
    """Le dossier « Anciennes versions/<jour> » de cette copie : y ranger, en reprendre."""

    def __init__(self, hako, jour):
        self.hako = hako
        self.jour = jour
        self.contenus = {}          # dossier → {clé : (nom, vrai dossier)}

    def _contenu(self, dossier):
        if dossier not in self.contenus:
            contenu = {}
            try:
                with os.scandir(dossier) as lecture:
                    for entree in lecture:
                        reel = entree.is_dir(follow_symlinks=False) and not entree.is_symlink()
                        contenu.setdefault(cle(entree.name), (entree.name, reel))
            except FileNotFoundError:
                pass
            self.contenus[dossier] = contenu
        return self.contenus[dossier]

    def _sous_dossier(self, parent, nom):
        contenu = self._contenu(parent)
        numero, candidat = 1, nom
        while True:
            trouve = contenu.get(cle(candidat))
            if trouve is None:
                os.mkdir(parent / candidat)
                contenu[cle(candidat)] = (candidat, True)
                return parent / candidat
            if trouve[1]:
                return parent / trouve[0]
            numero += 1
            candidat = avec_numero(nom, numero, dossier=True)

    def ranger(self, chemin):
        """Déplace HAKO/<chemin> dans Anciennes versions/<jour>/<chemin> ; rend sa nouvelle place."""
        _dossier_reel(self.hako / ANCIENNES)
        dossier = self._sous_dossier(self.hako / ANCIENNES, self.jour)
        parties = chemin.split('/')
        for partie in parties[:-1]:
            dossier = self._sous_dossier(dossier, partie)
        est_dossier = stat.S_ISDIR(os.lstat(self.hako / chemin).st_mode)
        contenu = self._contenu(dossier)
        numero, nom = 1, parties[-1]
        while cle(nom) in contenu:
            numero += 1
            nom = avec_numero(parties[-1], numero, est_dossier)
        os.rename(self.hako / chemin, dossier / nom)
        contenu[cle(nom)] = (nom, est_dossier)
        return dossier / nom

    def remettre(self, rangee, chemin):
        """Annule ranger (copie coupée ou sautée) : l'ancienne version reprend sa place."""
        os.rename(rangee, self.hako / chemin)
        self._contenu(rangee.parent).pop(cle(rangee.name), None)


class _Copie:
    """Une copie de secours en train de se faire (voir copier)."""

    def __init__(self, plan, date, avancement, arret, horloge, interruption):
        self.plan = plan
        self.hako = plan.hako
        self.date = date
        self.avancement = avancement or _rien
        self.arret = arret or _jamais
        self.horloge = horloge or _maintenant
        self.interruption = interruption
        self.rangement = _Rangement(self.hako, date.date().isoformat())
        self.tampon = bytearray(BLOC)
        self.nouveau = {}               # chemin → Empreinte, pour empreintes.json
        self.copies = []                # (chemin, Empreinte) copiés cette fois : à relire
        self.prets = set()              # dossiers du disque déjà vérifiés ou créés
        self.journal = None
        self.non_synchronises = 0
        self.etat_avant = {}
        self.debut = None
        self.etape = None
        self.position = (0, 0)          # fichiers faits et total de l'étape en cours
        self.octets_etape = (0, 0)      # octets écrits et à écrire dans l'étape en cours
        self.nombres = dict.fromkeys(('copies', 'octets', 'controles', 'de_cote', 'sautes', 'illisibles',
                                      'relus', 'ecarts', 'ecarts_restants'), 0)
        self.trop_gros = dict(plan.trop_gros)

    # Ce que voit la page

    def _avancer(self, etape=None, fait=None, total=None, phrase=None):
        self.avancement(etape=etape, fait=fait, total=total, phrase=phrase)

    def _arreter_si_demande(self, message=ARRET):
        if self.arret():
            self.fermer_journal()
            raise self.interruption(message)

    # Le journal des fichiers copiés (reprise d'une copie coupée)

    def _noter(self, chemin, entree):
        self.nouveau[chemin] = entree
        if self.journal is None:
            descripteur = os.open(self.hako / TECHNIQUE / JOURNAL,
                                  os.O_WRONLY | os.O_APPEND | os.O_CREAT | O_NOFOLLOW, 0o644)
            self.journal = open(descripteur, 'a', encoding='utf-8', newline='\n')
        self.journal.write(_json({'chemin': chemin, **entree._asdict()}) + '\n')
        self.journal.flush()
        self.non_synchronises += 1
        if self.non_synchronises >= FSYNC_JOURNAL:
            os.fsync(self.journal.fileno())
            self.non_synchronises = 0

    def fermer_journal(self):
        if self.journal is not None:
            with contextlib.suppress(OSError):
                self.journal.flush()
                os.fsync(self.journal.fileno())
            with contextlib.suppress(OSError):
                self.journal.close()
            self.journal = None
            self.non_synchronises = 0

    # Les étapes

    def executer(self):
        self.debut = self.horloge()
        self._preparer()
        for sorte, taches in groupby(self.plan.taches, key=lambda t: t.sorte):
            self._copier_sorte(sorte, list(taches))
        self._verifier()
        return self._finir()

    def _ecrire_etat(self, etat, fin=None, nombres=None):
        donnees = {'version': 1, 'etat': etat, 'jour': self.date.date().isoformat(),
                   'debut': self.debut.isoformat(timespec='seconds'),
                   'fin': fin.isoformat(timespec='seconds') if fin else None,
                   'systeme': self.plan.systeme, 'nombres': nombres or {},
                   'derniere_complete': self.etat_avant.get('derniere_complete')}
        if etat == 'complete':
            donnees['derniere_complete'] = donnees['fin']
        if isinstance(self.etat_avant.get('verification'), dict):
            donnees['verification'] = self.etat_avant['verification']
        ecrire_etat(self.plan.racine, donnees)

    def _preparer(self):
        _dossier_reel(self.hako)
        _dossier_reel(self.hako / TECHNIQUE)
        self.etat_avant = lire_etat(self.plan.racine)    # « en cours » d'une copie coupée : sans effet
        self._ecrire_etat('en cours')
        self._avancer(ETAPE_PREPARATION, None, None, 'Préparation de la copie.')
        if not os.path.lexists(self.hako / LISEZ_MOI):
            ecrire_atomique(self.hako / LISEZ_MOI, texte_lisez_moi(), encodage='utf-8-sig')
        for dossier in (self.hako, self.hako / TECHNIQUE):
            with os.scandir(dossier) as lecture:
                restes = [entree.name for entree in lecture
                          if PROVISOIRE.fullmatch(entree.name) and entree.is_file(follow_symlinks=False)]
            for nom in restes:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(dossier / nom)
        vides = set()
        for chemin in self.plan.partiels:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.hako / chemin)
            vides.add(posixpath.dirname(chemin))
        for chemin in self.plan.de_cote:
            self._arreter_si_demande()
            if self._mettre_de_cote(chemin) is not None:
                vides.add(posixpath.dirname(chemin))
        self._retirer_dossiers_vides(vides)

    def _mettre_de_cote(self, chemin):
        """HAKO/<chemin> → Anciennes versions/<jour>/<chemin> ; None s'il n'y est plus (ou dossier vide)."""
        try:
            mesure = os.lstat(self.hako / chemin)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if stat.S_ISDIR(mesure.st_mode):
            with contextlib.suppress(OSError):
                os.rmdir(self.hako / chemin)        # vide : rien à garder
                return None
        rangee = self.rangement.ranger(chemin)
        self.nombres['de_cote'] += 1
        return rangee

    def _retirer_dossiers_vides(self, dossiers):
        """Dossiers vidés par la mise de côté ou le retrait des restes, que cette copie ne remplit plus."""
        gardes = {cle(''), cle(TECHNIQUE), cle(ANCIENNES)}
        for dossier in sorted(dossiers, key=len, reverse=True):
            while dossier and cle(dossier) not in gardes and cle(dossier) not in self.plan.dossiers:
                try:
                    os.rmdir(self.hako / dossier)
                except OSError:
                    break
                dossier = posixpath.dirname(dossier)

    def _dossier_pret(self, relatif):
        courant, chemin = self.hako, ''
        for partie in relatif.split('/'):
            chemin = f'{chemin}/{partie}' if chemin else partie
            courant = courant / partie
            if chemin not in self.prets:
                _dossier_reel(courant)
                self.prets.add(chemin)
        return courant

    def _copier_sorte(self, sorte, taches):
        total = len(taches)
        octets_total = sum(t.taille for t in taches if not t.controler)
        self.etape, self.octets_etape = sorte, (0, octets_total)
        self._avancer(ETAPES[sorte], 0, total, phrase_avancement(sorte, 0, total, self.octets_etape))
        for fait, tache in enumerate(taches, 1):
            self._arreter_si_demande()
            self.position = (fait - 1, total)
            self._copier_fichier(tache)
            phrase = phrase_avancement(sorte, fait, total, self.octets_etape)
            self._avancer(ETAPES[sorte], fait, total, phrase)

    def _dans_le_fichier(self, ecrits):
        """Avancement au milieu d'un gros fichier (toutes les 256 Mio) : les octets bougent."""
        fait, total = self.position
        faits = (self.octets_etape[0] + ecrits, self.octets_etape[1])
        self._avancer(ETAPES[self.etape], fait, total, phrase_avancement(self.etape, fait, total, faits))

    def _sauter(self, tache, compteur):
        """Fichier laissé pour la prochaine copie : sa copie d'avant, restée sur le disque, reste connue."""
        if compteur == 'trop_gros':
            self.trop_gros[tache.sorte] = self.trop_gros.get(tache.sorte, 0) + 1
        else:
            self.nombres[compteur] += 1
        for chemin in {tache.chemin, tache.ecarter} - {None}:
            entree = self.plan.manifeste.get(chemin)
            if entree is not None and chemin not in self.nouveau and os.path.lexists(self.hako / chemin):
                self.nouveau[chemin] = entree

    def _racine_de(self, chemin):
        """Le dossier de la source qui contient chemin (les sources ne s'emboîtent jamais) ; None sinon."""
        for source in self.plan.sources:
            racine = str(source.dossier).rstrip('/')
            if chemin.startswith(racine + '/'):
                return racine
        return None

    def _copier_fichier(self, tache, relecture=False):
        """Copie (ou contrôle) un fichier ; rend son Empreinte, ou None s'il est sauté."""
        descripteur, mesure = _ouvrir_source(tache.source, self._racine_de(tache.source))
        if descripteur is None:
            self._sauter(tache, mesure)
            return None
        try:
            if self.plan.systeme == 'vfat' and mesure.st_size > LIMITE_FAT32:
                self._sauter(tache, 'trop_gros')
                return None
            ecarter = tache.ecarter
            if tache.controler:
                entree = self._controler(descripteur, mesure, tache)
                if entree is not None:
                    self.nombres['controles'] += 1
                    self._noter(tache.chemin, entree)
                    return entree
                ecarter = tache.chemin if os.path.lexists(self.hako / tache.chemin) else None
            return self._ecrire(descripteur, mesure, tache, ecarter, relecture)
        except _SourceIllisible:
            self._sauter(tache, 'illisibles')
            return None
        finally:
            os.close(descripteur)

    def _controler(self, descripteur, mesure, tache):
        """Fichier déjà là, sans empreinte sûre : relu des deux côtés ; son Empreinte s'ils sont égaux."""
        try:
            sha_disque, taille_disque = empreinte(self.hako / tache.chemin, self.tampon)
        except (FileNotFoundError, NotADirectoryError):
            return None
        sha_source, taille_source = _empreinte_source(descripteur, self.tampon)
        if sha_disque != sha_source or taille_disque != taille_source or taille_source != mesure.st_size:
            return None
        return Empreinte(mesure.st_size, round(mesure.st_mtime_ns / 1e9, 6), sha_source, tache.source)

    def _ecrire(self, descripteur, mesure, tache, ecarter, relecture):
        dossier = self._dossier_pret(posixpath.dirname(tache.chemin))
        final = self.hako / tache.chemin
        partiel = dossier / _nom_partiel(final.name)
        rangee = self._mettre_de_cote(ecarter) if ecarter else None
        avancer = _rien_octets if relecture or self.etape is None else self._dans_le_fichier
        try:
            sha = _transferer(descripteur, mesure, partiel, os.O_CREAT | os.O_TRUNC, self.tampon, self.arret,
                              avancer)
            os.replace(partiel, final)
        except (_SourceChangee, _SourceIllisible, _Arret) as raison:
            if rangee is not None:
                self.rangement.remettre(rangee, ecarter)
                self.nombres['de_cote'] -= 1
            if isinstance(raison, _Arret):
                self.fermer_journal()
                raise self.interruption(ARRET) from None
            self._sauter(tache, 'sautes' if isinstance(raison, _SourceChangee) else 'illisibles')
            return None
        except OSError:
            # Disque qui ne suit plus : l'ancienne version reprend sa place si c'est encore possible.
            with contextlib.suppress(OSError):
                os.unlink(partiel)
            if rangee is not None:
                with contextlib.suppress(OSError):
                    self.rangement.remettre(rangee, ecarter)
            raise
        entree = Empreinte(mesure.st_size, round(mesure.st_mtime_ns / 1e9, 6), sha, tache.source)
        if not relecture:
            self.nombres['copies'] += 1
            self.nombres['octets'] += mesure.st_size
            self.octets_etape = (self.octets_etape[0] + mesure.st_size, self.octets_etape[1])
            self.copies.append((tache.sorte, tache.chemin, entree))
        self._noter(tache.chemin, entree)
        return entree

    def _relit_bien(self, chemin, entree):
        try:
            sha, taille = empreinte(self.hako / chemin, self.tampon)
        except (FileNotFoundError, NotADirectoryError):
            return False
        return sha == entree.sha256 and taille == entree.taille

    def _verifier(self):
        """Relecture de chaque fichier copié cette fois ; un écart est recopié une fois, puis compté."""
        total = len(self.copies)
        if not total:
            return
        self.etape = None
        self._avancer(ETAPE_VERIFICATION, 0, total, phrase_avancement('relus', 0, total))
        for fait, (sorte, chemin, entree) in enumerate(self.copies, 1):
            self._arreter_si_demande()
            if not self._relit_bien(chemin, entree):
                self.nombres['ecarts'] += 1
                tache = Tache(sorte, entree.source, chemin, entree.taille, entree.date, None, False)
                nouvelle = self._copier_fichier(tache, relecture=True)
                if nouvelle is None or not self._relit_bien(chemin, nouvelle):
                    self.nombres['ecarts_restants'] += 1
                    self.nouveau[chemin] = (nouvelle or entree)._replace(a_refaire=True)
            self.nombres['relus'] += 1
            self._avancer(ETAPE_VERIFICATION, fait, total, phrase_avancement('relus', fait, total))

    def _finir(self):
        self.fermer_journal()
        for chemin in self.plan.garder:
            self.nouveau.setdefault(chemin, self.plan.manifeste[chemin])
        ecrire_manifeste(self.plan.racine, self.nouveau)
        ecrire_atomique(self.hako / TECHNIQUE / NOMS, texte_noms(self.plan.noms_changes),
                        encodage='utf-8-sig')
        # Complète seulement si tout ce qui est sur la HAKO est sur le disque et s'y relit : un fichier ou
        # un dossier de la HAKO illisible, ou le dossier d'une source déjà copiée qui manque : à refaire.
        manquants = self.plan.illisibles + self.plan.absentes_copiees
        complete = not (self.nombres['ecarts_restants'] or self.nombres['illisibles'] or manquants)
        etat = 'complete' if complete else 'a refaire'
        fin = self.horloge()
        ecrire_atomique(self.hako / LISEZ_MOI, texte_lisez_moi(fin if etat == 'complete' else None,
                                                                bool(self.plan.noms_changes)),
                        encodage='utf-8-sig')
        bilan = {'fichiers': self.plan.fichiers, **self.nombres,
                 'inchanges': len(self.plan.garder) + self.nombres['controles'],
                 'illisibles': self.nombres['illisibles'] + self.plan.illisibles,
                 'fichiers_illisibles': self.nombres['illisibles'], 'dossiers_manquants': manquants,
                 'sources_absentes': self.plan.absentes,
                 'trop_gros': sum(self.trop_gros.values()),
                 **{f'trop_gros_{sorte}': self.trop_gros.get(sorte, 0) for sorte in SORTES},
                 'noms_changes': len(self.plan.noms_changes),
                 'duree': max(0, round((fin - self.debut).total_seconds()))}
        self._ecrire_etat(etat, fin, bilan)
        return {'etat': etat, **bilan}


def _rien_octets(_):
    pass


def copier(plan, date, avancement=None, arret=None, *, horloge=None, interruption=Interruption):
    """Fait la copie que décrit plan (planifier) ; rend le bilan : {'etat', nombres…}.

    date : datetime de la copie (dossier « Anciennes versions/<AAAA-MM-JJ> ») ; avancement(etape,
    fait, total, phrase) et arret() : ceux du travail long ; horloge() : heure de fin (injectée dans
    les essais) ; interruption : la classe levée quand arret() est vrai (celle du service).
    Étapes : restes effacés, mises de côté, copie par sorte, relecture, puis empreintes.json,
    noms-modifies.txt, LISEZ-MOI.txt et copie.json (« complete », ou « a refaire » si une relecture
    reste fausse, si des fichiers ou des dossiers de la HAKO ne se lisent pas, ou si le dossier d'une
    source déjà copiée manque). Arrêtée ou coupée, la copie reste « en cours » et la suivante reprend.
    La place doit avoir été faite avant (liberer_place) ; ErreurCopie si le disque ne suit pas.
    """
    copie = _Copie(plan, date, avancement, arret, horloge, interruption)
    try:
        return copie.executer()
    except OSError as erreur:
        raise _erreur_disque(erreur) from erreur
    finally:
        copie.fermer_journal()


def copie_de_secours(sources, racine, systeme, date, avancement=None, arret=None, *, horloge=None,
                     interruption=Interruption, mesurer=place):
    """Toute la copie : manifeste, plan, place, copie. Rien n'est commencé si la place manque."""
    plan = planifier(sources, racine, systeme, lire_manifeste(racine))
    effaces = liberer_place(racine, plan.place_necessaire, mesurer)
    bilan = copier(plan, date, avancement, arret, horloge=horloge, interruption=interruption)
    bilan['anciennes_effacees'] = effaces
    return bilan


# Relecture de chaque mois --------------------------------------------------------------------------------

def verifier_echantillon(racine, manifeste, part, alea, avancement=None, arret=None, *, date=None,
                         interruption=Interruption):
    """Relit au hasard une part des fichiers de la copie, un au moins ; rend {'relus', 'ecarts', 'manquants'}.

    manifeste : lire_manifeste(racine), ou None pour le lire ; part : 0.02 pour 2 % ; alea : un
    random.Random (injecté). Un écart n'est jamais caché : le fichier est marqué « à refaire » dans
    empreintes.json (la prochaine copie le recopie) et copie.json passe de « complete » à « a refaire ».
    copie.json garde la date et les nombres de la relecture. Arrêtée (arret()) après un écart, elle le note
    aussi, avec « interrompue », avant de lever interruption ; arrêtée sans écart, elle ne change rien.
    """
    avancement, arret = avancement or _rien, arret or _jamais
    hako = Path(racine) / DOSSIER
    if manifeste is None:
        manifeste = lire_manifeste(racine)
    chemins = sorted(chemin for chemin, entree in manifeste.items() if not entree.a_refaire)
    nombre_choisi = min(len(chemins), max(1, math.ceil(len(chemins) * part))) if chemins and part > 0 else 0
    choisis = sorted(alea.sample(chemins, nombre_choisi))
    resultat = {'relus': 0, 'ecarts': 0, 'manquants': 0}
    fautifs = []
    tampon = bytearray(BLOC)
    verifs = _VerifChemins(hako)
    avancement(etape=ETAPE_VERIFICATION, fait=0, total=nombre_choisi,
               phrase=phrase_avancement('relus', 0, nombre_choisi))
    arretee = False
    try:
        for fait, chemin in enumerate(choisis, 1):
            if arret():
                arretee = True
                break
            entree = manifeste[chemin]
            if not verifs.fichier_reel(chemin):
                resultat['manquants'] += 1
                fautifs.append(chemin)
            else:
                sha, taille = empreinte(hako / chemin, tampon)
                if sha != entree.sha256 or taille != entree.taille:
                    resultat['ecarts'] += 1
                    fautifs.append(chemin)
            resultat['relus'] += 1
            avancement(etape=ETAPE_VERIFICATION, fait=fait, total=nombre_choisi,
                       phrase=phrase_avancement('relus', fait, nombre_choisi))
        if fautifs:
            nouveau = dict(manifeste)
            for chemin in fautifs:
                nouveau[chemin] = nouveau[chemin]._replace(a_refaire=True)
            ecrire_manifeste(racine, nouveau)
        if (fautifs or not arretee) and _VerifChemins(hako).dossier_reel(TECHNIQUE):
            etat = lire_etat(racine)
            if fautifs and etat.get('etat') == 'complete':
                etat['etat'] = 'a refaire'
            quand = date or _maintenant()
            etat['verification'] = {'date': quand.isoformat(timespec='seconds'), **resultat}
            if arretee:
                etat['verification']['interrompue'] = True
            ecrire_etat(racine, etat)
    except OSError as erreur:
        raise _erreur_disque(erreur, PLEIN_VERIFICATION, PROBLEME_VERIFICATION) from erreur
    if arretee:
        raise interruption(ARRET_VERIFICATION)
    return resultat


# Sens inverse : du disque vers la HAKO -----------------------------------------------------------------

def _deja_vu(chemin, vus):
    """Vrai si ce dossier a déjà été lu (boucle d'un disque abîmé) ; sinon le note. Illisible : faux."""
    try:
        mesure = os.stat(chemin, follow_symlinks=False)
    except OSError:
        return False
    marque = (mesure.st_dev, mesure.st_ino)
    if marque in vus:
        return True
    vus.add(marque)
    return False


def _compter(source, arret=None, interruption=Interruption):
    """(fichiers, octets) à copier depuis source, sans les liens ni les restes de copie.

    arret() est écouté à chaque dossier : sur un gros disque, compter prend déjà du temps.
    """
    fichiers = octets = 0
    vus = set()
    pile = [(str(source), 0)]
    while pile:
        if arret is not None and arret():
            raise interruption(ARRET_REMISE)   # comme _Remise
        dossier, profondeur = pile.pop()
        if profondeur > PROFONDEUR_MAX or _deja_vu(dossier, vus):
            continue
        for nom, genre, taille, _ in _lire_source(dossier) or ():
            if genre == 'dossier':
                pile.append((os.path.join(dossier, nom), profondeur + 1))
            elif not cle(nom).endswith(PARTIEL):
                fichiers += 1
                octets += taille
    return fichiers, octets


class _Remise:
    """Une copie d'un dossier vers un autre, sans mise de côté ni écrasement (voir copier_dossier).

    Côté destination, tout se fait dans des dossiers ouverts (dir_fd), jamais par un chemin : la HAKO
    écrit en root dans des dossiers où une application (Nextcloud) écrit aussi ; un dossier remplacé
    par un lien pendant la remise ne mène donc jamais l'écriture hors du dossier prévu. Seuls les
    dossiers du chemin en cours restent ouverts.
    """

    def __init__(self, systeme, avancement, arret, interruption, proprietaire, etape, mots, total, octets,
                 noms=None, tient=None):
        self.systeme = systeme
        self.tient = tient          # tient(taille) : faux quand le fichier ne tient plus (marge gardée)
        self.noms = noms            # vers la HAKO : nom d'arrivée voulu par l'application (Nextcloud)
        self.cle = cle if systeme is not None else (lambda nom: nom)
        self.probleme = PROBLEME_HAKO if systeme is None else PROBLEME_DISQUE
        self.avancement = avancement
        self.arret = arret
        self.interruption = interruption
        self.proprietaire = proprietaire
        self.etape = etape
        self.mots = mots
        self.total = total
        self.octets_total = octets
        self.tampon = bytearray(BLOC)
        self.fait = 0
        self.nombres = dict.fromkeys(('copies', 'octets', 'renommes', 'sautes', 'illisibles', 'trop_gros'), 0)
        self._vus = set()           # (st_dev, st_ino) des dossiers source déjà lus
        self._racine_source = None

    def _phrase(self, octets_faits):
        return phrase_avancement(self.mots, self.fait, self.total, (octets_faits, self.octets_total))

    def _avancer(self, ecrits=0):
        self.avancement(etape=self.etape, fait=self.fait, total=self.total,
                        phrase=self._phrase(self.nombres['octets'] + ecrits))

    def _nom(self, nom):
        """Nom à l'arrivée : adapté au disque, ou vers la HAKO (ext4) 255 octets au plus, extension gardée."""
        if self.systeme is not None:
            return nom_pour_disque(nom, self.systeme)
        return _raccourcir(self.noms(nom) if self.noms else nom)

    def _contenu(self, dossier):
        """{clé : (nom, vrai dossier)} du dossier ouvert dossier ; ses restes de copie coupée effacés."""
        contenu = {}
        with os.scandir(dossier) as lecture:
            entrees = list(lecture)
        for entree in entrees:
            if PROVISOIRE.fullmatch(entree.name) and entree.is_file(follow_symlinks=False):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(entree.name, dir_fd=dossier)
                continue
            contenu.setdefault(self.cle(entree.name), (entree.name, entree.is_dir(follow_symlinks=False)))
        return contenu

    def _ouvrir_destination(self, destination):
        """Crée destination et les dossiers qui lui manquent (au propriétaire voulu), puis l'ouvre."""
        manquants, chemin = [], destination
        while not os.path.lexists(chemin):
            manquants.append(chemin)
            chemin = chemin.parent
        for dossier in reversed(manquants):
            os.mkdir(dossier)
            if self.proprietaire:
                os.chown(dossier, *self.proprietaire, follow_symlinks=False)
        try:
            return os.open(destination, O_DOSSIER)
        except OSError as erreur:
            if erreur.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ErreurCopie('disque', self.probleme,
                                  'la destination n’est pas un vrai dossier') from erreur
            raise

    def _sous_dossier(self, parent, contenu, nom):
        """Nom, dans le dossier ouvert parent, du dossier qui reçoit le dossier nom : déjà là, ou créé."""
        propose = candidat = self._nom(nom)
        numero = 1
        while True:
            trouve = contenu.get(self.cle(candidat))
            if trouve is None:
                try:
                    os.mkdir(candidat, dir_fd=parent)
                except FileExistsError:
                    contenu[self.cle(candidat)] = (candidat, _est_dossier(candidat, parent))
                    continue
                if self.proprietaire:
                    descripteur = os.open(candidat, O_DOSSIER, dir_fd=parent)
                    try:
                        os.fchown(descripteur, *self.proprietaire)
                    finally:
                        os.close(descripteur)
                contenu[self.cle(candidat)] = (candidat, True)
                return candidat
            if trouve[1]:
                return trouve[0]
            numero += 1
            candidat = avec_numero(propose, numero, dossier=True)

    def _placer(self, provisoire, dossier, contenu, propose):
        """Donne au provisoire du dossier ouvert le premier nom libre (« IMG (2).jpg »…), sans écraser."""
        numero, candidat = 1, propose
        while True:
            while self.cle(candidat) in contenu:
                numero += 1
                candidat = avec_numero(propose, numero)
            try:
                os.link(provisoire, candidat, src_dir_fd=dossier, dst_dir_fd=dossier, follow_symlinks=False)
            except FileExistsError:
                contenu[self.cle(candidat)] = (candidat, False)
                continue
            except OSError as erreur:
                # Disque sans liens durs (exFAT, FAT) : renommage après vérification.
                if erreur.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK,
                                        errno.ENOSYS):
                    raise
                if _existe(candidat, dossier):
                    contenu[self.cle(candidat)] = (candidat, False)
                    continue
                os.rename(provisoire, candidat, src_dir_fd=dossier, dst_dir_fd=dossier)
            else:
                os.unlink(provisoire, dir_fd=dossier)
            contenu[self.cle(candidat)] = (candidat, False)
            return candidat

    def _copier(self, chemin_source, dossier, contenu, nom):
        """Copie un fichier dans le dossier ouvert dossier."""
        descripteur, mesure = _ouvrir_source(chemin_source, self._racine_source)
        if descripteur is None:
            self.nombres[mesure] += 1
            return
        provisoire = f'.{secrets.token_hex(8)}{PARTIEL}'
        try:
            if self.systeme == 'vfat' and mesure.st_size > LIMITE_FAT32:
                self.nombres['trop_gros'] += 1      # FAT32 le refuserait : sauté, compté
                return
            if self.tient is not None and not self.tient(mesure.st_size):
                raise OSError(errno.ENOSPC, 'place gardée pour les bases')
            _transferer(descripteur, mesure, provisoire, os.O_CREAT | os.O_EXCL, self.tampon, self.arret,
                        self._avancer, dossier=dossier, proprietaire=self.proprietaire)
            final = self._placer(provisoire, dossier, contenu, self._nom(nom))
        except _Arret:
            raise self.interruption(ARRET_REMISE) from None
        except (_SourceChangee, _SourceIllisible) as raison:
            self.nombres['sautes' if isinstance(raison, _SourceChangee) else 'illisibles'] += 1
            return
        finally:
            os.close(descripteur)
            with contextlib.suppress(OSError):
                os.unlink(provisoire, dir_fd=dossier)
        if final != nom:
            self.nombres['renommes'] += 1
        self.nombres['copies'] += 1
        self.nombres['octets'] += mesure.st_size

    def _remplir(self, dossier_source, dossier):
        """Copie les fichiers de dossier_source dans le dossier ouvert dossier, crée ses sous-dossiers ;
        rend (dossier, sous-dossiers à remplir ensuite : (nom à l'arrivée, chemin de la source))."""
        entrees = None if _deja_vu(dossier_source, self._vus) else _lire_source(dossier_source)
        if entrees is None:
            self.nombres['illisibles'] += 1
            return dossier, iter(())
        contenu = self._contenu(dossier)
        suivants = []
        for nom, genre, _, _ in entrees:
            if genre == 'dossier':
                arrivee = self._sous_dossier(dossier, contenu, nom)
                suivants.append((arrivee, os.path.join(dossier_source, nom)))
            elif not cle(nom).endswith(PARTIEL):
                if self.arret():
                    raise self.interruption(ARRET_REMISE)
                self._copier(os.path.join(dossier_source, nom), dossier, contenu, nom)
                self.fait += 1
                self._avancer()
        return dossier, iter(suivants)

    def executer(self, source, destination):
        cadres = []                 # (dossier ouvert, sous-dossiers à remplir), du haut vers le bas
        self._racine_source = str(source)
        try:
            cadres.append((self._ouvrir_destination(destination), iter(())))
            self._avancer()
            cadres[-1] = self._remplir(str(source), cadres[-1][0])
            while cadres:
                dossier, suivants = cadres[-1]
                prochain = next(suivants, None)
                if prochain is None:
                    cadres.pop()
                    os.close(dossier)
                    continue
                nom, dossier_source = prochain
                if len(cadres) > PROFONDEUR_MAX:
                    self.nombres['illisibles'] += 1
                    continue
                # Ouvert par son nom dans le dossier parent déjà ouvert, sans suivre de lien.
                cadres.append((os.open(nom, O_DOSSIER, dir_fd=dossier), iter(())))
                cadres[-1] = self._remplir(dossier_source, cadres[-1][0])
        finally:
            for dossier, _ in cadres:
                with contextlib.suppress(OSError):
                    os.close(dossier)
        return {'total': self.total, **self.nombres}


def _existe(nom, dossier):
    """Vrai si nom (fichier, dossier ou lien) est dans le dossier ouvert dossier."""
    try:
        os.stat(nom, dir_fd=dossier, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _est_dossier(nom, dossier):
    """Vrai si nom est un vrai dossier (pas un lien) dans le dossier ouvert dossier."""
    try:
        return stat.S_ISDIR(os.stat(nom, dir_fd=dossier, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def copier_dossier(source, destination, avancement=None, arret=None, *, systeme=None, etape=ETAPE_COPIE,
                   mots='fichiers', interruption=Interruption, proprietaire=None, noms=None, tient=None):
    """Copie l'arbre source dans destination, sans jamais rien écraser ni mettre de côté.

    Un fichier dont le nom est déjà pris reçoit « (2) », « (3) »… ; un dossier déjà là est complété.
    Chaque fichier passe par un provisoire caché (« .<16 chiffres>.hako-partiel », effacé au début de
    la copie suivante s'il reste), garde sa date, puis prend son nom par un lien dur (jamais par-dessus
    un autre). systeme : None vers la HAKO (noms gardés, raccourcis à 255 octets si besoin), ou exfat,
    vfat, ntfs vers un disque (noms adaptés, casse ignorée ; plus de 4 Gio vers vfat : sauté, compté
    dans trop_gros). proprietaire : (uid, gid) des fichiers et dossiers créés, dossiers manquants de
    destination compris. noms : vers la HAKO, fonction qui adapte chaque nom à l'application qui le reçoit
    (exports_fichiers.nom_pour_nextcloud : jamais « .htaccess » ni « .part »). Liens symboliques et
    restes « .hako-partiel » de la source ignorés. tient(taille) : faux quand le fichier suivant ne
    tient plus sur la destination (place gardée pour les bases) : ErreurCopie « plein ». Rend
    {'total', 'copies', 'octets', 'renommes', 'sautes', 'illisibles', 'trop_gros'}.
    """
    if systeme is not None:
        verifier_systeme(systeme)
    source, destination = Path(source), Path(destination)
    total, octets = _compter(source, arret, interruption)
    remise = _Remise(systeme, avancement or _rien, arret or _jamais, interruption, proprietaire, etape, mots,
                     total, octets, noms, tient)
    try:
        return remise.executer(source, destination)
    except OSError as erreur:
        if systeme is None:
            raise _erreur_disque(erreur, PLEIN_HAKO, PROBLEME_HAKO) from erreur
        raise _erreur_disque(erreur, PLEIN_DISQUE, PROBLEME_DISQUE) from erreur


def copier_vers_hako(source, destination, avancement=None, arret=None, *, interruption=Interruption,
                     proprietaire=None, noms=None, tient=None):
    """Remet dans la HAKO les fichiers d'un dossier du disque (« Remis depuis la copie du … »).

    Rien n'est écrasé ni mis de côté : un nom déjà pris reçoit « (2) ». Voir copier_dossier.
    """
    return copier_dossier(source, destination, avancement, arret, etape=ETAPE_REMISE, mots='remis',
                          interruption=interruption, proprietaire=proprietaire, noms=noms, tient=tient)
