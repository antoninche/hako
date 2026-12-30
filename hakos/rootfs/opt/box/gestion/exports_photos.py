"""Exports de Google Photos et d'iCloud Photos : les reconnaître sur un disque, puis les lire (PH5).

Sert au déménageur (modules/photos_demenager.py). Bibliothèque standard de Python seulement : rien
n'est extrait sur un disque, chaque photo est lue dans son archive au moment de l'envoyer.

  reconnaitre(point, arret)   les exports posés sur le disque ouvert sous point : archives .zip
                              (takeout-…-001.zip de Google, « iCloud Photos Part 1 of 3.zip » d'Apple),
                              ou dossiers déjà décompressés (Takeout/…, dossier qui tient un
                              « Photo Details.csv ») ; rend une Reconnaissance
  ouvrir(point, sources)      les sources ouvertes (archives et dossiers), à fermer avec fermer()
  catalogue(ouvertes, arret)  la liste des photos et vidéos à ranger, avec ce que l'export dit de
                              chacune : date, lieu, favori, archivée, albums ; rend un Catalogue

Google (Takeout) : chaque photo a, dans le même dossier, une fiche JSON (« IMG_1234.jpg.json »,
« IMG_1234.jpg.supplemental-metadata.json », noms coupés à 46 caractères, numéro « (1) » placé
avant « .json ») qui donne la date (photoTakenTime.timestamp, secondes depuis 1970 en texte), le
lieu (geoDataExif, sinon geoData), favorited, archived, trashed. Un dossier d'album a une fiche sans
photoTakenTime mais avec un titre (metadata.json, métadonnées.json, Metadaten.json… : le nom ne
compte pas, seul le contenu). Les dossiers « Photos from 2023 » n'ont pas de telle fiche : ce ne
sont pas des albums. Une photo d'un album est souvent aussi dans son dossier d'année : elle est lue
deux fois, Immich la reconnaît à son empreinte, elle n'est rangée qu'une fois et va dans l'album.
Les photos de la corbeille de Google (trashed) sont laissées de côté. Une photo sans fiche est
quand même rangée : Immich prend alors la date écrite dans la photo (EXIF).

Apple (iCloud Photos, demandé sur privacy.apple.com) : les photos sont dans des dossiers Photos/,
avec des fichiers « Photo Details.csv » (ou « Photo Details-1.csv »…) dont les colonnes imgName,
originalCreationDate (« Monday June 4,2022 12:11 PM GMT »), favorite, hidden, deleted sont lues
par leur nom ; les albums sont des fichiers CSV d'un dossier dont le nom finit par « Albums », un
nom de photo par ligne après la ligne de titre. Les souvenirs (Memories) ne sont pas repris. Une
photo marquée deleted (« Supprimés récemment ») est laissée de côté ; hidden la range archivée.
Le lien entre CSV et photo se fait par le nom du fichier : si un même nom a des dates différentes
dans plusieurs parties, aucune date n'est donnée (Immich prend celle de la photo).

Règles tirées de la lecture du code d'immich-go v0.32.0 (adapters/googlePhotos, adapters/folder) et
de ses fichiers d'essai, notées dans docs/chantier/preparation/briques-photos.md. Non vérifié sur de
vrais exports : forme exacte de l'arborescence d'Apple au-dessus de Photos/ ; noms des dossiers et
des suffixes « -modifié » de Google dans toutes les langues ; archives .zip de plus de 4 Gio (ZIP64,
lues par zipfile) ; durée de lecture d'un export de 100 Go sur un Pi 5.

Sûreté : aucun lien symbolique n'est suivi (archives ouvertes avec O_NOFOLLOW, dossiers lus avec
scandir sans suivre) ; une fiche JSON de plus de 1 Mio ou un CSV de plus de 64 Mio n'est pas lu ;
une photo d'une archive est lue par morceaux et ne peut pas dépasser la taille que l'archive annonce
(LectureTropLongue). Les noms de fichiers ne sortent jamais d'ici vers le journal.
"""

import csv
import io
import json
import os
import re
import stat
import struct
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone

from envoi_photos import dossier_ignore, est_media, est_video
from travaux import Interruption

GOOGLE, APPLE = 'google', 'apple'
SORTES = (GOOGLE, APPLE)
ZIP, DOSSIER = 'zip', 'dossier'

PROFONDEUR = 3                      # dossiers regardés sous la racine du disque pour trouver un export
ARCHIVES_MAX = 400                  # archives .zip regardées au plus
NOMS_REGARDES = 4000                # noms lus dans une archive au nom inconnu pour savoir ce qu'elle est
# Une archive est refusée avant d'être lue au-delà : zipfile lit tout son répertoire central et crée un
# objet par entrée (environ 660 octets chacun, mesuré), une clé piégée prendrait toute la mémoire.
ENTREES_MAX = 200_000
REPERTOIRE_MAX = 32 * 1024 * 1024   # octets du répertoire central
FICHE_MAX = 1024 * 1024             # taille maximale d'une fiche JSON de Google
CSV_MAX = 64 * 1024 * 1024          # taille maximale d'un CSV d'Apple
CONTROLE = 256                      # entrées lues entre deux regards sur arret()
DATE_MIN = -2208988800              # 1er janvier 1900, temps universel
DATE_MAX = 32503680000              # 1er janvier 3000
O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
O_DOSSIER = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | O_NOFOLLOW

# Noms des archives. Le navigateur ajoute parfois « (1) » quand le fichier existe déjà.
ZIP_GOOGLE = re.compile(r'^takeout-\d{8}T\d{6}Z(?:-\d+)*(?:\s*\(\d+\))?\.zip$', re.IGNORECASE)
TGZ_GOOGLE = re.compile(r'^takeout-.*\.(?:tgz|tar\.gz)$', re.IGNORECASE)
ZIP_APPLE = re.compile(r'^icloud photos part (\d+) of (\d+)(?:\s*\(\d+\))?\.zip$', re.IGNORECASE)
DOSSIER_APPLE = re.compile(r'^icloud photos part (\d+) of (\d+)(?:\s*\(\d+\))?$', re.IGNORECASE)
# Dossier « Takeout » décompressé ; l'Utilitaire d'archive du Mac nomme les suivants « Takeout 2 »…
DOSSIER_TAKEOUT = re.compile(r'^takeout(?:[ _-]?\(?\d+\)?)?$', re.IGNORECASE)
CSV_DETAILS = re.compile(r'^photo details(?:[-_ ]?\d+)?\.csv$', re.IGNORECASE)

# Fiches JSON de Google : « nom.ext » + partie coupée de « .supplemental-metadata » + « (n) » + .json.
SUPPLEMENT = '.supplemental-metadata'
NUMERO = re.compile(r'^(.*)\((\d+)\)$', re.DOTALL)
LONGUEUR_COUPE = 46                 # Google coupe le nom de la fiche (sans « .json ») vers 46 caractères
# Suffixes des copies retouchées par Google, selon la langue du compte (liste de GooglePhotosTakeoutHelper
# et d'immich-go ; pas vérifiée langue par langue).
RETOUCHES = ('-edited', '-modifié', '-modifie', '-bearbeitet', '-editado', '-modificato', '-bewerkt',
             '-redigeret', '-redigerad', '-muokattu', '-edytowane', '-upravené', '-編集済み', '-已修改')

MOIS = {nom: rang for rang, nom in enumerate(
    ('january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october',
     'november', 'december'), start=1)}
DATE_APPLE = re.compile(
    r'^\s*(?:[A-Za-z]+,?\s+)?([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*'
    r'(AM|PM)?\s*(?:GMT|UTC)?\s*$', re.IGNORECASE)
OUI = frozenset(('yes', 'true', '1', 'oui'))
APPLE_A_PLAT = ('Photos', 'Albums', 'Memories', 'Recently Deleted')
DOSSIERS_SUPPRIMES = frozenset(('recently deleted', 'supprimés récemment', 'supprimes recemment'))
# Dossiers de Google (noms selon la langue du compte, d'après GooglePhotosTakeoutHelper, PhotoMigrator et
# ptsync ; pas vérifiés langue par langue). Les dossiers d'année gardent souvent « Photos from » en
# français et en italien ; leur metadata.json ({"title": "Photos from 2012"}) n'est pas un album.
# Dossier de Google Photos dans un Takeout (nom selon la langue) : Takeout/<conteneur>/… ; les autres
# produits (Drive, YouTube, Keep…) sont à côté et ne sont pas lus.
CONTENEURS_GOOGLE = frozenset(('google photos', 'google fotos', 'google foto', 'fotky google', 'google фото',
                               'google снимки', 'google zdjęcia', 'google fotók', 'google fotoğraf',
                               'google 相册', 'google 相簿', 'google フォト', 'google 포토', 'google ภาพถ่าย'))
ANNEE_GOOGLE = re.compile(r'^(?:photos from|fotos del|fotos de|fotos von|foto da|foto_s van|תמונות משנת) '
                          r'\d{4}$', re.IGNORECASE)
CORBEILLE_GOOGLE = frozenset(('trash', 'bin', 'corbeille', 'papierkorb', 'cestino', 'papelera', 'lixeira',
                              'prullenbak'))
ARCHIVE_GOOGLE = frozenset(('archive', 'archiver', 'archiv', 'archivio', 'archivo', 'arquivo', 'archief'))
VERROU_GOOGLE = frozenset(('locked folder', 'dossier verrouillé', 'gesperrter ordner', 'cartella bloccata',
                           'carpeta bloqueada', 'pasta trancada'))


class LectureTropLongue(Exception):
    """Une photo d'une archive donne plus d'octets que la taille annoncée : archive abîmée ou piégée."""


# Formes ---------------------------------------------------------------------------------------------

def nfc(texte):
    return unicodedata.normalize('NFC', str(texte))


@dataclass(frozen=True)
class Source:
    """Un export sur le disque : une archive .zip ou un dossier, chemin relatif à la racine du disque."""
    sorte: str
    genre: str
    chemin: str
    partie: tuple = None            # (n, total) pour une archive d'Apple, sinon None


@dataclass
class Reconnaissance:
    """Ce que reconnaitre() a trouvé : sources, et ce qui ne se lit pas (archives .tgz de Google)."""
    sources: list = field(default_factory=list)
    tgz: int = 0
    taille: int = 0                 # octets des archives trouvées (les dossiers ne sont pas parcourus ici)

    def sortes(self):
        return [s for s in SORTES if any(source.sorte == s for source in self.sources)]

    def manquantes(self):
        """Parties d'Apple manquantes : [(n, total)] d'après « Part n of total »."""
        vues, totaux = set(), set()
        for source in self.sources:
            if source.sorte == APPLE and source.partie:
                vues.add(source.partie)
                totaux.add(source.partie[1])
        manque = []
        for total in sorted(totaux):
            manque += [(n, total) for n in range(1, total + 1) if (n, total) not in vues]
        return manque

    def vide(self):
        return not self.sources

    def resume(self):
        """Ce que la carte du déménageur montre (sans nom de fichier), gardé avec la lecture du disque."""
        return {'sortes': self.sortes(), 'archives': sum(1 for s in self.sources if s.genre == ZIP),
                'dossiers': sum(1 for s in self.sources if s.genre == DOSSIER), 'taille': self.taille,
                'manquantes': [list(p) for p in self.manquantes()], 'tgz': self.tgz}


@dataclass(slots=True)
class Media:
    """Une photo ou une vidéo à ranger, et ce que l'export en dit."""
    source: int                     # rang de la source dans la liste ouverte
    chemin: str                     # chemin dans la source (séparateur « / »)
    nom: str                        # nom du fichier, tel qu'Immich le gardera
    taille: int
    date_fichier: float = None      # date de l'entrée de l'archive, ou du fichier
    date: float = None              # date de prise de vue d'après l'export (secondes, temps universel)
    latitude: float = None
    longitude: float = None
    favori: bool = False
    archive: bool = False
    albums: tuple = ()
    video: bool = False


@dataclass
class Catalogue:
    medias: list = field(default_factory=list)
    albums: list = field(default_factory=list)       # noms des albums, dans l'ordre de leur découverte
    corbeille: int = 0              # laissées de côté : corbeille de Google, supprimées d'Apple
    verrouillees: int = 0           # laissées de côté : dossier verrouillé de Google
    masquees: int = 0               # photos masquées chez Apple, rangées dans l'archive d'Immich
    sans_fiche: int = 0             # photos de Google sans fiche JSON (rangées avec la date de la photo)
    autres: int = 0                 # fichiers qui ne sont ni photo ni vidéo pour Immich, ni fiche

    @property
    def taille(self):
        return sum(m.taille for m in self.medias)

    def compte(self):
        videos = sum(1 for m in self.medias if m.video)
        return len(self.medias) - videos, videos


# Reconnaître ----------------------------------------------------------------------------------------

def sorte_archive(nom):
    """GOOGLE, APPLE ou None d'après le seul nom d'une archive."""
    if ZIP_GOOGLE.match(nom):
        return GOOGLE
    if ZIP_APPLE.match(nom):
        return APPLE
    return None


def partie_apple(nom):
    trouve = ZIP_APPLE.match(nom) or DOSSIER_APPLE.match(nom)
    if not trouve:
        return None
    n, total = int(trouve.group(1)), int(trouve.group(2))
    return (n, total) if 1 <= n <= total <= 999 else None


def sorte_des_noms(noms):
    """GOOGLE, APPLE ou None d'après les noms (chemins « / ») d'une archive ou d'un dossier."""
    google = apple = False
    for nom in noms:
        morceaux = nfc(nom).strip('/').split('/')
        dernier = morceaux[-1]
        if CSV_DETAILS.match(dernier):
            apple = True
        if len(morceaux) >= 3 and morceaux[0].casefold() == 'takeout' and dernier.casefold().endswith('.json'):
            google = True
    if google and not apple:
        return GOOGLE
    if apple and not google:
        return APPLE
    return None


def _ouvrir_sans_lien(chemin):
    """Descripteur d'un fichier ordinaire, sans suivre de lien ; OSError sinon.

    O_NONBLOCK : un tube nommé (possible sur NTFS) ne bloque pas l'ouverture ; il est refusé ensuite.
    """
    descripteur = os.open(chemin, os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descripteur).st_mode):
            raise OSError('pas un fichier ordinaire')
    except BaseException:
        os.close(descripteur)
        raise
    return descripteur


def taille_annoncee(fichier):
    """(entrées, octets du répertoire central) annoncés par la fin de l'archive, ZIP64 compris.

    Lit au plus 64 Kio, sans rien créer par entrée ; zipfile.BadZipFile si la fin est illisible.
    """
    fichier.seek(0, os.SEEK_END)
    taille = fichier.tell()
    debut = max(0, taille - (22 + 65535))
    fichier.seek(debut)
    fin = fichier.read()
    place = fin.rfind(b'PK\x05\x06')
    if place < 0 or len(fin) - place < 22:
        raise zipfile.BadZipFile('fin de l’archive introuvable')
    entrees, octets = struct.unpack('<10xHL6x', fin[place:place + 22])
    if entrees == 0xFFFF or octets == 0xFFFFFFFF:
        # ZIP64 : le localisateur (20 octets) précède la fin ordinaire et donne la place de la fin ZIP64.
        if place < 20 or fin[place - 20:place - 16] != b'PK\x06\x07':
            raise zipfile.BadZipFile('fin ZIP64 introuvable')
        place64, = struct.unpack('<8xQ4x', fin[place - 20:place])
        fichier.seek(place64)
        tete = fichier.read(56)
        if len(tete) < 56 or tete[:4] != b'PK\x06\x06':
            raise zipfile.BadZipFile('fin ZIP64 illisible')
        entrees, octets = struct.unpack('<32xQQ8x', tete)
    fichier.seek(0)
    return entrees, octets


class _Archive(zipfile.ZipFile):
    """ZipFile qui ferme aussi le fichier qu'on lui a donné (zipfile ne ferme pas un fichier reçu).

    Refusée (zipfile.BadZipFile) avant toute lecture si elle annonce plus de ENTREES_MAX entrées ou un
    répertoire central de plus de REPERTOIRE_MAX octets.
    """

    def __init__(self, fichier):
        self._fichier = fichier
        entrees, octets = taille_annoncee(fichier)
        if entrees > ENTREES_MAX or octets > REPERTOIRE_MAX:
            raise zipfile.BadZipFile('archive trop grande')
        super().__init__(fichier)

    def close(self):
        try:
            super().close()
        finally:
            self._fichier.close()


def _zip(chemin):
    """Archive ouverte sur un fichier ordinaire (sans lien) ; zipfile.BadZipFile ou OSError sinon."""
    fichier = os.fdopen(_ouvrir_sans_lien(chemin), 'rb')
    try:
        return _Archive(fichier)
    except BaseException:
        fichier.close()
        raise


def _noms_archive(chemin, limite=NOMS_REGARDES):
    with _zip(chemin) as archive:
        return [info.filename for info in archive.infolist()[:limite]]


def _takeout_photos(chemin):
    """Vrai si le dossier « Takeout » tient Google Photos : un conteneur au nom connu, ou un dossier qui
    tient des dossiers d'année (« Photos from 2023 »). Un Takeout de Drive seul n'est pas un export de
    photos."""
    return bool(_conteneurs_dans(chemin))


def _conteneurs_dans(chemin):
    """Chemins des dossiers de Google Photos d'un dossier « Takeout » (voir _takeout_photos)."""
    try:
        with os.scandir(chemin) as lecture:
            enfants = [e for e in lecture if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    rendus = []
    for enfant in enfants:
        if conteneur_photos(enfant.name):
            rendus.append(os.path.normpath(enfant.path))
            continue
        try:
            with os.scandir(enfant.path) as lecture:
                if any(ANNEE_GOOGLE.match(nfc(e.name)) and e.is_dir(follow_symlinks=False) for e in lecture):
                    rendus.append(os.path.normpath(enfant.path))
        except OSError:
            continue
    return rendus


def _csv_directement(chemin):
    try:
        with os.scandir(chemin) as lecture:
            return any(CSV_DETAILS.match(nfc(e.name)) and e.is_file(follow_symlinks=False) for e in lecture)
    except OSError:
        return False


def _dossier_apple(chemin):
    """Vrai si le dossier tient un « Photo Details*.csv », directement ou dans son sous-dossier Photos/."""
    for dossier in (chemin, os.path.join(chemin, 'Photos')):
        try:
            with os.scandir(dossier) as lecture:
                for entree in lecture:
                    if CSV_DETAILS.match(nfc(entree.name)) and entree.is_file(follow_symlinks=False):
                        return True
        except OSError:
            continue
    return False


def reconnaitre(point, arret=None):
    """Les exports de Google et d'Apple posés sur le disque ouvert sous point.

    Regarde la racine et PROFONDEUR niveaux de dossiers, sans suivre de lien ni entrer dans un
    dossier trouvé comme export. Une archive au nom inconnu est reconnue par les noms qu'elle
    contient. Interruption si arret() devient vrai.
    """
    arret = arret or (lambda: False)
    racine = str(point)
    trouve = Reconnaissance()
    archives = 0
    pile = [('', 0)]
    lues = 0
    while pile:
        if arret():
            raise Interruption()
        relatif, profondeur = pile.pop()
        dossier = os.path.join(racine, relatif) if relatif else racine
        try:
            with os.scandir(dossier) as lecture:
                entrees = sorted(lecture, key=lambda e: e.name)
        except OSError:
            continue
        for entree in entrees:
            lues += 1
            if lues % CONTROLE == 0 and arret():
                raise Interruption()
            nom = nfc(entree.name)
            chemin_relatif = f'{relatif}/{entree.name}' if relatif else entree.name
            try:
                if entree.is_symlink():
                    continue
                if entree.is_file(follow_symlinks=False):
                    bas = nom.casefold()
                    if TGZ_GOOGLE.match(nom):
                        trouve.tgz += 1
                        continue
                    if not bas.endswith('.zip') or nom.startswith('._') or archives >= ARCHIVES_MAX:
                        continue
                    archives += 1
                    sorte = sorte_archive(nom)
                    if sorte is None:
                        try:
                            sorte = sorte_des_noms(_noms_archive(entree.path))
                        except (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
                            continue
                    if sorte is None:
                        continue
                    partie = partie_apple(nom) if sorte == APPLE else None
                    trouve.sources.append(Source(sorte, ZIP, chemin_relatif, partie))
                    trouve.taille += entree.stat(follow_symlinks=False).st_size
                elif entree.is_dir(follow_symlinks=False):
                    if dossier_ignore(entree.name):
                        continue
                    sorte, source = None, chemin_relatif
                    if DOSSIER_TAKEOUT.match(nom):
                        sorte = GOOGLE if _takeout_photos(entree.path) else None
                    elif _dossier_apple(entree.path):
                        sorte = APPLE
                        # Export d'Apple copié à plat (Photos/ et Albums/ côte à côte) : la source est
                        # le dossier qui tient les deux, pour lire aussi les albums.
                        if nom.casefold() == 'photos' and _csv_directement(entree.path) and any(
                                os.path.isdir(os.path.join(dossier, a)) for a in ('Albums', 'Memories')):
                            source = relatif
                    if sorte is not None and not any(s.chemin == source for s in trouve.sources):
                        partie = partie_apple(os.path.basename(source) or nom) if sorte == APPLE else None
                        trouve.sources.append(Source(sorte, DOSSIER, source, partie))
                    elif profondeur < PROFONDEUR:
                        pile.append((chemin_relatif, profondeur + 1))
            except OSError:
                continue
    # Un « Photo Details.csv » à la racine même du disque : le disque entier est l'export d'Apple.
    if not trouve.sources and _dossier_apple(racine):
        trouve.sources.append(Source(APPLE, DOSSIER, '', None))
    trouve.sources.sort(key=lambda s: (s.sorte, s.partie or (0, 0), s.chemin))
    return trouve


def hors_rangement_ordinaire(point, trouve=None):
    """Pour le rangement ordinaire d'un disque (modules/photos_import.py) : (tout, ignorer). tout est vrai
    si le disque entier est un export ; ignorer(chemin, nom) dit si un dossier est à laisser au
    déménageur. Avec la reconnaissance (trouve) : les dossiers qu'elle a trouvés, rien d'autre. Sans elle
    (recherche trop longue) : par sûreté, les dossiers « Takeout… », « iCloud Photos Part N of M » et
    « Recently Deleted » aussi profonds que reconnaitre regarde."""
    racine = os.path.normpath(str(point))
    if trouve is not None:
        dossiers = set()
        for source in trouve.sources:
            if source.genre != DOSSIER:
                continue
            chemin = os.path.normpath(os.path.join(racine, source.chemin))
            if source.sorte == GOOGLE:
                # Seul Google Photos est au déménageur ; Drive ou Keep du même Takeout restent ordinaires.
                dossiers.update(_conteneurs_dans(chemin))
            elif chemin != racine:
                dossiers.add(chemin)
            else:
                # Export d'Apple à plat à la racine : ses dossiers seulement, le reste du disque est ordinaire.
                dossiers.update(os.path.join(chemin, nom) for nom in APPLE_A_PLAT)

        def ignorer(chemin, nom):
            return os.path.normpath(chemin) in dossiers
        return False, ignorer

    def ignorer_par_nom(chemin, nom):
        nom = nfc(nom)
        profondeur = os.path.relpath(os.path.normpath(chemin), racine).count(os.sep)
        return profondeur <= PROFONDEUR and (bool(DOSSIER_TAKEOUT.match(nom)) or bool(DOSSIER_APPLE.match(nom))
                                             or nom.casefold() in DOSSIERS_SUPPRIMES)
    return False, ignorer_par_nom


# Lire les sources -----------------------------------------------------------------------------------

@dataclass
class Entree:
    """Un fichier d'une source : chemin « / » dans la source, taille, date."""
    chemin: str
    taille: int
    date: float = None
    cle: object = None              # ZipInfo, ou chemin absolu pour un dossier


class Ouverte:
    """Une source ouverte : liste de ses fichiers, et lecture de l'un d'eux."""

    def __init__(self, racine, source):
        self.source = source
        self._archive = None
        self._racine = os.path.join(str(racine), source.chemin) if source.chemin else str(racine)
        if source.genre == ZIP:
            self._archive = _zip(self._racine)

    def fermer(self):
        if self._archive is not None:
            self._archive.close()
            self._archive = None

    def entrees(self, arret):
        """Les fichiers de la source (pas les dossiers), sans lien symbolique."""
        if self._archive is not None:
            rendues = []
            for rang, info in enumerate(self._archive.infolist()):
                if rang % CONTROLE == 0 and arret():
                    raise Interruption()
                if info.is_dir():
                    continue
                # Lien symbolique d'Unix rangé dans l'archive (attributs externes) : jamais suivi.
                if stat.S_ISLNK(info.external_attr >> 16):
                    continue
                nom = nfc(info.filename).replace('\\', '/').lstrip('/')
                if not nom or any(partie in ('', '.', '..') for partie in nom.split('/')):
                    continue
                try:
                    date = datetime(*info.date_time, tzinfo=timezone.utc).timestamp()
                except (ValueError, OverflowError):
                    date = None
                rendues.append(Entree(nom, info.file_size, date, info))
            return rendues
        rendues, pile, lues = [], [('', self._racine)], 0
        while pile:
            relatif, dossier = pile.pop()
            try:
                with os.scandir(dossier) as lecture:
                    entrees = list(lecture)
            except OSError:
                continue
            for entree in entrees:
                lues += 1
                if lues % CONTROLE == 0 and arret():
                    raise Interruption()
                nom = f'{relatif}/{nfc(entree.name)}' if relatif else nfc(entree.name)
                try:
                    if entree.is_symlink():
                        continue
                    if entree.is_dir(follow_symlinks=False):
                        if not dossier_ignore(entree.name):
                            pile.append((nom, entree.path))
                    elif entree.is_file(follow_symlinks=False):
                        mesure = entree.stat(follow_symlinks=False)
                        rendues.append(Entree(nom, mesure.st_size, mesure.st_mtime, entree.path))
                except OSError:
                    continue
        return rendues

    def ouvrir(self, entree):
        """Flux binaire du fichier, qui lève LectureTropLongue au-delà de sa taille annoncée."""
        if self._archive is not None:
            return _Borne(self._archive.open(entree.cle), entree.taille)
        return _Borne(os.fdopen(_ouvrir_sans_lien(entree.cle), 'rb'), entree.taille)

    def lire_petit(self, entree, maximum):
        """Contenu entier d'un petit fichier (fiche, CSV) ; None s'il est trop gros ou illisible."""
        if entree.taille > maximum:
            return None
        try:
            with self.ouvrir(entree) as flux:
                return flux.read(maximum + 1)
        except (OSError, zipfile.BadZipFile, LectureTropLongue, ValueError, RuntimeError, EOFError,
                NotImplementedError):
            return None


class _Borne(io.RawIOBase):
    """Flux qui refuse de rendre plus que la taille annoncée (archive piégée, « bombe » de zip)."""

    def __init__(self, flux, taille):
        super().__init__()
        self._flux = flux
        self._reste = taille

    def readable(self):
        return True

    def read(self, n=-1):
        if n is None or n < 0:
            n = self._reste + 1
        morceau = self._flux.read(min(n, self._reste + 1))
        self._reste -= len(morceau)
        if self._reste < 0:
            raise LectureTropLongue()
        return morceau

    def readinto(self, tampon):
        morceau = self.read(len(tampon))
        tampon[:len(morceau)] = morceau
        return len(morceau)

    def close(self):
        try:
            self._flux.close()
        finally:
            super().close()


def ouvrir(point, sources):
    """[Ouverte] dans l'ordre de sources ; une archive qui ne s'ouvre pas donne None à sa place."""
    ouvertes = []
    for source in sources:
        try:
            ouvertes.append(Ouverte(point, source))
        except (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
            ouvertes.append(None)
    return ouvertes


def fermer(ouvertes):
    for ouverte in ouvertes:
        if ouverte is not None:
            ouverte.fermer()


# Google ------------------------------------------------------------------------------------------------

def _nombre(valeur):
    try:
        nombre_lu = float(valeur)
    except (TypeError, ValueError):
        return None
    return nombre_lu if nombre_lu == nombre_lu and abs(nombre_lu) != float('inf') else None


def _date_google(fiche):
    """Secondes depuis 1970 de photoTakenTime (puis creationTime, date de mise en ligne, seulement si
    photoTakenTime n'en a pas) ; None si absente, nulle ou folle. Une photo d'avant 1970 (scan daté à la
    main) a un nombre négatif : il est gardé."""
    for cle in ('photoTakenTime', 'creationTime'):
        valeur = fiche.get(cle)
        if isinstance(valeur, dict):
            secondes = _nombre(valeur.get('timestamp'))
            if secondes is not None and secondes != 0 and DATE_MIN < secondes < DATE_MAX:
                return secondes
    return None


def _lieu_google(fiche):
    for cle in ('geoDataExif', 'geoData'):
        valeur = fiche.get(cle)
        if isinstance(valeur, dict):
            latitude, longitude = _nombre(valeur.get('latitude')), _nombre(valeur.get('longitude'))
            if latitude is None or longitude is None or (latitude == 0 and longitude == 0):
                continue
            if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                return latitude, longitude
    return None, None


def lire_fiche(contenu):
    """Une fiche JSON de Google → ('photo', fiche) | ('album', titre) | (None, None)."""
    if contenu is None:
        return None, None
    try:
        fiche = json.loads(contenu.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, None
    if not isinstance(fiche, dict):
        return None, None
    if isinstance(fiche.get('albumData'), dict):            # forme ancienne des albums
        fiche = fiche['albumData']
    if isinstance(fiche.get('photoTakenTime'), dict):
        return 'photo', fiche
    titre = fiche.get('title')
    if isinstance(titre, str) and titre.strip():
        return 'album', nfc(titre.strip())[:200]
    if isinstance(titre, str) and ('date' in fiche or 'access' in fiche):
        return 'album', ''              # album sans titre : il prend le nom de son dossier
    return None, None


def _coeur(nom_fiche):
    """« IMG.jpg.supplemental-metadata(1).json » → ('IMG.jpg.supplemental-metadata', 1)."""
    base = nom_fiche[:-5] if nom_fiche.casefold().endswith('.json') else nom_fiche
    trouve = NUMERO.match(base)
    if trouve:
        return trouve.group(1), int(trouve.group(2))
    return base, None


def _sans_numero(nom):
    """« IMG_1234(1).jpg » → ('IMG_1234.jpg', 1) ; « IMG_1234.jpg » → ('IMG_1234.jpg', None)."""
    base, extension = os.path.splitext(nom)
    trouve = NUMERO.match(base)
    if trouve and trouve.group(1):
        return trouve.group(1) + extension, int(trouve.group(2))
    return nom, None


def _sans_retouche(nom):
    """« IMG_1234-edited.jpg » → « IMG_1234.jpg » ; None si le nom n'a pas de suffixe de retouche."""
    base, extension = os.path.splitext(nom)
    plie = base.casefold()
    for suffixe in RETOUCHES:
        if plie.endswith(suffixe) and len(base) > len(suffixe):
            return base[:-len(suffixe)] + extension
    return None


def titre_de(nom, titre):
    """Vrai si le titre d'une fiche (le nom d'origine) peut être celui de la photo nom. Google coupe
    aussi les noms de photos trop longs : le titre peut alors commencer comme le nom, avec la même
    extension."""
    titre = nfc(titre)
    if titre == nom:
        return True
    base, extension = os.path.splitext(nom)
    base_titre, extension_titre = os.path.splitext(titre)
    return (len(nom.encode('utf-8')) >= LONGUEUR_COUPE - 6 and extension.casefold() == extension_titre.casefold()
            and base_titre.startswith(base))


def associer(noms_medias, fiches, arret=None):
    """Pour un dossier de Google : {nom de photo: fiche} d'après les noms des fiches et leur titre.

    noms_medias : noms des photos du dossier ; fiches : {nom de la fiche: fiche (dict)}. Règles, dans
    l'ordre : nom exact (« nom.json », « nom.supplemental-metadata.json » et numéro « (n) » du même
    rang) ; nom de fiche coupé (le début de « nom.supplemental-metadata », d'au moins le nom entier ou
    de LONGUEUR_COUPE - 6 caractères) ; titre de la fiche égal au nom ; copie retouchée (« -edited »,
    « -modifié »…) qui prend la fiche de l'original. Une fiche ne sert qu'à une photo, sauf à ses
    copies retouchées.
    """
    coeurs = {}
    for nom_fiche in fiches:
        coeur, rang = _coeur(nfc(nom_fiche))
        coeurs.setdefault(rang, []).append((coeur, nom_fiche))
    prises, rendu = set(), {}

    def titre_va(nom_fiche, original):
        titre = fiches[nom_fiche].get('title')
        return not isinstance(titre, str) or not titre.strip() or titre_de(original, titre)

    def chercher(nom):
        original, rang = _sans_numero(nom)
        voulu = original + SUPPLEMENT
        meilleure, longueur = None, -1
        for coeur, nom_fiche in coeurs.get(rang, ()):
            if nom_fiche in prises or not voulu.startswith(coeur):
                continue
            if len(coeur) < len(original):
                # Nom de fiche coupé : assez long, et le titre de la fiche (le vrai nom) doit aller.
                if len(coeur.encode('utf-8')) < LONGUEUR_COUPE - 6 or not titre_va(nom_fiche, original):
                    continue
            if len(coeur) > longueur:
                meilleure, longueur = nom_fiche, len(coeur)
        if meilleure is None and rang is not None:
            # Fiche « IMG.jpg(1).json » sans rang dans le coeur : déjà couvert ; « IMG(1).jpg.json » aussi.
            for coeur, nom_fiche in coeurs.get(None, ()):
                if nom_fiche not in prises and coeur in (nom, nom + SUPPLEMENT):
                    meilleure = nom_fiche
                    break
        if meilleure is None:
            for nom_fiche, fiche in fiches.items():
                titre = fiche.get('title')
                if nom_fiche in prises or not isinstance(titre, str):
                    continue
                if nfc(titre) == nom and rang is None:
                    meilleure = nom_fiche
                    break
        return meilleure

    arret = arret or (lambda: False)
    noms = sorted({nfc(n) for n in noms_medias})
    retouchees = []
    for numero, nom in enumerate(noms):
        if numero % CONTROLE == 0 and arret():
            raise Interruption()
        if _sans_retouche(nom) is not None:
            retouchees.append(nom)
            continue
        trouvee = chercher(nom)
        if trouvee is not None:
            prises.add(trouvee)
            rendu[nom] = fiches[trouvee]
    for nom in retouchees:
        trouvee = chercher(nom)
        if trouvee is not None:
            prises.add(trouvee)
            rendu[nom] = fiches[trouvee]
            continue
        original = _sans_retouche(nom)
        if original in rendu:
            rendu[nom] = rendu[original]
            continue
        # L'original n'est pas dans le dossier (ou a une autre extension) : sa fiche, si elle est libre.
        trouvee = chercher(original)
        if trouvee is not None:
            rendu[nom] = fiches[trouvee]
    return rendu


def conteneur_photos(nom):
    """Vrai si nom est le dossier de Google Photos dans un Takeout (« Google Photos », « Google Fotos »…)."""
    return nfc(nom).strip().casefold() in CONTENEURS_GOOGLE


def _dans_google_photos(chemin):
    """Chemin d'une entrée d'un export de Google → (conteneur, reste) si elle est dans le dossier de
    Google Photos, sinon None. Le chemin commence par « Takeout/ » dans une archive, pas dans un dossier
    « Takeout » décompressé (la source est ce dossier)."""
    morceaux = chemin.split('/')
    if morceaux and DOSSIER_TAKEOUT.match(morceaux[0]):
        morceaux = morceaux[1:]
    if len(morceaux) < 2:
        return None
    return morceaux[0], morceaux[1:]


def _conteneurs_retenus(par_conteneur):
    """Les conteneurs à lire : ceux au nom connu ; sinon (langue inconnue) ceux qui ressemblent à Google
    Photos (dossiers d'année, fiches « supplemental-metadata »)."""
    connus = {c for c in par_conteneur if conteneur_photos(c)}
    if connus:
        return connus
    return {c for c, signes in par_conteneur.items() if signes}


def _catalogue_google(ouvertes, rangs, arret, catalogue):
    """Ajoute au catalogue les photos des sources de Google (rangs) : un seul catalogue pour toutes les
    parties, car une fiche peut être dans une autre partie que sa photo (même chemin de dossier). Seul le
    dossier de Google Photos est lu : un Takeout peut aussi porter Drive, YouTube, Keep…"""
    dossiers = {}           # (conteneur, dossier) → {'medias': [(rang, entree)], 'fiches': {nom: (rang, entree)}}
    signes = {}             # conteneur → vrai s'il ressemble à Google Photos
    for rang in rangs:
        ouverte = ouvertes[rang]
        for entree in ouverte.entrees(arret):
            place_dans = _dans_google_photos(entree.chemin)
            if place_dans is None:
                continue
            conteneur, reste = place_dans
            nom = reste[-1]
            sous_dossier = '/'.join(reste[:-1])
            signe = signes.setdefault(conteneur, False)
            if not signe and ((len(reste) >= 2 and ANNEE_GOOGLE.match(nfc(reste[0]))) or
                              '.supplemental-' in nom.casefold() or '.suppl' in nom.casefold()):
                signes[conteneur] = True
            if nom.startswith('._'):
                continue
            place = dossiers.setdefault((conteneur, sous_dossier), {'medias': [], 'fiches': {}})
            if est_media(nom):
                place['medias'].append((rang, entree))
            elif nom.casefold().endswith('.json'):
                place['fiches'].setdefault(nom, (rang, entree))
            else:
                catalogue.autres += 1
    retenus = _conteneurs_retenus(signes)
    lues = 0
    for conteneur, sous_dossier in sorted(dossiers):
        if conteneur not in retenus:
            continue
        place = dossiers[(conteneur, sous_dossier)]
        lues += 1
        if lues % CONTROLE == 0 and arret():
            raise Interruption()
        nom_dossier = nfc(sous_dossier.rpartition('/')[2]).strip()
        fiches, album, titree = {}, None, False
        for nom, (rang, entree) in sorted(place['fiches'].items()):
            lues += 1
            if lues % CONTROLE == 0 and arret():
                raise Interruption()
            genre, valeur = lire_fiche(ouvertes[rang].lire_petit(entree, FICHE_MAX))
            if genre == 'photo':
                fiches[nom] = valeur
            elif genre == 'album':
                titree = titree or bool(valeur)
                album = valeur or nom_dossier[:200] or None
            else:
                catalogue.autres += 1
        # Dossiers à part de Google, reconnus à leur nom (selon la langue), seulement juste sous le
        # dossier de Google Photos et sans fiche d'album titrée : un album de la famille peut s'appeler
        # « Archive ». Les photos de la corbeille ont aussi « trashed » dans leur fiche.
        special = nom_dossier.casefold() if (sous_dossier and '/' not in sous_dossier and not titree) else ''
        if special in CORBEILLE_GOOGLE or special in VERROU_GOOGLE:
            nombre_vu = len({e.chemin for _, e in place['medias']})
            if special in CORBEILLE_GOOGLE:
                catalogue.corbeille += nombre_vu
            else:
                catalogue.verrouillees += nombre_vu
            continue
        if ANNEE_GOOGLE.match(nom_dossier) or (album and ANNEE_GOOGLE.match(album)) or special in ARCHIVE_GOOGLE:
            album = None
        if not place['medias']:
            continue
        if album and album not in catalogue.albums:
            catalogue.albums.append(album)
        noms = [entree.chemin.rpartition('/')[2] for _, entree in place['medias']]
        associees = associer(noms, fiches, arret)
        vus = set()
        for rang, entree in sorted(place['medias'], key=lambda m: m[1].chemin):
            nom = entree.chemin.rpartition('/')[2]
            if nom in vus:              # même chemin dans deux parties : un seul exemplaire
                continue
            vus.add(nom)
            fiche = associees.get(nom)
            media = Media(rang, entree.chemin, nom, entree.taille, entree.date, video=est_video(nom),
                          albums=(album,) if album else ())
            if fiche is None:
                catalogue.sans_fiche += 1
            else:
                if fiche.get('trashed') is True:
                    catalogue.corbeille += 1
                    continue
                media.date = _date_google(fiche)
                media.latitude, media.longitude = _lieu_google(fiche)
                media.favori = fiche.get('favorited') is True
                media.archive = fiche.get('archived') is True
            if special in ARCHIVE_GOOGLE:
                media.archive = True
            catalogue.medias.append(media)


# Apple -------------------------------------------------------------------------------------------------

def date_apple(texte):
    """« Monday June 4,2022 12:11 PM GMT » → secondes depuis 1970 (temps universel) ; None sinon."""
    trouve = DATE_APPLE.match(str(texte or ''))
    if not trouve:
        return None
    mois = MOIS.get(trouve.group(1).casefold())
    if mois is None:
        return None
    jour, annee, heure, minute = int(trouve.group(2)), int(trouve.group(3)), int(trouve.group(4)), \
        int(trouve.group(5))
    seconde = int(trouve.group(6) or 0)
    moment = (trouve.group(7) or '').upper()
    if moment == 'PM' and heure < 12:
        heure += 12
    elif moment == 'AM' and heure == 12:
        heure = 0
    try:
        return datetime(annee, mois, jour, heure, minute, seconde, tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _lignes_csv(contenu):
    if contenu is None or len(contenu) > CSV_MAX:
        return None
    try:
        texte = contenu.decode('utf-8-sig')
    except UnicodeDecodeError:
        texte = contenu.decode('latin-1')
    try:
        return list(csv.reader(io.StringIO(texte, newline='')))
    except csv.Error:
        return None


def lire_details(contenu):
    """Un « Photo Details.csv » → {nom: (date, favori, cachee, supprimee)} ; {} s'il ne se lit pas."""
    lignes = _lignes_csv(contenu)
    if not lignes:
        return {}
    titres = [nfc(t).strip().casefold() for t in lignes[0]]
    try:
        i_nom = titres.index('imgname')
    except ValueError:
        return {}
    colonne = {nom: (titres.index(nom) if nom in titres else None)
               for nom in ('originalcreationdate', 'favorite', 'hidden', 'deleted')}

    def valeur(ligne, nom):
        rang = colonne[nom]
        return ligne[rang].strip() if rang is not None and rang < len(ligne) else ''

    rendu = {}
    for ligne in lignes[1:]:
        if i_nom >= len(ligne) or not ligne[i_nom].strip():
            continue
        rendu.setdefault(nfc(ligne[i_nom].strip()), []).append((
            date_apple(valeur(ligne, 'originalcreationdate')),
            valeur(ligne, 'favorite').casefold() in OUI,
            valeur(ligne, 'hidden').casefold() in OUI,
            valeur(ligne, 'deleted').casefold() in OUI))
    return rendu


def lire_album_apple(contenu):
    """Un CSV d'album d'Apple → noms des photos (première colonne, après la ligne de titre)."""
    lignes = _lignes_csv(contenu)
    if not lignes:
        return []
    return [nfc(ligne[0].strip()) for ligne in lignes[1:] if ligne and ligne[0].strip()]


def _catalogue_apple(ouvertes, rangs, arret, catalogue):
    """Les photos des sources d'Apple. Une ligne de « Photo Details » se rapporte d'abord aux photos de
    sa propre partie : après IMG_9999, l'iPhone repart à IMG_0001, et deux photos différentes du même
    nom peuvent être dans deux parties. Sans ligne dans sa partie, une photo prend celles des autres
    parties ; si elles ne s'accordent pas, elle n'a ni date, ni favori, ni album (rangée quand même)."""
    details, par_partie, albums, medias = {}, {}, {}, []
    for rang in rangs:
        ouverte = ouvertes[rang]
        entrees = ouverte.entrees(arret)
        # Les photos d'Apple sont dans « Photos/ » ; une source qui est ce dossier même tient son CSV.
        csv_en_haut = any('/' not in e.chemin and CSV_DETAILS.match(e.chemin) for e in entrees)
        for entree in entrees:
            morceaux = entree.chemin.split('/')
            nom, dossier = morceaux[-1], (morceaux[-2] if len(morceaux) > 1 else '')
            if nom.startswith('._') or any(m.casefold() in DOSSIERS_SUPPRIMES for m in morceaux[:-1]):
                continue
            if nom.casefold().endswith('.csv'):
                if CSV_DETAILS.match(nom):
                    for cle, lignes in lire_details(ouverte.lire_petit(entree, CSV_MAX)).items():
                        details.setdefault(cle, []).extend(lignes)
                        par_partie.setdefault((rang, cle), []).extend(lignes)
                elif dossier.casefold().endswith('albums'):
                    titre = nfc(nom[:-4]).strip()[:200]
                    if titre:
                        albums.setdefault(titre, set()).update(
                            lire_album_apple(ouverte.lire_petit(entree, CSV_MAX)))
                continue
            if est_media(nom) and (dossier.casefold() == 'photos' or (len(morceaux) == 1 and csv_en_haut)):
                medias.append((rang, entree, nom))
            else:
                catalogue.autres += 1
    for titre in albums:
        catalogue.albums.append(titre)
    for numero, (rang, entree, nom) in enumerate(sorted(medias, key=lambda m: (m[0], m[1].chemin))):
        if numero % CONTROLE == 0 and arret():
            raise Interruption()
        lignes = par_partie.get((rang, nom)) or details.get(nom, [])
        if lignes and all(ligne[3] for ligne in lignes):
            catalogue.corbeille += 1
            continue
        media = Media(rang, entree.chemin, nom, entree.taille, entree.date, video=est_video(nom))
        # Plusieurs lignes pour ce nom : elles ne valent que si elles disent la même chose.
        sures = len({ligne[:3] for ligne in lignes}) == 1
        if sures:
            media.date, media.favori, media.archive = lignes[0][0], lignes[0][1], lignes[0][2]
        elif lignes:
            media.archive = any(ligne[2] for ligne in lignes)       # dans le doute, à l'abri des regards
        if media.archive:
            catalogue.masquees += 1
        if sures or not lignes:
            media.albums = tuple(titre for titre, noms in albums.items() if nom in noms)
        catalogue.medias.append(media)


# Catalogue ---------------------------------------------------------------------------------------------

def catalogue(ouvertes, arret=None):
    """Toutes les photos et vidéos des sources ouvertes (None : archive illisible, sautée)."""
    arret = arret or (lambda: False)
    rendu = Catalogue()
    for sorte, lire in ((GOOGLE, _catalogue_google), (APPLE, _catalogue_apple)):
        rangs = [rang for rang, ouverte in enumerate(ouvertes)
                 if ouverte is not None and ouverte.source.sorte == sorte]
        if rangs:
            lire(ouvertes, rangs, arret, rendu)
    dater_videos_animees(rendu.medias)
    return rendu


def dater_videos_animees(medias):
    """La vidéo d'une photo animée (IMG_0101.HEIC et IMG_0101.MOV, même dossier) sans date d'après
    l'export prend celle de sa photo ; Immich relie ensuite les deux d'après leurs données. Elle n'est
    pas mise dans les albums : Immich la cache derrière sa photo et la retire des albums
    (linkLivePhotos, server/src/services/metadata.service.ts de la v4.0.1)."""
    dates = {}
    for media in medias:
        if not media.video:
            dossier, _, nom = media.chemin.rpartition('/')
            cle = (media.source, dossier, os.path.splitext(nom)[0].casefold())
            if dates.get(cle) is None:
                dates[cle] = media.date
    for media in medias:
        if not media.video:
            continue
        dossier, _, nom = media.chemin.rpartition('/')
        cle = (media.source, dossier, os.path.splitext(nom)[0].casefold())
        if cle in dates:
            media.albums = ()
            if media.date is None:
                media.date = dates[cle]
