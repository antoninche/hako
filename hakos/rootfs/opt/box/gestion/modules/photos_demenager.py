"""« Gérer ma HAKO » : rapatrier les photos de Google Photos ou d'iCloud (déménageur, PH5).

Rubrique « photos ». La famille demande l'export de ses photos chez Google (Google Takeout, archives
« takeout-…-001.zip ») ou chez Apple (privacy.apple.com, « iCloud Photos Part 1 of 3.zip »), le
télécharge sur un ordinateur, copie les fichiers reçus (décompressés ou non) sur un disque USB et le
branche sur la HAKO. La lecture du disque (modules/photos_import.py, travail « lecture_disque »)
reconnaît l'export (exports_photos.reconnaitre) : la carte « Vous venez de brancher un export de
Google Photos. » remplace alors celle du rangement d'une carte mémoire, et propose :
  ranger       « Ranger ces photos chez… » (une personne de la HAKO) : travail long, sorte
               « demenagement » ; le disque est rouvert en lecture seule, l'export relu
               (exports_photos.catalogue), puis chaque photo envoyée dans Immich avec une clé
               temporaire de la personne, avec la date de l'export (fileCreatedAt : Immich la garde si
               la photo n'a pas de date à elle), favori et archivée ; le lieu de l'export est écrit
               ensuite (PATCH /api/assets/{id}) ; enfin les albums de l'export sont créés chez la
               personne (ou repris s'ils existent déjà sous le même nom) et remplis ; rien n'est
               jamais écrit ni effacé sur le disque, qui est éjecté à la fin ;
  rien         « Rien pour l'instant » ;
  debrancher   éjecte le disque.
Recommencer après un arrêt ne range pas deux fois : Immich reconnaît chaque photo à son empreinte
(SHA-1) et rend son identifiant, qui sert encore pour les albums.

Place : la carte prévient si l'export est plus gros que la place libre du disque de la HAKO (moins
MARGE), sans refuser : les photos déjà dans la HAKO ne prennent pas de place, et après un arrêt il ne
reste que la fin à ranger. Pendant l'envoi, la place est regardée de nouveau ; quand la prochaine photo
ne tient plus, le rangement s'arrête, et ce qui est rangé le reste.

Lit : le disque, en lecture seule ; la liste des personnes d'Immich (session, pour la carte) ; la place
libre de /opt/box/immich. Écrit : dans Immich, les photos, leur lieu, les albums de la personne ;
journal.json (« photos rapatriées », nombres seulement). Titres, avancement et « À faire » sans prénom
ni nom de fichier ; la phrase de fin, qui nomme la personne, n'est montrée qu'à la personne
responsable.

Non vérifié (rien n'a tourné sur un Pi 5) : durée pour 10 000 photos ; vrais exports de Google et
d'Apple (seuls des exports reconstitués ont été essayés, voir exports_photos.py).
"""

import contextlib
import hashlib
import os
import threading
import uuid
import zipfile
import zlib

import envoi_photos
import exports_photos
import photos_import
from contexte import ESPACE, Echec, Refus
from disques import OUVERTURE, ErreurDisque
from moteur_copie import nombre, taille_lisible
from travaux import DEBRANCHER_NON, PHRASE_RATE, Interruption, avec_consigne

NOM = 'photos_demenager'
RUBRIQUE = 'photos'
LIEN = '/gerer/#photos'
SORTE = 'demenagement'
NOM_CLE = 'demenageur'              # clé d'API temporaire « hakos-demenageur-… »
PERMISSIONS = ('asset.upload', 'asset.update', 'album.read', 'album.create', 'albumAsset.create')
# asset.upload sert aussi à POST /api/assets/bulk-upload-check (photo déjà là, quand la place manque).
ORDRE = 5
MARGE = 2 * 10 ** 9                 # octets gardés libres sur le disque de la HAKO
EN_MEMOIRE = 32 * 1024 * 1024       # une photo plus petite est lue une seule fois (empreinte et envoi)
PAQUET_ALBUM = envoi_photos.PAQUET_ALBUM

TITRE = 'Rapatriement de photos de Google ou d’Apple'
NOMS = {exports_photos.GOOGLE: 'Google Photos', exports_photos.APPLE: 'iCloud'}
PHRASE_LECTURE = 'La HAKO lit l’export.'
ETAPE = envoi_photos.ETAPE
ETAPE_ALBUMS = 'Albums'
MESSAGE_COMMENCE = f'Le rangement commence. Vous pouvez fermer cette page{ESPACE}: il continue.'
MESSAGE_RIEN = photos_import.MESSAGE_RIEN
MESSAGE_PERSONNE = photos_import.MESSAGE_PERSONNE
MESSAGE_LISTE = photos_import.MESSAGE_LISTE
MESSAGE_PLUS_D_EXPORT = 'La HAKO ne trouve plus d’export de Google ou d’Apple sur ce disque.'
MESSAGE_AUCUNE = 'La HAKO n’a trouvé aucune photo dans cet export.'
MESSAGE_SANS_CLE = photos_import.MESSAGE_SANS_CLE
PLEIN = ('La HAKO n’a plus de place pour les photos{e}: {fait} sur {total}. Celles qui sont rangées le '
         'restent. Faites de la place, puis recommencez{e}: la HAKO saute celles qu’elle a déjà.')
MESSAGE_PLEINE = (f'La HAKO n’a plus de place pour les photos{ESPACE}: rien n’a été rangé. Faites de la place, '
                  'puis recommencez.')
MESSAGE_ILLISIBLE = (f'La HAKO ne peut pas lire cet export{ESPACE}: ses fichiers sont peut-être abîmés. '
                     'Téléchargez-les à nouveau.')
MESSAGE_PARTI = 'Rien n’a été rangé.'
MESURE_PLACE = 1024 ** 3            # octets envoyés entre deux mesures de la place libre
MESSAGE_TGZ = (f'La HAKO ne lit pas les fichiers .tgz. Demandez à Google un nouvel export, au format .zip{ESPACE}: '
               'c’est un choix proposé au moment de la demande.')
QUOI = 'le disque'

_VERROU = threading.Lock()
_EN_COURS = set()                   # clés des disques en cours de rapatriement


# Textes -----------------------------------------------------------------------------------------------

def nom_des_sortes(sortes):
    """['google'] → « Google Photos » ; les deux → « Google Photos et d’iCloud »."""
    noms = [NOMS[s] for s in sortes if s in NOMS]
    return ' et d’'.join(noms) if noms else 'Google Photos'


def titre_carte(sortes):
    if sortes == [exports_photos.APPLE]:
        return 'Vous venez de brancher un export d’iCloud.'
    return f'Vous venez de brancher un export de {nom_des_sortes(sortes)}.'


def texte_parties(manquantes):
    """[(2, 3)] → « Il manque la partie 2 sur 3. » ; plusieurs : « les parties 2 et 3 sur 4 »."""
    if not manquantes:
        return ''
    if len(manquantes) == 1:
        n, total = manquantes[0]
        return f'Il manque la partie {n} sur {total}. '
    totaux = sorted({total for _, total in manquantes})
    numeros = [str(n) for n, _ in manquantes]
    liste = ', '.join(numeros[:-1]) + ' et ' + numeros[-1]
    if len(totaux) == 1:
        return f'Il manque les parties {liste} sur {totaux[0]}. '
    return f'Il manque les parties {liste}. '


def texte_carte(vue):
    export = vue.get('export') or {}
    morceaux = []
    if export.get('archives'):
        archives = export['archives']
        morceaux.append(f'{nombre(archives)} {"fichier" if archives <= 1 else "fichiers"}, '
                        f'{taille_lisible(export.get("taille", 0))}.')
    manque = texte_parties([tuple(p) for p in export.get('manquantes', [])])
    if manque:
        une = len(export.get('manquantes', [])) <= 1
        morceaux.append(manque.strip() + ' La HAKO range les autres parties maintenant, '
                        f'{"celle qui manque pourra" if une else "celles qui manquent pourront"} '
                        'se ranger plus tard.')
    morceaux.append('La HAKO range les photos et les vidéos chez la personne que vous choisissez, avec leurs '
                    'dates et leurs albums, et laisse de côté celles qu’elle a déjà. Le disque n’est pas '
                    'modifié.')
    if export.get('tgz'):
        morceaux.append(MESSAGE_TGZ)
    return ' '.join(morceaux)


def texte_compte(photos, videos):
    return photos_import.texte_compte(photos, videos)


def _suites(resultat):
    """Ce que la phrase de fin ajoute après les nombres : ce qui a été laissé de côté ou n'a pas pu."""
    phrase = ''
    photos, videos, deja = resultat.get('photos', 0), resultat.get('videos', 0), resultat.get('deja_la', 0)
    corbeille = resultat.get('corbeille', 0)
    if corbeille:
        une = corbeille <= 1
        phrase += (f' {nombre(corbeille)} {"photo de la corbeille a" if une else "photos de la corbeille ont"} '
                   f'été {"laissée" if une else "laissées"} de côté.')
    verrouillees = resultat.get('verrouillees', 0)
    if verrouillees:
        une = verrouillees <= 1
        quoi = 'photo du dossier verrouillé a' if une else 'photos du dossier verrouillé ont'
        phrase += f' {nombre(verrouillees)} {quoi} été {"laissée" if une else "laissées"} de côté.'
    masquees = resultat.get('masquees', 0)
    if masquees and photos + videos + deja:
        une = masquees <= 1
        phrase += (f' {nombre(masquees)} {"photo masquée" if une else "photos masquées"} chez Apple '
                   f'{"est" if une else "sont"} dans l’archive de Mes photos, hors de la chronologie.')
    archives = resultat.get('archives_illisibles', 0)
    if archives == 1:
        phrase += (f' Un fichier de l’export ne se lit pas{ESPACE}: il est peut-être abîmé, '
                   'téléchargez-le à nouveau.')
    elif archives:
        phrase += (f' {nombre(archives)} fichiers de l’export ne se lisent pas{ESPACE}: ils sont peut-être '
                   'abîmés, téléchargez-les à nouveau.')
    ratees = resultat.get('refusees', 0) + resultat.get('illisibles', 0)
    if ratees:
        phrase += (f' {nombre(ratees)} {"fichier n’a" if ratees <= 1 else "fichiers n’ont"} pas pu être '
                   f'{"rangé" if ratees <= 1 else "rangés"}{ESPACE}: '
                   f'{"il est resté" if ratees <= 1 else "ils sont restés"} sur le disque.')
    if resultat.get('hors_album'):
        phrase += ' Quelques photos n’ont pas pu être mises dans leur album.'
    sans_lieu = resultat.get('sans_lieu', 0)
    if sans_lieu:
        phrase += (f' {nombre(sans_lieu)} {"photo est rangée" if sans_lieu <= 1 else "photos sont rangées"} '
                   'sans leur lieu ou leur favori.')
    manquantes = resultat.get('manquantes', 0)
    if manquantes == 1:
        phrase += ' Il manque encore une partie de l’export d’Apple.'
    elif manquantes:
        phrase += f' Il manque encore {nombre(manquantes)} parties de l’export d’Apple.'
    return phrase


def phrase_fin(resultat, prenom, consigne):
    """Phrase de fin du rapatriement (personne responsable seulement)."""
    photos, videos = resultat.get('photos', 0), resultat.get('videos', 0)
    deja, albums = resultat.get('deja_la', 0), resultat.get('albums', 0)
    ratees = resultat.get('refusees', 0) + resultat.get('illisibles', 0)
    if photos + videos == 0 and deja and not ratees:
        phrase = f'Toutes ces photos étaient déjà chez {prenom}.'
        if albums:
            phrase = phrase[:-1] + f', rangées dans {nombre(albums)} {"album" if albums <= 1 else "albums"}.'
    elif photos + videos == 0 and deja:
        phrase = f'{nombre(deja)} {"photo était déjà" if deja <= 1 else "photos étaient déjà"} chez {prenom}.'
    elif photos + videos == 0:
        phrase = f'Aucune photo n’a pu être rangée chez {prenom}.'
    else:
        rangees = 'rangée' if photos + videos <= 1 else 'rangées'
        phrase = f'C’est fait{ESPACE}: {texte_compte(photos, videos)} {rangees} chez {prenom}'
        if albums:
            phrase += f', avec {nombre(albums)} {"album" if albums <= 1 else "albums"}'
        phrase += '.'
        if deja:
            phrase += (f' {nombre(deja)} {"était déjà" if deja <= 1 else "étaient déjà"} dans la HAKO.')
    return phrase + _suites(resultat) + photos_import.suite_retirer(QUOI, consigne)


# Ce que la lecture du disque a vu -------------------------------------------------------------------------

def a_un_export(vue):
    export = (vue or {}).get('export')
    return bool(export) and bool(export.get('sortes') or export.get('tgz') or export.get('incomplet'))


def rangeable(vue):
    export = (vue or {}).get('export') or {}
    return bool(export.get('sortes') or export.get('incomplet'))


def montrees(ctx):
    """[(disque, vue)] des disques branchés dont la lecture a vu un export."""
    return [(d, v) for d, v in photos_import.disques_libres(ctx)
            if v and (v.get('etat') in photos_import.VUES or v.get('etat') == photos_import.RANGEMENT)
            and a_un_export(v) and not v.get('ignore_export') and not v.get('range_fichiers')]


def _en_cours(cle):
    with _VERROU:
        return cle in _EN_COURS


# Cartes et actions -------------------------------------------------------------------------------------

def _actions(options, ranger):
    actions = []
    if options and ranger:
        actions.append({'id': 'ranger', 'libelle': 'Ranger ces photos chez…', 'style': 'principal',
                        'confirmer': None,
                        'champs': [{'id': 'qui', 'libelle': 'Chez qui', 'type': 'choix', 'options': options,
                                    'aide': 'Les photos vont dans Mes photos de cette personne.'}]})
    actions.append({'id': 'rien', 'libelle': 'Rien pour l’instant', 'style': 'normal', 'confirmer': None,
                    'champs': []})
    actions.append({'id': 'debrancher', 'libelle': 'Débrancher le disque', 'style': 'normal', 'confirmer': None,
                    'champs': []})
    return actions


def _carte(disque, vue, options, liste_lue):
    export = vue.get('export') or {}
    sortes = export.get('sortes') or []
    incomplet = export.get('incomplet') and not sortes
    titre = titre_carte(sortes) if sortes else 'Vous venez de brancher un export de Google Photos.'
    if incomplet:
        titre = 'Ce disque porte peut-être un export de Google Photos ou d’iCloud.'
    base = {'id': f'{NOM}-{photos_import.ident_carte(disque.cle)}', 'rubrique': RUBRIQUE, 'ordre': ORDRE,
            'titre': titre, 'lignes': [], 'choix': [], 'elements': []}
    if _en_cours(disque.cle) or vue.get('etat') == photos_import.RANGEMENT:
        base.update(texte='La HAKO range les photos. Ne débranchez pas le disque.',
                    etat={'niveau': 'attente', 'phrase': 'Rangement en cours.'}, actions=[])
        return base
    if incomplet:
        texte = ('Ce disque contient beaucoup de dossiers, et la HAKO n’a pas fini de les regarder. S’il porte '
                 'un export de Google ou d’Apple, elle le cherche et le range chez la personne choisie, avec ses '
                 'dates et ses albums. Le disque n’est pas modifié.')
        base.update(texte=texte if liste_lue else texte + ' ' + MESSAGE_LISTE, etat=None,
                    actions=_actions(options, True))
        return base
    if not sortes:
        base.update(texte=MESSAGE_TGZ, etat={'niveau': 'attention', 'phrase': 'Export illisible.'},
                    actions=_actions(options, False))
        return base
    texte = texte_carte(vue)
    place = _texte_place(vue.get('libre_hako'), export.get('taille', 0))
    if place:
        texte += ' ' + place
    if not liste_lue:
        texte += ' ' + MESSAGE_LISTE
    base.update(texte=texte, etat=None, actions=_actions(options, True))
    return base


def _texte_place(libre, taille):
    if libre is None or not taille or taille <= libre - MARGE:
        return ''
    return (f'L’export fait {taille_lisible(taille)} et la HAKO a {taille_lisible(max(0, libre - MARGE))} '
            f'de libre{ESPACE}: elle range ce qui tient, en sautant les photos qu’elle a déjà.')


def cartes(ctx):
    if ctx.immich is None:
        return []
    vues = montrees(ctx)
    if not vues:
        return []
    libre = place_libre(ctx)
    vues = [(d, {**v, 'libre_hako': libre}) for d, v in vues]   # pas 'libre' : place du disque USB
    try:
        options, liste_lue = photos_import.options_personnes(ctx), True
    except Echec as erreur:
        ctx.journal(f'déménageur : liste des personnes illisible ({erreur})')
        options, liste_lue = [], False
    return [_carte(d, v, options, liste_lue) for d, v in vues]


def a_faire(ctx):
    """Sans prénom ni nom de fichier, depuis ce que la lecture a gardé en mémoire."""
    rendues = []
    for disque in list(ctx.disques.liste()):
        vue = photos_import.lecture(disque)
        if not vue or vue.get('ignore_export') or vue.get('etat') not in photos_import.VUES or not a_un_export(vue):
            continue
        sortes = (vue.get('export') or {}).get('sortes') or []
        if not sortes or _en_cours(disque.cle):
            continue
        rendues.append({'id': f'{NOM}-{photos_import.ident_carte(disque.cle)}', 'niveau': 'attente',
                        'titre': titre_carte(sortes),
                        'texte': f'Ouvrez «{ESPACE}Gérer ma HAKO{ESPACE}» pour ranger ces photos.', 'lien': LIEN})
    return rendues


def agir(ctx, carte, action, element, champs):
    disque, vue = photos_import.trouver(ctx, carte, NOM)
    if action == 'rien':
        photos_import._noter(disque.cle, ignore_export=True)      # la carte ordinaire, elle, reste
        return {'message': MESSAGE_RIEN}
    if action == 'debrancher':
        return {'message': photos_import.ejecter(ctx, disque)}
    if action != 'ranger':
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    if not rangeable(vue):
        raise Refus(409, 'export', MESSAGE_TGZ)
    qui = champs.get('qui', '')
    try:
        qui = str(uuid.UUID(qui))
    except ValueError:
        raise Refus(409, 'perime', MESSAGE_PERSONNE) from None
    try:
        trouvee = next((o for o in photos_import.options_personnes(ctx) if o['valeur'] == qui), None)
    except Echec as erreur:
        ctx.journal(f'déménageur : liste des personnes illisible ({erreur})')
        raise Refus(503, 'photos', MESSAGE_LISTE) from None
    if trouvee is None:
        raise Refus(409, 'perime', MESSAGE_PERSONNE)
    prenom = trouvee['libelle']

    def fonction(avancement, arret):
        try:
            return rapatrier(ctx, disque, qui, prenom, avancement, arret)
        finally:
            with _VERROU:
                _EN_COURS.discard(disque.cle)
            photos_import._remettre(disque.cle)

    with _VERROU:
        if disque.cle in _EN_COURS:
            raise Refus(409, 'occupe', 'La HAKO range déjà les photos de ce disque.')
        _EN_COURS.add(disque.cle)
    # La carte « Copier des photos sur ce disque » (photos_export) se cache pendant le rangement.
    try:
        photos_import.marquer_rangement(disque.cle, demenagement=True)
    except Refus:
        with _VERROU:
            _EN_COURS.discard(disque.cle)
        raise
    try:
        ctx.travaux.lancer(SORTE, TITRE, fonction, debrancher='Ne débranchez pas le disque.')
    except BaseException:
        with _VERROU:
            _EN_COURS.discard(disque.cle)
        photos_import._remettre(disque.cle)
        raise
    return {'message': MESSAGE_COMMENCE}


# Le travail ----------------------------------------------------------------------------------------------

def place_libre(ctx):
    """Octets libres du disque de la HAKO (là où Immich range les photos) ; None s'il ne se mesure pas."""
    try:
        mesure = os.statvfs(ctx.chemins.immich)
    except OSError:
        return None
    return mesure.f_bavail * mesure.f_frsize


def _lire_tout(ouverte, entree):
    """(empreinte SHA-1, lire) d'une photo : lue une fois en mémoire si elle est petite, sinon deux fois
    (empreinte, puis envoi). Les erreurs de l'archive remontent (comptée « illisible » plus haut)."""
    if entree.taille <= EN_MEMOIRE:
        with ouverte.ouvrir(entree) as flux:
            contenu = flux.read(entree.taille + 1)
        if len(contenu) != entree.taille:
            raise envoi_photos._Illisible()
        reste = [contenu]
        return hashlib.sha1(contenu, usedforsecurity=False).hexdigest(), (lambda: reste.pop() if reste else b''), None
    calcul = hashlib.sha1(usedforsecurity=False)
    with ouverte.ouvrir(entree) as flux:
        while morceau := flux.read(envoi_photos.BLOC):
            calcul.update(morceau)
    flux = ouverte.ouvrir(entree)
    return calcul.hexdigest(), (lambda: flux.read(envoi_photos.BLOC)), flux


ERREURS_ARCHIVE = (OSError, zipfile.BadZipFile, zlib.error, EOFError, ValueError, RuntimeError,
                   NotImplementedError, exports_photos.LectureTropLongue, envoi_photos._Illisible)


def _champs(media):
    plus = []
    if media.favori:
        plus.append(('isFavorite', 'true'))
    if media.archive:
        plus.append(('visibility', 'archive'))
    return plus


def _preciser(cle, ident, corps, base):
    """Écrit sur la photo envoyée ce que l'envoi ne porte pas (lieu, favori d'une deuxième copie) ;
    vrai si Immich l'a pris, ou s'il n'y a rien à écrire."""
    if not corps:
        return True
    try:
        code, _ = envoi_photos.appel_cle(cle, 'PATCH', f'/api/assets/{ident}', corps, base=base)
    except Echec:
        return False                # la photo est rangée ; si Immich est coupé, l'envoi suivant le dira
    return code == 200


def _a_ecrire(media, deja=None):
    """Ce que PATCH /api/assets/{id} doit écrire pour cette copie ; deja : ce qu'une copie précédente
    de la même photo, dans ce même export, a déjà donné (dict modifié en place)."""
    deja = {} if deja is None else deja
    corps = {}
    if media.latitude is not None and media.longitude is not None and 'latitude' not in deja:
        corps.update(latitude=media.latitude, longitude=media.longitude)
    if deja.get('envoi') and media.favori and not deja.get('isFavorite'):
        corps['isFavorite'] = True
    deja.update(corps)
    return corps


def _deja_dans_immich(cle, empreinte, base):
    """Identifiant de la photo si Immich l'a déjà chez la personne (bulk-upload-check), sinon None."""
    code, corps = envoi_photos.appel_cle(cle, 'POST', '/api/assets/bulk-upload-check',
                                         {'assets': [{'id': 'a', 'checksum': empreinte}]}, base=base)
    resultats = corps.get('results') if code == 200 and isinstance(corps, dict) else None
    if isinstance(resultats, list) and resultats and isinstance(resultats[0], dict):
        if resultats[0].get('action') == 'reject' and isinstance(resultats[0].get('assetId'), str):
            return resultats[0]['assetId']
    return None


def _proprietaire(album):
    """Le compte à qui est l'album. Immich v4 ne donne plus ownerId : le premier de albumUsers est
    toujours le propriétaire (AlbumResponseSchema, server/src/dtos/album.dto.ts)."""
    if album.get('ownerId'):
        return album['ownerId']
    membres = album.get('albumUsers')
    if isinstance(membres, list) and membres and isinstance(membres[0], dict):
        premier = membres[0]
        if premier.get('role') == 'owner' and isinstance(premier.get('user'), dict):
            return premier['user'].get('id')
    return None


def _albums(ctx, cle, id_compte, voulus, base):
    """Crée ou reprend chaque album de l'export chez la personne et y met ses photos ; rend
    (albums remplis, photos pas ajoutées)."""
    if not voulus:
        return 0, 0
    code, corps = envoi_photos.appel_cle(cle, 'GET', '/api/albums?isOwned=true', base=base)
    existants = {}
    if code == 200 and isinstance(corps, list):
        for album in corps:
            if (isinstance(album, dict) and _proprietaire(album) == id_compte
                    and isinstance(album.get('albumName'), str)):
                existants.setdefault(exports_photos.nfc(album['albumName']), album.get('id'))
    remplis, manquees = 0, 0
    for titre, ids in voulus.items():
        ids = list(dict.fromkeys(ids))
        if not ids:
            continue
        ident = existants.get(titre)
        if not ident:
            code, corps = envoi_photos.appel_cle(cle, 'POST', '/api/albums', {'albumName': titre}, base=base)
            ident = corps.get('id') if code == 201 and isinstance(corps, dict) else None
            if not ident:
                ctx.journal(f'déménageur : album pas créé (code {code})')
                manquees += len(ids)
                continue
            existants[titre] = ident
        for debut in range(0, len(ids), PAQUET_ALBUM):
            paquet = ids[debut:debut + PAQUET_ALBUM]
            code, corps = envoi_photos.appel_cle(cle, 'PUT', f'/api/albums/{ident}/assets', {'ids': paquet},
                                                 base=base)
            if code != 200:
                ctx.journal(f'déménageur : ajout à l’album refusé (code {code})')
                manquees += len(paquet)
            elif isinstance(corps, list):
                manquees += sum(1 for r in corps if isinstance(r, dict) and r.get('success') is False
                                and r.get('error') != 'duplicate')
        remplis += 1
    return remplis, manquees


def envoyer_catalogue(ctx, id_compte, ouvertes, cat, avancement, arret, base=None):
    """Envoie les photos du catalogue, puis remplit les albums ; rend les nombres.

    Interruption entre deux photos si arret() (les albums des photos déjà rangées sont remplis
    avant) ; EchecEnvoi si Immich ne répond plus ou refuse la clé.
    """
    medias = sorted(cat.medias, key=lambda m: (m.source, getattr(m, 'chemin', '')))
    total = len(medias)
    resultat = {'photos': 0, 'videos': 0, 'deja_la': 0, 'refusees': 0, 'illisibles': 0, 'albums': 0,
                'hors_album': 0, 'sans_lieu': 0, 'masquees': 0}
    vues = {}                       # empreinte → (identifiant, ce qui est écrit) : doublons de l'export
    voulus = {titre: [] for titre in cat.albums}
    entrees = {}
    for rang, ouverte in enumerate(ouvertes):
        if ouverte is not None:
            entrees[rang] = {e.chemin: e for e in ouverte.entrees(arret)}

    def rangees():
        return resultat['photos'] + resultat['videos'] + resultat['deja_la']

    place = {'libre': place_libre(ctx), 'depuis': 0}

    def assez_de_place(taille):
        """Vrai si une photo de cette taille tient encore (moins MARGE) ; mesure de nouveau quand
        l'estimation ne suffit plus ou après MESURE_PLACE octets envoyés."""
        if place['libre'] is None:
            return True
        if place['libre'] - place['depuis'] - taille >= MARGE and place['depuis'] < MESURE_PLACE:
            return True
        place['libre'], place['depuis'] = place_libre(ctx), 0
        return place['libre'] is None or place['libre'] - taille >= MARGE

    with ctx.immich_cle(id_compte, list(PERMISSIONS), NOM_CLE) as cle:
        try:
            for fait, media in enumerate(medias):
                if arret():
                    raise Interruption(envoi_photos.ARRET.format(e=ESPACE, fait=envoi_photos.photos_rangees(rangees()),
                                                                 total=nombre(total)))
                avancement(etape=ETAPE, fait=fait, total=total, phrase=envoi_photos.photos_rangees(fait, total))
                ouverte = ouvertes[media.source]
                entree = entrees.get(media.source, {}).get(media.chemin)
                if ouverte is None or entree is None:
                    resultat['illisibles'] += 1
                    continue
                flux = None
                try:
                    empreinte, lire, flux = _lire_tout(ouverte, entree)
                    if empreinte in vues:
                        # Deuxième copie de l'export (album et dossier d'année) : pas renvoyée.
                        sorte, ident = 'copie', vues[empreinte].get('ident')
                    elif not assez_de_place(entree.taille):
                        ident = _deja_dans_immich(cle, empreinte, base)
                        if ident is None:
                            phrase = PLEIN.format(e=ESPACE, fait=envoi_photos.photos_rangees(rangees()),
                                                  total=nombre(total))
                            raise envoi_photos.EchecEnvoi('photos : plus de place', phrase, dict(resultat))
                        sorte = 'deja_la'
                    else:
                        date = envoi_photos.date_iso(media.date if media.date is not None
                                                     else (media.date_fichier or 0))
                        code, corps = envoi_photos.poster(cle, lire, entree.taille, media.nom, empreinte, date,
                                                          base, plus=_champs(media))
                        sorte, ident = envoi_photos.lire_reponse(code, corps)
                except ERREURS_ARCHIVE:
                    resultat['illisibles'] += 1
                    continue
                except envoi_photos.EchecEnvoi:
                    raise
                except Echec as erreur:
                    phrase = envoi_photos.COUPURE.format(fait=envoi_photos.photos_rangees(rangees()),
                                                         total=nombre(total))
                    raise envoi_photos.EchecEnvoi(str(erreur), phrase, dict(resultat)) from erreur
                finally:
                    if flux is not None:
                        with contextlib.suppress(*ERREURS_ARCHIVE):
                            flux.close()
                if sorte == 'cle':
                    phrase = envoi_photos.REFUS_CLE.format(fait=envoi_photos.photos_rangees(rangees()),
                                                           total=nombre(total))
                    raise envoi_photos.EchecEnvoi(f'photos : clé refusée ({code})', phrase, dict(resultat))
                if sorte == 'refusee':
                    resultat['refusees'] += 1
                    continue
                if sorte == 'envoyee':
                    place['depuis'] += entree.taille
                    resultat['videos' if media.video else 'photos'] += 1
                    resultat['masquees'] += 1 if media.archive and exports_photos.APPLE == ouverte.source.sorte else 0
                    ecrit = {'envoi': True, 'isFavorite': media.favori, 'ident': ident}
                    vues[empreinte] = ecrit
                    if not _preciser(cle, ident, _a_ecrire(media, ecrit), base):
                        resultat['sans_lieu'] += 1
                elif sorte == 'copie':
                    # Ce que la deuxième copie seule porte, si la première vient d'être envoyée par ce
                    # rangement (une photo déjà dans la HAKO avant n'est pas retouchée).
                    if ident and vues[empreinte].get('envoi') and \
                            not _preciser(cle, ident, _a_ecrire(media, vues[empreinte]), base):
                        resultat['sans_lieu'] += 1
                else:
                    resultat['deja_la'] += 1
                    vues[empreinte] = {'envoi': False, 'ident': ident}
                if ident:
                    for titre in media.albums:
                        voulus.setdefault(titre, []).append(ident)
            avancement(etape=ETAPE, fait=total, total=total, phrase=envoi_photos.photos_rangees(total, total))
        finally:
            # Arrêt, coupure ou fin : les photos déjà rangées vont dans leurs albums.
            avancement(etape=ETAPE_ALBUMS, phrase='La HAKO range les photos dans leurs albums.')
            try:
                resultat['albums'], resultat['hors_album'] = _albums(ctx, cle, id_compte, voulus, base)
            except Echec as erreur:
                ctx.journal(f'déménageur : albums pas remplis ({erreur})')
                resultat['hors_album'] = sum(len(v) for v in voulus.values())
            if resultat['sans_lieu']:
                ctx.journal(f'déménageur : {resultat["sans_lieu"]} photo(s) sans lieu ni favori (PATCH refusé)')
            # Même après un arrêt ou une coupure : ce qui est rangé est noté.
            if rangees():
                ctx.historique('photos rapatriées de Google ou d’Apple',
                               photos=resultat['photos'] + resultat['videos'], deja_la=resultat['deja_la'],
                               albums=resultat['albums'])
    return resultat


def rapatrier(ctx, disque, id_compte, prenom, avancement, arret, monte=os.path.ismount, base=None):
    """Le travail « demenagement » : lecture seule, catalogue, envoi, albums, éjection."""
    avancement(etape='Lecture', phrase=PHRASE_LECTURE)
    try:
        point = ctx.disques.monter(disque, ecriture=False)
    except ErreurDisque as erreur:
        ctx.journal(f'déménageur : ouverture impossible ({erreur.detail or "disque"})')
        raise Refus(409, 'disque', erreur.message) from None
    ejecte, parti, ouvertes = False, [], []

    def arret_ou_parti():
        if arret():
            return True
        if not photos_import.toujours_la(ctx, disque, point, monte):
            parti.append(True)
            return True
        return False

    def finir():
        exports_photos.fermer(ouvertes)
        ouvertes.clear()
        return photos_import._finir(ctx, disque)

    try:
        if not monte(str(point)):
            raise Refus(409, 'disque', OUVERTURE)
        if photos_import.porte_marque_secours(point):
            raise Refus(409, 'secours', photos_import.MESSAGE_SECOURS)
        trouve = exports_photos.reconnaitre(point, arret_ou_parti)
        if trouve.vide():
            raise Refus(409, 'export', MESSAGE_TGZ if trouve.tgz else MESSAGE_PLUS_D_EXPORT)
        ouvertes.extend(exports_photos.ouvrir(point, trouve.sources))
        illisibles = sum(1 for o in ouvertes if o is None)
        if illisibles:
            ctx.journal(f'déménageur : {illisibles} archive(s) illisible(s)')
        if illisibles == len(ouvertes):
            if not photos_import.toujours_la(ctx, disque, point, monte):
                parti.append(True)
                raise Interruption()
            raise Refus(409, 'export', MESSAGE_ILLISIBLE)
        cat = exports_photos.catalogue(ouvertes, arret_ou_parti)
        if not cat.medias:
            ejecte = finir()
            consigne = photos_import.consigne_disque(ctx, disque, ejecte)
            vide = {'archives_illisibles': illisibles, 'corbeille': cat.corbeille,
                    'verrouillees': cat.verrouillees, 'manquantes': len(trouve.manquantes())}
            phrase = MESSAGE_AUCUNE + _suites(vide) + photos_import.suite_retirer(QUOI, consigne)
            return {'phrase': phrase, 'nombres': {'photos': 0}, 'debrancher': consigne}
        libre = place_libre(ctx)
        if libre is not None and libre < MARGE:
            raise Refus(507, 'place', MESSAGE_PLEINE)
        try:
            resultat = envoyer_catalogue(ctx, id_compte, ouvertes, cat, avancement, arret_ou_parti, base)
        except envoi_photos.EchecEnvoi as erreur:
            ctx.journal(f'déménageur : envoi arrêté ({erreur})')
            ejecte = finir()
            consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
            raise avec_consigne(Refus(503, 'photos', erreur.phrase + photos_import.suite_retirer(QUOI, consigne)),
                                consigne) from None
        except Echec as erreur:
            ctx.journal(f'déménageur : envoi impossible ({erreur})')
            ejecte = finir()
            consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
            raise avec_consigne(Refus(503, 'photos', MESSAGE_SANS_CLE + photos_import.suite_retirer(QUOI, consigne)),
                                consigne) from None
        resultat['archives_illisibles'] = illisibles
        resultat['corbeille'] = cat.corbeille
        resultat['verrouillees'] = cat.verrouillees
        resultat['manquantes'] = len(trouve.manquantes())
        ejecte = finir()
    except Interruption as interruption:
        if not ejecte:
            ejecte = finir()
        texte = str(interruption) or (MESSAGE_PARTI if parti else 'Arrêté à votre demande.')
        if parti:
            texte = photos_import.PLUS_LU.format(quoi=QUOI) + texte
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        raise avec_consigne(Interruption(texte + photos_import.suite_retirer(QUOI, consigne)), consigne) from None
    except Refus as refus:
        if hasattr(refus, 'debrancher'):
            raise
        if not ejecte:
            ejecte = finir()
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        if consigne == DEBRANCHER_NON:
            raise avec_consigne(Refus(refus.statut, refus.code, photos_import.phrase_pas_ferme(refus.message, QUOI),
                                      **refus.plus), consigne) from None
        raise avec_consigne(refus, consigne)
    except Exception as erreur:
        if not ejecte:
            ejecte = finir()
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        if consigne is None:
            raise
        ctx.journal(f'déménageur : rangement pas allé au bout ({type(erreur).__name__})')
        raise avec_consigne(Refus(500, 'rate', PHRASE_RATE + photos_import.suite_retirer(QUOI, consigne)),
                            consigne) from None
    except BaseException:
        if not ejecte:
            finir()
        raise
    consigne = photos_import.consigne_disque(ctx, disque, ejecte)
    nombres = {cle: resultat[cle] for cle in ('photos', 'videos', 'deja_la', 'refusees', 'illisibles', 'albums',
                                              'corbeille')}
    return {'phrase': phrase_fin(resultat, prenom, consigne), 'nombres': nombres, 'debrancher': consigne}
