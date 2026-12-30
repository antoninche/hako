"""« Gérer ma HAKO » : les personnes de la maison (conception, § 7.1 ; rubrique « personnes »).

Une carte, « Les personnes de la maison » : un élément par personne (prénom, « personne
responsable » pour un administrateur d'Immich, photos et vidéos et leur place, date des dernières
photos reçues), et les gestes de la personne responsable :
  ajouter       prénom → compte d'Immich (POST /api/admin/users) puis de Nextcloud (occ user:add
                --password-from-env) ; si Nextcloud refuse, le compte d'Immich est défait comme dans
                comptes.py (Immich._retirer : adresse et étiquette libérées, puis suppression forcée :
                le compte est neuf, sans photo) ; réponse : la fiche ;
  mot_de_passe  fiche perdue, pour chacun : Nextcloud d'abord (occ user:resetpassword
                --password-from-env, ou user:add si le compte des fichiers manque ; les appareils déjà
                connectés à Mes fichiers sont mis à jour, voir _garder_appareils), puis Immich
                (PATCH /api/admin/users/{id}) ; si Immich refuse après Nextcloud, le mot de passe reste
                en mémoire 15 minutes et le geste suivant finit avec le même ; réponse : la fiche ;
  deconnecter   appareils perdus ou à couper : toutes les sessions du compte d'Immich (base, sauf celle de
                « Gérer ma HAKO ») et tous les jetons du compte de Nextcloud (occ user:auth-tokens:list
                puis :delete : mots de passe d'application et sessions des navigateurs) ; le mot de
                passe ne change pas ; refait sans risque si une moitié a échoué ;
  retirer       pas un administrateur ; confirmé en tapant le prénom ; Immich DELETE sans force
                (Immich garde tout 7 jours, user.deleteDelay, puis l'efface lui-même la nuit), puis
                occ user:disable ; si Nextcloud refuse, Immich est rendu (restore) ;
  annuler       pendant les 7 jours : POST /api/admin/users/{id}/restore puis occ user:enable.
Un appel d'Immich sans réponse (délai dépassé) a pu aboutir : avant de rien défaire ou oublier, le
compte est relu (création retrouvée par son adresse et défaite ; retrait ou retour poursuivi s'il a eu
lieu ; si Immich ne répond plus, la note du retrait est gardée, pour que « Annuler » reste possible).
Passé 7 jours, la veille lance un travail (sorte « personnes ») : occ user:delete du compte des
fichiers, après avoir vérifié dans la base d'Immich que le compte des photos est toujours retiré
(s'il a été rendu entre-temps, le compte des fichiers est rouvert au lieu d'être effacé).

L'adresse et l'étiquette de rangement d'un compte retiré ne sont PAS libérées au retrait : Immich
efface library/<étiquette ou id> (StorageCore.getLibraryFolder, lu dans le code v4.0.1) ; sans
étiquette, il effacerait library/<id> et laisserait les photos de la personne sur le disque. Elles
se libèrent quand Immich efface le compte. D'ici là, une nouvelle personne du même prénom reçoit
« lea2 » : l'identifiant est choisi libre parmi les adresses et les étiquettes d'Immich (comptes
retirés compris), les comptes de Nextcloud, les retraits en attente et les dossiers déjà présents
dans immich/library/library/.

Règles des prénoms, des identifiants et des mots de passe : celles de l'assistant (foyer.py, importé
tel quel, liste de mots mots.txt à côté de lui) ; deux personnes du même prénom sont permises, comme
dans l'assistant (lea, lea2 : chaque élément montre l'identifiant) ; 8 personnes au plus, retraits en
attente non comptés. Les adresses de la fiche sont celles d'une HAKO seule sur le réseau (hako-photos.local,
hako-fichiers.local), comme la fiche du site.

Lit : l'API d'Immich par la session (GET /api/admin/users?withDeleted=true, GET
/api/server/statistics), la base d'Immich en lecture (date du dernier envoi de chaque compte ; état
d'un compte retiré, pour la veille), occ user:list --output=json, reglages.json.
Écrit : reglages.json (« personnes.retraits » : liste de {id du compte d'Immich, identifiant, date du
retrait} ; « personnes.essai_effacement » : date d'un effacement raté, pour attendre 30 minutes),
journal.json par ctx.historique (« personne ajoutée », « nouveau mot de passe donné », « appareils
déconnectés », « personne
retirée », « retrait annulé », « personne effacée »). Un mot de passe ne passe que par la mémoire, le
corps des requêtes vers Immich (127.0.0.1) et l'environnement de « docker exec » (NC_PASS, que
--password-from-env lit avant OC_PASS) ; jamais la ligne de commande, le disque ni le journal. Le
journal n'a que des mots fixes et les messages d'Echec (sans prénom ni identifiant).

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : formes exactes des réponses d'Immich (lues
dans son code v4.0.1, pas relevées) et code rendu par restore (200 ou 201, les deux acceptés) ;
PATCH et DELETE refusés sur un compte déjà retiré (findOrFail sans withDeleted : d'où le restore
avant tout autre geste) ; user:list qui liste aussi les comptes fermés (user:disable) ; ce que
deviennent les photos d'un compte retiré dans un album partagé ; heure et fuseau de la tâche de nuit
d'Immich qui efface le compte (00:00 par défaut d'après le code) ; durées de user:add, de
user:delete (180 s au plus, délai de comptes.Docker) et des appels d'Immich sur un Pi 5 ; requête
SQL des derniers envois (colonnes « ownerId », « createdAt », « deletedAt », « libraryId » de la table
asset, lues dans le code v4.0.1).
"""

import contextlib
import functools
import json
import math
import os
import re
import secrets
import subprocess
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import comptes
import foyer
from contexte import ESPACE, Echec, Refus
from moteur_copie import MOIS, nombre, taille_lisible
from travaux import instant

NOM = 'personnes'
RUBRIQUE = 'personnes'
CARTE = 'personnes'
SORTE = 'personnes'
CLE_RETRAITS = 'personnes.retraits'
CLE_ESSAI = 'personnes.essai_effacement'
DELAI_RETRAIT = timedelta(days=7)        # user.deleteDelay d'Immich, par défaut
ATTENTE_ESSAI = timedelta(minutes=30)    # après un effacement raté
GARDE_SUSPENS = timedelta(minutes=15)    # mot de passe posé dans Nextcloud, pas encore dans Immich
ATTENTE_VERROU = 20                      # secondes, pour une demande de la page
ATTENTE_VERROU_TRAVAIL = 120
CANDIDATS = 50                           # identifiants essayés pour un même prénom (lea, lea2… lea50)
ADRESSE_PHOTOS = 'http://hako-photos.local'
ADRESSE_FICHIERS = 'http://hako-fichiers.local'
LIEN = '/gerer/#personnes'
IDENTIFIANT = re.compile(r'[a-z0-9][a-z0-9._@-]{0,79}')   # passé à occ : jamais « -… »
ETIQUETTE = re.compile(r'[a-z0-9][a-z0-9._-]{0,67}')
SQL_ENVOIS = ('SELECT "ownerId", floor(extract(epoch FROM max("createdAt")))::bigint FROM asset '
              'WHERE "deletedAt" IS NULL AND "libraryId" IS NULL GROUP BY "ownerId";')
SQL_ETAT = 'SELECT "deletedAt" IS NULL FROM "user" WHERE id = :\'id\';'

MESSAGE_PERIME = ('La page n’était plus à jour. Elle vient de se mettre à jour\u00a0: regardez, puis '
                  'recommencez si besoin.')
MESSAGE_OCCUPE = 'La HAKO fait déjà un changement dans les personnes. Réessayez dans un instant.'
MESSAGE_PLEIN = (f'La HAKO a déjà {foyer.MAX_PERSONNES}{ESPACE}personnes{ESPACE}: '
                 'c’est le plus grand nombre possible.')
MESSAGE_RESPONSABLE = 'La personne responsable ne peut pas être retirée.'
MESSAGES_PRENOM = {
    'missing': 'Tapez un prénom.',
    'tooLong': f'Ce prénom est trop long{ESPACE}: {foyer.LONGUEUR_MAX_PRENOM}{ESPACE}caractères au plus.',
    'characters': ('Écrivez seulement des lettres, séparées au besoin par une espace, un trait d’union '
                   'ou une apostrophe.'),
}
NOTE_FICHE = ('Le mot de passe s’écrit en minuscules, avec les tirets (-), sans espace. L’identifiant '
              'ressemble à une adresse e-mail, mais n’en est pas une.')
TELEPHONES_RESTENT = 'Les téléphones déjà connectés le restent.'
TELEPHONES_SECOURS = 'Si un téléphone ou un ordinateur redemande le mot de passe, tapez celui-ci.'
NOTE_NOUVEAU = ('L’ancien mot de passe ne marche plus. {telephones}'
                'Notez ce mot de passe sur la fiche de secours.')
# Mot de passe d'application provisoire de _garder_appareils : il ne vit que le temps d'un geste. Son
# nom paraît dans l'activité de Mes fichiers (« Un administrateur a créé un mot de passe d'application
# pour une session nommée … ») : il doit rassurer.
NOM_RATTRAPAGE = 'HAKO, après le nouveau mot de passe (retiré aussitôt)'
NOTE_RESPONSABLE = ' Il sert aussi à ouvrir «\u00a0Gérer ma HAKO\u00a0».'
TITRE_EFFACEMENT = 'Effacement d’une personne retirée'

_VERROU = threading.Lock()   # un seul changement à la fois : page, veille et travail
_SUSPENS = {}                # id du compte d'Immich → (mot de passe, échéance) ; en mémoire seulement


# Textes et petites règles (fonctions pures) ------------------------------------------------------------

def compte_valide(identifiant):
    return isinstance(identifiant, str) and IDENTIFIANT.fullmatch(identifiant) is not None


def identifiant_de(utilisateur):
    """Identifiant du compte de Nextcloud d'une personne d'Immich ; None si la HAKO ne l'a pas fait.

    Tiré de son étiquette de rangement (storageLabel), posée à la création (comptes.etiquette_rangement)
    et que seul un administrateur d'Immich peut changer. Jamais de son adresse : chacun peut changer la
    sienne dans les réglages de Mes photos, et les gestes viseraient alors un autre compte des fichiers,
    ou aucun (une personne retirée garderait Mes fichiers).
    """
    etiquette = utilisateur.get('storageLabel')
    if not isinstance(etiquette, str) or ETIQUETTE.fullmatch(etiquette.lower()) is None:
        return None
    identifiant = etiquette.lower() + foyer.DOMAINE
    return identifiant if compte_valide(identifiant) else None


def uuid_valide(texte):
    try:
        return isinstance(texte, str) and str(uuid.UUID(texte)) == texte.lower()
    except ValueError:
        return False


def choisir_identifiant(prenom, adresses, etiquettes, dossier_pris=None):
    """Premier identifiant de foyer (lea, lea2, lea3…) libre ; None s'il n'y en a pas.

    adresses : identifiants déjà pris (Immich, Nextcloud, retraits), en minuscules ; etiquettes :
    étiquettes de rangement d'Immich ; dossier_pris(etiquette) : vrai si son dossier existe déjà.
    """
    for candidat in foyer.identifiants([prenom] * CANDIDATS):
        if not candidat or candidat in adresses:
            continue
        etiquette = comptes.etiquette_rangement(candidat)
        if etiquette in etiquettes or (dossier_pris is not None and dossier_pris(etiquette)):
            continue
        return candidat
    return None


def quand_lisible(envoi, maintenant):
    """« aujourd’hui », « hier », « il y a 3 jours », « il y a 2 mois », « il y a 1 an »."""
    jours = (maintenant.date() - envoi.astimezone(maintenant.tzinfo).date()).days
    if jours <= 0:
        return 'aujourd’hui'
    if jours == 1:
        return 'hier'
    if jours < 60:
        return f'il y a {jours}{ESPACE}jours'
    if jours < 365:
        return f'il y a {jours // 30}{ESPACE}mois'
    ans = jours // 365
    return f'il y a {ans}{ESPACE}an{"s" if ans > 1 else ""}'


def jour_lisible(quand, maintenant):
    """« 4 janvier », « 1er mars » ; l'année seulement si ce n'est pas celle de maintenant."""
    quand = quand.astimezone(maintenant.tzinfo)
    texte = f'{"1er" if quand.day == 1 else quand.day} {MOIS[quand.month - 1]}'
    return texte if quand.year == maintenant.year else f'{texte} {quand.year}'


def dans_combien(echeance, maintenant):
    """« dans 3 jours », « dans moins d’un jour »."""
    reste = (echeance - maintenant).total_seconds()
    if reste <= 24 * 3600:
        return 'dans moins d’un jour'
    return f'dans {math.ceil(reste / (24 * 3600))}{ESPACE}jours'


def phrase_photos(photos, videos, octets):
    """« 1 204 photos et 56 vidéos (12 Go). » ou « Aucune photo pour l’instant. »."""
    if not photos and not videos:
        return 'Aucune photo pour l’instant.'
    morceaux = []
    if photos:
        morceaux.append(f'{nombre(photos)} photo{"s" if photos > 1 else ""}')
    if videos:
        morceaux.append(f'{nombre(videos)} vidéo{"s" if videos > 1 else ""}')
    return f'{" et ".join(morceaux)} ({taille_lisible(octets)}).'


def lire_retraits(valeur):
    """Retraits en attente relus dans reglages.json ; une entrée abîmée est oubliée."""
    propres, vus = [], set()
    for entree in valeur if isinstance(valeur, list) else []:
        if not isinstance(entree, dict):
            continue
        ident, compte, date = entree.get('id'), entree.get('identifiant'), entree.get('date')
        if not uuid_valide(ident) or not compte_valide(compte) or instant(date) is None or ident in vus:
            continue
        vus.add(ident)
        propres.append({'id': ident, 'identifiant': compte, 'date': date})
    return propres


def echeance(retrait):
    return instant(retrait['date']) + DELAI_RETRAIT


def lire_envois(lignes):
    """Lignes de SQL_ENVOIS → {id du compte : date du dernier envoi (UTC)}."""
    envois = {}
    for ligne in lignes:
        if len(ligne) != 2 or not uuid_valide(ligne[0]):
            continue
        try:
            envois[ligne[0]] = datetime.fromtimestamp(int(ligne[1]), tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            continue
    return envois


def lire_statistiques(corps):
    """GET /api/server/statistics → {id du compte : (photos, vidéos, octets)}."""
    resultat = {}
    for ligne in (corps.get('usageByUser') if isinstance(corps, dict) else None) or []:
        if not isinstance(ligne, dict) or not uuid_valide(ligne.get('userId')):
            continue
        valeurs = [ligne.get(cle) for cle in ('photos', 'videos', 'usage')]
        if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in valeurs):
            resultat[ligne['userId']] = tuple(valeurs)
    return resultat


def ordonner(utilisateurs):
    """Les administrateurs d'abord, puis par date de création du compte."""
    return sorted(utilisateurs, key=lambda u: (not u.get('isAdmin'), str(u.get('createdAt') or ''), u['id']))


def prenom_de(utilisateur):
    nom = utilisateur.get('name')
    return nom if isinstance(nom, str) and nom.strip() else utilisateur['email']


def libelle_personne(utilisateur, utilisateurs):
    """Le prénom, suivi de l'identifiant quand un autre compte porte le même prénom : « Léa (lea2) ».

    Pour les choix « Chez qui » et « Toutes les photos de … » : deux Léa ne s'y confondent pas.
    """
    prenom = prenom_de(utilisateur)
    cle = prenom.strip().casefold()
    if sum(1 for autre in utilisateurs if prenom_de(autre).strip().casefold() == cle) < 2:
        return prenom
    identifiant = identifiant_de(utilisateur) or utilisateur['email']
    if identifiant.lower().endswith(foyer.DOMAINE):
        identifiant = identifiant[:-len(foyer.DOMAINE)]
    return f'{prenom} ({identifiant})'


def fiche(titre, prenom, identifiant, mot, note):
    # unique : la HAKO ne remontrera pas ce mot de passe ; la page demande de garder la fiche.
    return {'titre': titre, 'note': note, 'unique': True,
            'lignes': [{'libelle': 'Prénom', 'valeur': prenom},
                       {'libelle': 'Identifiant', 'valeur': identifiant},
                       {'libelle': 'Mot de passe', 'valeur': mot},
                       {'libelle': 'Mes photos', 'valeur': ADRESSE_PHOTOS},
                       {'libelle': 'Mes fichiers', 'valeur': ADRESSE_FICHIERS}]}


def carte_a_faire(retraits, maintenant):
    """La carte « À faire » des retraits à venir, sans prénom ; None s'il n'y en a pas."""
    a_venir = sorted(e for e in (echeance(r) for r in retraits) if e > maintenant)
    if not a_venir:
        return None
    quand = dans_combien(a_venir[0], maintenant)
    if len(a_venir) == 1:
        titre = f'Une personne sera retirée {quand}.'
        texte = 'Ses photos et ses fichiers seront alors effacés de la HAKO.'
    else:
        titre = f'{len(a_venir)}{ESPACE}personnes seront retirées, la première {quand}.'
        texte = 'Leurs photos et leurs fichiers seront alors effacés de la HAKO.'
    return {'id': 'personnes-retrait', 'niveau': 'attention', 'titre': titre,
            'texte': texte + ' D’ici là, la personne responsable peut annuler.', 'lien': LIEN}


# Lectures --------------------------------------------------------------------------------------------

def mots():
    """Liste de mots des mots de passe, celle de l'assistant (lue une fois)."""
    try:
        return _mots()
    except (OSError, ValueError):
        raise Echec('liste de mots illisible') from None


@functools.cache
def _mots():
    return foyer.lire_mots(Path(foyer.__file__).with_name('mots.txt'))


def appel(ctx, methode, chemin, corps=None, attendus=(200,), quoi='appel'):
    """Appel d'Immich avec la session ; Echec (message sûr pour le journal) si la réponse surprend."""
    code, reponse = ctx.immich.appel(methode, chemin, corps)
    if code not in attendus:
        raise Echec(f'photos : {quoi} refusé ({code})')
    return reponse


def occ(ctx, *arguments, mot=None, quoi='occ', delai=None):
    """ctx.nextcloud.occ, qui rend toujours un Echec (délai dépassé, docker absent compris) ; delai : secondes
    laissées à occ, si ce n'est pas le délai ordinaire (180 s)."""
    plus = {} if delai is None else {'delai': delai}
    try:
        return ctx.nextcloud.occ(*arguments, mot=mot, quoi=quoi, **plus)
    except subprocess.TimeoutExpired:
        raise Echec(f'Nextcloud : {quoi} trop long') from None
    except OSError as erreur:
        raise Echec(f'Nextcloud : {quoi} impossible ({type(erreur).__name__})') from None


def lire_utilisateurs(ctx, supprimes=False):
    """Comptes d'Immich (retirés compris si supprimes), dans l'ordre de l'écran."""
    chemin = '/api/admin/users?withDeleted=true' if supprimes else '/api/admin/users'
    corps = appel(ctx, 'GET', chemin, quoi='liste des personnes')
    if not isinstance(corps, list):
        raise Echec('photos : liste des personnes illisible')
    propres = [u for u in corps if isinstance(u, dict) and uuid_valide(u.get('id'))
               and isinstance(u.get('email'), str)]
    return ordonner(propres)


def comptes_fichiers(ctx):
    """Identifiants des comptes de Nextcloud (occ user:list --output=json), en minuscules."""
    sortie = occ(ctx, 'user:list', '--output=json', quoi='liste des comptes')
    try:
        liste = json.loads(sortie or '{}')
    except ValueError:
        raise Echec('Nextcloud : liste des comptes illisible') from None
    if not isinstance(liste, dict):
        raise Echec('Nextcloud : liste des comptes illisible')
    return {str(uid).lower() for uid in liste}


def retraits(ctx):
    return lire_retraits(ctx.reglages.lire(CLE_RETRAITS, []))


def _ecrire_retraits(ctx, liste):
    ctx.reglages.ecrire(CLE_RETRAITS, liste)


def _retirer_entree(ctx, ident):
    _ecrire_retraits(ctx, [r for r in retraits(ctx) if r['id'] != ident])


@contextlib.contextmanager
def _occupe(attente=ATTENTE_VERROU):
    if not _VERROU.acquire(timeout=attente):
        raise Refus(409, 'occupe', MESSAGE_OCCUPE)
    try:
        yield
    finally:
        _VERROU.release()


# La carte --------------------------------------------------------------------------------------------

def _texte_personne(utilisateur, statistiques, envois, maintenant):
    morceaux = []
    if utilisateur.get('isAdmin'):
        morceaux.append('Personne responsable de la HAKO.')
    # L'identifiant distingue aussi deux personnes du même prénom (lea, lea2), permises par foyer.py.
    morceaux.append(f'Identifiant{ESPACE}: {utilisateur["email"]}.')
    if statistiques is not None:
        morceaux.append(phrase_photos(*statistiques.get(utilisateur['id'], (0, 0, 0))))
    envoi = envois.get(utilisateur['id']) if envois is not None else None
    if envoi is not None:
        morceaux.append(f'Dernières photos reçues{ESPACE}: {quand_lisible(envoi, maintenant)}.')
    return ' '.join(morceaux)


def _actions_personne(utilisateur, prenom, libelle=None):
    """libelle : comme dans « Toutes les photos de … » de la copie sur un disque (Léa (lea2))."""
    responsable = bool(utilisateur.get('isAdmin'))
    texte = (f'L’ancien mot de passe de {prenom} ne marchera plus, ni pour les photos ni pour les '
             'fichiers. Les téléphones déjà connectés le restent.')
    if responsable:
        texte += ' Ce mot de passe sert aussi à ouvrir «\u00a0Gérer ma HAKO\u00a0».'
    actions = [{'id': 'mot_de_passe', 'libelle': 'Nouveau mot de passe', 'style': 'normal', 'champs': [],
                'annulable': f'Nouveau mot de passe pour {prenom}',
                'confirmer': {'titre': f'Donner un nouveau mot de passe à {prenom}', 'texte': texte,
                              'bouton': 'Créer un nouveau mot de passe'}},
               {'id': 'deconnecter', 'libelle': 'Déconnecter ses appareils', 'style': 'normal', 'champs': [],
                'annulable': f'Déconnexion des appareils de {prenom}',
                'confirmer': {'titre': f'Déconnecter les appareils de {prenom}',
                              'bouton': 'Déconnecter ses appareils',
                              'texte': (f'Les téléphones, ordinateurs et navigateurs connectés aux photos '
                                        f'et aux fichiers de {prenom} devront se reconnecter avec son mot '
                                        'de passe. Son mot de passe ne change pas. Si un appareil a été '
                                        'perdu ou volé, donnez aussi un nouveau mot de passe.'
                                        + (' Cette page reste ouverte.' if responsable else ''))}}]
    if not responsable:
        actions.append({'id': 'retirer', 'libelle': 'Retirer', 'style': 'danger', 'champs': [],
                        'annulable': f'Retrait de {prenom}',
                        'confirmer': {'titre': f'Retirer {prenom}', 'bouton': f'Retirer {prenom}',
                                      'taper': prenom,
                                      'texte': (f'{prenom} ne pourra plus se connecter. Ses photos et ses '
                                                'fichiers seront effacés de la HAKO dans 7\u00a0jours. '
                                                'D’ici là, vous pouvez annuler. Pensez à copier ses '
                                                'photos avant\u00a0: branchez une clé ou un disque, puis '
                                                'dans Photos, «\u00a0Copier des photos sur ce '
                                                'disque\u00a0», «\u00a0Toutes les photos de '
                                                f'{libelle or prenom}\u00a0».')}})
    return actions


def cartes(ctx):
    if ctx.immich is None:
        return []
    maintenant = ctx.maintenant()
    utilisateurs = lire_utilisateurs(ctx, supprimes=True)
    en_attente = {r['id']: r for r in retraits(ctx) if echeance(r) > maintenant}
    actifs = [u for u in utilisateurs if not u.get('deletedAt')]
    retires = [u for u in utilisateurs if u.get('deletedAt') and u['id'] in en_attente]
    try:
        statistiques = lire_statistiques(appel(ctx, 'GET', '/api/server/statistics', quoi='statistiques'))
    except Echec as erreur:
        ctx.journal(f'personnes : statistiques illisibles ({erreur})')
        statistiques = None
    try:
        envois = lire_envois(ctx.immich_sql(SQL_ENVOIS))
    except Echec as erreur:
        ctx.journal(f'personnes : derniers envois illisibles ({erreur})')
        envois = None
    elements = []
    for utilisateur in actifs:
        prenom = prenom_de(utilisateur)
        elements.append({'id': utilisateur['id'], 'titre': prenom, 'etat': None,
                         'texte': _texte_personne(utilisateur, statistiques, envois, maintenant),
                         'actions': _actions_personne(utilisateur, prenom,
                                                      libelle_personne(utilisateur, actifs))})
    for utilisateur in retires:
        jour = jour_lisible(echeance(en_attente[utilisateur['id']]), maintenant)
        elements.append({'id': utilisateur['id'], 'titre': prenom_de(utilisateur),
                         'etat': {'niveau': 'attention', 'phrase': f'Retrait prévu le {jour}.'},
                         'texte': ('Ne peut plus se connecter. Ses photos et ses fichiers seront effacés '
                                   f'de la HAKO à partir du {jour}. D’ici là, vous pouvez annuler.'),
                         'actions': [{'id': 'annuler', 'libelle': 'Annuler le retrait', 'style': 'principal',
                                      'confirmer': None, 'champs': []}]})
    texte = ('Chaque personne a un identifiant et un mot de passe, les mêmes pour Mes photos et pour '
             'Mes fichiers.')
    actions = []
    if len(actifs) < foyer.MAX_PERSONNES:
        actions.append({'id': 'ajouter', 'libelle': 'Ajouter une personne', 'style': 'principal',
                        'confirmer': None,
                        'champs': [{'id': 'prenom', 'libelle': 'Prénom', 'type': 'texte',
                                    'aide': ('Elle aura son compte pour ses photos et ses fichiers, avec '
                                             'un mot de passe inventé par la HAKO.')}]})
    else:
        texte += ' ' + MESSAGE_PLEIN
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 10, 'titre': 'Les personnes de la maison',
             'texte': texte, 'etat': None,
             'lignes': [{'libelle': 'Personnes',
                         'valeur': f'{len(actifs)} sur {foyer.MAX_PERSONNES} au plus'}],
             'choix': [], 'actions': actions, 'elements': elements}]


# Les gestes ------------------------------------------------------------------------------------------

def agir(ctx, carte, action, element, champs):
    if carte != CARTE or ctx.immich is None:
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    with _occupe():
        if element is None and action == 'ajouter':
            return _ajouter(ctx, (champs or {}).get('prenom', ''))
        if element is not None and action == 'mot_de_passe':
            return _nouveau_mot(ctx, element)
        if element is not None and action == 'deconnecter':
            return _deconnecter(ctx, element)
        if element is not None and action == 'retirer':
            return _retirer(ctx, element)
        if element is not None and action == 'annuler':
            return _annuler(ctx, element)
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


def _trouver(utilisateurs, ident, retire=False):
    for utilisateur in utilisateurs:
        if utilisateur['id'] == ident and bool(utilisateur.get('deletedAt')) == retire:
            return utilisateur
    raise Refus(409, 'perime', MESSAGE_PERIME)


def _identifiant_de(utilisateur):
    identifiant = identifiant_de(utilisateur)
    if identifiant is None:
        raise Refus(409, 'hors_hako', f'Le compte de {prenom_de(utilisateur)} n’a pas été fait par la '
                                      f'HAKO{ESPACE}: ce geste ne peut pas se faire ici.')
    return identifiant


def _ajouter(ctx, brut):
    prenom = foyer.nettoyer_prenom(brut if isinstance(brut, str) else '')
    erreur = foyer.erreur_prenom(prenom)
    if erreur:
        raise Refus(400, 'prenom', MESSAGES_PRENOM.get(erreur, MESSAGES_PRENOM['characters']))
    echec = (f'La HAKO n’a pas pu créer le compte de {prenom}. Rien n’a été changé. '
             'Réessayez dans un moment.')
    en_cours = retraits(ctx)
    try:
        utilisateurs = lire_utilisateurs(ctx, supprimes=True)
        fichiers = comptes_fichiers(ctx)
    except Echec as erreur:
        ctx.journal(f'personnes : ajout impossible ({erreur})')
        raise Refus(500, 'echec', echec) from None
    actifs = [u for u in utilisateurs if not u.get('deletedAt')]
    if len(actifs) >= foyer.MAX_PERSONNES:
        raise Refus(409, 'plein', MESSAGE_PLEIN)
    adresses = {u['email'].lower() for u in utilisateurs} | fichiers | {r['identifiant'] for r in en_cours}
    etiquettes = {u['storageLabel'].lower() for u in utilisateurs if isinstance(u.get('storageLabel'), str)}
    rangement = Path(ctx.chemins.immich) / 'library' / 'library'
    # lexists : un lien symbolique compte comme pris, et il n'est jamais suivi.
    identifiant = choisir_identifiant(prenom, adresses, etiquettes,
                                      lambda etiquette: os.path.lexists(rangement / etiquette))
    if identifiant is None:
        raise Refus(409, 'identifiant', 'La HAKO ne trouve pas d’identifiant libre pour ce prénom. '
                                        'Essayez avec une initiale.')
    try:
        mot = foyer.tirer_mot_de_passe(mots())
        cree = appel(ctx, 'POST', '/api/admin/users',
                     {'email': identifiant, 'name': prenom, 'password': mot,
                      'storageLabel': comptes.etiquette_rangement(identifiant),
                      'shouldChangePassword': False, 'notify': False},
                     attendus=(201,), quoi='création du compte')
        ident = cree.get('id') if isinstance(cree, dict) else None
        if not uuid_valide(ident):
            # Créé, mais réponse illisible : retrouvé par son adresse, pour pouvoir le défaire.
            ident = next((u['id'] for u in lire_utilisateurs(ctx) if u['email'].lower() == identifiant), None)
            if ident is None:
                raise Echec('photos : compte créé sans identifiant lisible')
    except Echec as erreur:
        ctx.journal(f'personnes : ajout impossible ({erreur})')
        # La réponse a pu se perdre après la création (délai dépassé) : un compte à cette adresse, libre
        # juste avant et sous le verrou, ne peut être que celui-ci.
        _defaire_si_cree(ctx, identifiant, fichiers)
        raise Refus(500, 'echec', echec) from None
    try:
        occ(ctx, 'user:add', '--password-from-env', '--display-name', prenom, identifiant, mot=mot,
            quoi="création d'un compte")
    except Echec as erreur:
        ctx.journal(f'personnes : compte des fichiers refusé, création défaite ({erreur})')
        _defaire_creation(ctx, ident, identifiant, fichiers)
        raise Refus(500, 'echec', echec) from None
    ctx.historique('personne ajoutée', personnes=len(actifs) + 1)
    return {'message': f'C’est fait{ESPACE}: {prenom} a son compte. Identifiant{ESPACE}: {identifiant}.',
            'fiche': fiche(f'Fiche de {prenom}', prenom, identifiant, mot, NOTE_FICHE)}


def _defaire_si_cree(ctx, identifiant, avant):
    """Création refusée ou sans réponse : le compte d'Immich est défait s'il existe quand même."""
    try:
        ident = next((u['id'] for u in lire_utilisateurs(ctx) if u['email'].lower() == identifiant), None)
    except Echec as erreur:
        ctx.journal(f'attention : personnes : compte des photos peut-être créé, pas vérifié ({erreur})')
        return
    if ident is not None:
        ctx.journal('personnes : compte des photos créé malgré la réponse, création défaite')
        _defaire_creation(ctx, ident, identifiant, avant)


def _etat_compte(ctx, ident):
    """« actif », « retire » ou « absent » d'après Immich (session) ; None s'il ne répond pas."""
    try:
        utilisateurs = lire_utilisateurs(ctx, supprimes=True)
    except Echec as erreur:
        ctx.journal(f'personnes : état du compte des photos illisible ({erreur})')
        return None
    utilisateur = next((u for u in utilisateurs if u['id'] == ident), None)
    if utilisateur is None:
        return 'absent'
    return 'retire' if utilisateur.get('deletedAt') else 'actif'


def _defaire_creation(ctx, ident, identifiant, avant):
    """Compte neuf défait comme dans comptes.Immich._retirer ; compte de Nextcloud à moitié créé, retiré."""
    try:
        appel(ctx, 'PATCH', f'/api/admin/users/{ident}',
              {'email': f'retire-{secrets.token_hex(6)}@hako.local', 'storageLabel': None},
              quoi='renommage du compte à défaire')
        appel(ctx, 'DELETE', f'/api/admin/users/{ident}', {'force': True}, attendus=(200, 204),
              quoi='suppression du compte à défaire')
    except Echec as erreur:
        ctx.journal(f'attention : personnes : compte des photos pas défait ({erreur})')
    # user:add a pu créer le compte avant d'échouer : seulement s'il n'existait pas avant.
    try:
        if identifiant not in avant and identifiant in comptes_fichiers(ctx):
            occ(ctx, 'user:delete', identifiant, quoi='suppression du compte à défaire')
    except Echec as erreur:
        ctx.journal(f'attention : personnes : compte des fichiers pas défait ({erreur})')


def _garder_appareils(ctx, identifiant, mot):
    """Après occ user:resetpassword : les appareils déjà connectés à Mes fichiers le restent.

    resetpassword change le mot de passe du compte sans toucher aux mots de passe d'application. Ceux
    qui gardent une copie de l'ancien (appareil connecté en tapant son mot de passe, ou QR code après une
    connexion par mot de passe) seraient refusés à leur vérification suivante, au plus 5 minutes après :
    l'application redemanderait le mot de passe. Un mot de passe d'application créé avec le nouveau mot
    recopie celui-ci dans tous les autres et lève leur refus (Nextcloud 35.0.4 :
    PublicKeyTokenProvider::generateToken, puis updatePasswords). Il est retiré aussitôt, avec ceux
    qu'une fois précédente aurait laissés ; sa sortie (qui le contient) n'est pas gardée. Rend False si
    la mise à jour n'a pas pu se faire.

    Limites connues, laissées telles quelles (la fiche dit toujours quoi faire si le mot de passe est
    redemandé) : un appareil vérifié dans les quelques secondes entre les deux commandes peut rester
    refusé ; les navigateurs ouverts sur Mes fichiers sont déconnectés (Nextcloud efface exprès leurs
    sessions) ; un occ trop long peut créer le mot de passe provisoire après son retrait, il reste alors,
    inutilisable (personne ne l'a lu), jusqu'au nouveau mot de passe suivant.
    """
    fait = True
    try:
        occ(ctx, 'user:auth-tokens:add', '--password-from-env', '--name', NOM_RATTRAPAGE, identifiant,
            mot=mot, quoi='mise à jour des appareils')
    except Echec as erreur:
        ctx.journal(f'attention : personnes : appareils pas mis à jour ({erreur})')
        fait = False
    # Même après un Echec : un occ trop long a pu le créer déjà.
    try:
        liste = json.loads(occ(ctx, 'user:auth-tokens:list', '--output=json', identifiant,
                               quoi='liste des appareils') or '[]')
        for jeton in liste if isinstance(liste, list) else []:
            if isinstance(jeton, dict) and jeton.get('name') == NOM_RATTRAPAGE and type(jeton.get('id')) is int:
                occ(ctx, 'user:auth-tokens:delete', identifiant, str(jeton['id']),
                    quoi='retrait du mot de passe provisoire')
    except Echec as erreur:
        ctx.journal(f'attention : personnes : mot de passe provisoire pas retiré ({erreur})')
    except ValueError:
        ctx.journal('attention : personnes : mot de passe provisoire pas retiré (liste illisible)')
    return fait


def _nouveau_mot(ctx, ident):
    utilisateur = _trouver(lire_utilisateurs(ctx, supprimes=False), ident)
    prenom = prenom_de(utilisateur)
    identifiant = _identifiant_de(utilisateur)
    maintenant = ctx.maintenant()
    garde = _SUSPENS.get(ident)
    suspens = garde is not None and garde[1] > maintenant
    mot = garde[0] if suspens else foyer.tirer_mot_de_passe(mots())
    appareils_gardes = True
    try:
        if identifiant in comptes_fichiers(ctx):
            occ(ctx, 'user:resetpassword', '--password-from-env', identifiant, mot=mot,
                quoi='nouveau mot de passe')
            appareils_gardes = _garder_appareils(ctx, identifiant, mot)
        else:
            # Compte des fichiers qui manque (création défaite à moitié) : il est refait ici.
            options = ['--group', comptes.GROUPE_ADMIN] if utilisateur.get('isAdmin') else []
            occ(ctx, 'user:add', '--password-from-env', '--display-name', prenom, *options, identifiant,
                mot=mot, quoi="création d'un compte")
    except Echec as erreur:
        ctx.journal(f'personnes : nouveau mot de passe refusé par les fichiers ({erreur})')
        phrase = '' if suspens else ' L’ancien marche toujours.'
        raise Refus(500, 'echec', f'La HAKO n’a pas pu changer le mot de passe de {prenom}.{phrase} '
                                  'Réessayez dans un moment.') from None
    try:
        appel(ctx, 'PATCH', f'/api/admin/users/{ident}', {'password': mot, 'shouldChangePassword': False},
              quoi='nouveau mot de passe')
    except Echec as erreur:
        _SUSPENS[ident] = (mot, maintenant + GARDE_SUSPENS)
        ctx.journal(f'personnes : nouveau mot de passe à moitié, fichiers faits ({erreur})')
        raise Refus(500, 'a_moitie', f'Le mot de passe a changé pour les fichiers de {prenom}, pas encore '
                                     f'pour ses photos. Appuyez de nouveau sur «{ESPACE}Nouveau mot de '
                                     f'passe{ESPACE}»{ESPACE}: la HAKO finira avec le même mot de '
                                     'passe.') from None
    _SUSPENS.pop(ident, None)
    ctx.historique('nouveau mot de passe donné')
    note = NOTE_NOUVEAU.format(telephones=(TELEPHONES_RESTENT + ' ' if appareils_gardes else '')
                               + TELEPHONES_SECOURS + ' ')
    note += NOTE_RESPONSABLE if utilisateur.get('isAdmin') else ''
    return {'message': f'Voici le nouveau mot de passe de {prenom}.',
            'fiche': fiche(f'Nouveau mot de passe de {prenom}', prenom, identifiant, mot, note)}


def _deconnecter_fichiers(ctx, identifiant, telephones):
    """Retire tous les jetons du compte de Nextcloud ; rend (nombre retiré, vrai s'il en reste).

    Un jeton d'effacement à distance reste : Nextcloud le retire lui-même après l'effacement. La liste
    est relue après : delete ne dit pas s'il a retiré quelque chose. Nextcloud garde un jeton en mémoire
    (APCu) quelques secondes : dans la VM, un jeton retiré marchait encore 5 s après, plus 35 s après.
    """
    if identifiant not in comptes_fichiers(ctx):
        ctx.journal('attention : personnes : pas de compte des fichiers à déconnecter')
        return 0, False
    # Verrou de la carte des téléphones : aucun QR code ne se crée pendant ce temps, et ses relevés
    # suivent ce qui reste.
    with telephones.verrou():
        jetons = telephones.lister(ctx, identifiant)
        cibles = {i for i, j in jetons.items() if j['type'] != telephones.TYPE_EFFACEMENT}
        for cible in sorted(cibles):
            try:
                telephones.retirer(ctx, identifiant, cible)
            except Echec as erreur:
                ctx.journal(f'personnes : appareil des fichiers pas retiré ({erreur})')
        lu_a = ctx.maintenant()
        apres = telephones.lister(ctx, identifiant)
        telephones.garder_releves(ctx, identifiant, apres, lu_a, sous_verrou=True)
    restes = cibles & set(apres)
    return len(cibles - restes), bool(restes)


def _deconnecter(ctx, ident):
    utilisateur = _trouver(lire_utilisateurs(ctx, supprimes=False), ident)
    prenom = prenom_de(utilisateur)
    identifiant = _identifiant_de(utilisateur)
    try:
        photos = ctx.immich_fermer_sessions(ident)
    except Echec as erreur:
        ctx.journal(f'personnes : appareils des photos pas déconnectés ({erreur})')
        raise Refus(500, 'echec', f'La HAKO n’a pas pu déconnecter les appareils de {prenom}. '
                                  'Réessayez dans un moment.') from None
    import telephones   # ici : telephones importe ce module
    try:
        fichiers, restes = _deconnecter_fichiers(ctx, identifiant, telephones)
    except Echec as erreur:
        ctx.journal(f'personnes : appareils des fichiers pas déconnectés ({erreur})')
        restes = True
    if restes:
        raise Refus(500, 'a_moitie', f'Les appareils de {prenom} sont déconnectés des photos, pas encore '
                                     f'tous des fichiers. Appuyez de nouveau sur «{ESPACE}Déconnecter ses '
                                     f'appareils{ESPACE}».') from None
    ctx.historique('appareils déconnectés', photos=photos, fichiers=fichiers)
    if photos + fichiers == 0:
        return {'message': f'Aucun appareil de {prenom} n’était connecté.'}
    return {'message': f'Les appareils de {prenom} sont déconnectés. Pour s’en servir de nouveau, il faudra '
                       'se reconnecter avec son mot de passe.'}


def _retirer(ctx, ident):
    utilisateurs = lire_utilisateurs(ctx, supprimes=False)
    utilisateur = _trouver(utilisateurs, ident)
    responsable = ctx.responsable['id'] if ctx.responsable else None
    if utilisateur.get('isAdmin') or utilisateur['id'] == responsable:
        raise Refus(409, 'responsable', MESSAGE_RESPONSABLE)
    prenom = prenom_de(utilisateur)
    identifiant = _identifiant_de(utilisateur)
    echec = f'La HAKO n’a pas pu retirer {prenom}. Rien n’a changé. Réessayez dans un moment.'
    maintenant = ctx.maintenant()
    avant = retraits(ctx)
    # Noté d'abord : une coupure au milieu laisse une trace que la veille saura finir ou défaire.
    _ecrire_retraits(ctx, [r for r in avant if r['id'] != ident]
                     + [{'id': ident, 'identifiant': identifiant,
                         'date': maintenant.isoformat(timespec='seconds')}])
    try:
        appel(ctx, 'DELETE', f'/api/admin/users/{ident}', {'force': False}, attendus=(200, 204),
              quoi='retrait du compte')
    except Echec as erreur:
        ctx.journal(f'personnes : retrait refusé par les photos ({erreur})')
        # La réponse a pu se perdre après le retrait (délai dépassé). Oublier la note ferait disparaître
        # la personne de la carte, sans « Annuler », alors qu'Immich effacerait ses photos dans 7 jours.
        etat = _etat_compte(ctx, ident)
        if etat == 'actif':
            _ecrire_retraits(ctx, avant)
            raise Refus(500, 'echec', echec) from None
        if etat is None:
            # Note gardée : compte retiré, la carte offre « Annuler le retrait » ; compte actif, la veille
            # oublie la note au bout de 7 jours.
            raise Refus(500, 'a_verifier', f'La HAKO n’a pas pu vérifier où en est le retrait de {prenom}. '
                                           'Mettez la page à jour dans un moment pour le voir.') from None
        ctx.journal('personnes : compte des photos retiré malgré la réponse, retrait poursuivi')
    try:
        if identifiant in comptes_fichiers(ctx):
            occ(ctx, 'user:disable', identifiant, quoi='fermeture du compte')
        else:
            ctx.journal('attention : personnes : pas de compte des fichiers à fermer')
    except Echec as erreur:
        ctx.journal(f'personnes : compte des fichiers pas fermé, retrait défait ({erreur})')
        try:
            appel(ctx, 'POST', f'/api/admin/users/{ident}/restore', attendus=(200, 201),
                  quoi='retour du compte')
        except Echec as autre:
            ctx.journal(f'attention : personnes : retrait pas défait, gardé en attente ({autre})')
            raise Refus(500, 'a_moitie', f'La HAKO n’a pas fini de retirer {prenom}{ESPACE}: ses photos '
                                         'sont fermées, pas encore ses fichiers. Appuyez sur «'
                                         f'{ESPACE}Annuler le retrait{ESPACE}», puis recommencez dans '
                                         'un moment.') from None
        _ecrire_retraits(ctx, avant)
        raise Refus(500, 'echec', echec) from None
    ctx.historique('personne retirée')
    jour = jour_lisible(maintenant + DELAI_RETRAIT, maintenant)
    return {'message': f'{prenom} ne peut plus se connecter. Ses photos et ses fichiers seront effacés de '
                       f'la HAKO à partir du {jour}. D’ici là, vous pouvez annuler.'}


def _annuler(ctx, ident):
    maintenant = ctx.maintenant()
    retrait = next((r for r in retraits(ctx) if r['id'] == ident), None)
    if retrait is None:
        raise Refus(409, 'perime', MESSAGE_PERIME)
    utilisateurs = lire_utilisateurs(ctx, supprimes=True)
    utilisateur = next((u for u in utilisateurs if u['id'] == ident), None)
    prenom = prenom_de(utilisateur) if utilisateur else 'cette personne'
    if utilisateur is None or echeance(retrait) <= maintenant:
        raise Refus(409, 'trop_tard', f'Il est trop tard pour annuler{ESPACE}: les photos et les fichiers '
                                      f'de {prenom} sont en train d’être effacés.')
    if sum(1 for u in utilisateurs if not u.get('deletedAt')) >= foyer.MAX_PERSONNES:
        raise Refus(409, 'plein', MESSAGE_PLEIN + ' Retirez d’abord une autre personne.')
    echec = (f'La HAKO n’a pas pu annuler le retrait de {prenom}. Rien n’a changé. '
             'Réessayez dans un moment.')
    identifiant = retrait['identifiant']
    retire = bool(utilisateur.get('deletedAt'))
    try:
        if retire:
            appel(ctx, 'POST', f'/api/admin/users/{ident}/restore', attendus=(200, 201),
                  quoi='retour du compte')
    except Echec as erreur:
        ctx.journal(f'personnes : retour refusé par les photos ({erreur})')
        # La réponse a pu se perdre après le retour : sans cela, les fichiers resteraient fermés 7 jours.
        if _etat_compte(ctx, ident) != 'actif':
            raise Refus(500, 'echec', echec) from None
        ctx.journal('personnes : compte des photos rendu malgré la réponse, retour poursuivi')
    try:
        if identifiant in comptes_fichiers(ctx):
            occ(ctx, 'user:enable', identifiant, quoi='réouverture du compte')
    except Echec as erreur:
        ctx.journal(f'personnes : compte des fichiers pas rouvert, retour défait ({erreur})')
        if retire:
            try:
                appel(ctx, 'DELETE', f'/api/admin/users/{ident}', {'force': False}, attendus=(200, 204),
                      quoi='retrait du compte')
            except Echec as autre:
                # Le retrait reste noté : la veille rouvrira les fichiers, puisque les photos sont rendues.
                ctx.journal(f'attention : personnes : retour pas défait ({autre})')
        raise Refus(500, 'echec', echec) from None
    _retirer_entree(ctx, ident)
    ctx.historique('retrait annulé')
    return {'message': f'C’est fait{ESPACE}: {prenom} peut de nouveau se connecter, avec le même mot de '
                       'passe. Ses photos et ses fichiers sont gardés.'}


# Sans session : « À faire » et veille ----------------------------------------------------------------

def a_faire(ctx):
    carte = carte_a_faire(retraits(ctx), ctx.maintenant())
    return [carte] if carte else []


def veille(ctx, maintenant):
    """Retraits passés de 7 jours : effacement des comptes de Nextcloud, par un travail."""
    if not any(echeance(r) <= maintenant for r in retraits(ctx)):
        return
    essai = instant(ctx.reglages.lire(CLE_ESSAI))
    if essai is not None and maintenant - essai < ATTENTE_ESSAI:
        return
    if ctx.travaux.en_cours() is not None:
        return
    try:
        ctx.travaux.lancer(SORTE, TITRE_EFFACEMENT, lambda avancement, arret: _effacer(ctx, avancement))
    except Refus:
        return  # un autre travail vient de commencer : à la minute suivante


def _etat_photos(ctx, ident):
    """« actif », « retire » ou « absent » (compte déjà effacé par Immich), lu dans la base."""
    lignes = ctx.immich_sql(SQL_ETAT, id=ident)
    if not lignes:
        return 'absent'
    return 'actif' if lignes[0][0] == 't' else 'retire'


def _effacer(ctx, avancement):
    try:
        with _occupe(ATTENTE_VERROU_TRAVAIL):
            maintenant = ctx.maintenant()
            dus = [r for r in retraits(ctx) if echeance(r) <= maintenant]
            fichiers = comptes_fichiers(ctx)
            effaces = rouverts = 0
            for rang, retrait in enumerate(dus):
                avancement(etape='Effacement', fait=rang, total=len(dus))
                identifiant = retrait['identifiant']
                if _etat_photos(ctx, retrait['id']) == 'actif':
                    # Rendu dans les photos entre-temps : rien n'est effacé, les fichiers sont rouverts.
                    if identifiant in fichiers:
                        occ(ctx, 'user:enable', identifiant, quoi='réouverture du compte')
                    ctx.journal('personnes : retrait déjà annulé dans les photos, fichiers rouverts')
                    rouverts += 1
                else:
                    if identifiant in fichiers:
                        occ(ctx, 'user:delete', identifiant, quoi='effacement du compte')
                    ctx.historique('personne effacée')
                    effaces += 1
                _retirer_entree(ctx, retrait['id'])
            avancement(etape='Effacement', fait=len(dus), total=len(dus))
    except Exception:
        ctx.reglages.ecrire(CLE_ESSAI, ctx.maintenant().isoformat(timespec='seconds'))
        raise
    ctx.reglages.retirer(CLE_ESSAI)
    if effaces == 1:
        phrase = 'Les fichiers d’une personne retirée sont effacés.'
    elif effaces:
        phrase = f'Les fichiers de {effaces}{ESPACE}personnes retirées sont effacés.'
    else:
        phrase = 'Rien à effacer.'
    return {'phrase': phrase, 'nombres': {'effaces': effaces, 'rouverts': rouverts}}
