"""« Gérer ma HAKO » : le cadre photo (PH1, conception § 7.4 ; rubrique « photos »).

Une carte, « Cadre photo » :
  faire    « Faire un cadre photo avec un album » (album de la personne responsable, heures de l'écran
           noir) : lien de partage en lecture seule sur l'album (POST /api/shared-links : allowUpload
           faux, allowDownload faux, showMetadata faux, expiresAt dans un an à 23 h 59, sans mot de
           passe) ; réponse : la fiche avec l'adresse http://hako-photos.local/cadre/#<clé>
           (« &nuit=23-6 » ou « &nuit=non » si les heures ne sont pas celles par défaut) et son QR code ;
  montrer  la même fiche pour un cadre déjà fait (clé relue dans Immich) ;
  prolonger « Prolonger d'un an » : PATCH /api/shared-links/{id} (expiresAt), proposé le dernier mois et
           après la fin ; la clé ne change pas, la tablette n'a rien à refaire ;
  couper   « Couper le cadre » : DELETE /api/shared-links/{id} ; l'album n'est pas touché.
Un lien sans fin, qu'un appareil passé dans la maison garderait à vie, n'est jamais fait. Le dernier
mois, une carte « À faire » (sans nom d'album) le rappelle ; après la fin, le cadre n'affiche plus rien
tant qu'il n'est pas prolongé.
La page du cadre (home/site/cadre/, servie à /cadre/ par le nginx des photos, même origine qu'Immich)
lit la clé après « # » : elle n'est jamais envoyée au nginx, donc jamais dans ses journaux.

Albums proposés : ceux dont la personne responsable est propriétaire (GET /api/albums : en v4.0.1, le
propriétaire est l'entrée de albumUsers au rôle « owner » ; plus de champ ownerId, relevé dans la VM)
— un lien de partage d'album demande le droit de partager cet album (api-immich.md, partie 4).

Lit : l'API d'Immich (session ; clé temporaire du propriétaire du lien quand une autre personne
responsable a ouvert la page), la base d'Immich en lecture (nom de l'album et nombre de photos de
chaque cadre), reglages.json.
Écrit : reglages.json (« photos_cadre.cadres » : liste de {lien, album, proprietaire : identifiants
d'Immich ; nuit : « 22-7 » ou « non » ; fin : date ISO, absente pour un cadre fait avant la fin
d'un an}) ; aucune clé de lien ; journal.json par ctx.historique
(« cadre photo fait », « cadre photo coupé »). Le journal n'a que des mots fixes.

showMetadata faux : avec vrai, Immich rend à tout appareil qui a la clé les noms des fichiers, leur
chemin (où figure l'étiquette tirée du prénom) et exifInfo (lieu GPS, appareil). Le cadre ne montre donc
que la date (localDateTime, gardé dans la réponse réduite d'après briques-photos.md, partie 1.4).

Relevé dans la VM (Immich v4.0.1, 28/12/2026) : GET /api/albums rend id, albumName, assetCount, shared,
albumUsers ([{user: {id, …}, role}]) et pas ownerId. À vérifier dans la VM : que la réponse de
POST /api/search/metadata et de GET /api/shared-links/me avec la clé du cadre ne contient ni
originalFileName, ni originalPath, ni exifInfo, et garde localDateTime. Non vérifié : la page sur une
vieille tablette ou une télé.
"""

import threading
from datetime import timedelta

import photos_invites as outils
from contexte import ESPACE, Echec, Refus
from moteur_copie import nombre
from travaux import instant

NOM = 'photos_cadre'
RUBRIQUE = 'photos'
CARTE = 'photos_cadre'
CLE_CADRES = 'photos_cadre.cadres'
NOM_CLE = 'cadre'
MAX_CADRES = 3
JOURS_CADRE = 365                   # le lien du cadre vaut un an, puis il est prolongé d'un geste
PREVENIR = timedelta(days=30)       # « À faire » et « Prolonger d'un an » le dernier mois
LIEN = '/gerer/#photos'
MAX_ALBUMS = 100
NUIT_DEFAUT = '22-7'
NUITS = (('22-7', 'De 22 h à 7 h (conseillé)'), ('21-7', 'De 21 h à 7 h'), ('23-7', 'De 23 h à 7 h'),
         ('22-6', 'De 22 h à 6 h'), ('20-8', 'De 20 h à 8 h'), ('non', 'Jamais : l’écran reste allumé'))
ADRESSE_CADRE = f'{outils.ADRESSE_PHOTOS}/cadre/'
IDENTIFIANTS = ('lien', 'album', 'proprietaire')
CONFIRMER_COUPER = {'titre': 'Couper ce cadre\u00a0?', 'bouton': 'Couper le cadre',
                    'texte': ('La tablette ou la télé n’affichera plus ces photos. L’album et ses photos '
                              'ne sont pas touchés.')}

MESSAGE_INCONNU = 'La HAKO ne connaît pas cette demande. Mettez la page à jour, puis recommencez.'
MESSAGE_PERIME = ('La page n’était plus à jour. Elle vient de se mettre à jour\u00a0: regardez, puis '
                  'recommencez si besoin.')
MESSAGE_VIDE = f'Cet album est vide{ESPACE}: ajoutez-y des photos dans Mes photos, puis revenez ici.'
MESSAGE_RATE = 'La HAKO n’a pas pu préparer le cadre. Rien n’a été changé. Réessayez dans un instant.'
MESSAGE_RELU = 'La HAKO n’a pas pu retrouver ce cadre. Réessayez dans un instant.'
MESSAGE_COUPE_RATE = 'La HAKO n’a pas pu couper ce cadre. Réessayez dans un instant.'
MESSAGE_PROLONGE_RATE = 'La HAKO n’a pas pu prolonger ce cadre. Réessayez dans un instant.'
MESSAGE_PLEIN = f'Il y a déjà {MAX_CADRES}{ESPACE}cadres. Coupez-en un avant d’en faire un autre.'
TEXTE = ('Une vieille tablette ou la télé montre les photos d’un album, l’une après l’autre. Tout appareil '
         'de la maison qui ouvre l’adresse du cadre pourra voir cet album, sans mot de passe.')
NOTE_FICHE = ('Sur la tablette ou la télé, ouvrez cette adresse dans le navigateur, ou visez ce QR code'
              f'{ESPACE}: une photo toutes les 30 secondes, avec sa date. L’appareil doit être '
              'relié au Wi-Fi de la maison. Pour que l’écran reste allumé, réglez sa mise en veille sur '
              '«\u00a0jamais\u00a0».')

_VERROU = threading.Lock()


# Fonctions pures ---------------------------------------------------------------------------------------

def libelle_nuit(nuit):
    if nuit == 'non':
        return 'Écran toujours allumé.'
    debut, fin = nuit.split('-')
    return f'Écran noir de {debut}{ESPACE}h à {fin}{ESPACE}h.'


def adresse_cadre(cle, nuit):
    """http://hako-photos.local/cadre/#<clé>, avec « &nuit=… » si ce n'est pas l'heure par défaut."""
    return ADRESSE_CADRE + '#' + cle + ('' if nuit == NUIT_DEFAUT else f'&nuit={nuit}')


def lire_cadres(valeur):
    """Cadres relus dans reglages.json ; une entrée abîmée est oubliée."""
    nuits = {n for n, _ in NUITS}
    propres = []
    for cadre in valeur if isinstance(valeur, list) else []:
        if isinstance(cadre, dict) and all(outils.uuid_valide(cadre.get(c)) for c in IDENTIFIANTS):
            propre = {**{c: cadre[c] for c in IDENTIFIANTS},
                      'nuit': cadre.get('nuit') if cadre.get('nuit') in nuits else NUIT_DEFAUT}
            if instant(cadre.get('fin')) is not None:
                propre['fin'] = cadre['fin']
            propres.append(propre)
    return propres


def fin_cadre(maintenant):
    """Fin du lien d'un cadre fait ou prolongé maintenant : dans un an, à 23 h 59."""
    return outils.fin_depot(maintenant, JOURS_CADRE)


def etat_cadre(cadre, maintenant):
    """(état de l'élément, à prolonger) d'après la fin du lien."""
    fin = instant(cadre.get('fin'))
    if fin is None:
        return {'niveau': 'ok', 'phrase': 'Allumé.'}, False
    if fin <= maintenant:
        return {'niveau': 'attention', 'phrase': f'Arrêté depuis le {outils.date_lisible(fin, maintenant)}.'}, True
    phrase = f'Allumé jusqu’au {outils.date_lisible(fin, maintenant)}.'
    if fin - maintenant <= PREVENIR:
        return {'niveau': 'attention', 'phrase': phrase}, True
    return {'niveau': 'ok', 'phrase': phrase}, False


def albums_proposes(corps, proprietaire):
    """Réponse de GET /api/albums → [(id, nom, photos)] des albums de ce compte, par nom ; 100 au plus."""
    albums = []
    for album in corps if isinstance(corps, list) else []:
        if not isinstance(album, dict) or proprietaire_album(album) != proprietaire \
                or not outils.uuid_valide(album.get('id')):
            continue
        nom = album.get('albumName') if isinstance(album.get('albumName'), str) and album['albumName'] else \
            'Album sans nom'
        photos = album.get('assetCount') if isinstance(album.get('assetCount'), int) else 0
        albums.append((album['id'], nom, photos))
    albums.sort(key=lambda a: (a[1].casefold(), a[0]))
    return albums[:MAX_ALBUMS]


def proprietaire_album(album):
    """Identifiant du propriétaire d'un album de GET /api/albums (v4 : albumUsers, rôle « owner »)."""
    for entree in album.get('albumUsers') if isinstance(album.get('albumUsers'), list) else ():
        if isinstance(entree, dict) and entree.get('role') == 'owner' \
                and isinstance(entree.get('user'), dict):
            return entree['user'].get('id')
    return album.get('ownerId')     # forme d'avant la v4, si elle revenait


def libelle_album(nom, photos):
    return f'{nom} ({nombre(photos)}{ESPACE}photo{"s" if photos > 1 else ""})'


# Carte -------------------------------------------------------------------------------------------------

def cadres(ctx):
    return lire_cadres(ctx.reglages.lire(CLE_CADRES, []))


def _garder(ctx, garder):
    with _VERROU:
        avant = cadres(ctx)
        apres = [c for c in avant if garder(c)]
        if len(apres) != len(avant):
            ctx.reglages.ecrire(CLE_CADRES, apres)


def _albums(ctx):
    _, corps = outils.appel_session(ctx, 'GET', '/api/albums', quoi='liste des albums')
    return albums_proposes(corps, ctx.responsable['id'])


def cartes(ctx):
    if ctx.immich is None:
        return []
    liste = cadres(ctx)
    infos = outils.infos_liens(ctx, liste)
    if infos is not None:
        # Lien ou album effacé dans Mes photos. Seuls les cadres demandés à la base sont jugés : un cadre
        # fait pendant la requête (autre fil) est gardé, sinon son lien resterait ouvert sans « Couper ».
        vus = {c['lien'] for c in liste}
        _garder(ctx, lambda c: c['lien'] in infos or c['lien'] not in vus)
        liste = [c for c in liste if c['lien'] in infos]
    elements = []
    maintenant = ctx.maintenant()
    for cadre in liste:
        nom, photos = (infos or {}).get(cadre['lien'], ('Cadre photo', None))
        texte = libelle_nuit(cadre['nuit'])
        if photos is not None:
            texte += ' ' + outils.phrase_photos(photos)
        etat, prolonger = etat_cadre(cadre, maintenant)
        gestes = [{'id': 'prolonger', 'libelle': 'Prolonger d’un an', 'style': 'principal',
                   'confirmer': None, 'champs': []}] if prolonger else []
        elements.append({'id': cadre['lien'], 'titre': nom, 'texte': texte, 'etat': etat,
                         'actions': gestes + [{'id': 'montrer', 'libelle': 'Montrer l’adresse du cadre',
                                      'style': 'normal', 'confirmer': None, 'champs': []},
                                     {'id': 'couper', 'libelle': 'Couper le cadre', 'style': 'danger',
                                      'champs': [], 'confirmer': CONFIRMER_COUPER,
                                      'annulable': f'Coupure du cadre «\u00a0{nom}\u00a0»'}]})
    texte = TEXTE
    actions = []
    albums = _albums(ctx)
    if not albums:
        texte += ' Créez d’abord un album dans Mes photos, puis revenez ici.'
    elif len(liste) < MAX_CADRES:
        actions.append({'id': 'faire', 'libelle': 'Faire un cadre photo avec un album', 'style': 'principal',
                        'confirmer': None, 'champs': [
                            {'id': 'album', 'libelle': 'Album', 'type': 'choix',
                             'options': [{'valeur': i, 'libelle': libelle_album(n, p)}
                                         for i, n, p in albums]},
                            {'id': 'nuit', 'libelle': 'Écran noir la nuit', 'type': 'choix',
                             'aide': 'Vous pourrez aussi changer ces heures dans l’adresse du cadre.',
                             'options': [{'valeur': n, 'libelle': libelle} for n, libelle in NUITS]}]})
    else:
        texte += ' ' + MESSAGE_PLEIN
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 40, 'titre': 'Cadre photo', 'texte': texte,
             'etat': None, 'lignes': [], 'choix': [], 'actions': actions, 'elements': elements}]


def fiche(ctx, nom, cle, nuit, lancer=None):
    adresse = adresse_cadre(cle, nuit)
    resultat = {'titre': 'Cadre photo', 'note': NOTE_FICHE, 'adresse': adresse,
                'lignes': [{'libelle': 'Album', 'valeur': nom},
                           {'libelle': 'La nuit', 'valeur': libelle_nuit(nuit)},
                           {'libelle': 'Adresse', 'valeur': adresse}]}
    qr = outils.code_qr(ctx, adresse, lancer)
    if qr:
        resultat['qr'] = qr
    return resultat


# Les gestes --------------------------------------------------------------------------------------------

def agir(ctx, carte, action, element, champs, appel=None, lancer=None):
    if carte != CARTE or ctx.immich is None:
        raise Refus(404, 'inconnu', MESSAGE_INCONNU)
    if element is None and action == 'faire':
        return _faire(ctx, champs or {}, lancer)
    entree = next((c for c in cadres(ctx) if c['lien'] == element), None)
    if entree is None:
        raise Refus(409, 'perime', MESSAGE_PERIME)
    if action == 'montrer':
        try:
            cle = outils.lire_cle_lien(ctx, entree, NOM_CLE, appel)
            infos = outils.infos_liens(ctx, [entree]) or {}
        except Echec as erreur:
            ctx.journal(f'photos : cadre illisible ({erreur})')
            raise Refus(500, 'photos', MESSAGE_RELU) from None
        nom = infos.get(entree['lien'], ('Cadre photo',))[0]
        return {'message': 'Voici l’adresse du cadre.', 'fiche': fiche(ctx, nom, cle, entree['nuit'], lancer)}
    if action == 'prolonger':
        return _prolonger(ctx, entree, appel)
    if action == 'couper':
        try:
            outils.effacer_lien(ctx, entree, NOM_CLE, appel)
        except Echec as erreur:
            ctx.journal(f'photos : cadre pas coupé ({erreur})')
            raise Refus(500, 'photos', MESSAGE_COUPE_RATE) from None
        _garder(ctx, lambda c: c['lien'] != entree['lien'])
        ctx.historique('cadre photo coupé')
        ctx.journal('photos : cadre photo coupé')
        return {'message': f'C’est fait{ESPACE}: le cadre est coupé. L’album n’a pas été touché.'}
    raise Refus(404, 'inconnu', MESSAGE_INCONNU)


def _faire(ctx, champs, lancer):
    nuit = champs.get('nuit', '')
    if nuit not in {n for n, _ in NUITS}:
        raise Refus(400, 'choix', 'Choisissez les heures de l’écran noir.')
    try:
        albums = {i: (n, p) for i, n, p in _albums(ctx)}
    except Echec as erreur:
        ctx.journal(f'photos : cadre pas fait ({erreur})')
        raise Refus(500, 'photos', MESSAGE_RATE) from None
    album = champs.get('album', '')
    if album not in albums:
        raise Refus(409, 'perime', MESSAGE_PERIME)
    nom, photos = albums[album]
    if photos == 0:
        raise Refus(409, 'vide', MESSAGE_VIDE)
    with _VERROU:
        if len(cadres(ctx)) >= MAX_CADRES:
            raise Refus(409, 'plein', MESSAGE_PLEIN)
        fin = fin_cadre(ctx.maintenant())
        try:
            _, lien = outils.appel_session(ctx, 'POST', '/api/shared-links', {
                'type': 'ALBUM', 'albumId': album, 'allowUpload': False, 'allowDownload': False,
                'showMetadata': False, 'description': 'Cadre photo', 'expiresAt': outils.date_immich(fin)},
                attendus=(201,), quoi='création du lien')
            cle = lien.get('key') if isinstance(lien, dict) else None
            id_lien = lien.get('id') if isinstance(lien, dict) else None
            if not outils.cle_valide(cle) or not outils.uuid_valide(id_lien):
                raise Echec('photos : lien de partage hors format')
        except Echec as erreur:
            ctx.journal(f'photos : cadre pas fait ({erreur})')
            raise Refus(500, 'photos', MESSAGE_RATE) from None
        ctx.reglages.ecrire(CLE_CADRES, cadres(ctx) + [{'lien': id_lien, 'album': album,
                                                        'proprietaire': ctx.responsable['id'], 'nuit': nuit,
                                                        'fin': fin.isoformat(timespec='seconds')}])
    ctx.historique('cadre photo fait')
    ctx.journal('photos : cadre photo fait')
    return {'message': ('Le cadre est prêt. Ouvrez l’adresse de la fiche sur la tablette ou la télé, '
                        'ou visez le QR code.'),
            'fiche': fiche(ctx, nom, cle, nuit, lancer)}


def _prolonger(ctx, entree, appel=None):
    fin = fin_cadre(ctx.maintenant())
    try:
        outils.appel_proprietaire(ctx, entree['proprietaire'], ['sharedLink.update'], NOM_CLE, 'PATCH',
                                  f'/api/shared-links/{entree["lien"]}', {'expiresAt': outils.date_immich(fin)},
                                  quoi='prolongation du lien', appel=appel)
    except Echec as erreur:
        ctx.journal(f'photos : cadre pas prolongé ({erreur})')
        raise Refus(500, 'photos', MESSAGE_PROLONGE_RATE) from None
    with _VERROU:
        ctx.reglages.ecrire(CLE_CADRES, [{**c, 'fin': fin.isoformat(timespec='seconds')}
                                         if c['lien'] == entree['lien'] else c for c in cadres(ctx)])
    ctx.historique('cadre photo prolongé')
    ctx.journal('photos : cadre photo prolongé')
    return {'message': (f'C’est fait{ESPACE}: le cadre reste allumé jusqu’au '
                        f'{outils.date_lisible(fin, ctx.maintenant())}. La tablette n’a rien à refaire.')}


def a_faire(ctx):
    """Un cadre dont le lien finit dans le mois, ou a fini : sans nom d'album (page sans mot de passe)."""
    maintenant = ctx.maintenant()
    etats = [etat_cadre(c, maintenant) for c in cadres(ctx)]
    if not any(prolonger for _, prolonger in etats):
        return []
    fini = any(etat['phrase'].startswith('Arrêté') for etat, _ in etats)
    titre = 'Un cadre photo n’affiche plus rien.' if fini else 'Un cadre photo s’arrête bientôt.'
    return [{'id': 'cadre-a-prolonger', 'niveau': 'attention', 'titre': titre,
             'texte': f'Dans Photos, Cadre photo, appuyez sur «{ESPACE}Prolonger d’un an{ESPACE}».', 'lien': LIEN}]
