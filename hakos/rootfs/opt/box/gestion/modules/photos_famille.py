"""« Gérer ma HAKO » : l'album « La famille » (PH2, conception § 7.4 ; rubrique « photos »).

Une carte, « Album « La famille » », avec un choix « Un album « La famille » que tout le monde voit et
remplit » (non par défaut) :
  oui   la première fois : album créé par la session de la personne responsable (POST /api/albums,
        toutes les autres personnes en « editor ») ; ensuite (choix remis à oui) : le même album, si
        Immich l'a encore, et les personnes qui n'y sont pas y sont mises (PUT /api/albums/{id}/users) ;
        sinon un nouvel album ;
  non   le partage est retiré (DELETE /api/albums/{id}/user/{userId} pour chaque personne) ; l'album
        reste chez la personne qui l'a créé, avec ses photos : rien n'est effacé.
Personnes ajoutées plus tard : la veille (toutes les 5 minutes, et au premier tour) cherche dans la base
d'Immich les comptes actifs qui ne sont pas dans l'album, et les y met avec une clé d'API temporaire du
propriétaire de l'album (ctx.immich_cle, permission albumUser.create) et envoi_photos.appel_cle.
Hors session, la HAKO ne connaît pas la personne responsable : le propriétaire est gardé dans
reglages.json avec l'album.

Seul le propriétaire d'un album peut y ajouter ou en retirer des personnes (non vérifié ligne à ligne,
d'après album.service.ts lu pour api-immich.md partie 3) : si une autre personne responsable ouvre la
page, la HAKO agit avec la clé temporaire du propriétaire.

Lit : l'API d'Immich (GET /api/admin/users par la session), la base d'Immich en lecture (album encore là,
nombre de photos, personnes de l'album, comptes actifs absents de l'album : tables album, album_user,
album_asset, "user"), reglages.json.
Écrit : reglages.json (« photos_famille.actif » : vrai ou faux ; « photos_famille.album » : {id,
proprietaire} : identifiants d'Immich) ; journal.json par ctx.historique (« album de la famille
partagé », « personne mise dans l'album de la famille », « album de la famille plus partagé »), avec
des nombres seulement.

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : réponses exactes d'Immich v4.0.1 (lues dans
son code et sa spécification, pas relevées) ; permission « albumUser.delete » pour DELETE
/api/albums/{id}/user/{userId} et code rendu (200 ou 204, les deux acceptés) ; que les photos ajoutées
par une personne restent dans l'album quand son partage est retiré ; colonnes et valeurs des requêtes
SQL (rôle « owner » de album_user, lu dans les tables de la v4.0.1) ; ce que voient les téléphones
quand une personne est mise dans l'album par la base d'une autre (avis de nouvel album).
"""

import threading
from datetime import timedelta

import photos_invites as outils
from contexte import ESPACE, Echec, Refus
from moteur_copie import nombre

NOM = 'photos_famille'
RUBRIQUE = 'photos'
CARTE = 'photos_famille'
CHOIX = 'album'
CLE_ACTIF = 'photos_famille.actif'
CLE_ALBUM = 'photos_famille.album'
NOM_CLE = 'famille'
NOM_ALBUM = 'La famille'
DESCRIPTION = 'L’album de toute la maison : chacun peut y ajouter ses photos.'
INTERVALLE = timedelta(minutes=5)
SQL_ALBUM = ('SELECT (SELECT count(*) FROM album_asset aa WHERE aa."albumId" = a.id), '
             '(SELECT count(*) FROM album_user au WHERE au."albumId" = a.id AND au.role <> \'owner\') '
             "FROM album a WHERE a.id = :'album' AND a.\"deletedAt\" IS NULL;")
SQL_MANQUANTS = ('SELECT u.id FROM "user" u JOIN album a ON a.id = :\'album\' AND a."deletedAt" IS NULL '
                 'WHERE u."deletedAt" IS NULL AND NOT EXISTS (SELECT 1 FROM album_user au '
                 'WHERE au."albumId" = a.id AND au."userId" = u.id) ORDER BY u."createdAt";')
SQL_MEMBRES = ("SELECT \"userId\" FROM album_user WHERE \"albumId\" = :'album' AND role <> 'owner' "
               'ORDER BY "createdAt";')

MESSAGE_RATE = 'La HAKO n’a pas pu créer l’album. Rien n’a été changé. Réessayez dans un instant.'
MESSAGE_RETRAIT_RATE = 'La HAKO n’a pas pu retirer le partage de l’album. Réessayez dans un instant.'
MESSAGE_INACHEVE = 'La HAKO n’a pas pu finir l’album. Regardez dans Mes photos, puis réessayez.'
PHRASE_EFFACE = ('L’album a été effacé dans Mes photos. Choisissez «\u00a0Non\u00a0» puis «\u00a0Oui\u00a0» '
                 'pour en refaire un.')
TITRE_CHOIX = 'Un album «\u00a0La famille\u00a0» que tout le monde voit et remplit'
AIDE_CHOIX = ('Chaque personne de la maison le trouve dans Mes photos, avec les albums, et peut y ajouter '
              'ses photos. Les personnes ajoutées plus tard y sont mises aussi.')
CONSEIL_CHOIX = f'Par défaut{ESPACE}: non. Si vous l’arrêtez, l’album reste, rien n’est effacé.'
TEXTE = 'Un album que toutes les personnes de la maison voient, et où chacune peut ajouter ses photos.'

_VERROU = threading.Lock()
_DERNIERE = {'veille': None}     # heure de la dernière veille qui a regardé l'album (en mémoire)


# Fonctions pures ---------------------------------------------------------------------------------------

def lire_album(valeur):
    """{'id', 'proprietaire'} relu dans reglages.json, ou None."""
    if isinstance(valeur, dict) and outils.uuid_valide(valeur.get('id')) \
            and outils.uuid_valide(valeur.get('proprietaire')):
        return {'id': valeur['id'], 'proprietaire': valeur['proprietaire']}
    return None


def lire_ids(lignes):
    """Lignes d'une colonne d'identifiants → liste d'identifiants valables, dans l'ordre."""
    return [ligne[0] for ligne in lignes if ligne and outils.uuid_valide(ligne[0])]


def lire_etat(lignes):
    """Ligne de SQL_ALBUM → (photos, personnes qui le partagent) ; None si l'album n'est plus là."""
    if len(lignes) != 1 or len(lignes[0]) != 2 or not all(c.isdigit() for c in lignes[0]):
        return None
    return int(lignes[0][0]), int(lignes[0][1])


def personnes(nombre_):
    return f'{nombre(nombre_)}{ESPACE}personne{"s" if nombre_ > 1 else ""}'


def editeurs(ids):
    return [{'userId': ident, 'role': 'editor'} for ident in ids]


# État --------------------------------------------------------------------------------------------------

def album(ctx):
    return lire_album(ctx.reglages.lire(CLE_ALBUM))


def actif(ctx):
    return ctx.reglages.lire(CLE_ACTIF, False) is True


def _etat(ctx, entree):
    """(photos, personnes) de l'album, None s'il a été effacé ; Echec si la base ne répond pas."""
    return lire_etat(ctx.immich_sql(SQL_ALBUM, album=entree['id']))


# Carte -------------------------------------------------------------------------------------------------

def cartes(ctx):
    if ctx.immich is None:
        return []
    est_actif = actif(ctx)
    entree = album(ctx)
    etat, lignes = None, []
    if est_actif and entree:
        try:
            vu = _etat(ctx, entree)
        except Echec as erreur:
            ctx.journal(f'photos : album de la famille illisible ({erreur})')
            vu = False
        if vu is None:
            etat = {'niveau': 'attention', 'phrase': PHRASE_EFFACE}
        elif vu:
            photos, partages = vu
            etat = {'niveau': 'ok', 'phrase': f'Partagé avec {personnes(partages)}.' if partages else
                    'Prêt. Les personnes ajoutées ensuite y seront mises.'}
            lignes = [{'libelle': 'Photos dans l’album', 'valeur': nombre(photos)}]
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 20, 'titre': 'Album «\u00a0La famille\u00a0»',
             'texte': TEXTE, 'etat': etat, 'lignes': lignes, 'actions': [], 'elements': [],
             'choix': [{'id': CHOIX, 'titre': TITRE_CHOIX, 'aide': AIDE_CHOIX, 'valeur': est_actif,
                        'conseil': CONSEIL_CHOIX}]}]


# Les gestes --------------------------------------------------------------------------------------------

def agir(ctx, carte, action, element, champs):
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


def choisir(ctx, carte, choix, valeur, appel=None):
    if carte != CARTE or choix != CHOIX or ctx.immich is None:
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    with _VERROU:
        return _partager(ctx, appel) if valeur else _arreter(ctx, appel)


def _autres(ctx):
    """Identifiants des personnes actives d'Immich, sauf la personne responsable, dans l'ordre de création."""
    _, corps = outils.appel_session(ctx, 'GET', '/api/admin/users', quoi='liste des personnes')
    if not isinstance(corps, list):
        raise Echec('photos : liste des personnes illisible')
    return [u['id'] for u in corps if isinstance(u, dict) and outils.uuid_valide(u.get('id'))
            and u['id'] != ctx.responsable['id'] and not u.get('deletedAt')]


def _partager(ctx, appel):
    entree = album(ctx)
    try:
        encore = entree is not None and _etat(ctx, entree) is not None
        if encore:
            mis = _completer(ctx, entree, appel)
            ctx.reglages.ecrire(CLE_ACTIF, True)
            partages = _etat(ctx, entree)
            total = partages[1] if partages else mis
            ctx.historique('album de la famille partagé', personnes=total)
            return {'message': _message_pret(total)}
        autres = _autres(ctx)
        _, cree = outils.appel_session(ctx, 'POST', '/api/albums', {
            'albumName': NOM_ALBUM, 'description': DESCRIPTION, 'albumUsers': editeurs(autres)},
            attendus=(201,), quoi='création de l’album')
    except Echec as erreur:
        ctx.journal(f'photos : album de la famille pas partagé ({erreur})')
        raise Refus(500, 'photos', MESSAGE_RATE) from None
    ident = cree.get('id') if isinstance(cree, dict) else None
    if not outils.uuid_valide(ident):
        ctx.journal('photos : album de la famille sans identifiant')
        raise Refus(500, 'photos', MESSAGE_INACHEVE)
    ctx.reglages.ecrire(CLE_ALBUM, {'id': ident, 'proprietaire': ctx.responsable['id']})
    ctx.reglages.ecrire(CLE_ACTIF, True)
    ctx.historique('album de la famille partagé', personnes=len(autres))
    ctx.journal(f'photos : album de la famille créé ({len(autres)} personnes)')
    return {'message': _message_pret(len(autres))}


def _message_pret(partages):
    if not partages:
        return 'L’album «\u00a0La famille\u00a0» est prêt. Les personnes ajoutées ensuite y seront mises.'
    return f'L’album «\u00a0La famille\u00a0» est prêt, partagé avec {personnes(partages)}.'


def _arreter(ctx, appel):
    entree = album(ctx)
    if entree is not None:
        try:
            # Album effacé dans Mes photos : plus de partage à retirer (sinon « Non » serait refusé, alors
            # que PHRASE_EFFACE demande « Non » puis « Oui »).
            encore = _etat(ctx, entree) is not None
            membres = lire_ids(ctx.immich_sql(SQL_MEMBRES, album=entree['id'])) if encore else []
            for membre in membres:
                outils.appel_proprietaire(ctx, entree['proprietaire'], ['albumUser.delete'], NOM_CLE,
                                          'DELETE', f'/api/albums/{entree["id"]}/user/{membre}',
                                          attendus=(200, 204), quoi='retrait du partage', appel=appel)
        except Echec as erreur:
            ctx.journal(f'photos : partage de l’album de la famille pas retiré ({erreur})')
            raise Refus(500, 'photos', MESSAGE_RETRAIT_RATE) from None
        ctx.journal(f'photos : album de la famille plus partagé ({len(membres)} personnes)')
    ctx.reglages.ecrire(CLE_ACTIF, False)
    ctx.historique('album de la famille plus partagé')
    return {'message': ('C’est fait. Les autres personnes ne voient plus l’album «\u00a0La famille\u00a0». '
                        f'Rien n’est effacé{ESPACE}: l’album et ses photos restent chez la personne qui '
                        'l’a créé.')}


def _completer(ctx, entree, appel=None):
    """Met dans l'album les comptes actifs qui n'y sont pas ; rend leur nombre (Echec si Immich refuse)."""
    manquants = lire_ids(ctx.immich_sql(SQL_MANQUANTS, album=entree['id']))
    if not manquants:
        return 0
    outils.appel_proprietaire(ctx, entree['proprietaire'], ['albumUser.create'], NOM_CLE, 'PUT',
                              f'/api/albums/{entree["id"]}/users', {'albumUsers': editeurs(manquants)},
                              quoi='ajout à l’album', appel=appel)
    return len(manquants)


def veille(ctx, maintenant, appel=None):
    """Toutes les 5 minutes (et au premier tour) : les personnes ajoutées depuis sont mises dans l'album."""
    derniere = _DERNIERE['veille']
    if not ctx.premier_tour and derniere is not None and abs(maintenant - derniere) < INTERVALLE:
        return
    _DERNIERE['veille'] = maintenant
    entree = album(ctx)
    if not actif(ctx) or entree is None:
        return
    with _VERROU:
        try:
            mis = _completer(ctx, entree, appel)
        except Echec as erreur:
            ctx.journal(f'photos : album de la famille pas complété ({erreur}), nouvel essai plus tard')
            return
    if mis:
        ctx.historique('personne mise dans l’album de la famille', personnes=mis)
        ctx.journal(f'photos : {mis} personnes mises dans l’album de la famille')
