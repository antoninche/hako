"""Envoi de photos et de vidéos dans Immich, au nom d'une personne (conception, § 7.4).

Sert au rangement d'une carte ou d'une clé (modules/photos_import.py), à la remise des photos depuis
une copie de secours (copie) et au partage (photos_partage). Bibliothèque standard de Python seulement.

  EXTENSIONS_PHOTOS, EXTENSIONS_VIDEOS   extensions acceptées par Immich v4.0.1 (minuscules, avec le point)
  est_media(nom), est_video(nom)         d'après l'extension ; jamais les « ._* » de macOS
  lister_medias(racine, arret)           photos et vidéos sous racine, triées par chemin
  compter_medias(racine, arret)          (photos, vidéos)
  appel_cle(cle, methode, chemin, …)     appel JSON à l'API d'Immich avec l'en-tête x-api-key
  envoyer(ctx, id_compte, fichiers, …)   envoi un par un, avec une clé d'API temporaire de la personne
  garde_place, libre                     de moteur_copie : la place libre, 2 Go gardés

Lit : les fichiers donnés (jamais un lien symbolique : ni fichier ni dossier n'est suivi), l'API
d'Immich sur 127.0.0.1:12283 (HAKOS_IMMICH_URL, comme gestion.py). Écrit : rien sur le disque ; dans
Immich, les photos envoyées (POST /api/assets) et, si un album est donné, leur place dans l'album
(PUT /api/albums/{id}/assets). La clé temporaire passe par ctx.immich_cle (écrite dans la base par
son empreinte, retirée à la fin) : jamais ctx.immich, dont le jeton expire avec la session. Le secret
de la clé ne va ni au journal ni sur le disque. ctx.journal ne reçoit que des mots fixes et des
nombres : jamais un nom de fichier.

Extensions : liste de server/src/utils/mime-types.ts d'Immich v4.0.1, relevée dans
docs/chantier/preparation/briques-photos.md (partie 2.3, lignes 4-35 pour les RAW, 42-66 pour les
images, 103-124 pour les vidéos). Les .xmp (fiches à côté des photos), .THM et .LRV n'y sont pas.

Envoi (docs/chantier/preparation/api-immich.md, partie 5 ; briques-photos.md, partie 2.3) : corps
multipart écrit par morceaux de 1 Mio (jamais le fichier entier en mémoire), longueur connue d'avance ;
champs fileCreatedAt et fileModifiedAt (date du fichier, en temps universel), filename (nom d'origine),
assetData (le fichier) ; en-tête x-immich-checksum = SHA-1 du fichier en hexadécimal : si la personne a
déjà ce fichier, Immich répond 200 « duplicate » sans lire le corps. 201 « created » sinon.

Non vérifié (lu dans le code d'Immich, jamais lancé ici) : forme exacte des réponses de POST /api/assets
et de PUT /api/albums/{id}/assets ; nom d'origine pris dans le champ filename plutôt que dans le nom de
la partie du fichier (celui-ci est écrit en ASCII, extension gardée, car son décodage n'a pas été relu) ;
type du fichier reconnu par son extension ; date de la photo remplacée par celle de l'EXIF après la
tâche d'extraction d'Immich ; code rendu quand la personne n'a plus de place (compté « refusé ») ;
vitesse sur un Pi 5 (le fichier est lu deux fois : empreinte, puis envoi).
"""

import hashlib
import http.client
import json
import os
import re
import secrets
import stat
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from contexte import ESPACE, Echec
from moteur_copie import garde_place, libre, nombre  # noqa: F401 : garde_place, libre servent aux modules
from travaux import Interruption

BASE = os.environ.get('HAKOS_IMMICH_URL', 'http://127.0.0.1:12283')
BLOC = 1024 * 1024
DELAI_ENVOI = 600                   # secondes sans nouvelle d'Immich pendant un envoi
PAQUET_ALBUM = 500                  # photos ajoutées à un album par appel
O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)

# server/src/utils/mime-types.ts d'Immich v4.0.1 (voir l'en-tête).
EXTENSIONS_RAW = frozenset((
    '.3fr', '.ari', '.arw', '.cap', '.cin', '.cr2', '.cr3', '.crw', '.dcr', '.dng', '.erf', '.fff', '.iiq',
    '.k25', '.kdc', '.mrw', '.nef', '.nrw', '.orf', '.ori', '.pef', '.psd', '.raf', '.raw', '.rw2', '.rwl',
    '.sr2', '.srf', '.srw', '.x3f'))
EXTENSIONS_PHOTOS = EXTENSIONS_RAW | frozenset((
    '.avif', '.bmp', '.gif', '.jfif', '.jpeg', '.jpg', '.png', '.webp', '.heic', '.heif', '.hif', '.insp',
    '.jp2', '.jpe', '.jxl', '.mpo', '.svg', '.tif', '.tiff'))
EXTENSIONS_VIDEOS = frozenset((
    '.3gp', '.3gpp', '.avi', '.flv', '.insv', '.m2t', '.m2ts', '.m4v', '.mkv', '.mov', '.mp4', '.mpe',
    '.mpeg', '.mpg', '.mts', '.mxf', '.ts', '.vob', '.webm', '.wmv'))

# Dossiers que macOS, Windows ou un NAS posent sur un disque : jamais lus. Tout dossier dont le nom
# commence par un point est aussi sauté (.Trashes, .Spotlight-V100, .fseventsd, .TemporaryItems…).
DOSSIERS_IGNORES = frozenset(('system volume information', '$recycle.bin', 'recycler', '@eadir', '#recycle',
                              '#snapshot'))
CONTROLE = 256                      # entrées lues entre deux regards sur arret()
NOM_PARTIE = re.compile(r'[^A-Za-z0-9._ -]')

ETAPE = 'Rangement des photos'
ARRET = ('Le rangement s’est arrêté{e}: {fait} sur {total}. Celles qui sont rangées le restent. '
         'Recommencez pour ranger les autres{e}: la HAKO saute celles qu’elle a déjà.')
REFUS_CLE = ('La HAKO n’a pas pu ranger ces photos. {fait} sur {total}. Celles qui sont rangées le '
             'restent. Si cela revient, écrivez-nous.')
COUPURE = ('L’application des photos ne répond plus. {fait} sur {total}. Celles qui sont rangées le '
           'restent. Réessayez dans quelques minutes.')
PLEIN = ('La HAKO n’a plus de place pour les photos{e}: {fait} sur {total}. Celles qui sont rangées le '
         'restent. Faites de la place, puis recommencez{e}: la HAKO saute celles qu’elle a déjà.')


class _Illisible(Exception):
    """Le fichier à envoyer ne se lit plus (ou a changé de taille) : compté « illisible »."""


class EchecEnvoi(Echec):
    """Immich ne répond plus, ou refuse la clé, au milieu d'un envoi.

    str() : pour le journal (mots fixes et codes) ; phrase : pour la famille ; resultat : les nombres
    de ce qui était fait avant.
    """

    def __init__(self, detail, phrase, resultat):
        super().__init__(detail)
        self.phrase = phrase
        self.resultat = resultat


# Fonctions pures ------------------------------------------------------------------------------------

def _extension(nom):
    return os.path.splitext(str(nom))[1].lower()


def est_media(nom):
    """Vrai pour une photo ou une vidéo qu'Immich accepte ; jamais pour un « ._* » de macOS."""
    nom = os.path.basename(str(nom))
    if nom.startswith('._'):
        return False
    extension = _extension(nom)
    return extension in EXTENSIONS_PHOTOS or extension in EXTENSIONS_VIDEOS


def est_video(nom):
    return est_media(nom) and _extension(nom) in EXTENSIONS_VIDEOS


def dossier_ignore(nom):
    return nom.startswith('.') or nom.casefold() in DOSSIERS_IGNORES


def photos_rangees(nombre_fait, total=None):
    """« 2 140 photos rangées sur 12 431. » ; sans total : « 298 photos rangées »."""
    texte = f'{nombre(nombre_fait)} {"photo rangée" if nombre_fait <= 1 else "photos rangées"}'
    return texte if total is None else f'{texte} sur {nombre(total)}.'


def nom_de_partie(nom):
    """Nom écrit dans l'en-tête de la partie du fichier : ASCII, sans guillemet, extension gardée."""
    base, extension = os.path.splitext(nom)
    propre = NOM_PARTIE.sub('_', base)[:200] or 'photo'
    return propre + NOM_PARTIE.sub('_', extension)


def date_iso(secondes):
    """Date d'un fichier (secondes depuis 1970) en ISO 8601, temps universel ; 1970 si elle est folle."""
    try:
        return datetime.fromtimestamp(secondes, timezone.utc).isoformat(timespec='milliseconds')
    except (OverflowError, OSError, ValueError):
        return datetime.fromtimestamp(0, timezone.utc).isoformat(timespec='milliseconds')


def tete_multipart(borne, nom, date, plus=(), date_modif=None):
    """Début du corps : les champs, puis l'en-tête de la partie du fichier (octets).

    plus : champs de plus [(nom, valeur texte)], par exemple isFavorite ou visibility (déménageur) ;
    date_modif : fileModifiedAt, si elle n'est pas la date de création.
    """
    morceaux = []
    champs = (('fileCreatedAt', date), ('fileModifiedAt', date_modif or date), ('filename', nom)) + tuple(plus)
    for champ, valeur in champs:
        morceaux.append(f'--{borne}\r\nContent-Disposition: form-data; name="{champ}"\r\n\r\n'.encode()
                        + valeur.replace('\r', '_').replace('\n', '_').encode('utf-8', 'replace') + b'\r\n')
    morceaux.append(f'--{borne}\r\nContent-Disposition: form-data; name="assetData"; '
                    f'filename="{nom_de_partie(nom)}"\r\nContent-Type: application/octet-stream\r\n\r\n'
                    .encode())
    return b''.join(morceaux)


def fin_multipart(borne):
    return f'\r\n--{borne}--\r\n'.encode()


def lire_reponse(code, corps):
    """Réponse de POST /api/assets → ('envoyee' | 'deja_la' | 'refusee' | 'cle', id ou None)."""
    ident = corps.get('id') if isinstance(corps, dict) and isinstance(corps.get('id'), str) else None
    if code in (401, 403):
        return 'cle', None
    if code == 201:
        return 'envoyee', ident
    if code == 200 and isinstance(corps, dict) and corps.get('status') == 'duplicate':
        return 'deja_la', ident
    if code == 200 and ident:
        return 'envoyee', ident
    return 'refusee', None


# Disques ---------------------------------------------------------------------------------------------

def lister_medias(racine, arret=None, ignorer=None):
    """Photos et vidéos sous racine (Path), triées par chemin ; aucun lien symbolique suivi.

    Un dossier qui ne se lit pas est sauté, comme un dossier pour lequel ignorer(chemin, nom) est vrai.
    Lève Interruption si arret() devient vrai.
    """
    arret = arret or (lambda: False)
    trouves, pile, lues = [], [str(racine)], 0
    while pile:
        if arret():
            raise Interruption()
        dossier = pile.pop()
        try:
            with os.scandir(dossier) as lecture:
                entrees = list(lecture)
        except OSError:
            continue
        for entree in entrees:
            lues += 1
            if lues % CONTROLE == 0 and arret():
                raise Interruption()
            try:
                if entree.is_symlink():
                    continue
                if entree.is_dir(follow_symlinks=False):
                    if not dossier_ignore(entree.name) and not (ignorer and ignorer(entree.path, entree.name)):
                        pile.append(entree.path)
                elif entree.is_file(follow_symlinks=False) and est_media(entree.name):
                    trouves.append(entree.path)
            except OSError:
                continue
    return [Path(chemin) for chemin in sorted(trouves)]


def compter_medias(racine, arret=None, ignorer=None):
    """(photos, vidéos) sous racine, mêmes règles que lister_medias."""
    fichiers = lister_medias(racine, arret, ignorer)
    videos = sum(1 for chemin in fichiers if est_video(chemin.name))
    return len(fichiers) - videos, videos


# Immich -------------------------------------------------------------------------------------------------

def appel_cle(cle, methode, chemin, corps=None, delai=60, base=None):
    """Appel JSON à l'API d'Immich avec la clé ; rend (code, données) comme comptes.Immich.appel."""
    donnees = None if corps is None else json.dumps(corps).encode()
    requete = urllib.request.Request((base or BASE) + chemin, data=donnees, method=methode)
    requete.add_header('Accept', 'application/json')
    requete.add_header('x-api-key', cle)
    if donnees is not None:
        requete.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(requete, timeout=delai) as reponse:
            code, texte = reponse.status, reponse.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as erreur:
        code, texte = erreur.code, erreur.read().decode('utf-8', 'replace')
    except (urllib.error.URLError, OSError, http.client.HTTPException) as erreur:
        partie = chemin.split('/')[2] if chemin.count('/') >= 2 else '?'
        raise Echec(f'Immich injoignable ({methode} {partie})') from erreur
    try:
        return code, (json.loads(texte) if texte else None)
    except ValueError:
        return code, None


def _empreinte(descripteur):
    """SHA-1 (hexadécimal) d'un fichier ouvert, depuis le début ; le curseur revient au début."""
    calcul = hashlib.sha1(usedforsecurity=False)
    os.lseek(descripteur, 0, os.SEEK_SET)
    while morceau := os.read(descripteur, BLOC):
        calcul.update(morceau)
    os.lseek(descripteur, 0, os.SEEK_SET)
    return calcul.hexdigest()


def _lire(descripteur):
    try:
        return os.read(descripteur, BLOC)
    except OSError as erreur:
        raise _Illisible from erreur


def _envoyer_un(cle, descripteur, mesure, nom, empreinte, base, delai):
    """POST /api/assets en flux ; rend (code, données). Echec si Immich ne répond pas."""
    return poster(cle, lambda: _lire(descripteur), mesure.st_size, nom, empreinte, date_iso(mesure.st_mtime),
                  base, delai)


def poster(cle, lire, taille, nom, empreinte, date, base=None, delai=DELAI_ENVOI, plus=(), date_modif=None):
    """POST /api/assets d'un fichier de taille connue, lu par lire() (morceau d'octets, b'' à la fin).

    Rend (code, données) ; Echec si Immich ne répond pas ; _Illisible si lire() échoue (OSError ou
    _Illisible) ou si le fichier ne fait pas la taille annoncée. date (et date_modif) en ISO 8601.
    """
    adresse = urllib.parse.urlsplit(base or BASE)
    borne = f'hakos{secrets.token_hex(16)}'
    tete = tete_multipart(borne, nom, date, plus, date_modif)
    fin = fin_multipart(borne)
    connexion = http.client.HTTPConnection(adresse.hostname, adresse.port or 80, timeout=delai)
    try:
        connexion.putrequest('POST', '/api/assets')
        for entete, valeur in (('Accept', 'application/json'), ('x-api-key', cle),
                               ('x-immich-checksum', empreinte),
                               ('Content-Type', f'multipart/form-data; boundary={borne}'),
                               ('Content-Length', str(len(tete) + taille + len(fin)))):
            connexion.putheader(entete, valeur)
        connexion.endheaders()
        connexion.send(tete)
        envoyes = 0
        while True:
            try:
                morceau = lire()
            except OSError as erreur:
                raise _Illisible from erreur
            if not morceau:
                break
            envoyes += len(morceau)
            if envoyes > taille:
                raise _Illisible
            connexion.send(morceau)
        if envoyes != taille:
            # Le fichier a changé depuis sa mesure : la longueur annoncée serait fausse.
            raise _Illisible
        connexion.send(fin)
        reponse = connexion.getresponse()
        code, texte = reponse.status, reponse.read().decode('utf-8', 'replace')
    except (OSError, http.client.HTTPException) as erreur:
        raise Echec('Immich injoignable (POST assets)') from erreur
    finally:
        connexion.close()
    try:
        return code, (json.loads(texte) if texte else None)
    except ValueError:
        return code, None


def _ouvrir(chemin):
    """(descripteur, stat) d'un fichier ordinaire, sans suivre de lien ; None s'il ne se lit pas."""
    try:
        descripteur = os.open(chemin, os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        mesure = os.fstat(descripteur)
    except OSError:
        os.close(descripteur)
        return None
    if not stat.S_ISREG(mesure.st_mode):
        os.close(descripteur)
        return None
    return descripteur, mesure


def _ajouter_a_album(ctx, cle, album, ids, base):
    """PUT /api/albums/{album}/assets par paquets ; rend le nombre de photos pas ajoutées."""
    manquees = 0
    for debut in range(0, len(ids), PAQUET_ALBUM):
        paquet = ids[debut:debut + PAQUET_ALBUM]
        code, _ = appel_cle(cle, 'PUT', f'/api/albums/{album}/assets', {'ids': paquet}, base=base)
        if code != 200:
            ctx.journal(f'envoi de photos : ajout à l’album refusé (code {code})')
            manquees += len(paquet)
    return manquees


def envoyer(ctx, id_compte, fichiers, avancement, arret, nom='import', album=None, base=None,
            delai=DELAI_ENVOI, tient=None):
    """Envoie les fichiers dans le compte id_compte, un par un ; rend les nombres.

    {'envoyees', 'deja_la', 'refusees', 'illisibles'} (et 'hors_album' si un album est donné) :
    envoyées = nouvelles dans Immich ; déjà là = doublons repérés par Immich ; refusées = Immich a dit
    non (type, place) ; illisibles = fichier qui ne s'ouvre pas ou qui n'est pas un fichier ordinaire.
    Interruption (phrase pour la famille) entre deux fichiers si arret() ; EchecEnvoi si Immich ne
    répond plus ou refuse la clé, ou si tient(taille) dit que le fichier suivant ne tient plus (PLEIN) :
    un disque rempli jusqu'au bout arrêterait les bases d'Immich et de Nextcloud.
    """
    fichiers = list(fichiers)
    total = len(fichiers)
    album = str(uuid.UUID(str(album))) if album is not None else None
    permissions = ['asset.upload'] + (['albumAsset.create'] if album else [])
    resultat = {'envoyees': 0, 'deja_la': 0, 'refusees': 0, 'illisibles': 0}
    ids = []

    def rangees():
        return resultat['envoyees'] + resultat['deja_la']

    with ctx.immich_cle(id_compte, permissions, nom) as cle:
        for fait, chemin in enumerate(fichiers):
            if arret():
                raise Interruption(ARRET.format(e=ESPACE, fait=photos_rangees(rangees()),
                                                total=nombre(total)))
            avancement(etape=ETAPE, fait=fait, total=total, phrase=photos_rangees(fait, total))
            ouvert = _ouvrir(chemin)
            if ouvert is None:
                resultat['illisibles'] += 1
                continue
            descripteur, mesure = ouvert
            if tient is not None and not tient(mesure.st_size):
                os.close(descripteur)
                phrase = PLEIN.format(e=ESPACE, fait=photos_rangees(rangees()), total=nombre(total))
                raise EchecEnvoi('photos : plus de place', phrase, dict(resultat))
            try:
                empreinte = _empreinte(descripteur)
                code, corps = _envoyer_un(cle, descripteur, mesure, Path(chemin).name, empreinte,
                                          base or BASE, delai)
            except (OSError, _Illisible):
                resultat['illisibles'] += 1
                continue
            except Echec as erreur:
                phrase = COUPURE.format(fait=photos_rangees(rangees()), total=nombre(total))
                raise EchecEnvoi(str(erreur), phrase, dict(resultat)) from erreur
            finally:
                os.close(descripteur)
            sorte, ident = lire_reponse(code, corps)
            if sorte == 'cle':
                phrase = REFUS_CLE.format(fait=photos_rangees(rangees()), total=nombre(total))
                raise EchecEnvoi(f'photos : clé refusée ({code})', phrase, dict(resultat))
            if sorte == 'refusee':
                resultat['refusees'] += 1
                continue
            resultat['envoyees' if sorte == 'envoyee' else 'deja_la'] += 1
            if ident:
                ids.append(ident)
        avancement(etape=ETAPE, fait=total, total=total, phrase=photos_rangees(total, total))
        if album:
            resultat['hors_album'] = _ajouter_a_album(ctx, cle, album, ids, base or BASE)
    return resultat
