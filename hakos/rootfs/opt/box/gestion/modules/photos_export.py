"""« Gérer ma HAKO » : copier des photos sur un disque, en dossiers (PH8, PH6 ; conception, § 7.4).

Rubrique « photos ». Pour chaque disque branché, lisible, qui n'est pas un disque de secours et que
modules/photos_import.py a fini de regarder, une carte « Copier des photos sur ce disque » propose une
action « copier » avec un choix : toutes les photos d'une personne, un album, ou une année. Le travail
long (sorte « export ») :
  1. lit la liste des photos dans la base d'Immich (ctx.immich_sql, lecture seule) : chemin de
     l'original, nom d'origine, date de prise de vue ; photos à la corbeille, cachées (vidéo d'une
     photo animée), dans le dossier verrouillé, de bibliothèques externes ou de personnes retirées :
     jamais ; une même photo (même empreinte) une seule fois ;
  2. ouvre le disque en écriture, vérifie os.path.ismount du point et qu'il ne porte pas la marque
     d'un disque de secours (HAKO/.hako/disque.json) ;
  3. prévoit les noms : « Photos HAKO/<Prénom>/<année>/ », « Photos HAKO/<album>/ » ou
     « Photos HAKO/<année>/ », noms d'origine adaptés au disque par moteur_copie.nom_pour_disque,
     « (2) », « (3) »… sans distinction de casse (moteur_copie.cle, avec_numero) ; un fichier déjà là
     avec la même taille et la même date (à 2 s près, moteur_copie.meme_version) n'est pas recopié :
     recommencer la même copie complète la précédente sans rien doubler ;
  4. compare la place qu'il faut à la place libre (rien n'est commencé s'il en manque) ;
  5. copie chaque fichier dans « .<16 chiffres>.hako-partiel » (le moteur de la copie efface ces
     restes, et cette copie aussi, dossier par dossier), date de prise de vue posée, fsync, puis
     renommage, jamais par-dessus un fichier ; plus de 4 Gio vers FAT32 : sauté et compté ;
  6. éjecte le disque. Fin : « 1 204 photos copiées. Vous pouvez débrancher la clé. » (consigne
     travaux.DEBRANCHER_OUI, ou DEBRANCHER_NON si le disque n'a pas pu être fermé) ;
Rien n'est jamais effacé ni remplacé sur le disque, sauf les restes « .hako-partiel » ; rien n'est
changé dans Immich.

Originaux : lus directement sur le disque de la HAKO. Le chemin écrit en base (« originalPath ») est
celui du conteneur d'Immich, /data/… ; /data est monté depuis ${UPLOAD_LOCATION} = ./library
(immich/docker-compose.yml, immich/env.modele), donc ctx.chemins.immich / 'library' sur la box. Un
chemin qui ne commence pas par /data/, ou qui contient « .. », est écarté ; chaque dossier est ouvert
par son nom dans le précédent, sans suivre de lien : la lecture ne sort jamais de la bibliothèque.
Sur le disque USB aussi, tout se fait dans des dossiers ouverts (dir_fd), sans suivre de lien.

Lit : la base d'Immich (tables asset, album, album_asset, album_user, "user" ; requêtes ci-dessous),
la liste des personnes d'Immich par la session (pour les prénoms, dans la carte et au moment de
l'action seulement : jamais dans le travail), les originaux, le disque USB. Écrit : le disque USB ;
journal.json (« photos copiées sur un disque », nombres). Titre du travail et avancement sans prénom
ni nom d'album ; la phrase de fin ne contient que des nombres. Le journal n'a que des mots fixes.

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : colonnes et types de la base d'Immich v4.0.1
(lus dans son code, docs/chantier/preparation/api-immich.md, parties 10 et 11) : visibility (texte
« hidden », « locked »), localDateTime (heure locale rangée comme du temps universel : l'année est
lue en UTC), album_user.role ; originalPath toujours sous /data/ pour un envoi ordinaire ; version
retouchée d'une photo (asset_file) pas copiée : l'original seulement ; vidéo d'une photo animée
d'iPhone pas copiée ; durée de la requête pour 50 000 photos sur un Pi 5 ; dates des fichiers lues
par un ordinateur Windows sur un disque FAT32 (voir disques.py, tz=UTC) ; rename sur ntfs-3g.
"""

import contextlib
import errno
import os
import re
import secrets
import stat
import uuid
from dataclasses import dataclass

import personnes
import photos_import
from contexte import ESPACE, SEPARATEUR, Echec, Refus
from disques import OUVERTURE, PROTEGE, ErreurDisque
from moteur_copie import (BLOC, LIMITE_FAT32, PARTIEL, PLEIN_DISQUE, PROBLEME_DISQUE, PROVISOIRE, TRANCHE,
                          avec_numero, cle, meme_version, nom_pour_disque, nombre, phrase_avancement,
                          taille_lisible)
from travaux import DEBRANCHER_NON, DEBRANCHER_OUI, PHRASE_RATE, Interruption, avec_consigne

NOM = 'photos_export'
RUBRIQUE = 'photos'
SORTE = photos_import.SORTE_EXPORT   # 'export'
ORDRE = 40
DOSSIER = 'Photos HAKO'
PREFIXE_CONTENEUR = '/data/'
MARGE = 16 * BLOC                    # place gardée en plus : dossiers, entrées
ALBUMS_MAX = 100
O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
O_DOSSIER = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | O_NOFOLLOW
CHOIX = re.compile(r'(personne|album)-([0-9a-f-]{36})|annee-([0-9]{4})')

# Requêtes (lecture seule ; valeurs par psql -v). Colonnes : api-immich.md, partie 11.
ANNEE = 'extract(year FROM COALESCE(a."localDateTime", a."fileCreatedAt") AT TIME ZONE \'UTC\')::int'
FILTRE = ('a."deletedAt" IS NULL AND a."libraryId" IS NULL '
          "AND a.visibility::text NOT IN ('hidden', 'locked') "
          'AND a."ownerId" IN (SELECT u.id FROM "user" u WHERE u."deletedAt" IS NULL)')
COLONNES = ('SELECT a.id, floor(extract(epoch FROM a."fileCreatedAt"))::bigint, ' + ANNEE + ', '
            "encode(a.checksum, 'hex'), a.\"originalPath\", a.\"originalFileName\" FROM asset a ")
ORDRE_SQL = ' ORDER BY a."fileCreatedAt", a.id;'
SQL_PERSONNE = COLONNES + "WHERE a.\"ownerId\" = :'compte' AND " + FILTRE + ORDRE_SQL
SQL_ALBUM = (COLONNES + 'JOIN album_asset aa ON aa."assetId" = a.id WHERE aa."albumId" = :\'album\' AND '
             + FILTRE + ORDRE_SQL)
SQL_ANNEE = COLONNES + 'WHERE ' + ANNEE + " = :'annee'::int AND " + FILTRE + ORDRE_SQL
SQL_ALBUMS = ('SELECT al.id, count(aa."assetId"), al."albumName" FROM album al '
              'LEFT JOIN album_asset aa ON aa."albumId" = al.id '
              'WHERE al."deletedAt" IS NULL GROUP BY al.id ORDER BY lower(al."albumName"), al.id LIMIT '
              + str(ALBUMS_MAX) + ';')
SQL_ANNEES = 'SELECT ' + ANNEE + ', count(*) FROM asset a WHERE ' + FILTRE + ' GROUP BY 1 ORDER BY 1 DESC;'
SQL_NOM_ALBUM = 'SELECT al."albumName" FROM album al WHERE al.id = :\'album\' AND al."deletedAt" IS NULL;'

TITRE = 'Copie de photos sur un disque'
TITRE_CARTE = 'Copier des photos sur ce disque'
TEXTE_CARTE = ('Une clé souvenir à offrir, ou toutes les photos d’une personne, rangées en dossiers. '
               'Ce disque se lit sur n’importe quel ordinateur, sans la HAKO. Il n’a pas de mot de passe'
               f'{ESPACE}: toute personne qui l’a peut voir ces photos.')
CONFIRMER = {'titre': 'Copier ces photos sur le disque{e}?'.format(e=ESPACE),
             'texte': f'La HAKO ajoute les photos dans le dossier «{ESPACE}{DOSSIER}{ESPACE}», sans rien '
                      'effacer. Ce qui est déjà sur le disque y reste.',
             'bouton': 'Copier'}
MESSAGE_COMMENCE = f'La copie commence. Vous pouvez fermer cette page{ESPACE}: elle continue.'
MESSAGE_RIEN = 'Il n’y a aucune photo à copier.'
MESSAGE_PERIME = ('La page n’était plus à jour. Elle vient de se mettre à jour\u00a0: regardez, puis '
                  'recommencez si besoin.')
MESSAGE_LISTE = 'La liste des photos ne se lit pas pour l’instant. Réessayez dans un moment.'
MESSAGE_SECOURS = 'Ce disque est un disque de secours. La HAKO n’y copie que la copie de secours.'
ARRET = 'La copie s’est arrêtée. {fait}. Les photos déjà copiées restent sur le disque.'


@dataclass(frozen=True)
class Photo:
    parties: tuple          # chemin de l'original sous la bibliothèque, élément par élément
    nom: str                # nom d'origine
    date: int               # date de prise de vue (secondes depuis 1970), posée sur la copie
    annee: int
    empreinte: str          # SHA-1 en hexadécimal (doublons)


@dataclass(frozen=True)
class Choix:
    genre: str              # personne, album, annee
    ident: str              # id du compte ou de l'album, ou l'année
    dossiers: tuple         # dossiers sous « Photos HAKO » : (prénom,), (album,), (année,)
    par_annee: bool         # un dossier de plus par année (photos d'une personne)


# Fonctions pures ------------------------------------------------------------------------------------

def parties_original(chemin):
    """« /data/library/lea/2024/IMG.jpg » → ('library', 'lea', '2024', 'IMG.jpg') ; None si hors /data/."""
    if not isinstance(chemin, str) or not chemin.startswith(PREFIXE_CONTENEUR) or '\0' in chemin:
        return None
    parties = tuple(chemin[len(PREFIXE_CONTENEUR):].split('/'))
    if not parties or any(p in ('', '.', '..') for p in parties):
        return None
    return parties


def lire_photos(lignes):
    """Lignes des requêtes SQL_PERSONNE, SQL_ALBUM, SQL_ANNEE → [Photo], sans doublon d'empreinte.

    Le nom d'origine est la dernière colonne : un séparateur qui y serait est remis tel quel.
    """
    photos, vues = [], set()
    for ligne in lignes:
        if len(ligne) < 6:
            continue
        try:
            date, annee = int(ligne[1]), int(ligne[2])
        except ValueError:
            continue
        parties = parties_original(ligne[4])
        nom = SEPARATEUR.join(ligne[5:])
        if parties is None or not nom or (ligne[3] and ligne[3] in vues):
            continue
        if ligne[3]:
            vues.add(ligne[3])
        photos.append(Photo(parties, nom, date, annee, ligne[3]))
    return photos


def lire_albums(lignes):
    """Lignes de SQL_ALBUMS → [(id, nom, nombre de photos)] (albums vides écartés)."""
    albums = []
    for ligne in lignes:
        if len(ligne) < 3:
            continue
        try:
            ident, combien = str(uuid.UUID(ligne[0])), int(ligne[1])
        except ValueError:
            continue
        nom = SEPARATEUR.join(ligne[2:]).strip()
        if combien > 0 and nom:
            albums.append((ident, nom, combien))
    return albums


def lire_annees(lignes):
    """Lignes de SQL_ANNEES → [(année, nombre)]."""
    annees = []
    for ligne in lignes:
        try:
            annee, combien = int(ligne[0]), int(ligne[1])
        except (ValueError, IndexError):
            continue
        if 1800 <= annee <= 2999 and combien > 0:
            annees.append((annee, combien))
    return annees


def lire_choix(valeur):
    """'personne-<uuid>' | 'album-<uuid>' | 'annee-2024' → (genre, ident) ; None sinon."""
    trouve = CHOIX.fullmatch(valeur or '')
    if not trouve:
        return None
    if trouve.group(3):
        return 'annee', trouve.group(3)
    try:
        return trouve.group(1), str(uuid.UUID(trouve.group(2)))
    except ValueError:
        return None


def mot_disque(disque):
    """« la clé » pour un petit disque (512 Go au plus), « le disque » sinon."""
    return 'la clé' if 0 < getattr(disque, 'taille', 0) <= 512 * 10 ** 9 else 'le disque'


def photos_copiees(fait):
    return f'{nombre(fait)} {"photo copiée" if fait <= 1 else "photos copiées"}'


def phrase_fin(nombres, quoi, ejecte):
    """Phrase de fin : des nombres seulement."""
    phrase = photos_copiees(nombres['copiees']) + '.'
    if nombres['deja_la']:
        deja = nombres['deja_la']
        phrase += f' {nombre(deja)} {"était" if deja <= 1 else "étaient"} déjà sur {quoi}.'
    if nombres['trop_grandes']:
        grandes = nombres['trop_grandes']
        sujet = 'vidéo est trop grande' if grandes <= 1 else 'vidéos sont trop grandes'
        phrase += (f' {nombre(grandes)} {sujet}'
                   f' pour ce disque{ESPACE}: {"elle n’a" if grandes <= 1 else "elles n’ont"} pas été copiée'
                   f'{"" if grandes <= 1 else "s"}.')
    if nombres['illisibles']:
        illisibles = nombres['illisibles']
        phrase += (f' {nombre(illisibles)} {"photo ne se lit" if illisibles <= 1 else "photos ne se lisent"} '
                   'pas sur la HAKO. Si cela revient, écrivez-nous.')
    return phrase + suite_debrancher(quoi, DEBRANCHER_OUI if ejecte else DEBRANCHER_NON)


def suite_debrancher(quoi, consigne):
    """Ce que la phrase de fin ajoute pour cette consigne (photos_import.consigne_disque) ; le bouton
    nommé est celui de la carte (« Débrancher la clé »)."""
    if consigne == DEBRANCHER_OUI:
        return f' Vous pouvez débrancher {quoi}.'
    if consigne == DEBRANCHER_NON:
        return photos_import.pas_ferme(quoi)
    return ''


def nom_de_copie(nom, systeme):
    """nom_pour_disque, et jamais un nom qui finit comme un reste de copie coupée (effacé sinon)."""
    propre = nom_pour_disque(nom, systeme)
    if cle(propre).endswith(PARTIEL):
        propre = nom_pour_disque(propre + '_', systeme)
    return propre


# Les deux côtés de la copie ---------------------------------------------------------------------------

def ouvrir_original(bibliotheque, parties):
    """(descripteur, stat) de l'original, dossier par dossier sans suivre de lien ; None sinon."""
    dossier = bibliotheque
    ouverts = []
    try:
        for partie in parties[:-1]:
            dossier = os.open(partie, O_DOSSIER, dir_fd=dossier)
            ouverts.append(dossier)
        descripteur = os.open(parties[-1], os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dossier)
    except OSError:
        return None
    finally:
        for ouvert in ouverts:
            os.close(ouvert)
    try:
        mesure = os.fstat(descripteur)
    except OSError:
        os.close(descripteur)
        return None
    if not stat.S_ISREG(mesure.st_mode):
        os.close(descripteur)
        return None
    return descripteur, mesure


class Arrivee:
    """Les dossiers de « Photos HAKO » sur le disque : noms prévus, puis ouverts (dir_fd) à la copie.

    contenus : noms réels du dossier (tuple) → {clé : [nom, est_dossier, taille, date, pris]} ; « pris »
    vaut vrai pour un nom réservé par cette copie (ou un fichier déjà là qui lui correspond).
    """

    def __init__(self, racine, systeme):
        self.racine = racine                # descripteur du point du disque
        self.systeme = systeme
        self.contenus = {}
        self.noms = {}                      # dossiers voulus (tuple) → noms réels (tuple)
        self.ouverts = {}                   # noms réels (tuple) → descripteur

    def _lire(self, reels):
        if reels in self.contenus:
            return self.contenus[reels]
        contenu = {}
        descripteur = self._ouvrir_existant(reels)
        if descripteur is not None:
            try:
                with os.scandir(descripteur) as lecture:
                    entrees = list(lecture)
                for entree in entrees:
                    try:
                        mesure = entree.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if PROVISOIRE.fullmatch(entree.name) and stat.S_ISREG(mesure.st_mode):
                        with contextlib.suppress(OSError):
                            os.unlink(entree.name, dir_fd=descripteur)
                        continue
                    contenu.setdefault(cle(entree.name), [entree.name, stat.S_ISDIR(mesure.st_mode),
                                                          mesure.st_size, mesure.st_mtime, False])
            finally:
                os.close(descripteur)
        self.contenus[reels] = contenu
        return contenu

    def _ouvrir_existant(self, reels):
        dossier = os.dup(self.racine)
        try:
            for nom in reels:
                suivant = os.open(nom, O_DOSSIER, dir_fd=dossier)
                os.close(dossier)
                dossier = suivant
        except FileNotFoundError:
            os.close(dossier)
            return None
        except OSError as erreur:
            os.close(dossier)
            if erreur.errno in (errno.ELOOP, errno.ENOTDIR):
                return None
            raise
        return dossier

    def dossier(self, voulus):
        """Noms réels des dossiers voulus (créés plus tard) : un dossier déjà là est repris."""
        if voulus in self.noms:
            return self.noms[voulus]
        reels = ()
        for nom in voulus:
            contenu = self._lire(reels)
            propose = candidat = nom_de_copie(nom, self.systeme)
            numero = 1
            while True:
                entree = contenu.get(cle(candidat))
                if entree is None:
                    contenu[cle(candidat)] = [candidat, True, 0, 0, True]
                    self.contenus[reels + (candidat,)] = {}
                    break
                if entree[1]:
                    candidat = entree[0]
                    break
                numero += 1
                candidat = avec_numero(propose, numero, dossier=True)
            reels += (candidat,)
        self.noms[voulus] = reels
        return reels

    def nom(self, reels, nom, taille, date):
        """('copier' | 'deja_la', nom sur le disque) pour un fichier de ce dossier."""
        contenu = self._lire(reels)
        propose = candidat = nom_de_copie(nom, self.systeme)
        numero = 1
        while True:
            entree = contenu.get(cle(candidat))
            if entree is None:
                contenu[cle(candidat)] = [candidat, False, taille, date, True]
                return 'copier', candidat
            if not entree[1] and not entree[4] and meme_version(entree[2], entree[3], taille, date):
                entree[4] = True
                return 'deja_la', entree[0]
            numero += 1
            candidat = avec_numero(propose, numero)

    def ouvrir(self, reels):
        """Descripteur du dossier, créé au besoin, chaque élément ouvert dans le précédent."""
        if reels in self.ouverts:
            return self.ouverts[reels]
        dossier = os.dup(self.racine)
        try:
            for nom in reels:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(nom, 0o755, dir_fd=dossier)
                suivant = os.open(nom, O_DOSSIER, dir_fd=dossier)
                os.close(dossier)
                dossier = suivant
        except BaseException:
            os.close(dossier)
            raise
        self.ouverts[reels] = dossier
        return dossier

    def fermer(self):
        for descripteur in self.ouverts.values():
            with contextlib.suppress(OSError):
                os.close(descripteur)
        self.ouverts.clear()


@dataclass
class Tache:
    photo: Photo
    dossier: tuple
    nom: str
    taille: int


def planifier(photos, bibliotheque, arrivee, choix, vfat=False):
    """(tâches à copier, nombres) : noms prévus, fichiers déjà là, originaux illisibles, trop grands."""
    taches = []
    nombres = {'copiees': 0, 'deja_la': 0, 'illisibles': 0, 'trop_grandes': 0}
    for photo in photos:
        ouvert = ouvrir_original(bibliotheque, photo.parties)
        if ouvert is None:
            nombres['illisibles'] += 1
            continue
        descripteur, mesure = ouvert
        os.close(descripteur)
        if vfat and mesure.st_size > LIMITE_FAT32:
            nombres['trop_grandes'] += 1
            continue
        voulus = (DOSSIER, *choix.dossiers) + ((str(photo.annee),) if choix.par_annee else ())
        reels = arrivee.dossier(voulus)
        sorte, nom = arrivee.nom(reels, photo.nom, mesure.st_size, photo.date)
        if sorte == 'deja_la':
            nombres['deja_la'] += 1
        else:
            taches.append(Tache(photo, reels, nom, mesure.st_size))
    return taches, nombres


def place_necessaire(taches, bloc=4096):
    return sum(-(-t.taille // bloc) * bloc for t in taches) + MARGE


def _ecrire(source, cible, dossier, date, arret, avancer):
    """Copie le fichier ouvert source dans cible (créé dans le dossier ouvert) ; date posée, fsync."""
    descripteur = os.open(cible, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o644, dir_fd=dossier)
    fini = False
    try:
        depuis = 0
        while True:
            try:
                morceau = os.read(source, BLOC)
            except OSError as erreur:
                raise _Illisible from erreur
            if not morceau:
                break
            vue = memoryview(morceau)
            while vue:
                vue = vue[os.write(descripteur, vue):]
            depuis += len(morceau)
            avancer(len(morceau))
            if depuis >= TRANCHE:
                depuis = 0
                if arret():
                    raise _Arret
        os.utime(descripteur, ns=(date * 10 ** 9, date * 10 ** 9))
        os.fsync(descripteur)
        fini = True
    finally:
        os.close(descripteur)
        if not fini:
            with contextlib.suppress(OSError):
                os.unlink(cible, dir_fd=dossier)


class _Illisible(Exception):
    pass


class _Arret(Exception):
    pass


def _existe(nom, dossier):
    try:
        os.stat(nom, dir_fd=dossier, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def copier(taches, bibliotheque, arrivee, nombres, avancement, arret):
    """Copie les tâches prévues ; rend nombres complété. Interruption si arret() ; OSError : disque."""
    total, octets_total = len(taches), sum(t.taille for t in taches)
    faits = {'octets': 0}

    def avancer(ecrits=0):
        faits['octets'] += ecrits
        avancement(etape='Copie des photos', fait=nombres['copiees'], total=total,
                   phrase=phrase_avancement('photos', nombres['copiees'], total,
                                            (faits['octets'], octets_total)))

    def arreter():
        return Interruption(ARRET.format(fait=photos_copiees(nombres['copiees']) + f' sur {nombre(total)}'))

    avancer()
    for tache in taches:
        if arret():
            raise arreter()
        ouvert = ouvrir_original(bibliotheque, tache.photo.parties)
        if ouvert is None:
            nombres['illisibles'] += 1
            continue
        source, _ = ouvert
        try:
            dossier = arrivee.ouvrir(tache.dossier)
        except BaseException:
            os.close(source)
            raise
        provisoire = f'.{secrets.token_hex(8)}{PARTIEL}'
        try:
            _ecrire(source, provisoire, dossier, tache.photo.date, arret, avancer)
            nom, numero = tache.nom, 1
            while _existe(nom, dossier):       # quelqu'un l'a pris depuis : jamais par-dessus
                numero += 1
                nom = avec_numero(tache.nom, numero)
            os.rename(provisoire, nom, src_dir_fd=dossier, dst_dir_fd=dossier)
        except _Illisible:
            nombres['illisibles'] += 1
            continue
        except _Arret:
            raise arreter() from None
        finally:
            os.close(source)
            with contextlib.suppress(OSError):
                os.unlink(provisoire, dir_fd=dossier)
        nombres['copiees'] += 1
        avancer()
    return nombres


# Le travail ----------------------------------------------------------------------------------------------

def _finir(ctx, disque):
    try:
        ctx.disques.ejecter(disque)
    except (ErreurDisque, OSError) as erreur:
        ctx.journal(f'copie de photos : éjection impossible ({getattr(erreur, "detail", "") or "disque"})')
        return False
    photos_import.oublier(disque.cle)      # sinon l'« À faire » de l'accueil le montre encore
    return True


def _requete(choix):
    if choix.genre == 'personne':
        return SQL_PERSONNE, {'compte': choix.ident}
    if choix.genre == 'album':
        return SQL_ALBUM, {'album': choix.ident}
    return SQL_ANNEE, {'annee': choix.ident}


def exporter(ctx, disque, choix, avancement, arret, monte=os.path.ismount):
    """Le travail « export » ; rend {'phrase', 'nombres'}."""
    quoi = mot_disque(disque)
    avancement(etape='Préparation', phrase='La HAKO prépare la liste des photos.')
    requete, valeurs = _requete(choix)
    try:
        photos = lire_photos(ctx.immich_sql(requete, **valeurs))
    except Echec as erreur:
        ctx.journal(f'copie de photos : liste illisible ({erreur})')
        raise Refus(503, 'photos', MESSAGE_LISTE) from None
    if not photos:
        return {'phrase': MESSAGE_RIEN, 'nombres': {'copiees': 0}}
    try:
        point = ctx.disques.monter(disque, ecriture=True)
    except ErreurDisque as erreur:
        ctx.journal(f'copie de photos : ouverture impossible ({erreur.detail or "disque"})')
        raise Refus(409, 'disque', erreur.message) from None
    ejecte, racine, bibliotheque, arrivee = False, None, None, None
    try:
        if not monte(str(point)):
            raise Refus(409, 'disque', OUVERTURE)
        if photos_import.porte_marque_secours(point):
            raise Refus(409, 'secours', MESSAGE_SECOURS)
        try:
            bibliotheque = os.open(ctx.chemins.immich / 'library', O_DOSSIER)
        except OSError:
            raise Refus(503, 'photos', MESSAGE_LISTE) from None
        racine = os.open(point, O_DOSSIER)
        systeme = disque.principale.systeme
        arrivee = Arrivee(racine, systeme)
        try:
            taches, nombres = planifier(photos, bibliotheque, arrivee, choix, vfat=systeme == 'vfat')
            libre = ctx.disques.place(point)[1]
            besoin = place_necessaire(taches, max(512, os.statvfs(point).f_frsize or 4096))
            if taches and besoin > libre:
                raise Refus(507, 'place', f'Il n’y a pas assez de place sur {quoi}{ESPACE}: il faut '
                                          f'{taille_lisible(besoin, vers_le_haut=True)}, il reste '
                                          f'{taille_lisible(libre)}.')
            copier(taches, bibliotheque, arrivee, nombres, avancement, arret)
        except OSError as erreur:
            plein = erreur.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC))
            ctx.journal(f'copie de photos : disque ({errno.errorcode.get(erreur.errno, "inconnu")})')
            raise Refus(507 if plein else 500, 'disque', PLEIN_DISQUE if plein else PROBLEME_DISQUE) from None
        finally:
            arrivee.fermer()
    except Interruption as interruption:
        consigne = photos_import.consigne_disque(ctx, disque, _ferme(ctx, disque, racine, bibliotheque))
        raise avec_consigne(Interruption(str(interruption) + suite_debrancher(quoi, consigne)), consigne) \
            from None
    except Refus as refus:
        consigne = photos_import.consigne_disque(ctx, disque, _ferme(ctx, disque, racine, bibliotheque))
        message = photos_import.phrase_pas_ferme(refus.message, quoi) if consigne == DEBRANCHER_NON \
            else refus.message + suite_debrancher(quoi, consigne)
        raise avec_consigne(Refus(refus.statut, refus.code, message, **refus.plus), consigne) from None
    except Exception as erreur:
        # Ni Interruption ni Refus (défaut, erreur inattendue) : « raté », avec la consigne du disque.
        consigne = photos_import.consigne_disque(ctx, disque, _ferme(ctx, disque, racine, bibliotheque))
        if consigne is None:
            raise
        ctx.journal(f'copie de photos : pas allée au bout ({type(erreur).__name__})')
        raise avec_consigne(Refus(500, 'rate', PHRASE_RATE + suite_debrancher(quoi, consigne)), consigne) \
            from None
    except BaseException:
        _ferme(ctx, disque, racine, bibliotheque)
        raise
    ejecte = _ferme(ctx, disque, racine, bibliotheque)
    ctx.historique('photos copiées sur un disque', photos=nombres['copiees'], deja_la=nombres['deja_la'])
    return {'phrase': phrase_fin(nombres, quoi, ejecte), 'nombres': nombres,
            'debrancher': photos_import.consigne_disque(ctx, disque, ejecte)}


def _ferme(ctx, disque, *descripteurs):
    for descripteur in descripteurs:
        if descripteur is not None:
            with contextlib.suppress(OSError):
                os.close(descripteur)
    return _finir(ctx, disque)


# Cartes et actions -------------------------------------------------------------------------------------

def options(ctx):
    """Options du choix « quoi » : personnes, albums, années ; Echec si la liste ne se lit pas."""
    utilisateurs = personnes.lire_utilisateurs(ctx)
    rendues = [{'valeur': f'personne-{u["id"]}',
                'libelle': f'Toutes les photos de {personnes.libelle_personne(u, utilisateurs)}'}
               for u in utilisateurs]
    for ident, nom_album, combien in lire_albums(ctx.immich_sql(SQL_ALBUMS)):
        rendues.append({'valeur': f'album-{ident}',
                        'libelle': f'L’album «{ESPACE}{nom_album}{ESPACE}» ({nombre(combien)})'})
    for annee, combien in lire_annees(ctx.immich_sql(SQL_ANNEES)):
        rendues.append({'valeur': f'annee-{annee}', 'libelle': f'Les photos de {annee} ({nombre(combien)})'})
    return rendues


def _carte(disque, vue, choix_possibles):
    quoi = mot_disque(disque)
    carte = {'id': f'{NOM}-{photos_import.ident_carte(disque.cle)}', 'rubrique': RUBRIQUE, 'ordre': ORDRE,
             'titre': TITRE_CARTE, 'texte': TEXTE_CARTE, 'etat': None, 'lignes': [], 'choix': [],
             'actions': [], 'elements': []}
    if (vue or {}).get('libre') is not None:
        carte['lignes'].append({'libelle': 'Place libre sur le disque',
                                'valeur': taille_lisible(vue['libre'])})
    if disque.protege:
        carte['etat'] = {'niveau': 'attention', 'phrase': 'La HAKO ne peut pas écrire sur ce disque.'}
        carte['texte'] = PROTEGE
        return carte
    if choix_possibles is None:
        carte['etat'] = {'niveau': 'attention', 'phrase': 'Pas possible pour l’instant.'}
        carte['texte'] = TEXTE_CARTE + ' ' + MESSAGE_LISTE
    elif choix_possibles:
        carte['actions'].append({'id': 'copier', 'libelle': f'Copier sur {quoi}', 'style': 'principal',
                                 'confirmer': CONFIRMER,
                                 'champs': [{'id': 'quoi', 'libelle': 'Quelles photos', 'type': 'choix',
                                             'options': choix_possibles}]})
    carte['actions'].append({'id': 'debrancher', 'libelle': f'Débrancher {quoi}', 'style': 'normal',
                             'confirmer': None, 'champs': []})
    return carte


def cartes(ctx):
    if ctx.immich is None:
        return []
    montres = [(d, v) for d, v in photos_import.disques_libres(ctx)
               if v and v.get('etat') in photos_import.VUES]
    if not montres:
        return []
    try:
        choix_possibles = options(ctx)
    except Echec as erreur:
        ctx.journal(f'copie de photos : choix illisibles ({erreur})')
        choix_possibles = None
    return [_carte(d, v, choix_possibles) for d, v in montres]


def _choix(ctx, valeur):
    """Le Choix de l'action, d'après la valeur reçue (déjà vérifiée par le socle) et Immich maintenant."""
    lu = lire_choix(valeur)
    if lu is None:
        raise Refus(409, 'perime', MESSAGE_PERIME)
    genre, ident = lu
    try:
        if genre == 'personne':
            trouve = next((u for u in personnes.lire_utilisateurs(ctx) if u['id'] == ident), None)
            if trouve is None:
                raise Refus(409, 'perime', MESSAGE_PERIME)
            return Choix(genre, ident, (personnes.prenom_de(trouve),), True)
        if genre == 'album':
            lignes = ctx.immich_sql(SQL_NOM_ALBUM, album=ident)
            nom_album = SEPARATEUR.join(lignes[0]).strip() if lignes else ''
            if not nom_album:
                raise Refus(409, 'perime', MESSAGE_PERIME)
            return Choix(genre, ident, (nom_album,), False)
    except Echec as erreur:
        ctx.journal(f'copie de photos : choix illisible ({erreur})')
        raise Refus(503, 'photos', MESSAGE_LISTE) from None
    return Choix(genre, ident, (ident,), False)


def agir(ctx, carte, action, element, champs):
    disque, _ = photos_import.trouver(ctx, carte, NOM)
    if action == 'debrancher':
        return {'message': photos_import.ejecter(ctx, disque)}
    if action != 'copier':
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    if disque.protege:
        raise Refus(409, 'protege', PROTEGE)
    choix = _choix(ctx, champs.get('quoi', ''))

    def fonction(avancement, arret):
        return exporter(ctx, disque, choix, avancement, arret)

    ctx.travaux.lancer(SORTE, TITRE, fonction, debrancher=f'Ne débranchez pas {mot_disque(disque)}.')
    return {'message': MESSAGE_COMMENCE}
