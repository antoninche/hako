"""Les fichiers d'un disque branché, pour le déménageur de fichiers (modules/fichiers_demenager.py).

Deux sortes de contenu :
  - les exports des services en ligne, chacun recopié dans un dossier à son nom chez la personne
    (« Google Drive », « iCloud Drive », « OneDrive », « Dropbox »…) : la partie Drive d'un Google
    Takeout (archives « takeout-…-001.zip » ou dossier « Takeout » décompressé), l'export d'iCloud
    Drive d'Apple (« iCloud Drive.zip », « iCloud Drive Part 1 of 2.zip », ou le dossier), le
    téléchargement de OneDrive (« OneDrive_1_29-12-2026.zip »), et les dossiers de synchronisation
    copiés tels quels (« OneDrive - Personal », « Dropbox », « pCloud Drive », « MEGA »…) ;
  - le reste du disque (disque dur d'un ancien ordinateur, clé USB), recopié dans « Disque <nom> ».
Sont laissés de côté : les exports de photos (exports_photos.py, pour le déménageur de photos), les
fichiers et dossiers du système (corbeille, index de macOS et de Windows, « ._* »…), et les fichiers
qui ne sont qu'un lien vers un service en ligne (« .gdoc » de Google Drive pour ordinateur, « .icloud »
d'un fichier d'iCloud pas téléchargé) : ceux-là sont comptés, pour le dire à la famille.

Le rangement (classe Rangement) écrit dans le dossier « files » de la personne dans Nextcloud, comme
la remise de la copie de secours (moteur_copie) : par dossiers ouverts, au propriétaire de Nextcloud,
date du fichier gardée, jamais par-dessus un fichier. Un fichier déjà là, même nom (ou « nom (2) »),
même taille et même date à 2 s près, est sauté : rebrancher le disque ne recopie rien deux fois.

Non vérifié : vrais exports de chaque service (seuls des exports reconstitués d'après leurs pages
d'aide ont été essayés) ; durée sur un Pi 5.
"""

import contextlib
import os
import re
import secrets
import stat
import struct
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass, field

import exports_photos
import moteur_copie
from envoi_photos import dossier_ignore, est_media
from exports_photos import DOSSIER, ZIP, Entree, Ouverte, nfc
from travaux import Interruption

DISQUE = 'disque'
GOOGLE_DRIVE = 'google_drive'
ICLOUD_DRIVE = 'icloud_drive'
ONEDRIVE = 'onedrive'
DROPBOX = 'dropbox'
BOX = 'box'
PCLOUD = 'pcloud'
MEGA = 'mega'
PROTON = 'proton_drive'
KDRIVE = 'kdrive'
NEXTCLOUD = 'nextcloud'
SYNOLOGY = 'synology_drive'
SORTES = (GOOGLE_DRIVE, ICLOUD_DRIVE, ONEDRIVE, DROPBOX, BOX, PCLOUD, MEGA, PROTON, KDRIVE, NEXTCLOUD, SYNOLOGY)
NOMS = {GOOGLE_DRIVE: 'Google Drive', ICLOUD_DRIVE: 'iCloud Drive', ONEDRIVE: 'OneDrive', DROPBOX: 'Dropbox',
        BOX: 'Box', PCLOUD: 'pCloud', MEGA: 'MEGA', PROTON: 'Proton Drive', KDRIVE: 'kDrive',
        NEXTCLOUD: 'Nextcloud', SYNOLOGY: 'Synology Drive'}

PROFONDEUR = exports_photos.PROFONDEUR
CONTROLE = exports_photos.CONTROLE
NOMS_REGARDES = exports_photos.NOMS_REGARDES
ARCHIVES_MAX = exports_photos.ARCHIVES_MAX

# Dossier de Drive dans un Takeout, selon la langue du compte (« Takeout/Drive/… »).
CONTENEURS_DRIVE = frozenset(('drive', 'google drive', 'mon drive', 'my drive', 'meine ablage', 'mi unidad',
                              'il mio drive', 'meu drive', 'mijn drive'))
ZIP_TAKEOUT = exports_photos.ZIP_GOOGLE
# Téléchargement depuis drive.google.com : « drive-download-20160516T125832Z-001.zip », ou pour un dossier
# « <dossier>-20170517T210208Z-001.zip » (parties de 2 Go).
ZIP_DRIVE = re.compile(r'^.+-\d{8}T\d{6}Z-\d+(?:-\d+)?(?:\s*\(\d+\))?\.zip$', re.IGNORECASE)
# privacy.apple.com : « iCloud Drive Part 5 of 20.zip », « iCloud_Drive_Part_1_of_6.zip ».
ZIP_ICLOUD = re.compile(r'^icloud[ _]?drive(?:[ _]part[ _]\d+[ _]of[ _]\d+)?(?:\s*\(archive(?: \d+)?\))?(?: \d+)?'
                        r'(?:\s*\(\d+\))?\.zip$', re.IGNORECASE)
PARTIE_ICLOUD = re.compile(r'^icloud[ _]drive[ _]part[ _]\d+[ _]of[ _]\d+(?:\s*\(\d+\))?\.zip$', re.IGNORECASE)
# onedrive.live.com : « OneDrive_1_8-19-2020.zip », « OneDrive_1_23.11.2026.zip », « OneDrive-2026-12-29.zip ».
ZIP_ONEDRIVE = re.compile(r'^onedrive[_-].*\.zip$', re.IGNORECASE)
ZIP_DROPBOX = re.compile(r'^dropbox(?:\s*\(\d+\))?\.zip$', re.IGNORECASE)
ZIPS = ((ZIP_ICLOUD, ICLOUD_DRIVE), (ZIP_ONEDRIVE, ONEDRIVE), (ZIP_DROPBOX, DROPBOX), (ZIP_DRIVE, GOOGLE_DRIVE))
# Dossier qu'une archive met en tête (« iCloud Drive/… ») : retiré à l'arrivée.
TETES = {ICLOUD_DRIVE: frozenset(('icloud drive', 'icloud_drive')), DROPBOX: frozenset(('dropbox',)),
         ONEDRIVE: frozenset(), GOOGLE_DRIVE: frozenset()}
DOSSIERS = (
    (re.compile(r'^icloud ?drive(?: \(archive(?: \d+)?\))?(?: \d+)?$', re.IGNORECASE), ICLOUD_DRIVE),
    (re.compile(r'^(?:google ?drive(?:-.+)?)$', re.IGNORECASE), GOOGLE_DRIVE),
    (re.compile(r'^onedrive(?:(?: - |-).+)?$', re.IGNORECASE), ONEDRIVE),
    (re.compile(r'^dropbox(?: \(.+\))?$', re.IGNORECASE), DROPBOX),
    (re.compile(r'^box(?: sync|-box)$', re.IGNORECASE), BOX),
    (re.compile(r'^pcloud(?: drive| sync)?$', re.IGNORECASE), PCLOUD),
    (re.compile(r'^mega(?:sync)?(?: downloads)?$', re.IGNORECASE), MEGA),
    (re.compile(r'^proton ?drive(?: - .+)?$', re.IGNORECASE), PROTON),
    (re.compile(r'^kdrive\d*$', re.IGNORECASE), KDRIVE),
    (re.compile(r'^(?:nextcloud|owncloud)$', re.IGNORECASE), NEXTCLOUD),
    (re.compile(r'^synology ?drive$', re.IGNORECASE), SYNOLOGY),
)

# Ce qui n'est pas aux personnes : système, index, corbeilles, restes de synchronisation.
FICHIERS_SYSTEME = frozenset((
    '.ds_store', 'thumbs.db', 'ehthumbs.db', 'ehthumbs_vista.db', 'desktop.ini', '.localized', 'icon\r',
    '.apdisk', '.volumeicon.icns', '.com.apple.timemachine.donotpresent', 'pagefile.sys', 'hiberfil.sys',
    'swapfile.sys', 'dumpstack.log.tmp', '.dropbox', '.dropbox.attr', '.owncloudsync.log', '.nextcloudsync.log',
    '.sync.ffs_db', '.849c9593-d756-4e56-8d6e-42412f2a707b', '.megaignore', 'archive_browser.html',
    'photothumb.db', '.directory', '.lsoverride', 'rules.dropboxignore', '.stfolder',
))
DOSSIERS_SYSTEME = frozenset((
    '$recycle.bin', 'recycler', 'recycled', 'system volume information', '.trashes', '.trash',
    '.spotlight-v100', '.fseventsd', '.temporaryitems', '.documentrevisions-v100', '.pkinstallsandboxmanager',
    '.pkinstallsandboxmanager-systemsoftware', '.dropbox.cache', '.dropbox', 'lost+found', '$windows.~bt',
    '$windows.~ws', '$winreagent', '$sysreset', 'found.000', 'backups.backupdb', '.mobilebackups',
    '.mobilebackups.trash', '.debris', '.stversions', '.sync', '.hidden-pcloud', '.ocsynced', '.~tmp',
    '__macosx', '.appledouble', 'network trash folder', 'temporary items', '.hfs+ private directory data\r',
    '@eadir', '#recycle', '#snapshot',
))
DOSSIERS_APPAREIL = frozenset(('dcim', 'private', 'misc', 'avchd', 'mp_root'))
# Seulement à la racine d'un disque, et seulement si c'est bien un Windows (dossier System32).
RACINE_WINDOWS = frozenset(('windows', 'program files', 'program files (x86)', 'programdata', 'perflogs',
                            'recovery', 'msocache'))
# Restes de synchronisation et fichiers provisoires (liste d'exclusion du client de Nextcloud, entre autres).
SYNCHRO = re.compile(r'^\.?_?sync_[0-9a-f]+\.db|^\.csync_journal\.db|^\.owncloudsync\.log|^\.~lock\.|^~\$'
                     r'|\.crdownload$|^\.fuse_hidden|^\.nfs[0-9a-f]', re.IGNORECASE)
TRASH_LINUX = re.compile(r'^\.trash-\d+$', re.IGNORECASE)
# Fichiers qui ne sont qu'un lien vers le service (leur contenu est resté en ligne).
EN_LIGNE = re.compile(r'\.(?:gdoc|gsheet|gslides|gdraw|gform|gmap|gsite|gjam|gtable|gscript|glink)$'
                      r'|^\..+\.icloud$', re.IGNORECASE)
# Nextcloud ne montre pas ces noms (forbidden_filenames et extensions de config.sample.php, 35.0.4).
CACHES_NEXTCLOUD = re.compile(r'(?:\.part|\.filepart)$', re.IGNORECASE)
A_NETTOYER = re.compile(r'[/\\\x00-\x1f\x7f]')


def fichier_systeme(nom):
    bas = nom.casefold()
    return (bas in FICHIERS_SYSTEME or nom.startswith('._') or bool(SYNCHRO.search(nom))
            or bas.endswith(moteur_copie.PARTIEL))


def dossier_systeme(nom):
    return nom.casefold() in DOSSIERS_SYSTEME or bool(TRASH_LINUX.match(nom))


def en_ligne(nom):
    return bool(EN_LIGNE.search(nom))


def nom_pour_nextcloud(nom):
    """Un nom d'un seul morceau que Nextcloud montre : sans « / », « \\ » ni caractère de contrôle, jamais
    « . », « .. », « .htaccess » ni « .part »."""
    propre = A_NETTOYER.sub('_', nfc(nom)).strip() or '_'
    if propre in ('.', '..'):
        propre = '_'
    if propre.casefold() == '.htaccess':
        propre = 'htaccess.txt'
    if CACHES_NEXTCLOUD.search(propre):
        propre = propre[:propre.rfind('.')] + '_' + propre[propre.rfind('.') + 1:]
    return propre


def date_zip(info):
    """Date d'un fichier d'archive, en secondes : celle du champ « UT » (temps universel) s'il y est, sinon
    l'heure de l'archive lue comme une heure locale (celle de l'ordinateur qui l'a faite, en général la même
    que la HAKO) ; None si elle ne se lit pas."""
    extra, rang = info.extra or b'', 0
    while rang + 4 <= len(extra):
        ident, taille = struct.unpack('<HH', extra[rang:rang + 4])
        donnees = extra[rang + 4:rang + 4 + taille]
        if ident == 0x5455 and len(donnees) >= 5 and donnees[0] & 1:
            return float(struct.unpack('<I', donnees[1:5])[0])
        rang += 4 + taille
    try:
        return time.mktime((*info.date_time, 0, 0, -1))
    except (OverflowError, ValueError, TypeError):
        return None


EQUIPE_DROPBOX = re.compile(r'^.+ dropbox$', re.IGNORECASE)


def sorte_dossier(nom, chemin=None):
    """Le service dont ce dossier est le dossier de synchronisation, ou None. « <Équipe> Dropbox » n'est pris
    que s'il porte la marque du client de Dropbox (.dropbox), sinon « Photos Dropbox » le serait aussi."""
    nom = nfc(nom)
    for motif, sorte in DOSSIERS:
        if motif.match(nom):
            return sorte
    if chemin is not None and EQUIPE_DROPBOX.match(nom) and os.path.lexists(os.path.join(chemin, '.dropbox')):
        return DROPBOX
    return None


def sorte_zip(nom):
    nom = nfc(nom)
    for motif, sorte in ZIPS:
        if motif.match(nom):
            return sorte
    return None


# Reconnaître ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Source:
    """Une source de fichiers : archive ou dossier (chemin relatif au disque) ; tete : ce qui est retiré
    au début des chemins de l'archive (« Takeout/Drive/ ») ; seul ce qui commence par tete est pris."""
    sorte: str
    genre: str
    chemin: str
    tete: str = ''


@dataclass
class Trouve:
    sources: list = field(default_factory=list)
    taille: int = 0                 # octets des archives trouvées

    def sortes(self):
        return [s for s in SORTES if any(source.sorte == s for source in self.sources)]

    def chemins(self):
        return {s.chemin for s in self.sources}


def _tete_takeout(noms):
    """« Takeout/Drive/ » si l'archive de Google tient Drive (dans la langue du compte), sinon None."""
    for nom in noms:
        morceaux = nfc(nom).replace('\\', '/').split('/')
        if len(morceaux) >= 3 and exports_photos.DOSSIER_TAKEOUT.match(morceaux[0]) \
                and morceaux[1].casefold() in CONTENEURS_DRIVE:
            return f'{morceaux[0]}/{morceaux[1]}/'
    return None


def _tete_commune(noms, sorte):
    """Le dossier de tête d'une archive d'iCloud Drive ou de Dropbox (« iCloud Drive/ »), s'il y en a un."""
    tetes = set()
    for nom in noms:
        morceaux = nfc(nom).replace('\\', '/').lstrip('/').split('/')
        if len(morceaux) == 1 and sorte == ICLOUD_DRIVE and PARTIE_ICLOUD.match(morceaux[0]):
            continue                    # partie d'Apple rangée dans l'archive : pas un fichier de la tête
        tetes.add(morceaux[0] if len(morceaux) > 1 else None)
        if len(tetes) > 1:
            return ''
    seule = next(iter(tetes), None)
    if seule and seule.casefold() in TETES.get(sorte, ()):
        return seule + '/'
    return ''


def _conteneur_drive(chemin):
    """Le dossier de Drive d'un dossier « Takeout » décompressé, ou None."""
    try:
        with os.scandir(chemin) as lecture:
            for entree in lecture:
                if entree.is_dir(follow_symlinks=False) and nfc(entree.name).casefold() in CONTENEURS_DRIVE:
                    return entree.name
    except OSError:
        return None
    return None


def _source_zip(chemin_absolu, chemin, nom):
    """La Source d'une archive d'un service (sa partie de fichiers), ou None (pas un export de fichiers,
    Takeout sans Drive, archive illisible)."""
    sorte = GOOGLE_DRIVE if ZIP_TAKEOUT.match(nom) else sorte_zip(nom)
    if sorte is None:
        return None
    try:
        with exports_photos._zip(chemin_absolu) as archive:
            noms = [i.filename for i in archive.infolist()]         # déjà lue en entier par zipfile
    except (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
        return None
    tete = _tete_takeout(noms) if ZIP_TAKEOUT.match(nom) else _tete_commune(noms, sorte)
    return None if tete is None else Source(sorte, ZIP, chemin, tete)


def reconnaitre(point, arret=None, photos=None):
    """Les exports de fichiers posés sur le disque ouvert sous point (Trouve).

    Regarde la racine et PROFONDEUR niveaux de dossiers, comme exports_photos.reconnaitre, sans suivre
    de lien ; dans un dossier de synchronisation, seulement les archives d'export (un Takeout posé dans
    Dropbox). photos (exports_photos.Reconnaissance) : ses archives de Google sont aussi regardées pour
    leur partie Drive, quels que soient leur nom et leur place. Interruption si arret().
    """
    arret = arret or (lambda: False)
    racine = str(point)
    trouve = Trouve()
    archives = lues = 0
    pile = [('', 0, False)]             # (dossier, profondeur, archives seulement)
    while pile:
        if arret():
            raise Interruption()
        relatif, profondeur, archives_seulement = pile.pop()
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
            chemin = f'{relatif}/{entree.name}' if relatif else entree.name
            try:
                if entree.is_symlink():
                    continue
                if entree.is_file(follow_symlinks=False):
                    if not nom.casefold().endswith('.zip') or nom.startswith('._') or archives >= ARCHIVES_MAX:
                        continue
                    if not (ZIP_TAKEOUT.match(nom) or sorte_zip(nom)):
                        continue
                    archives += 1
                    source = _source_zip(entree.path, chemin, nom)
                    if source is not None:
                        trouve.sources.append(source)
                        trouve.taille += entree.stat(follow_symlinks=False).st_size
                elif entree.is_dir(follow_symlinks=False):
                    if dossier_systeme(nom) or nom.startswith('.') or profondeur >= PROFONDEUR + 1:
                        continue
                    suivant = (chemin, profondeur + 1, archives_seulement)
                    if archives_seulement:
                        if profondeur < PROFONDEUR:
                            pile.append(suivant)
                        continue
                    if exports_photos.DOSSIER_TAKEOUT.match(nom):
                        conteneur = _conteneur_drive(entree.path)
                        if conteneur:
                            trouve.sources.append(Source(GOOGLE_DRIVE, DOSSIER, f'{chemin}/{conteneur}'))
                        elif profondeur < PROFONDEUR:
                            pile.append(suivant)            # les archives takeout-…zip rangées dedans
                        continue
                    sorte = sorte_dossier(nom, entree.path)
                    if sorte is not None and profondeur <= 1:
                        trouve.sources.append(Source(sorte, DOSSIER, chemin))
                        if profondeur < PROFONDEUR:
                            pile.append((chemin, profondeur + 1, True))
                    elif profondeur < PROFONDEUR:
                        pile.append(suivant)
            except OSError:
                continue
    # Archives de Google que la reconnaissance des photos a trouvées ailleurs, ou sous un autre nom.
    vues = trouve.chemins()
    for source in (photos.sources if photos is not None else ()):
        if source.genre != ZIP or source.sorte != exports_photos.GOOGLE or source.chemin in vues:
            continue
        try:
            with exports_photos._zip(os.path.join(racine, source.chemin)) as archive:
                tete = _tete_takeout(i.filename for i in archive.infolist())
            if tete is not None:
                trouve.sources.append(Source(GOOGLE_DRIVE, ZIP, source.chemin, tete))
                trouve.taille += os.lstat(os.path.join(racine, source.chemin)).st_size
        except (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
            continue
    trouve.sources.sort(key=lambda s: (SORTES.index(s.sorte), s.chemin))
    return trouve


def _dossiers_de_photos(racine, photos):
    """Dossiers d'un export de photos à laisser au déménageur de photos, chemins absolus normalisés : le
    dossier Google Photos d'un Takeout ; un dossier « iCloud Photos Part N of M » en entier ; d'un export
    d'Apple copié à plat (Photos/ et Albums/ côte à côte), ces dossiers seulement, pas leurs voisins."""
    dossiers = set()
    for source in photos.sources:
        if source.genre != DOSSIER:
            continue
        chemin = os.path.normpath(os.path.join(racine, source.chemin))
        if source.sorte == exports_photos.GOOGLE:
            dossiers.update(exports_photos._conteneurs_dans(chemin))
        elif chemin != racine and (exports_photos.DOSSIER_APPLE.match(nfc(os.path.basename(chemin)))
                                   or exports_photos._csv_directement(chemin)):
            dossiers.add(chemin)                # l'export lui-même : ses photos et leurs CSV
        else:
            a_plat = {n.casefold() for n in exports_photos.APPLE_A_PLAT}
            try:
                with os.scandir(chemin) as lecture:
                    dossiers.update(os.path.normpath(e.path) for e in lecture
                                    if nfc(e.name).casefold() in a_plat and e.is_dir(follow_symlinks=False))
            except OSError:
                pass
    return dossiers


def exclus(point, fichiers, photos):
    """Ce que le reste du disque (et un dossier de synchronisation) ne reprend pas : (chemins exacts, ignorer
    par le nom ou None). Chemins : les exports de fichiers, les archives et dossiers d'export de photos
    (photos : exports_photos.Reconnaissance). Si photos est None (recherche trop longue), par sûreté, les
    dossiers qui portent un nom d'export de photos, comme exports_photos.hors_rangement_ordinaire."""
    racine = os.path.normpath(str(point))
    chemins = {os.path.normpath(os.path.join(racine, s.chemin)) for s in fichiers.sources}
    _, carte = exports_photos.hors_rangement_ordinaire(point, photos)
    if photos is None:
        return chemins, carte, carte
    for source in photos.sources:
        if source.genre == ZIP:
            chemins.add(os.path.normpath(os.path.join(racine, source.chemin)))
    chemins |= _dossiers_de_photos(racine, photos)
    return chemins, None, carte


# Parcourir ------------------------------------------------------------------------------------------

def _est_windows(racine):
    return os.path.isdir(os.path.join(racine, 'Windows', 'System32')) or \
        os.path.isdir(os.path.join(racine, 'windows', 'system32'))


class Disque(Ouverte):
    """Le reste du disque, ou un dossier de synchronisation : ses fichiers, sans ce qui est exclu ni le
    système. Les fichiers « en ligne » et les photos et vidéos (si sans_medias) sont comptés à part."""

    def __init__(self, point, source, exclus_=None, sans_medias=False):
        super().__init__(point, source)
        self._exclus = exclus_ or (set(), None, None)
        self._point = str(point)
        self.dossiers_illisibles = 0
        self.illisibles = 0
        self._sans_medias = sans_medias
        self.en_ligne = 0
        self.medias = 0

    def _ignorer(self, chemin, nom, dossier):
        chemins, par_nom, _ = self._exclus
        if os.path.normpath(chemin) in chemins:
            return True
        if not dossier:
            return bool(exports_photos.TGZ_GOOGLE.match(nfc(nom)))      # .tgz de Google : pas lu, pas recopié
        return par_nom is not None and par_nom(chemin, nom)

    def entrees(self, arret):
        self.en_ligne = self.medias = self.illisibles = self.dossiers_illisibles = 0
        windows = _est_windows(self._racine) if not self.source.chemin else False
        # Vu par la carte des photos : elle saute les dossiers cachés et ceux du système (dossier_ignore),
        # et ceux qu'elle laisse au déménageur de photos ; leurs photos ne sont donc jamais laissées de côté
        # ici, même sans_medias.
        carte = self._exclus[2]
        vu = not any(dossier_ignore(partie) for partie in self.source.chemin.split('/') if partie)
        if vu and self.source.chemin and carte is not None:
            haut, vu = self._point, True
            for partie in self.source.chemin.split('/'):
                if carte(os.path.join(haut, partie), partie):
                    vu = False
                    break
                haut = os.path.join(haut, partie)
        rendues, pile, lues = [], [('', self._racine, vu)], 0
        while pile:
            relatif, dossier, vu_par_photos = pile.pop()
            try:
                with os.scandir(dossier) as lecture:
                    entrees = sorted(lecture, key=lambda e: e.name)
            except OSError:
                self.dossiers_illisibles += 1       # dossier qui ne se lit pas : dit à la fin
                continue
            for entree in entrees:
                lues += 1
                if lues % CONTROLE == 0 and arret():
                    raise Interruption()
                nom = nfc(entree.name)
                chemin = f'{relatif}/{nom}' if relatif else nom
                try:
                    if entree.is_symlink() or self._ignorer(entree.path, entree.name,
                                                            entree.is_dir(follow_symlinks=False)):
                        continue
                    if entree.is_dir(follow_symlinks=False):
                        if dossier_systeme(nom) or (windows and not relatif and nom.casefold() in RACINE_WINDOWS):
                            continue
                        pile.append((chemin, entree.path, vu_par_photos and not dossier_ignore(entree.name)
                                     and not (carte is not None and carte(entree.path, entree.name))))
                    elif entree.is_file(follow_symlinks=False):
                        if fichier_systeme(nom):
                            continue
                        if en_ligne(nom):
                            self.en_ligne += 1
                            continue
                        if self._sans_medias and vu_par_photos and est_media(nom):
                            self.medias += 1
                            continue
                        mesure = entree.stat(follow_symlinks=False)
                        rendues.append(Entree(chemin, mesure.st_size, mesure.st_mtime, entree.path))
                except OSError:
                    self.illisibles += 1
                    continue
        return rendues


class Archive(Ouverte):
    """Une archive d'un service : seuls les fichiers sous sa tête, la tête retirée, sans le système.

    Une archive d'iCloud Drive peut tenir d'autres archives (.zip dans le .zip, d'après des personnes qui
    en ont reçu) : elles sont mises dans internes, et lues ensuite une à une (ouvrir_interne)."""

    def __init__(self, point, source):
        super().__init__(point, source)
        self._imbriquees = source.sorte == ICLOUD_DRIVE
        self.en_ligne = 0
        self.medias = 0             # toujours 0 : les photos d'une archive ne sont rangées par rien d'autre
        self.internes = []
        self.autres = 0             # Takeout : fichiers ni de Drive ni de Google Photos, laissés dans l'archive

    def entrees(self, arret):
        self.en_ligne = self.autres = 0
        self.internes = []
        tete = nfc(self.source.tete).casefold()
        takeout = self.source.sorte == GOOGLE_DRIVE and ZIP_TAKEOUT.match(nfc(os.path.basename(self.source.chemin)))
        rendues = []
        for entree in super().entrees(arret):
            entree.date = date_zip(entree.cle)
            # Seules les parties d'Apple posées à la racine de l'archive (« iCloud Drive Part 2 of 3.zip »)
            # sont lues comme des archives ; un .zip de la famille reste un fichier comme les autres.
            if self._imbriquees and '/' not in entree.chemin and PARTIE_ICLOUD.match(entree.chemin):
                self.internes.append(entree)
                continue
            if tete and not entree.chemin.casefold().startswith(tete):
                if takeout and _autre_de_takeout(entree.chemin):
                    self.autres += 1
                continue
            chemin = entree.chemin[len(tete):]
            morceaux = chemin.split('/')
            if not chemin or any(dossier_systeme(m) for m in morceaux[:-1]) or fichier_systeme(morceaux[-1]):
                continue
            if en_ligne(morceaux[-1]):
                self.en_ligne += 1
                continue
            entree.chemin = chemin
            rendues.append(entree)
        return rendues


def _autre_de_takeout(chemin):
    """Vrai pour un fichier d'un Takeout qui n'est ni de Google Photos ni la page de l'archive (Keep, Gmail…)."""
    morceaux = nfc(chemin).split('/')
    if len(morceaux) < 3 or not exports_photos.DOSSIER_TAKEOUT.match(morceaux[0]):
        return False
    return morceaux[1].casefold() not in exports_photos.CONTENEURS_GOOGLE and not fichier_systeme(morceaux[-1])


@contextlib.contextmanager
def ouvrir_interne(archive, entree, dossier_provisoire, arret=None):
    """Une archive rangée dans une archive d'iCloud Drive, recopiée dans un fichier provisoire (effacé
    dès sa création : rien ne reste) sous dossier_provisoire, puis ouverte comme une Archive ; None si
    elle ne se lit pas. La tête « iCloud Drive/ » de l'archive intérieure est retirée aussi.
    Interruption si arret() ; ErreurCopie (moteur_copie) si le disque de la HAKO refuse d'écrire."""
    arret = arret or (lambda: False)
    try:
        provisoire = tempfile.TemporaryFile(dir=dossier_provisoire)
    except OSError as erreur:
        raise moteur_copie._erreur_disque(erreur, moteur_copie.PLEIN_HAKO, moteur_copie.PROBLEME_HAKO) from erreur
    interne = None
    try:
        lisible = True
        try:
            flux = archive.ouvrir(entree)
        except ERREURS_LECTURE:
            lisible = False
        if lisible:
            with flux:
                depuis = 0
                while True:
                    try:
                        morceau = flux.read(moteur_copie.BLOC)
                    except ERREURS_LECTURE:
                        lisible = False
                        break
                    if not morceau:
                        break
                    try:
                        provisoire.write(morceau)
                    except OSError as erreur:
                        raise moteur_copie._erreur_disque(erreur, moteur_copie.PLEIN_HAKO,
                                                          moteur_copie.PROBLEME_HAKO) from erreur
                    depuis += len(morceau)
                    if depuis >= moteur_copie.TRANCHE:
                        depuis = 0
                        if arret():
                            raise Interruption(ARRET)
        zip_interne = None
        if lisible:
            try:
                provisoire.flush()
                provisoire.seek(0)
                zip_interne = exports_photos._Archive(provisoire)
            except (zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError, EOFError):
                zip_interne = None
            except OSError as erreur:
                raise moteur_copie._erreur_disque(erreur, moteur_copie.PLEIN_HAKO,
                                                  moteur_copie.PROBLEME_HAKO) from erreur
        if zip_interne is None:
            yield None
            return
        interne = object.__new__(Archive)
        noms = [i.filename for i in zip_interne.infolist()]
        interne.source = Source(ICLOUD_DRIVE, ZIP, f'{archive.source.chemin}/{entree.chemin}',
                                _tete_commune(noms, ICLOUD_DRIVE))
        interne._archive = zip_interne
        interne._racine = ''
        interne._imbriquees = False
        interne.en_ligne = interne.medias = 0
        interne.internes = []
        yield interne
    finally:
        if interne is not None:
            interne.fermer()
        else:
            provisoire.close()


def ouvrir(point, trouve, photos, sans_medias=False, avec_disque=True):
    """[(destination, Ouverte ou None)] : les exports dans l'ordre de trouve, puis le reste du disque.
    Une archive qui ne s'ouvre pas donne None."""
    ouvertes = []
    # Les exports de photos sont laissés au déménageur de photos, même dans un dossier de synchronisation.
    laisses = exclus(point, trouve, photos)
    for source in trouve.sources:
        try:
            if source.genre == ZIP:
                ouvertes.append((source.sorte, Archive(point, source)))
            else:
                # sans_medias : les photos d'un dossier, que la carte des photos du disque range aussi.
                ouvertes.append((source.sorte, Disque(point, source, laisses, sans_medias)))
        except (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
            ouvertes.append((source.sorte, None))
    if avec_disque:
        ouvertes.append((DISQUE, Disque(point, exports_photos.Source(DISQUE, DOSSIER, ''), laisses, sans_medias)))
    return ouvertes


def compter(point, trouve, photos, arret):
    """Ce que la carte montre : {'sortes', 'documents', 'medias', 'octets', 'en_ligne'} ; documents :
    fichiers du reste du disque qui ne sont ni photo ni vidéo ; octets : tout ce qui serait recopié."""
    resume = {'sortes': trouve.sortes(), 'documents': 0, 'medias': 0, 'octets': 0, 'en_ligne': 0,
              'exports': 0, 'internes': 0}
    for sorte, ouverte in ouvrir(point, trouve, photos):
        if ouverte is None:
            continue
        try:
            entrees = ouverte.entrees(arret)
        finally:
            ouverte.fermer()
        resume['en_ligne'] += ouverte.en_ligne
        resume['octets'] += sum(e.taille for e in entrees)
        # Archives dans l'archive : pas ouvertes ici ; leur taille compte, leurs fichiers pas encore.
        internes = getattr(ouverte, 'internes', [])
        resume['internes'] += len(internes)
        resume['octets'] += sum(e.taille for e in internes)
        if sorte == DISQUE:
            medias = sum(1 for e in entrees if est_media(e.chemin))
            resume['medias'] += medias
            # Ce qu'un appareil photo laisse à côté des photos (vignettes .THM, fichiers de réglage) n'est pas
            # compté comme des documents : une carte d'appareil seule ne montre pas la carte des fichiers.
            resume['documents'] += sum(1 for e in entrees if not est_media(e.chemin)
                                       and e.chemin.split('/', 1)[0].casefold() not in DOSSIERS_APPAREIL)
        else:
            resume['exports'] += len(entrees)
    return resume


# Ranger ---------------------------------------------------------------------------------------------

ARRET = 'Arrêté à votre demande. Les fichiers déjà recopiés restent dans la HAKO.'
ERREURS_LECTURE = (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError, EOFError,
                   exports_photos.LectureTropLongue, zlib.error)


class Plein(Exception):
    """Le prochain fichier ne tient plus sur le disque de la HAKO."""


class _Illisible(Exception):
    """Le fichier ne se lit pas sur le disque branché (archive abîmée, secteur illisible)."""


class Rangement(moteur_copie._Remise):
    """Écrit des fichiers (Entree d'une Ouverte) sous un dossier de la HAKO, comme moteur_copie.copier_dossier
    (dossiers ouverts, provisoire caché, jamais par-dessus un fichier), en sautant ceux déjà là."""

    def __init__(self, avancement, arret, proprietaire, total, octets, tient=None, etape='Recopie'):
        super().__init__(None, avancement, arret, Interruption, proprietaire, etape, 'recopies', total, octets)
        self.nombres['deja_la'] = 0
        self.tient = tient or (lambda taille: True)
        self._changes = set()       # (st_dev, st_ino) des fichiers écrits ici sous un nom changé
        self.arrivees = []          # dossiers d'arrivée ouverts par ranger, dans l'ordre (pour Nextcloud)

    def _nom(self, nom):
        propre = moteur_copie._raccourcir(nom_pour_nextcloud(nom))
        if nom_pour_nextcloud(propre) != propre:        # raccourci en « … .part » : caché par Nextcloud
            propre = moteur_copie._raccourcir(nom_pour_nextcloud(propre))
        if moteur_copie.cle(propre).endswith(moteur_copie.PARTIEL):
            # Jamais le nom d'un reste de copie coupée : la copie suivante l'effacerait.
            propre = moteur_copie._raccourcir(propre + '_')
        return propre

    def _meme_contenu(self, ouverte, entree, dossier, nom):
        """Vrai si le fichier nom du dossier ouvert a exactement le contenu de entree."""
        try:
            descripteur = os.open(nom, os.O_RDONLY | moteur_copie.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dossier)
        except OSError:
            return False
        try:
            with os.fdopen(descripteur, 'rb', closefd=False) as la, ouverte.ouvrir(entree) as source:
                while True:
                    a, b = la.read(moteur_copie.BLOC), source.read(moteur_copie.BLOC)
                    if a != b:
                        return False
                    if not a:
                        return True
        except ERREURS_LECTURE:
            return False
        finally:
            os.close(descripteur)

    def _deja_la(self, dossier, contenu, propose, entree, ouverte, change):
        """Vrai si le fichier est déjà là : même nom (ou « nom (2) »…), même taille, même date à 2 s près (même
        taille seule si l'archive ne donne pas de date). change : le nom ou un dossier du chemin a été changé
        pour Nextcloud (nettoyé, raccourci) ; deux fichiers différents peuvent alors arriver au même nom,
        et le contenu est comparé."""
        numero, candidat = 1, propose
        while candidat in contenu:
            nom, est_dossier = contenu[candidat]
            if not est_dossier:
                try:
                    mesure = os.stat(nom, dir_fd=dossier, follow_symlinks=False)
                except OSError:
                    mesure = None
                if mesure is not None and stat.S_ISREG(mesure.st_mode) and (
                        mesure.st_size == entree.taille if entree.date is None else moteur_copie.meme_version(
                            entree.taille, entree.date, mesure.st_size, mesure.st_mtime)) and (
                        not (change or (mesure.st_dev, mesure.st_ino) in self._changes)
                        or self._meme_contenu(ouverte, entree, dossier, nom)):
                    return True
            numero += 1
            candidat = moteur_copie.avec_numero(propose, numero)
        return False

    def _ecrire(self, ouverte, entree, dossier, contenu, nom, change=False):
        propose = self._nom(nom)
        change = change or propose != nom
        if self._deja_la(dossier, contenu, propose, entree, ouverte, change):
            self.nombres['deja_la'] += 1
            return
        if not self.tient(entree.taille):
            raise Plein()
        provisoire = f'.{secrets.token_hex(8)}{moteur_copie.PARTIEL}'
        try:
            try:
                flux = ouverte.ouvrir(entree)
            except ERREURS_LECTURE as erreur:
                raise _Illisible() from erreur
            with flux:
                self._transferer(flux, entree, provisoire, dossier)
            final = self._placer(provisoire, dossier, contenu, propose)
        except _Illisible:
            self.nombres['illisibles'] += 1
            return
        finally:
            with contextlib.suppress(OSError):
                os.unlink(provisoire, dir_fd=dossier)
        if change:
            with contextlib.suppress(OSError):
                mesure = os.stat(final, dir_fd=dossier, follow_symlinks=False)
                self._changes.add((mesure.st_dev, mesure.st_ino))
        if final != nom:
            self.nombres['renommes'] += 1
        self.nombres['copies'] += 1
        self.nombres['octets'] += entree.taille

    def _transferer(self, flux, entree, cible, dossier):
        descripteur = os.open(cible, os.O_WRONLY | os.O_CREAT | os.O_EXCL | moteur_copie.O_NOFOLLOW, 0o644,
                              dir_fd=dossier)
        try:
            ecrits = depuis = 0
            while True:
                try:
                    morceau = flux.read(moteur_copie.BLOC)
                except ERREURS_LECTURE as erreur:
                    raise _Illisible() from erreur
                if not morceau:
                    break
                moteur_copie._ecrire_tout(descripteur, memoryview(morceau))
                ecrits += len(morceau)
                depuis += len(morceau)
                if depuis >= moteur_copie.TRANCHE:
                    depuis = 0
                    if self.arret():
                        raise self.interruption(ARRET)
                    self._avancer(ecrits)
            if ecrits != entree.taille:
                raise _Illisible()
            if entree.date is not None:
                ns = int(entree.date * 1e9)
                os.utime(descripteur, ns=(ns, ns))
            if self.proprietaire:
                os.fchown(descripteur, *self.proprietaire)
            os.fsync(descripteur)
        finally:
            os.close(descripteur)

    def _cadre(self, dessus, arrivee, chemin, change):
        ouvert = os.open(arrivee, moteur_copie.O_DOSSIER, dir_fd=dessus)
        try:
            return (arrivee, ouvert, self._contenu(ouvert), chemin, change)
        except BaseException:
            os.close(ouvert)
            raise

    def ranger(self, parent, nom, ouverte, entrees):
        """Écrit les entrees de ouverte dans le dossier nom (créé au besoin, ou « nom (2) » si nom est un
        fichier) du dossier ouvert parent : jamais par un chemin, pour qu'un dossier remplacé par un lien ne
        mène pas l'écriture ailleurs. Rend les nombres, et 'arrivee' : le nom du dossier.
        Interruption si arret() ; Plein."""
        entrees = sorted(entrees, key=lambda e: e.chemin.split('/'))
        cadres = []                 # [(nom à l'arrivée ou None, dossier ouvert, contenu)] du haut vers le bas
        arrivee_racine = None
        try:
            arrivee_racine = self._sous_dossier(parent, self._contenu(parent), nom)
            if arrivee_racine not in self.arrivees:
                self.arrivees.append(arrivee_racine)
            cadres.append(self._cadre(parent, arrivee_racine, (), False))
            confondus = _confondus(entrees, self._nom)
            for entree in entrees:
                if self.arret():
                    raise self.interruption(ARRET)
                morceaux = entree.chemin.split('/')
                dossiers, nom = morceaux[:-1], morceaux[-1]
                # Garder les dossiers ouverts communs au chemin, fermer les autres.
                commun = 0
                while commun < len(cadres) - 1 and commun < len(dossiers) and cadres[commun + 1][3] == \
                        tuple(dossiers[:commun + 1]):
                    commun += 1
                while len(cadres) > commun + 1:
                    os.close(cadres.pop()[1])
                for rang in range(commun, len(dossiers)):
                    _, dessus, contenu, _, change = cadres[-1]
                    arrivee = self._sous_dossier(dessus, contenu, dossiers[rang])
                    cadres.append(self._cadre(dessus, arrivee, tuple(dossiers[:rang + 1]),
                                              change or self._nom(dossiers[rang]) != dossiers[rang]))
                _, dossier, contenu, _, change = cadres[-1]
                self._ecrire(ouverte, entree, dossier, contenu, nom, change or id(entree) in confondus)
                self.fait += 1
                self._avancer()
        except OSError as erreur:
            raise moteur_copie._erreur_disque(erreur, moteur_copie.PLEIN_HAKO, moteur_copie.PROBLEME_HAKO) \
                from erreur
        finally:
            for cadre in cadres:
                with contextlib.suppress(OSError):
                    os.close(cadre[1])
        return {**self.nombres, 'arrivee': arrivee_racine}


def _confondus(entrees, nettoyer):
    """id() des entrées dont le chemin nettoyé pour Nextcloud est aussi celui d'une autre entrée : pour
    elles, « déjà là » se décide sur le contenu, même d'une recopie à l'autre."""
    vus = {}
    for entree in entrees:
        cle = tuple(moteur_copie.cle(nettoyer(m)) for m in entree.chemin.split('/'))
        vus.setdefault(cle, []).append(id(entree))
    return {i for ids in vus.values() if len(ids) > 1 for i in ids}


def ouvrir_dossiers(racine, parties):
    """Descripteur du dossier racine/parties…, chaque morceau ouvert dans le précédent sans suivre de lien ;
    OSError sinon (comme copie.ouvrir_dossier)."""
    descripteur = os.open(racine, moteur_copie.O_DOSSIER)
    try:
        for partie in parties:
            if not partie or partie in ('.', '..') or '/' in partie:
                raise OSError(22, 'nom de dossier refusé')
            suivant = os.open(partie, moteur_copie.O_DOSSIER, dir_fd=descripteur)
            os.close(descripteur)
            descripteur = suivant
    except BaseException:
        os.close(descripteur)
        raise
    return descripteur



def lire(point, photos, arret, trop_long):
    """Ce que la lecture d'un disque garde pour la carte du déménageur de fichiers (compter), ou
    {'incomplet': True} si c'est trop long (trop_long()). Interruption si arret()."""
    try:
        trouve = reconnaitre(point, lambda: arret() or trop_long(), photos)
        return compter(point, trouve, photos, lambda: arret() or trop_long())
    except Interruption:
        if arret():
            raise
        return {'incomplet': True}
