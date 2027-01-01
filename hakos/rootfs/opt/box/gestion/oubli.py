"""Nouveau mot de passe de la personne responsable qui a oublié le sien, après un appui sur le bouton.

Sans session : personne ne connaît le mot de passe. La HAKO agit donc par ce qu'elle tient déjà :
- Mes photos : une clé d'API temporaire au nom de la personne responsable (posée dans la base
  d'Immich, retirée aussitôt), puis PATCH /api/admin/users/{id}, comme « Nouveau mot de passe » ;
- Mes fichiers : occ user:resetpassword, puis les appareils déjà connectés le restent
  (personnes._garder_appareils).
La personne responsable est le premier administrateur d'Immich (celui de la première installation).
Les fichiers d'abord : si les photos refusent ensuite, le même mot de passe est repris au nouvel
essai, tant que la fenêtre du bouton est ouverte. Le mot de passe n'est jamais écrit ni journalisé.
"""

import threading

import foyer
import personnes
from contexte import ESPACE, Echec, Refus
from envoi_photos import appel_cle

SQL_RESPONSABLE = ('SELECT id, name, "storageLabel" FROM "user" WHERE "isAdmin" AND "deletedAt" IS NULL '
                   'ORDER BY "createdAt" LIMIT 1;')
PERMISSIONS = ['adminUser.update']
MESSAGE_FERME = (f'La HAKO n’a pas vu d’appui sur son bouton, ou les 10{ESPACE}minutes sont passées. '
                 'Appuyez une fois, brièvement, sur le bouton de la box, puis réessayez.')
MESSAGE_ECHEC = ('La HAKO n’a pas pu changer le mot de passe. L’ancien marche toujours. '
                 'Réessayez dans un moment.')
MESSAGE_MOITIE = ('Le mot de passe a changé pour Mes fichiers, pas encore pour Mes photos. Appuyez de '
                  f'nouveau sur «{ESPACE}Donner un nouveau mot de passe{ESPACE}»{ESPACE}: la HAKO finira avec '
                  'le même mot de passe.')
NOTE = ('L’ancien mot de passe ne marche plus. {telephones}Il sert aussi à ouvrir «\u00a0Gérer ma '
        'HAKO\u00a0». Notez-le sur la fiche de secours.')

_verrou = threading.Lock()
_suspens = {}           # appui du bouton → mot déjà posé dans Nextcloud, pas encore dans Immich


def responsable(ctx):
    """(id, prénom, identifiant des fichiers) de la personne responsable ; Echec si introuvable."""
    lignes = ctx.immich_sql(SQL_RESPONSABLE)
    if len(lignes) != 1 or len(lignes[0]) != 3 or not personnes.uuid_valide(lignes[0][0]):
        raise Echec('personne responsable introuvable dans la base des photos')
    ident, prenom, etiquette = lignes[0]
    identifiant = personnes.identifiant_de({'storageLabel': etiquette})
    if identifiant is None:
        raise Echec('personne responsable sans identifiant des fichiers')
    return ident, (prenom or '').strip() or 'la personne responsable', identifiant


def nouveau_mot(ctx, bouton, fermer_sessions):
    """Rend {'message', 'fiche'} ; Refus si la fenêtre est fermée ou si un geste échoue.

    fermer_sessions : ferme les sessions de « Gérer ma HAKO » ouvertes avec l'ancien mot de passe.
    """
    if not _verrou.acquire(blocking=False):
        raise Refus(409, 'occupe', 'La HAKO change déjà le mot de passe. Attendez un instant.')
    try:
        appui = bouton.appui()
        if appui is None or not bouton.ouverte():
            _suspens.clear()
            raise Refus(403, 'bouton', MESSAGE_FERME)
        try:
            ident, prenom, identifiant = responsable(ctx)
        except Echec as erreur:
            ctx.journal(f'bouton : {erreur}')
            raise Refus(503, 'indisponible', MESSAGE_ECHEC) from None
        mot = _suspens.get(appui) or foyer.tirer_mot_de_passe(personnes.mots())
        gardes = True
        if appui not in _suspens:
            try:
                if identifiant in personnes.comptes_fichiers(ctx):
                    personnes.occ(ctx, 'user:resetpassword', '--password-from-env', identifiant, mot=mot,
                                  quoi='nouveau mot de passe')
                    gardes = personnes._garder_appareils(ctx, identifiant, mot)
            except Echec as erreur:
                ctx.journal(f'bouton : nouveau mot de passe refusé par les fichiers ({erreur})')
                raise Refus(500, 'echec', MESSAGE_ECHEC) from None
            _suspens.clear()
            _suspens[appui] = mot
        try:
            with ctx.immich_cle(ident, PERMISSIONS, 'bouton') as cle:
                code, _ = appel_cle(cle, 'PATCH', f'/api/admin/users/{ident}',
                                    {'password': mot, 'shouldChangePassword': False})
            if code != 200:
                raise Echec(f'photos : nouveau mot de passe refusé ({code})')
        except Echec as erreur:
            ctx.journal(f'bouton : nouveau mot de passe à moitié, fichiers faits ({erreur})')
            raise Refus(500, 'a_moitie', MESSAGE_MOITIE) from None
        _suspens.clear()
        bouton.consommer(appui)
        fermer_sessions()
        ctx.historique('nouveau mot de passe de la personne responsable, par le bouton')
        ctx.journal('bouton : nouveau mot de passe donné à la personne responsable')
        telephones = (personnes.TELEPHONES_RESTENT + ' ' if gardes else '') + personnes.TELEPHONES_SECOURS + ' '
        return {'message': f'Voici le nouveau mot de passe de {prenom}.',
                'fiche': personnes.fiche(f'Nouveau mot de passe de {prenom}', prenom, identifiant, mot,
                                         NOTE.format(telephones=telephones))}
    finally:
        _verrou.release()
