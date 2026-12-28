"""« Gérer ma HAKO » : les fichiers (conception, § 7.5 ; rubrique « fichiers »).

Une carte, « Les fichiers de chacun », en lecture : la place prise dans Mes fichiers par chaque
personne (dossier « files » de son compte de Nextcloud) et par la corbeille (dossier
« files_trashbin/files », tous les comptes ensemble). Un choix : « Garder les fichiers effacés
30 jours dans la corbeille » (oui par défaut) :
  oui  occ config:system:set trashbin_retention_obligation --value='auto, 30'
       (d'après config.sample.php de Nextcloud 35.0.4 : effacé après 30 jours, ou avant s'il faut
       de la place) ;
  non  occ config:system:delete trashbin_retention_obligation (défaut de Nextcloud, « auto » :
       gardé au moins 30 jours, puis effacé seulement s'il faut de la place).
Les anciennes versions des fichiers restent au défaut de Nextcloud (versions_retention_obligation
« auto ») : rien n'y touche ici. Tant que le choix n'a jamais été appliqué (box neuve), la veille
l'applique une fois, par un travail (sorte « fichiers »), puis plus jamais : c'est la famille qui
décide ensuite.

Lit : la liste des personnes d'Immich (par personnes.py, pour les prénoms et l'ordre de l'écran),
la base de Nextcloud en lecture (conteneur « db » du projet hakos-nextcloud, psql comme
contexte.BaseImmich : tables oc_storages et oc_filecache, une seule requête, sans parcourir les
dossiers), reglages.json.
Écrit : reglages.json (« fichiers.corbeille_30 » : le choix ; « fichiers.corbeille_appliquee » : la
dernière valeur posée dans Nextcloud ; « fichiers.essai_corbeille » : date d'un essai raté de la
veille, pour attendre 30 minutes), config.php de Nextcloud par occ. Le journal n'a que des mots
fixes et les messages d'Echec ; jamais un prénom, un identifiant ni un nom de fichier.

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : préfixe « oc_ » des tables (défaut de
Nextcloud ; l'entrypoint de l'image n'en donne pas d'autre, lu dans son code) ; identifiant du
stockage de chacun « home::<identifiant> » (Home.php), passé en md5 au-delà de 64 caractères
(Storage::adjustStorageId) ; path_hash = md5(chemin) (Cache.php) ; tailles des dossiers tenues à jour
par Nextcloud (-1 : pas encore calculée) et dossier « files » absent tant que la personne ne s'est
jamais connectée ; durée d'occ sur un Pi 5 (le choix attend sa fin, 180 s au plus) ; effet réel de
trashbin_retention_obligation (tâche de fond de Nextcloud, toutes les 5 minutes sur la HAKO).
"""

import contextlib
import hashlib
import subprocess
import threading
from datetime import timedelta

import comptes
import personnes
from contexte import ESPACE, SCRIPT_PSQL, SQL_LECTURE, Echec, Refus, arguments_psql, lire_lignes
from moteur_copie import taille_lisible
from travaux import instant

NOM = 'fichiers'
RUBRIQUE = 'fichiers'
CARTE = 'fichiers'
CHOIX = 'corbeille_30'
SORTE = 'fichiers'
CLE_CHOIX = 'fichiers.corbeille_30'
CLE_APPLIQUEE = 'fichiers.corbeille_appliquee'
CLE_ESSAI = 'fichiers.essai_corbeille'
REGLAGE = 'trashbin_retention_obligation'
VALEUR_30 = 'auto, 30'
DOSSIER_FICHIERS = 'files'
DOSSIER_CORBEILLE = 'files_trashbin/files'
LONGUEUR_STOCKAGE = 64                   # au-delà, Nextcloud range l'identifiant en md5
DELAI_SQL = 15                           # secondes : la carte doit venir vite
ATTENTE_ESSAI = timedelta(minutes=30)
ATTENTE_VERROU = 20
TITRE_TRAVAIL = 'Réglage de la corbeille des fichiers'
# Les identifiants des stockages arrivent par psql -v (jamais dans le texte de la requête).
SQL_TAILLES = ('SELECT s.id, f.path, f.size FROM oc_storages s '
               'JOIN oc_filecache f ON f.storage = s.numeric_id '
               "WHERE s.id = ANY (string_to_array(:'stockages', ' ')) "
               "AND f.path_hash IN (md5('files'), md5('files_trashbin/files'));")

PHRASE_OUI = ('Un fichier effacé reste au plus 30\u00a0jours dans la corbeille, puis la HAKO l’efface '
              'pour de bon.')
PHRASE_NON = ('Un fichier effacé reste dans la corbeille au moins 30\u00a0jours, puis tant qu’il reste '
              'de la place.')
MESSAGE_OUI = f'C’est fait. {PHRASE_OUI}'
MESSAGE_NON = f'C’est fait. {PHRASE_NON}'
MESSAGE_RATE = 'La HAKO n’a pas pu changer ce réglage. Rien n’a changé. Réessayez dans un moment.'
MESSAGE_OCCUPE = 'La HAKO change déjà ce réglage. Réessayez dans un instant.'

_VERROU = threading.Lock()


# Fonctions pures ------------------------------------------------------------------------------------

def stockage(identifiant):
    """Identifiant du stockage d'un compte dans oc_storages (Home.php, Storage::adjustStorageId)."""
    brut = f'home::{identifiant}'
    if len(brut) > LONGUEUR_STOCKAGE:
        return hashlib.md5(brut.encode('utf-8'), usedforsecurity=False).hexdigest()
    return brut


def lire_tailles(lignes, stockages):
    """Lignes de SQL_TAILLES → ({identifiant : octets ou -1}, octets de la corbeille).

    stockages : {identifiant du stockage : identifiant du compte}. Une taille négative (pas encore
    calculée par Nextcloud) vaut -1 pour les fichiers et ne compte pas dans la corbeille.
    """
    fichiers, corbeille = {}, 0
    for ligne in lignes:
        if len(ligne) != 3 or ligne[0] not in stockages:
            continue
        try:
            taille = int(ligne[2])
        except ValueError:
            continue
        compte = stockages[ligne[0]]
        if ligne[1] == DOSSIER_FICHIERS:
            fichiers[compte] = taille if taille >= 0 else -1
        elif ligne[1] == DOSSIER_CORBEILLE and taille > 0:
            corbeille += taille
    return fichiers, corbeille


def valeur_taille(octets):
    if octets is None:
        return 'Rien pour l’instant'
    if octets < 0:
        return 'Pas encore calculée'
    return taille_lisible(octets) if octets else 'Rien pour l’instant'


def lignes_carte(gens, fichiers, corbeille):
    """gens : [(identifiant, prénom)] dans l'ordre de l'écran.

    Deux personnes du même prénom (lea, lea2, permises par foyer.py) : l'identifiant les distingue.
    """
    prenoms = [prenom for _, prenom in gens]
    lignes = [{'libelle': prenom if prenoms.count(prenom) == 1 else f'{prenom} ({identifiant})',
               'valeur': valeur_taille(fichiers.get(identifiant))}
              for identifiant, prenom in gens]
    lignes.append({'libelle': 'Dans la corbeille',
                   'valeur': taille_lisible(corbeille) if corbeille else 'Vide'})
    return lignes


def arguments_occ(valeur):
    """Arguments d'occ pour le choix (sans shell : la valeur est un seul argument)."""
    if valeur:
        return ('config:system:set', REGLAGE, f'--value={VALEUR_30}')
    return ('config:system:delete', REGLAGE)


# Lectures --------------------------------------------------------------------------------------------

def sql_fichiers(ctx, requete, **valeurs):
    """Requête en lecture dans la base de Nextcloud (comme contexte.BaseImmich.lire)."""
    arguments = arguments_psql((), valeurs)
    try:
        conteneur = ctx.docker.conteneur(comptes.PROJET_NEXTCLOUD, 'db')
        resultat = ctx.docker.lancer('exec', '-i', conteneur, 'sh', '-c', SCRIPT_PSQL, 'sh', *arguments,
                                     entree=SQL_LECTURE + requete.rstrip() + '\n', delai=DELAI_SQL)
    except subprocess.TimeoutExpired:
        raise Echec('base des fichiers : délai dépassé') from None
    except OSError as erreur:
        raise Echec(f'base des fichiers : commande docker impossible ({type(erreur).__name__})') from None
    if resultat.returncode != 0:
        raise Echec(f'base des fichiers : requête refusée (code {resultat.returncode})')
    return lire_lignes(resultat.stdout)


def tailles(ctx, identifiants):
    stockages = {stockage(identifiant): identifiant for identifiant in identifiants}
    if not stockages:
        return {}, 0
    return lire_tailles(sql_fichiers(ctx, SQL_TAILLES, stockages=' '.join(stockages)), stockages)


# La carte et le choix -------------------------------------------------------------------------------

def _choix(ctx):
    return {'id': CHOIX, 'titre': 'Garder les fichiers effacés 30\u00a0jours dans la corbeille',
            'aide': ('Oui\u00a0: après 30\u00a0jours, un fichier effacé l’est pour de bon (plus tôt si '
                     'la HAKO manque de place). Non\u00a0: il reste au moins 30\u00a0jours, puis tant '
                     'qu’il reste de la place.'),
            'valeur': bool(ctx.reglages.lire(CLE_CHOIX, True)),
            'conseil': f'Conseillé{ESPACE}: oui.'}


def cartes(ctx):
    if ctx.immich is None:
        return []
    texte = ('La place prise dans Mes fichiers par chaque personne. Un fichier effacé va d’abord dans '
             'la corbeille de Mes fichiers, d’où on peut encore le reprendre.')
    lignes = []
    try:
        gens = []
        for utilisateur in personnes.lire_utilisateurs(ctx, supprimes=False):
            identifiant = utilisateur['email'].lower()
            if personnes.compte_valide(identifiant):
                gens.append((identifiant, personnes.prenom_de(utilisateur)))
        fichiers, corbeille = tailles(ctx, [identifiant for identifiant, _ in gens])
        lignes = lignes_carte(gens, fichiers, corbeille)
    except Echec as erreur:
        ctx.journal(f'fichiers : place prise illisible ({erreur})')
        texte += ' La place prise ne se lit pas pour l’instant. Réessayez dans un moment.'
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 10, 'titre': 'Les fichiers de chacun',
             'texte': texte, 'etat': None, 'lignes': lignes, 'choix': [_choix(ctx)], 'actions': [],
             'elements': []}]


def agir(ctx, carte, action, element, champs):
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


@contextlib.contextmanager
def _occupe(attente=ATTENTE_VERROU):
    if not _VERROU.acquire(timeout=attente):
        raise Refus(409, 'occupe', MESSAGE_OCCUPE)
    try:
        yield
    finally:
        _VERROU.release()


def appliquer(ctx, valeur):
    """Pose le choix dans Nextcloud, puis le note ; Echec si occ refuse (rien n'est noté)."""
    personnes.occ(ctx, *arguments_occ(valeur), quoi='réglage de la corbeille')
    ctx.reglages.ecrire(CLE_CHOIX, bool(valeur))
    ctx.reglages.ecrire(CLE_APPLIQUEE, bool(valeur))
    ctx.reglages.retirer(CLE_ESSAI)


def choisir(ctx, carte, choix, valeur):
    if carte != CARTE or choix != CHOIX:
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    with _occupe():
        try:
            appliquer(ctx, valeur)
        except Echec as erreur:
            ctx.journal(f'fichiers : réglage de la corbeille refusé ({erreur})')
            raise Refus(500, 'echec', MESSAGE_RATE) from None
    return {'message': MESSAGE_OUI if valeur else MESSAGE_NON}


# Veille : le choix par défaut, posé une fois -------------------------------------------------------

def veille(ctx, maintenant):
    voulu = bool(ctx.reglages.lire(CLE_CHOIX, True))
    if ctx.reglages.lire(CLE_APPLIQUEE) == voulu:
        return
    essai = instant(ctx.reglages.lire(CLE_ESSAI))
    if essai is not None and maintenant - essai < ATTENTE_ESSAI:
        return
    if ctx.travaux.en_cours() is not None:
        return
    try:
        ctx.travaux.lancer(SORTE, TITRE_TRAVAIL, lambda avancement, arret: _travail(ctx))
    except Refus:
        return  # un autre travail vient de commencer : à la minute suivante


def _travail(ctx):
    try:
        with _occupe():
            # Relu sous le verrou : la famille a pu choisir entre-temps.
            voulu = bool(ctx.reglages.lire(CLE_CHOIX, True))
            if ctx.reglages.lire(CLE_APPLIQUEE) == voulu:
                return {'phrase': 'Rien à changer.'}
            appliquer(ctx, voulu)
    except Exception:
        ctx.reglages.ecrire(CLE_ESSAI, ctx.maintenant().isoformat(timespec='seconds'))
        raise
    return {'phrase': PHRASE_OUI if voulu else PHRASE_NON}
