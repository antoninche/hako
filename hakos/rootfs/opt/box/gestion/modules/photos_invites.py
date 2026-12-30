"""« Gérer ma HAKO » : les invités déposent leurs photos (PH3, conception § 7.4 ; rubrique « photos »).

Une carte, « Les invités déposent leurs photos » :
  ouvrir   « Ouvrir un dépôt pour une fête » (nom de la fête, durée de 1 à 7 jours) : un album neuf
           de la personne responsable (POST /api/albums, par la session), puis un lien de partage
           sur cet album (POST /api/shared-links : allowUpload vrai, allowDownload faux, showMetadata
           faux, expiresAt le dernier jour à 23 h 59) ; si le lien n'a pas pu être créé, l'album
           (vide) est effacé. Réponse : la fiche à imprimer « Déposez vos photos de la fête », avec
           l'adresse http://hako-photos.local/share/<clé> et son QR code ;
  qr       pour un dépôt ouvert : la même fiche (la clé est relue dans Immich, GET
           /api/shared-links/{id}) ;
  fermer   « Fermer ce dépôt » : DELETE /api/shared-links/{id} ; l'album et ses photos restent.
À la date de fin, Immich refuse lui-même la clé (api-immich.md, partie 4) ; la veille retire
ensuite le lien et sort le dépôt de la liste. Un lien effacé dans Mes photos sort aussi de la liste.

Le lien appartient au compte qui l'a créé (seul ce compte peut le lire ou l'effacer, api-immich.md
partie 4) : hors session, ou si une autre personne responsable a ouvert « Gérer ma HAKO », la HAKO
agit avec une clé d'API temporaire de ce compte (ctx.immich_cle) et envoi_photos.appel_cle.

Ce module donne aussi à photos_cadre et à photos_famille leurs petits outils communs : appel par la
session ou par la clé du propriétaire, QR code (lire_qr_ascii, code_qr), dates en français.

QR code : « qrencode -t ASCII -m 4 -l M -o - », l'adresse sur l'entrée standard (jamais sur la ligne
de commande, où d'autres programmes la verraient) ; chaque point s'écrit « ## » (noir) ou deux
espaces (blanc), marge de 4 points comprise (qrenc.c, writeASCII et writeASCII_margin, lus dans le
code source de libqrencode, branche master). Sans qrencode, la fiche est donnée sans QR code.

Lit : l'API d'Immich (session ou clé temporaire), la base d'Immich en lecture (nom de l'album et nombre
de photos de chaque dépôt, tables shared_link, album, album_asset), reglages.json.
Écrit : reglages.json (« photos_invites.depots » : liste de {lien, album, proprietaire : identifiants
d'Immich ; fin : date ISO}) ; aucune clé de lien, aucun nom de fête ; journal.json par ctx.historique
(« dépôt des invités ouvert », « dépôt des invités fermé »). Le journal n'a que des mots fixes.

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : réponses exactes d'Immich v4.0.1 (lues dans
son code et sa spécification, pas relevées) ; permissions « sharedLink.read » et « sharedLink.delete »
d'une clé d'API pour GET et DELETE /api/shared-links/{id} ; code rendu par DELETE (200 ou 204, les deux
acceptés) et par un lien déjà effacé (400 ou 404, pris comme « déjà fermé ») ; colonnes de la requête
SQL (lues dans les tables de la v4.0.1) ; sortie réelle de qrencode sur la box (paquet Debian, version
non relevée) ; la date de fin calculée avec le décalage horaire du moment (un changement d'heure
pendant le dépôt le décale d'une heure) ; ce que voient les invités (briques-photos.md, partie 4).
"""

import re
import subprocess
import threading
import uuid
from datetime import UTC, datetime, time, timedelta

from contexte import ESPACE, Echec, Refus
from moteur_copie import MOIS, nombre
from travaux import instant

NOM = 'photos_invites'
RUBRIQUE = 'photos'
CARTE = 'photos_invites'
CLE_DEPOTS = 'photos_invites.depots'
NOM_CLE = 'invites'
MAX_DEPOTS = 5
DUREES = range(1, 8)                       # jours
LONGUEUR_NOM = 60
ADRESSE_PHOTOS = 'http://hako-photos.local'
QRENCODE = '/usr/bin/qrencode'
QR_MIN, QR_MAX = 21, 177                    # comme gestion.qr_valide, marge comprise
CLE_LIEN = re.compile(r'[A-Za-z0-9_-]{20,200}')   # base64url (50 octets d'après le code d'Immich)
IDENTIFIANTS = ('lien', 'album', 'proprietaire')
AIDE_NOM = 'Ce sera aussi le nom de l’album, par exemple «\u00a0Anniversaire de Léa\u00a0».'
CONTROLE = re.compile(r'[\x00-\x1f\x7f]')
JOURS = ('lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche')
SQL_LIENS = ('SELECT sl.id, a."albumName", (SELECT count(*) FROM album_asset aa WHERE aa."albumId" = a.id) '
             'FROM shared_link sl JOIN album a ON a.id = sl."albumId" AND a."deletedAt" IS NULL '
             "WHERE sl.id = ANY(string_to_array(:'liens', ',')::uuid[]);")

MESSAGE_INCONNU = 'La HAKO ne connaît pas cette demande.'
MESSAGE_NOM = 'Écrivez le nom de la fête, par exemple «\u00a0Anniversaire de Léa\u00a0».'
MESSAGE_NOM_LONG = f'Ce nom est trop long{ESPACE}: {LONGUEUR_NOM}{ESPACE}caractères au plus.'
MESSAGE_PLEIN = f'Il y a déjà {MAX_DEPOTS}{ESPACE}dépôts ouverts. Fermez-en un avant d’en ouvrir un autre.'
MESSAGE_RATE = 'La HAKO n’a pas pu créer le QR code. Rien n’a été changé. Réessayez dans un instant.'
MESSAGE_RESTE = (f'La HAKO n’a pas pu créer le QR code. Un album vide est resté dans Mes photos{ESPACE}: '
                 'vous pouvez l’effacer. Réessayez dans un instant.')
MESSAGE_RELU = 'La HAKO n’a pas pu retrouver ce dépôt. Réessayez dans un instant.'
TEXTE = (f'Pour une fête à la maison{ESPACE}: les invités visent un QR code et ajoutent leurs photos à un '
         f'album, sans compte. Ils doivent être reliés au Wi-Fi de la maison{ESPACE}: le Wi-Fi '
         '«\u00a0invités\u00a0» de votre box internet ne convient pas.')
NOTE_FICHE = ('Visez ce QR code avec l’appareil photo de votre téléphone, puis ajoutez vos photos. Votre '
              f'téléphone doit être relié au Wi-Fi de la maison{ESPACE}: le Wi-Fi «\u00a0invités\u00a0» ne '
              'convient pas.')

_VERROU = threading.Lock()   # lecture puis écriture de la liste des dépôts : page, veille


# Petits outils, aussi pour photos_cadre et photos_famille (fonctions pures) ----------------------------

def uuid_valide(texte):
    try:
        return isinstance(texte, str) and str(uuid.UUID(texte)) == texte.lower()
    except ValueError:
        return False


def cle_valide(cle):
    return isinstance(cle, str) and CLE_LIEN.fullmatch(cle) is not None


def date_lisible(quand, maintenant):
    """« samedi 3 janvier », « jeudi 1er avril 2027 » (l'année si ce n'est pas celle de maintenant)."""
    quand = quand.astimezone(maintenant.tzinfo)
    texte = f'{JOURS[quand.weekday()]} {"1er" if quand.day == 1 else quand.day} {MOIS[quand.month - 1]}'
    return texte if quand.year == maintenant.year else f'{texte} {quand.year}'


def fin_depot(maintenant, jours):
    """Fin d'un dépôt de « jours » jours : ce jour-là à 23 h 59, heure de la box (décalage du moment)."""
    jour = (maintenant + timedelta(days=jours)).date()
    return datetime.combine(jour, time(23, 59), tzinfo=maintenant.tzinfo)


def date_immich(quand):
    """Date pour expiresAt : ISO 8601 en temps universel, « 2026-12-29T22:59:00.000Z »."""
    return quand.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z')


def libelle_duree(jours, maintenant):
    if jours == 1:
        return 'Jusqu’à demain soir'
    return f'{jours}{ESPACE}jours, jusqu’au {date_lisible(fin_depot(maintenant, jours), maintenant)} au soir'


def nom_fete(brut):
    """Nom de la fête nettoyé (espaces, caractères de contrôle) ; Refus s'il est vide ou trop long."""
    nom = ' '.join(CONTROLE.sub(' ', brut if isinstance(brut, str) else '').split())
    if not nom:
        raise Refus(400, 'nom', MESSAGE_NOM)
    if len(nom) > LONGUEUR_NOM:
        raise Refus(400, 'nom', MESSAGE_NOM_LONG)
    return nom


def lire_qr_ascii(sortie):
    """Sortie de « qrencode -t ASCII » → lignes de 0 et de 1 (1 = point noir), marge comprise.

    Chaque point tient deux caractères : « ## » noir, deux espaces blanc. Les lignes de la marge sont
    faites d'espaces ; une ligne plus courte (espaces de fin retirés en route) est complétée jusqu'au
    carré. Lève ValueError si ce n'est pas un carré de 21 à 177 points fait de ces deux paires seulement.
    """
    lignes = sortie.split('\n') if isinstance(sortie, str) else []
    if lignes and lignes[-1] == '':
        lignes.pop()            # après le dernier retour à la ligne
    if not lignes:
        raise ValueError('QR code vide')
    # Un carré : autant de points par ligne que de lignes, même si les espaces de fin ont été retirés.
    largeur = max(2 * len(lignes), *(len(ligne) for ligne in lignes))
    if largeur % 2:
        largeur += 1
    rendu = []
    for brute in lignes:
        ligne = brute.ljust(largeur)
        points = []
        for rang in range(0, largeur, 2):
            paire = ligne[rang:rang + 2]
            if paire == '##':
                points.append('1')
            elif paire == '  ':
                points.append('0')
            else:
                raise ValueError('QR code illisible')
        rendu.append(''.join(points))
    if len(rendu) != len(rendu[0]) or not QR_MIN <= len(rendu) <= QR_MAX or '1' not in ''.join(rendu):
        raise ValueError('QR code hors format')
    return rendu


def lire_liens(lignes):
    """Lignes de SQL_LIENS → {id du lien : (nom de l'album, nombre de photos)} ; lignes abîmées oubliées."""
    liens = {}
    for ligne in lignes:
        if len(ligne) == 3 and uuid_valide(ligne[0]) and ligne[2].isdigit():
            liens[ligne[0]] = (ligne[1] or 'Album sans nom', int(ligne[2]))
    return liens


def phrase_photos(photos):
    if photos == 0:
        return 'Aucune photo dans l’album pour l’instant.'
    return f'{nombre(photos)}{ESPACE}photo{"s" if photos > 1 else ""} dans l’album.'


# Appels à Immich ---------------------------------------------------------------------------------------

def appel_session(ctx, methode, chemin, corps=None, attendus=(200,), quoi='appel'):
    """Appel d'Immich avec la session ; Echec (message sûr pour le journal) si la réponse surprend."""
    code, reponse = ctx.immich.appel(methode, chemin, corps)
    if code not in attendus:
        raise Echec(f'photos : {quoi} refusé ({code})')
    return code, reponse


def appel_cle(cle, methode, chemin, corps=None):
    """envoi_photos.appel_cle : (code, données) avec l'en-tête x-api-key."""
    # Importé au premier appel : envoi_photos est écrit à part (pièce « photos_disques »), et ce module
    # se charge et s'essaie sans lui (les essais donnent leur propre appel).
    import envoi_photos  # noqa: PLC0415
    return envoi_photos.appel_cle(cle, methode, chemin, corps)


def appel_proprietaire(ctx, proprietaire, permissions, nom_cle, methode, chemin, corps=None, attendus=(200,),
                       quoi='appel', appel=None):
    """Appel au nom du compte qui a l'album ou le lien : sa session si c'est elle, sinon sa clé temporaire."""
    if ctx.immich is not None and ctx.responsable and ctx.responsable['id'] == proprietaire:
        return appel_session(ctx, methode, chemin, corps, attendus, quoi)
    with ctx.immich_cle(proprietaire, permissions, nom_cle) as cle:
        code, reponse = (appel or appel_cle)(cle, methode, chemin, corps)
    if code not in attendus:
        raise Echec(f'photos : {quoi} refusé ({code})')
    return code, reponse


def code_qr(ctx, adresse, lancer=None):
    """QR code de l'adresse (lignes de 0 et de 1), ou None si qrencode n'a pas pu le faire (journal)."""
    lancer = lancer or subprocess.run
    try:
        resultat = lancer([QRENCODE, '-t', 'ASCII', '-m', '4', '-l', 'M', '-o', '-'], input=adresse,
                          capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as erreur:
        ctx.journal(f'photos : QR code impossible ({type(erreur).__name__})')
        return None
    if resultat.returncode != 0:
        ctx.journal(f'photos : QR code impossible (code {resultat.returncode})')
        return None
    try:
        return lire_qr_ascii(resultat.stdout)
    except ValueError:
        ctx.journal('photos : QR code illisible')
        return None


def adresse_partage(cle):
    return f'{ADRESSE_PHOTOS}/share/{cle}'


def lire_cle_lien(ctx, entree, nom_cle, appel=None):
    """La clé d'un lien, relue dans Immich (elle n'est jamais gardée sur le disque de la HAKO)."""
    _, lien = appel_proprietaire(ctx, entree['proprietaire'], ['sharedLink.read'], nom_cle, 'GET',
                                 f'/api/shared-links/{entree["lien"]}', quoi='lecture du lien', appel=appel)
    cle = lien.get('key') if isinstance(lien, dict) else None
    if not cle_valide(cle):
        raise Echec('photos : clé du lien hors format')
    return cle


def effacer_lien(ctx, entree, nom_cle, appel=None):
    """DELETE /api/shared-links/{id} ; un lien déjà effacé compte comme fermé."""
    appel_proprietaire(ctx, entree['proprietaire'], ['sharedLink.delete'], nom_cle, 'DELETE',
                       f'/api/shared-links/{entree["lien"]}', attendus=(200, 204, 400, 404),
                       quoi='fermeture du lien', appel=appel)


# Les dépôts gardés dans reglages.json ------------------------------------------------------------------

def lire_depots(valeur):
    """Dépôts relus dans reglages.json ; une entrée abîmée est oubliée."""
    propres = []
    for depot in valeur if isinstance(valeur, list) else []:
        if isinstance(depot, dict) and all(uuid_valide(depot.get(c)) for c in IDENTIFIANTS) \
                and instant(depot.get('fin')) is not None:
            propres.append({c: depot[c] for c in ('lien', 'album', 'proprietaire', 'fin')})
    return propres


def depots(ctx):
    return lire_depots(ctx.reglages.lire(CLE_DEPOTS, []))


def _garder(ctx, garder):
    """Ne garde que les dépôts pour lesquels garder(dépôt) est vrai (sous le verrou)."""
    with _VERROU:
        avant = depots(ctx)
        apres = [d for d in avant if garder(d)]
        if len(apres) != len(avant):
            ctx.reglages.ecrire(CLE_DEPOTS, apres)
        return len(avant) - len(apres)


def infos_liens(ctx, entrees):
    """{id du lien : (nom de l'album, photos)} par la base ; None si elle ne répond pas."""
    if not entrees:
        return {}
    try:
        return lire_liens(ctx.immich_sql(SQL_LIENS, liens=','.join(e['lien'] for e in entrees)))
    except Echec as erreur:
        ctx.journal(f'photos : liens de partage illisibles ({erreur})')
        return None


# Carte -------------------------------------------------------------------------------------------------

def cartes(ctx):
    if ctx.immich is None:
        return []
    maintenant = ctx.maintenant()
    liste = depots(ctx)
    infos = infos_liens(ctx, liste)
    if infos is not None:
        # Lien effacé dans Mes photos (ou album effacé) : le dépôt n'existe plus. Seuls les dépôts demandés
        # à la base sont jugés : un dépôt ouvert pendant la requête (autre fil) est gardé.
        vus = {d['lien'] for d in liste}
        _garder(ctx, lambda d: d['lien'] in infos or d['lien'] not in vus)
        liste = [d for d in liste if d['lien'] in infos]
    elements = []
    ouverts = 0
    for depot in liste:
        nom, photos = (infos or {}).get(depot['lien'], ('Dépôt des invités', None))
        fin = instant(depot['fin'])
        texte = phrase_photos(photos) if photos is not None else ''
        if fin > maintenant:
            ouverts += 1
            etat = {'niveau': 'ok', 'phrase': f'Ouvert jusqu’au {date_lisible(fin, maintenant)} au soir.'}
            actions = [{'id': 'qr', 'libelle': 'Montrer le QR code', 'style': 'principal', 'confirmer': None,
                        'champs': []}]
        else:
            etat = {'niveau': 'attente', 'phrase': 'Fermé. Les photos déposées restent dans l’album.'}
            actions = []
        actions.append({'id': 'fermer', 'libelle': 'Fermer ce dépôt', 'style': 'danger', 'champs': [],
                        'annulable': f'Fermeture du dépôt «\u00a0{nom}\u00a0»',
                        'confirmer': {'titre': 'Fermer ce dépôt\u00a0?',
                                      'texte': ('Les invités ne pourront plus ajouter de photos. Celles '
                                                'déjà déposées restent dans l’album.'),
                                      'bouton': 'Fermer le dépôt'}})
        elements.append({'id': depot['lien'], 'titre': nom, 'texte': texte, 'etat': etat, 'actions': actions})
    actions = []
    if len(liste) < MAX_DEPOTS:
        actions.append({'id': 'ouvrir', 'libelle': 'Ouvrir un dépôt pour une fête', 'style': 'principal',
                        'confirmer': None, 'champs': [
                            {'id': 'nom', 'libelle': 'Nom de la fête', 'type': 'texte',
                             'aide': AIDE_NOM},
                            {'id': 'duree', 'libelle': 'Les invités peuvent déposer', 'type': 'choix',
                             'options': [{'valeur': str(j), 'libelle': libelle_duree(j, maintenant)}
                                         for j in DUREES]}]})
    etat = None
    if ouverts:
        etat = {'niveau': 'ok', 'phrase': f'{ouverts}{ESPACE}dépôt{"s" if ouverts > 1 else ""} ouvert'
                                          f'{"s" if ouverts > 1 else ""}.'}
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 30, 'titre': 'Les invités déposent leurs photos',
             'texte': TEXTE, 'etat': etat, 'lignes': [], 'choix': [], 'actions': actions,
             'elements': elements}]


def fiche(ctx, nom, fin, cle, maintenant, lancer=None):
    adresse = adresse_partage(cle)
    resultat = {'titre': 'Déposez vos photos de la fête',
                'lignes': [{'libelle': 'Fête', 'valeur': nom},
                           {'libelle': 'Jusqu’au', 'valeur': f'{date_lisible(fin, maintenant)} au soir'},
                           {'libelle': 'Adresse', 'valeur': adresse}],
                'note': NOTE_FICHE, 'adresse': adresse}
    qr = code_qr(ctx, adresse, lancer)
    if qr:
        resultat['qr'] = qr
    return resultat


# Les gestes --------------------------------------------------------------------------------------------

def agir(ctx, carte, action, element, champs, appel=None, lancer=None):
    if carte != CARTE or ctx.immich is None:
        raise Refus(404, 'inconnu', MESSAGE_INCONNU)
    if element is None and action == 'ouvrir':
        return _ouvrir(ctx, champs or {}, lancer)
    entree = next((d for d in depots(ctx) if d['lien'] == element), None)
    if entree is None:
        raise Refus(409, 'perime', 'La page n’était plus à jour. Elle vient de se mettre à jour\u00a0: '
                                   'regardez, puis recommencez si besoin.')
    if action == 'qr':
        return _montrer(ctx, entree, appel, lancer)
    if action == 'fermer':
        return _fermer(ctx, entree, appel)
    raise Refus(404, 'inconnu', MESSAGE_INCONNU)


def _ouvrir(ctx, champs, lancer):
    nom = nom_fete(champs.get('nom', ''))
    duree = champs.get('duree', '')
    if not duree.isdigit() or int(duree) not in DUREES:
        raise Refus(400, 'choix', 'Choisissez combien de temps les invités peuvent déposer leurs photos.')
    maintenant = ctx.maintenant()
    fin = fin_depot(maintenant, int(duree))
    with _VERROU:
        if len(depots(ctx)) >= MAX_DEPOTS:
            raise Refus(409, 'plein', MESSAGE_PLEIN)
        try:
            _, album = appel_session(ctx, 'POST', '/api/albums', {'albumName': nom}, attendus=(201,),
                                     quoi='création de l’album')
        except Echec as erreur:
            ctx.journal(f'photos : dépôt des invités pas ouvert ({erreur})')
            raise Refus(500, 'photos', MESSAGE_RATE) from None
        id_album = album.get('id') if isinstance(album, dict) else None
        if not uuid_valide(id_album):
            ctx.journal('photos : dépôt des invités pas ouvert (album sans identifiant)')
            raise Refus(500, 'photos', MESSAGE_RESTE)
        try:
            _, lien = appel_session(ctx, 'POST', '/api/shared-links', {
                'type': 'ALBUM', 'albumId': id_album, 'allowUpload': True, 'allowDownload': False,
                'showMetadata': False, 'expiresAt': date_immich(fin)}, attendus=(201,),
                quoi='création du lien')
            cle = lien.get('key') if isinstance(lien, dict) else None
            id_lien = lien.get('id') if isinstance(lien, dict) else None
            if not cle_valide(cle) or not uuid_valide(id_lien):
                raise Echec('photos : lien de partage hors format')
        except Echec as erreur:
            ctx.journal(f'photos : dépôt des invités pas ouvert ({erreur})')
            try:
                appel_session(ctx, 'DELETE', f'/api/albums/{id_album}', attendus=(200, 204),
                              quoi='retrait de l’album vide')
            except Echec as autre:
                ctx.journal(f'photos : album vide resté ({autre})')
                raise Refus(500, 'photos', MESSAGE_RESTE) from None
            raise Refus(500, 'photos', MESSAGE_RATE) from None
        ctx.reglages.ecrire(CLE_DEPOTS, depots(ctx) + [{
            'lien': id_lien, 'album': id_album, 'proprietaire': ctx.responsable['id'],
            'fin': fin.isoformat(timespec='seconds')}])
    ctx.historique('dépôt des invités ouvert', jours=int(duree))
    ctx.journal(f'photos : dépôt des invités ouvert ({duree} jours)')
    return {'message': (f'Le QR code est prêt. Il marche jusqu’au {date_lisible(fin, maintenant)} au soir. '
                        'Imprimez la fiche, ou montrez-la sur un écran.'),
            'fiche': fiche(ctx, nom, fin, cle, maintenant, lancer)}


def _montrer(ctx, entree, appel, lancer):
    maintenant = ctx.maintenant()
    fin = instant(entree['fin'])
    if fin <= maintenant:
        raise Refus(409, 'ferme', 'Ce dépôt est fermé. Ouvrez-en un autre pour une nouvelle fête.')
    try:
        cle = lire_cle_lien(ctx, entree, NOM_CLE, appel)
        infos = infos_liens(ctx, [entree]) or {}
    except Echec as erreur:
        ctx.journal(f'photos : dépôt des invités illisible ({erreur})')
        raise Refus(500, 'photos', MESSAGE_RELU) from None
    nom = infos.get(entree['lien'], ('Fête',))[0]
    return {'message': 'Voici le QR code du dépôt.', 'fiche': fiche(ctx, nom, fin, cle, maintenant, lancer)}


def _fermer(ctx, entree, appel):
    try:
        effacer_lien(ctx, entree, NOM_CLE, appel)
    except Echec as erreur:
        ctx.journal(f'photos : dépôt des invités pas fermé ({erreur})')
        raise Refus(500, 'photos', 'La HAKO n’a pas pu fermer ce dépôt. Réessayez dans un instant.') from None
    _garder(ctx, lambda d: d['lien'] != entree['lien'])
    ctx.historique('dépôt des invités fermé')
    ctx.journal('photos : dépôt des invités fermé')
    return {'message': f'C’est fait{ESPACE}: le dépôt est fermé. Les photos déposées restent dans l’album.'}


def veille(ctx, maintenant, appel=None):
    """Dépôts arrivés à leur fin : le lien est retiré dans Immich, puis le dépôt sort de la liste."""
    finis = [d for d in depots(ctx) if instant(d['fin']) <= maintenant]
    for entree in finis:
        try:
            effacer_lien(ctx, entree, NOM_CLE, appel)
        except Echec as erreur:
            ctx.journal(f'photos : dépôt fini pas encore retiré ({erreur}), nouvel essai plus tard')
            continue
        _garder(ctx, lambda d, lien=entree['lien']: d['lien'] != lien)
        ctx.historique('dépôt des invités fermé')
        ctx.journal('photos : dépôt des invités fini, lien retiré')
