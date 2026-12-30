"""« Gérer ma HAKO » : la copie de secours sur un disque USB (conception, § 7.2 et § 9 ; rubrique « copie »).

Deux cartes :
  copie-disques   les disques de secours connus (deux au plus, S2) : dernière copie, place libre, et
                  pour un disque branché « Copier maintenant », « Vérifier la copie maintenant »,
                  « Remettre des photos et des fichiers depuis ce disque », « Débrancher le disque »,
                  « Ne plus utiliser ce disque » ; les choix « Copier chaque nuit sur le disque de
                  secours » (copie.nuit) et « Copier dès que je branche le disque de secours »
                  (copie.branchement), oui tous les deux par défaut ;
  copie-branches  les autres disques branchés : « Utiliser ce disque pour la copie de secours » (rien
                  n'est effacé), « Préparer ce disque » (tout est effacé, confirmé en tapant EFFACER,
                  après avoir montré la taille et le nombre de fichiers vus), « Remettre… » si le
                  disque porte une copie de secours (d'une autre HAKO, ou d'un disque oublié), et
                  « Débrancher le disque » quand aucun travail du module ne tourne (un refus peut le
                  laisser là sans l'avoir fermé : FIN_PAS_FERME nomme ce bouton). Un disque
                  d'une autre HAKO (disque.json : « hako » n'est pas copie.hako) n'est jamais « utilisé »
                  (refusé aussi par le travail) : seulement « Remettre… » ou « Préparer ». Si l'identité
                  d'un disque change, ses bases sont rangées dans .hako/bases-precedentes/, jamais écrasées.
Les cartes « À faire » (sans prénom ni nom de disque) : copie pas allée au bout ou à refaire, aucune
copie complète depuis 7 jours, disque presque plein, disque pas branché depuis 30 jours.

Travaux longs (ctx.travaux.lancer, « Ne débranchez pas le disque. ») :
  copie         (sorte « copie », la page d'accueil montre la date de la dernière allée au bout) :
                personnes lues d'abord (refus de commencer sinon), disque ouvert en écriture et
                os.path.ismount vérifié, identité du disque comparée (HAKO/.hako/disque.json), bases
                exportées (pg_dump par docker exec, gzip dans le service, « .partiel » puis renommé ;
                Nextcloud en maintenance pendant sa base seulement, toujours remis dans un finally),
                puis moteur_copie.copie_de_secours ; une fois par mois, relecture de 2 % de la copie ;
  verification  (sorte « verification ») : relecture de 2 % à la demande ;
  remise        (sorte « remise ») : disque ouvert en lecture seule ; photos de chaque dossier
                Photos/<Prénom> envoyées à la personne choisie par envoi_photos.envoyer (Immich saute
                celles qu'elle a déjà) ; fichiers de Fichiers/<Prénom> copiés par
                moteur_copie.copier_vers_hako dans « Remis depuis la copie du <date> » de la personne,
                au propriétaire de son dossier, puis occ files:scan --path. Rien n'est effacé ni
                remplacé dans la HAKO.
Une copie, une vérification ou une remise finit disque fermé (ctx.disques.demonter : tout est écrit,
« Vous pouvez débrancher le disque. », consigne travaux.DEBRANCHER_OUI ; pas fermé : FIN_PAS_FERME et
DEBRANCHER_NON, que la page montre même sans mot de passe) mais pas coupé : laissé branché, il sert
à la copie de nuit, que la coupure (« Débrancher le disque », ctx.disques.ejecter) empêcherait
jusqu'au prochain branchement.

Copie de nuit (veille) : entre 3 h et 6 h, une fois par nuit (jour gardé dans copie.nuit_faite, jamais
« 3 h 00 pile »), seulement si un disque de secours est branché et qu'aucun travail ne tourne : sinon
elle est sautée jusqu'à la nuit suivante. Copie dès qu'on branche (disque_branche), jamais au premier
tour de veille (ctx.premier_tour : disque déjà là au démarrage, la copie de nuit s'en charge) ; sautée
parce qu'un autre travail tourne, elle est lancée par la veille dès qu'il a fini (_SAUTES, en mémoire),
si le disque est encore branché.

Une copie n'est « complete » que si tout ce qui est sur la HAKO se lit et est sur le disque (moteur_copie) ;
sinon « a refaire », et la date « complete » du disque (celle de la page d'accueil, derniere_complete)
ne bouge pas. Des bases pas copiées (bases: false) rendent aussi la copie « à refaire » sur la carte.

Sources de la copie (sources_copie) : comptes d'Immich lus dans sa base (retirés exclus, ordre de
création ; un retrait de personnes.retraits dont le compte est encore actif dans Immich n'exclut rien),
comptes de Nextcloud par occ user:list ; Photos/<Prénom> ← immich/library/library/<étiquette
ou id> ; Fichiers/<Prénom> ← nextcloud/html/data/<identifiant>/files ; .hako/immich/upload,
encoded-video, profile ← immich/library/… ; un dossier d'étiquette sans compte garde son nom ; prénoms
rendus distincts pour le disque (« Léa (2) »), dans l'ordre de création des comptes.

Disques : un lien symbolique lu sur un disque n'est jamais suivi (chaque dossier ouvert avec O_NOFOLLOW,
à partir du point de montage) ; preparer() reçoit le Disque montré à la famille (mémoire _MONTRES), et
seul celui qu'il rend sert ensuite ; le Disque ouvert est celui qui est fermé ; ouvrir et fermer passent
par un même verrou (_OUVERTURE), pour que regarder() ne referme jamais un disque qu'un travail vient
d'ouvrir. Un disque rebranché est regardé et compté de nouveau.

Lit : reglages.json, la base d'Immich en lecture (comptes), occ (user:list, status), les dossiers
d'Immich et de Nextcloud, les disques branchés (disque.json, copie.json, empreintes.json par le moteur).
Écrit : reglages.json (copie.disques : liste de {id, cle, nom, ajoute, branche, copie, complete, etat,
total, libre, verifie, bases, controler} ; copie.nuit, copie.branchement, copie.nuit_faite ;
copie.hako : numéro tiré au hasard de cette HAKO ; copie.maintenance : noté avant d'entrer en mode
maintenance, retiré à la sortie ; la veille en sort Nextcloud, hors copie, s'il reste noté),
journal.json par ctx.historique, sur le disque HAKO/.hako/disque.json et les bases, dans
la HAKO les fichiers remis. Le journal (ctx.journal) n'a que des mots fixes, des nombres et les messages
d'Echec ou ErreurDisque.detail : jamais un prénom, un identifiant, un nom de disque ni de fichier.

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : pg_dump lancé par « sh -c » dans les deux
conteneurs de base avec POSTGRES_USER et POSTGRES_DB de leur environnement, sans mot de passe (socket
local) ; sortie de « occ status --output=json » (clé maintenance) ; « occ files:scan --path=/<id>/files/… »
avec un identifiant qui contient « @ » ; propriétaire www-data lu sur le dossier files ; dossiers
upload, encoded-video et profile d'Immich v4.0.1 sous immich/library (api-immich.md partie 10) ;
nom de la box rendu par socket.gethostname() dans le service ; durée des exports sur un Pi 5 (une heure
au plus, puis arrêt).
"""

import contextlib
import errno
import gzip
import hashlib
import json
import os
import random
import re
import secrets
import socket
import stat
import subprocess
import threading
import time
import uuid
from datetime import timedelta
from typing import NamedTuple

import comptes
import disques
import exports_fichiers
import moteur_copie
import personnes
from contexte import ESPACE, Echec, Refus
from disques import ErreurDisque
from moteur_copie import ErreurCopie, Source, date_lisible, nombre, taille_lisible
from travaux import DEBRANCHER_NON, PHRASE_ARRETE, PHRASE_RATE, Interruption, avec_consigne, consigne, instant

NOM = 'copie'
RUBRIQUE = 'copie'
SORTE = 'copie'
SORTE_VERIFICATION = 'verification'
SORTE_REMISE = 'remise'
SORTES = (SORTE, SORTE_VERIFICATION, SORTE_REMISE)
CARTE_DISQUES = 'copie-disques'
CARTE_BRANCHES = 'copie-branches'
CLE_DISQUES = 'copie.disques'
CLE_NUIT = 'copie.nuit'
CLE_BRANCHEMENT = 'copie.branchement'
CLE_NUIT_FAITE = 'copie.nuit_faite'
CLE_HAKO = 'copie.hako'
CLE_MAINTENANCE = 'copie.maintenance'
LIEN = '/gerer/#copie'

MAX_DISQUES = 2
HEURE_NUIT, FIN_NUIT = 3, 6                 # la copie de nuit part entre 3 h et 6 h
RAPPEL_COPIE = timedelta(days=7)
RAPPEL_DISQUE = timedelta(days=30)
VERIFICATION = timedelta(days=30)           # relecture d'un échantillon une fois par mois
PART_VERIFICATION = 0.02
PRESQUE_PLEIN = 0.10                        # moins de 10 % de place libre
COMPTE_MAX = 20_000                         # fichiers comptés sur un disque inconnu, au plus
DUREE_COMPTE = 1.5                          # secondes, au plus
DOSSIERS_REMISE = 12                        # dossiers proposés à la remise, au plus
DELAI_BASE = 3600                           # export d'une base : une heure au plus
BLOC = 1024 * 1024
JSON_MAX = 64 * 1024
DOSSIER = moteur_copie.DOSSIER              # « HAKO »
TECHNIQUE = moteur_copie.TECHNIQUE          # « .hako »
PHOTOS, FICHIERS = 'Photos', 'Fichiers'
IDENTITE = moteur_copie.IDENTITE            # « disque.json »
ETAT_COPIE = moteur_copie.ETAT              # « copie.json »
TECHNIQUES_IMMICH = ('upload', 'encoded-video', 'profile')
O_DOSSIER = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
IDENT_DISQUE = re.compile(r'[0-9a-f]{32}')
ETATS = ('complete', 'a refaire', 'en cours', 'interrompue', 'ratee')

# pg_dump dans le conteneur de la base : utilisateur et base viennent de son environnement ; la connexion
# passe par le socket local, sans mot de passe (comme psql dans contexte.py).
SCRIPT_EXPORT = 'exec pg_dump --clean --if-exists -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
SQL_COMPTES = ('SELECT id, email, name, coalesce("storageLabel", \'\'), '
               'CASE WHEN "deletedAt" IS NULL THEN \'0\' ELSE \'1\' END, '
               'floor(extract(epoch FROM "createdAt"))::bigint FROM "user" ORDER BY "createdAt", id;')

# Textes pour la famille (page-et-ton.md, parties 2, 3.6, 3.7 et 4.1).
TITRE_COPIE = 'Copie de secours'
TITRE_PREMIERE = 'Première copie de secours'
TITRE_VERIFICATION = 'Vérification de la copie de secours'
TITRE_REMISE = 'Remise depuis la copie de secours'
DEBRANCHER = 'Ne débranchez pas le disque.'
TEXTE_CARTE = 'Une deuxième copie de vos photos et de vos fichiers, sur un disque à vous.'
COMMENCE = f'La copie commence. Vous pouvez fermer cette page{ESPACE}: la copie continue.'
PERSONNES_ILLISIBLES = ('La HAKO n’a pas pu lire la liste des personnes. La copie n’a pas commencé. '
                        'Réessayez dans quelques minutes.')
PAS_OUVERT = ('La HAKO n’a pas pu ouvrir le disque. Rien n’a été écrit dessus. Débranchez-le, '
              'rebranchez-le, puis recommencez.')
AUTRE_DISQUE = ('Ce disque n’est pas celui que la HAKO connaît comme disque de secours. Rien n’a été '
                'écrit dessus.')
DEBRANCHE_COPIE = ('Le disque a été débranché pendant la copie. Rien n’est perdu sur la HAKO. '
                   'Rebranchez-le pour reprendre la copie.')
PHOTOS_SANS_PLACE = ('La HAKO n’a plus de place pour les photos. Celles déjà remises restent dans la HAKO. '
                     'Faites de la place, puis recommencez.')
PHOTOS_PAS_REMISES = ('La HAKO n’a pas pu ranger les photos. Celles déjà remises restent dans la HAKO. '
                      'Réessayez dans quelques minutes.')
DEBRANCHE_TRAVAIL = ('Le disque a été débranché. Rien n’est perdu sur la HAKO. Rebranchez-le, puis '
                     'recommencez.')
DEJA_DEUX = ('La HAKO a déjà deux disques de secours. Pour utiliser celui-ci, appuyez d’abord sur '
             f'«{ESPACE}Ne plus utiliser ce disque{ESPACE}» pour l’un des deux.')
EN_COURS = 'La HAKO utilise encore ce disque. Attendez la fin du travail en cours, puis recommencez.'
PAS_DE_COPIE = (f'Il n’y a pas encore de copie sur ce disque. Appuyez d’abord sur «{ESPACE}Copier '
                f'maintenant{ESPACE}».')
FIN_DEBRANCHER = 'Vous pouvez débrancher le disque.'
ACTION_DEBRANCHER = {'id': 'debrancher', 'libelle': 'Débrancher le disque', 'style': 'normal',
                     'confirmer': None, 'champs': []}
FIN_PAS_FERME = (f'Ne débranchez pas encore le disque{ESPACE}: dans une minute, appuyez sur '
                 f'«{ESPACE}Débrancher le disque{ESPACE}».')
# Les bases d'Immich et de Nextcloud sont copiées en entier : la liste des comptes et les empreintes
# des mots de passe y sont, pour qu'une remise rende à chacun le sien.
SANS_PROTECTION = (f'Ce disque n’aura pas de mot de passe{ESPACE}: une personne qui l’emporte peut voir '
                     'vos photos, vos fichiers et la liste de vos comptes. Rangez-le dans un endroit sûr, '
                     'pas à côté de la HAKO.')
AIDE_NOM = f'Pour le reconnaître, par exemple «{ESPACE}Chez mamie{ESPACE}». Vous pouvez laisser vide.'
AUCUN = 'aucun'
BASES_RATEES = ('Ce qu’il faut pour tout remettre n’a pas pu être copié en entier. La HAKO réessaiera à la '
                'prochaine copie.')
AUTRE_HAKO = ('Ce disque garde la copie de secours d’une autre HAKO. Pour ne rien perdre, la HAKO ne s’en '
              'sert pas pour sa copie. Vous pouvez en remettre les photos et les fichiers dans cette HAKO, '
              'ou le préparer (tout ce qu’il contient sera alors effacé).')

_VERROU = threading.RLock()     # copie.disques : lire, changer, écrire d'un coup
_MEMOIRE = threading.Lock()
# Ouvrir ou fermer un disque : regarder() (page, veille) ne referme jamais ce qu'un travail vient d'ouvrir
# entre-temps. Jamais pris deux fois par le même fil.
_OUVERTURE = threading.Lock()
ATTENTE_OUVERTURE = 5           # secondes : au-delà, regarder() renonce (le disque est pris)
_REGARDS = {}                   # empreinte du disque → ce que la HAKO y a vu (dict)
_MONTRES = {}                   # élément de la carte → Disque montré à la famille
_SAUTES = {}                    # disque dont la copie au branchement a été sautée -> quand (un travail tournait)

est_monte = os.path.ismount     # les essais donnent le leur (leurs dossiers ne sont pas des montages)
ENVOI = None                    # module d'envoi des photos ; None : envoi_photos (les essais donnent le leur)
ALEA = random.SystemRandom


def _envoi():
    """envoi_photos, importé au premier besoin (écrit par une autre pièce ; les essais donnent ENVOI)."""
    if ENVOI is not None:
        return ENVOI
    import envoi_photos  # noqa: PLC0415 : seulement pour une remise
    return envoi_photos


class Personne(NamedTuple):
    """Un compte d'Immich, lu dans sa base."""

    id: str
    adresse: str        # email : l'identifiant de foyer (lea@hako.local), aussi celui de Nextcloud
    prenom: str
    etiquette: str      # storageLabel ; '' sans étiquette (ses photos sont alors sous son id)
    cree: int           # secondes depuis 1970
    retiree: bool


# Fonctions pures --------------------------------------------------------------------------------------

def uuid_valide(texte):
    try:
        return isinstance(texte, str) and str(uuid.UUID(texte)) == texte.lower()
    except ValueError:
        return False


def composant_sur(nom):
    """Vrai si nom peut servir tel quel comme un dossier dans un chemin (ni « / », ni « .. », ni nul)."""
    return isinstance(nom, str) and nom not in ('', '.', '..') and '/' not in nom and '\0' not in nom


def lire_comptes(lignes):
    """Lignes de SQL_COMPTES → Personne, dans l'ordre de création ; les lignes hors format sont sautées."""
    gens = []
    for ligne in lignes:
        if len(ligne) != 6 or not uuid_valide(ligne[0]) or not ligne[1] or not ligne[5].lstrip('-').isdigit():
            continue
        prenom = ligne[2].strip() or ligne[1].split('@', 1)[0]
        gens.append(Personne(ligne[0].lower(), ligne[1], prenom, ligne[3], int(ligne[5]), ligne[4] == '1'))
    return gens


def lire_comptes_fichiers(sortie):
    """Sortie de « occ user:list --output=json » ({identifiant : nom affiché}) → dict ; Echec sinon."""
    try:
        liste = json.loads(sortie or '{}')
    except ValueError:
        raise Echec('Nextcloud : liste des comptes illisible') from None
    if not isinstance(liste, dict):
        raise Echec('Nextcloud : liste des comptes illisible')
    return {str(uid): (nom if isinstance(nom, str) else '') for uid, nom in liste.items()}


def sources_copie(gens, fichiers, dossiers_photos, chemins, systeme, retraits=frozenset()):
    """Les sources de la copie (moteur_copie.Source), dans l'ordre de création des comptes.

    gens : Personne (lire_comptes) ; fichiers : {identifiant de Nextcloud : nom affiché} ; dossiers_photos :
    noms des dossiers de immich/library/library ; retraits : identifiants retirés (personnes.retraits),
    en minuscules. Une personne retirée sort des sources (ses dossiers aussi) ; un dossier de photos sans
    compte garde son nom ; un compte de Nextcloud sans compte d'Immich prend son nom affiché.
    """
    bibliotheque = chemins.immich / 'library'
    donnees = chemins.nextcloud / 'html' / 'data'
    partis = {p.adresse.lower() for p in gens if p.retiree} | set(retraits)
    actives = [p for p in gens if not p.retiree and p.adresse.lower() not in partis]
    connus = {p.etiquette or p.id for p in gens}
    uids = {uid.lower(): uid for uid in fichiers if composant_sur(uid)}
    vus = set()
    entrees = []            # (nom voulu, dossier des photos ou None, dossier des fichiers ou None)
    for personne in actives:
        uid = uids.get(personne.adresse.lower())
        if uid is not None:
            vus.add(uid.lower())
        dossier = personne.etiquette if composant_sur(personne.etiquette) else personne.id
        entrees.append((personne.prenom, bibliotheque / 'library' / dossier,
                        donnees / uid / 'files' if uid is not None else None))
    for dossier in sorted(dossiers_photos):
        if dossier not in connus and composant_sur(dossier) and not dossier.startswith('.'):
            entrees.append((dossier, bibliotheque / 'library' / dossier, None))
    for cle_uid in sorted(uids):
        if cle_uid in vus or cle_uid in partis:
            continue
        uid = uids[cle_uid]
        nom = fichiers[uid].strip() or uid.split('@', 1)[0]
        entrees.append((nom, None, donnees / uid / 'files'))
    noms = moteur_copie.noms_distincts([entree[0] for entree in entrees], systeme)
    sources = []
    for nom, (_, photos, dossier_fichiers) in zip(noms, entrees, strict=True):
        if photos is not None:
            sources.append(Source(photos, f'{PHOTOS}/{nom}', 'photos'))
        if dossier_fichiers is not None:
            sources.append(Source(dossier_fichiers, f'{FICHIERS}/{nom}', 'fichiers'))
    for dossier in TECHNIQUES_IMMICH:
        sources.append(Source(bibliotheque / dossier, f'{TECHNIQUE}/immich/{dossier}', 'technique'))
    return sources


def lire_date(texte):
    return instant(texte) if isinstance(texte, str) else None


def quand(date, maintenant):
    """« aujourd’hui à 3 h 12 », « hier », « le 3 décembre 2026 »."""
    locale = date.astimezone(maintenant.tzinfo)
    jours = (maintenant.date() - locale.date()).days
    if jours == 0:
        return f'aujourd’hui à {locale.hour}{ESPACE}h{ESPACE}{locale.minute:02d}'
    if jours == 1:
        return 'hier'
    return f'le {date_lisible(locale)}'


def fichiers_lisibles(nombre_vu, complet):
    if not complet:
        return f'plus de {nombre(nombre_vu)}{ESPACE}fichiers'
    return f'{nombre(nombre_vu)}{ESPACE}fichier' + ('s' if nombre_vu > 1 else '')


def phrase_copie(bilan, bases_ratees, verification, ferme):
    """Phrase de fin d'une copie (montrée à la personne responsable seulement)."""
    illisibles = bilan.get('fichiers_illisibles', 0)
    manquants = bilan.get('dossiers_manquants', 0)
    if bilan['etat'] == 'complete':
        morceaux = ['Copie de secours terminée. Vos photos et vos fichiers sont maintenant sur deux disques.']
    else:
        morceaux = ['Copie de secours terminée, mais elle n’est pas complète.']
        if illisibles:
            morceaux.append(f'{nombre(illisibles)}{ESPACE}fichier' + (
                's de la HAKO ne se lisent pas' if illisibles > 1 else ' de la HAKO ne se lit pas')
                + f'{ESPACE}: ' + ('ils ne sont pas' if illisibles > 1 else 'il n’est pas')
                + ' sur le disque de secours.')
        if manquants:
            morceaux.append(f'Une partie des dossiers de la HAKO ne se lit pas{ESPACE}: ce qui a changé '
                            'dedans n’est pas sur le disque de secours.')
        if illisibles or manquants:
            morceaux.append('Écrivez-nous.')
        if bilan.get('ecarts_restants') or not (illisibles or manquants or verification):
            morceaux.append('Une partie ne se relit pas sur le disque. La HAKO la refera à la prochaine '
                            'copie.')
    trop_gros = bilan.get('trop_gros', 0)
    if trop_gros:
        videos = 'vidéo trop grande' if trop_gros == 1 else 'vidéos trop grandes'
        morceaux.append(f'{nombre(trop_gros)}{ESPACE}{videos} pour ce disque{ESPACE}: '
                        'préparez-le pour la HAKO.')
    if bases_ratees:
        morceaux.append(BASES_RATEES)
    if verification is not None:
        if verification['ecarts'] or verification['manquants']:
            morceaux.append('Une partie de l’ancienne copie ne se relit pas. La HAKO la recopiera la '
                            'prochaine fois.')
        else:
            morceaux.append(f'Copie vérifiée{ESPACE}: tout se relit.')
    morceaux.append(FIN_DEBRANCHER if ferme else FIN_PAS_FERME)
    return ' '.join(morceaux)


def phrase_verification(resultat, ferme):
    if resultat['ecarts'] or resultat['manquants']:
        texte = ('Une partie de la copie de secours ne se relit pas. Vos photos sur la HAKO ne sont pas '
                 'touchées. La HAKO recopiera ces fichiers à la prochaine copie. Si cela revient, ce disque '
                 f'est peut-être abîmé{ESPACE}: essayez-en un autre.')
    else:
        relus = resultat['relus']
        mot = 'fichier relu' if relus <= 1 else 'fichiers relus'
        texte = f'Copie vérifiée aujourd’hui{ESPACE}: tout se relit ({nombre(relus)}{ESPACE}{mot}).'
    return f'{texte} {FIN_DEBRANCHER if ferme else FIN_PAS_FERME}'


def phrase_remise(nombres, ferme):
    morceaux = []
    photos, deja = nombres.get('photos', 0), nombres.get('deja_la', 0)
    if photos or deja:
        texte = f'{nombre(photos)}{ESPACE}photo' + ('s remises' if photos > 1 else ' remise')
        if deja:
            texte += f', {nombre(deja)}{ESPACE}étai' + ('ent' if deja > 1 else 't') + ' déjà là'
        morceaux.append(texte + '.')
    remis = nombres.get('fichiers', 0)
    if remis:
        morceaux.append(f'{nombre(remis)}{ESPACE}fichier' + ('s remis' if remis > 1 else ' remis')
                        + ' dans Mes fichiers.')
    if not morceaux:
        morceaux.append('Il n’y avait rien à remettre.')
    if nombres.get('refusees', 0) or nombres.get('illisibles', 0) or nombres.get('sautes', 0):
        morceaux.append('Quelques fichiers n’ont pas pu être remis. Ils restent sur le disque.')
    morceaux.append('Rien n’a été effacé dans la HAKO.')
    morceaux.append(FIN_DEBRANCHER if ferme else FIN_PAS_FERME)
    return ' '.join(morceaux)


def dossier_remise(date):
    return f'Remis depuis la copie du {date_lisible(date)}' if date else 'Remis depuis la copie de secours'


def entree_propre(entree):
    """Une ligne de copie.disques relue ; None si elle est abîmée (elle est oubliée)."""
    if not isinstance(entree, dict) or not IDENT_DISQUE.fullmatch(str(entree.get('id', ''))) \
            or not isinstance(entree.get('cle'), str):
        return None
    propre = {'id': entree['id'], 'cle': entree['cle'],
              'nom': entree['nom'] if isinstance(entree.get('nom'), str) else 'Disque de secours',
              'etat': entree['etat'] if entree.get('etat') in ETATS else None,
              'bases': entree.get('bases') is not False, 'controler': entree.get('controler') is True}
    for cle in ('ajoute', 'branche', 'copie', 'complete', 'verifie'):
        propre[cle] = entree[cle] if lire_date(entree.get(cle)) is not None else None
    for cle in ('total', 'libre'):
        valeur = entree.get(cle)
        entier = isinstance(valeur, int) and not isinstance(valeur, bool) and valeur >= 0
        propre[cle] = valeur if entier else None
    return propre


def options_personnes(gens, nom):
    """Options d'un champ « chez qui » : la personne du même prénom d'abord, puis « Ne pas les remettre »."""
    actives = [p for p in gens if not p.retiree]
    meme = [p for p in actives if p.prenom.casefold() == nom.casefold()]
    autres = [p for p in actives if p not in meme]
    prenoms = [p.prenom.casefold() for p in actives]

    def libelle(personne):
        # Deux personnes du même prénom : l'identifiant les distingue (« Léa (lea2) »).
        if prenoms.count(personne.prenom.casefold()) < 2:
            return personne.prenom
        return f'{personne.prenom} ({personne.adresse.split("@", 1)[0] or personne.etiquette or personne.id})'

    options = [{'valeur': p.id, 'libelle': libelle(p)} for p in meme]
    options.append({'valeur': AUCUN, 'libelle': 'Ne pas les remettre'})
    options += [{'valeur': p.id, 'libelle': libelle(p)} for p in autres]
    return options


# Le disque : fichiers lus et écrits sans jamais suivre un lien -------------------------------------------

def ouvrir_dossier(racine, parties, creer=False):
    """Descripteur du dossier racine/parties…, chaque élément ouvert sans suivre de lien ; OSError sinon."""
    descripteur = os.open(racine, O_DOSSIER)
    try:
        for partie in parties:
            if not composant_sur(partie):
                raise OSError(errno.EINVAL, 'nom de dossier refusé')
            try:
                suivant = os.open(partie, O_DOSSIER, dir_fd=descripteur)
            except FileNotFoundError:
                if not creer:
                    raise
                os.mkdir(partie, 0o755, dir_fd=descripteur)
                suivant = os.open(partie, O_DOSSIER, dir_fd=descripteur)
            os.close(descripteur)
            descripteur = suivant
    except BaseException:
        os.close(descripteur)
        raise
    return descripteur


def lire_json_sur(racine, parties, nom):
    """Un petit fichier JSON du disque (objet) ; None s'il manque, est un lien, est trop gros ou abîmé."""
    try:
        dossier = ouvrir_dossier(racine, parties)
    except OSError:
        return None
    try:
        # O_NONBLOCK : un tube nommé à ce nom (possible sur NTFS) bloquerait l'ouverture, et avec elle
        # le fil de veille ; ouvert sans attendre, il est refusé juste après (S_ISREG).
        descripteur = os.open(nom, os.O_RDONLY | O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dossier)
    except OSError:
        return None
    finally:
        os.close(dossier)
    try:
        mesure = os.fstat(descripteur)
        if not stat.S_ISREG(mesure.st_mode) or mesure.st_size > JSON_MAX:
            return None
        with os.fdopen(descripteur, 'rb') as fichier:
            descripteur = None
            donnees = json.loads(fichier.read(JSON_MAX + 1).decode('utf-8'))
    except (OSError, ValueError, RecursionError):
        # RecursionError : « [[[[… » assez profond fait sauter json, même sous JSON_MAX.
        return None
    finally:
        if descripteur is not None:
            os.close(descripteur)
    return donnees if isinstance(donnees, dict) else None


def ecrire_json_sur(racine, parties, nom, donnees):
    """Écrit un fichier JSON du disque en entier ou pas du tout (provisoire, fsync, renommage)."""
    texte = (json.dumps(donnees, ensure_ascii=False, indent=1, sort_keys=True) + '\n').encode('utf-8')
    dossier = ouvrir_dossier(racine, parties, creer=True)
    try:
        # Même forme que les provisoires du moteur : un reste est effacé au début de la copie suivante.
        provisoire = f'.{secrets.token_hex(8)}{moteur_copie.PARTIEL}'
        descripteur = os.open(provisoire, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o644,
                              dir_fd=dossier)
        with os.fdopen(descripteur, 'wb') as fichier:
            fichier.write(texte)
            fichier.flush()
            os.fsync(fichier.fileno())
        os.rename(provisoire, nom, src_dir_fd=dossier, dst_dir_fd=dossier)
        with contextlib.suppress(OSError):
            os.fsync(dossier)
    finally:
        os.close(dossier)


def sous_dossiers(racine, parties):
    """Noms des vrais dossiers (pas des liens, pas cachés) de racine/parties ; [] s'il ne se lit pas."""
    try:
        dossier = ouvrir_dossier(racine, parties)
    except OSError:
        return []
    noms = []
    try:
        with os.scandir(dossier) as lecture:
            for entree in lecture:
                with contextlib.suppress(OSError):
                    if not entree.name.startswith('.') and entree.is_dir(follow_symlinks=False):
                        noms.append(entree.name)
    except OSError:
        return []
    finally:
        os.close(dossier)
    return sorted(noms)


def compter_fichiers(racine, horloge, limite=COMPTE_MAX, duree=DUREE_COMPTE):
    """(fichiers vus, complet) sous racine, sans suivre de lien ; s'arrête à limite ou après duree."""
    fin = horloge() + duree
    vus, pile = 0, [str(racine)]
    while pile:
        dossier = pile.pop()
        try:
            with os.scandir(dossier) as lecture:
                for entree in lecture:
                    if vus >= limite or horloge() > fin:
                        return vus, False
                    with contextlib.suppress(OSError):
                        if entree.is_dir(follow_symlinks=False):
                            pile.append(entree.path)
                        elif entree.is_file(follow_symlinks=False):
                            vus += 1
        except OSError:
            continue
    return vus, True


# Les réglages du module -------------------------------------------------------------------------------

def connus(ctx):
    """Les disques de secours connus (deux au plus)."""
    with _VERROU:
        valeur = ctx.reglages.lire(CLE_DISQUES, [])
    lignes = [entree_propre(e) for e in (valeur if isinstance(valeur, list) else [])]
    return [e for e in lignes if e is not None][:MAX_DISQUES]


def derniere_complete(ctx):
    """Date ISO de la dernière copie complète sur l'un des disques de secours, ou None (page d'accueil)."""
    dates = [(lire_date(e['complete']), e['complete']) for e in connus(ctx) if e['complete']]
    return max(dates)[1] if dates else None


def _ecrire_connus(ctx, liste):
    ctx.reglages.ecrire(CLE_DISQUES, liste)


def _modifier(ctx, ident, **valeurs):
    with _VERROU:
        liste = connus(ctx)
        for entree in liste:
            if entree['id'] == ident:
                entree.update(valeurs)
        _ecrire_connus(ctx, liste)


def _connu(ctx, ident):
    return next((e for e in connus(ctx) if e['id'] == ident), None)


def numero_hako(ctx):
    """Numéro tiré au hasard une fois pour cette HAKO : un disque d'une autre HAKO se reconnaît."""
    with _VERROU:
        numero = ctx.reglages.lire(CLE_HAKO)
        if not (isinstance(numero, str) and IDENT_DISQUE.fullmatch(numero)):
            numero = secrets.token_hex(16)
            ctx.reglages.ecrire(CLE_HAKO, numero)
    return numero


def _date(ctx):
    return ctx.maintenant().isoformat(timespec='seconds')


# Les disques branchés ---------------------------------------------------------------------------------

def _branches(ctx):
    if ctx.disques is None:
        return []
    try:
        return list(ctx.disques.liste())
    except Exception as erreur:  # noqa: BLE001 : la carte se montre quand même, sans disque
        ctx.journal(f'copie : liste des disques impossible ({type(erreur).__name__})')
        return []


def _signature(disque):
    """Ce qui distingue un disque branché d'un autre (et du même, préparé ou changé entre-temps)."""
    parties = tuple((p.nom, p.systeme, p.uuid, p.taille) for p in getattr(disque, 'partitions', []) or [])
    texte = repr((disque.cle, disque.nom, getattr(disque, 'taille', 0), parties))
    return hashlib.sha256(texte.encode('utf-8', errors='replace')).hexdigest()


def element_branche(disque):
    return 'b' + hashlib.sha256(disque.cle.encode('utf-8', errors='replace')).hexdigest()[:16]


def _systeme(disque):
    principale = getattr(disque, 'principale', None)
    return getattr(principale, 'systeme', '') if principale is not None else ''


def _present(ctx, disque):
    return any(d.cle == disque.cle for d in _branches(ctx))


def _parti(ctx, disque):
    """Vrai seulement si la liste des disques se lit et que ce disque n'y est plus. Liste illisible
    (disques.liste_ou_rien) : il est peut-être encore là, et ouvert."""
    branches = None if ctx.disques is None else disques.liste_ou_rien(ctx.disques)
    return branches is not None and all(d.cle != disque.cle for d in branches)


def _travail_disque(ctx):
    """Vrai si un travail de ce module tourne (le disque est alors pris)."""
    courant = ctx.travaux.en_cours()
    return courant is not None and courant.get('sorte') in SORTES


def regarder(ctx, disque, compter=True):
    """Ce que contient un disque branché : identité, état de la copie, dossiers à remettre, fichiers vus.

    Ouvert en lecture seule, puis refermé s'il ne l'était pas avant. Gardé en mémoire tant que le disque
    ne change pas. None s'il ne s'ouvre pas.
    """
    signature = _signature(disque)
    with _MEMOIRE:
        vu = _REGARDS.get(signature)
    if vu is not None and (vu['fichiers'] is not None or not compter):
        return vu
    if not getattr(disque, 'lisible', False):
        return None
    if not _OUVERTURE.acquire(timeout=ATTENTE_OUVERTURE):
        return None
    try:
        return _regarder(ctx, disque, compter, signature)
    finally:
        _OUVERTURE.release()


def _regarder(ctx, disque, compter, signature):
    point = ctx.disques.point(disque)
    deja = est_monte(str(point))
    try:
        point = ctx.disques.monter(disque, False)
    except ErreurDisque as erreur:
        ctx.journal(f'copie : disque pas ouvert pour le regarder ({erreur.detail or "sans détail"})')
        return None
    vu = None
    try:
        if not est_monte(str(point)):
            return None
        identite = lire_json_sur(point, [DOSSIER, TECHNIQUE], IDENTITE)
        etat = lire_json_sur(point, [DOSSIER, TECHNIQUE], ETAT_COPIE) or {}
        photos = sous_dossiers(point, [DOSSIER, PHOTOS])
        fichiers = sous_dossiers(point, [DOSSIER, FICHIERS])
        if not (identite and IDENT_DISQUE.fullmatch(str(identite.get('id', '')))):
            identite = None
        vu = {'identite': identite,
              'date': etat.get('derniere_complete') or etat.get('fin'),
              'photos': photos, 'fichiers_dossiers': fichiers,
              'dossiers': sorted(set(photos) | set(fichiers))[:DOSSIERS_REMISE],
              'fichiers': None, 'complet': False}
        if compter:
            vu['fichiers'], vu['complet'] = compter_fichiers(point, time.monotonic)
    finally:
        # Un travail d'un autre module a pu commencer et se servir de ce disque ouvert : il reste ouvert
        # (en lecture seule, rien n'est perdu s'il est débranché).
        courant = ctx.travaux.en_cours()
        if not deja and (courant is None or courant.get('sorte') in SORTES):
            with contextlib.suppress(ErreurDisque):
                ctx.disques.demonter(disque)
    with _MEMOIRE:
        _REGARDS[signature] = vu
    return vu


def _oublier_regard(disque):
    with _MEMOIRE:
        _REGARDS.pop(_signature(disque), None)


def reconnaitre(ctx, disque, compter=False, adopter=False):
    """La ligne de copie.disques de ce disque branché, ou None.

    Un disque reconnu à son seul disque.json (clé changée : autre boîtier, numéro de série différent)
    n'est repris que sur demande (adopter, geste « C'est mon disque de secours ») : une simple copie de
    disque.json sur une clé ne doit pas suffire pour qu'elle reçoive toute la copie.
    compter : compter aussi les fichiers d'un disque inconnu (pour la carte : une seule ouverture).
    """
    for entree in connus(ctx):
        if entree['cle'] == disque.cle:
            return entree
    if not adopter:
        return None
    entree = a_reprendre(ctx, disque, compter=compter)
    if entree is not None:
        _modifier(ctx, entree['id'], cle=disque.cle)
        entree['cle'] = disque.cle
    return entree


def a_reprendre(ctx, disque, compter=False):
    """La ligne de copie.disques dont ce disque inconnu porte l'identité, si son propre disque n'est
    pas branché ; None sinon."""
    vu = regarder(ctx, disque, compter=compter) if getattr(disque, 'lisible', False) else None
    ident = (vu or {}).get('identite') or {}
    entree = _connu(ctx, ident.get('id')) if ident and not autre_hako(ctx, ident) else None
    if entree is None or any(d.cle == entree['cle'] for d in _branches(ctx)):
        return None
    return entree


# Ouvrir, fermer ---------------------------------------------------------------------------------------

def autre_hako(ctx, identite):
    """Vrai si l'identité lue sur un disque (disque.json) est celle d'un disque d'une autre HAKO."""
    return bool(identite) and identite.get('hako') != numero_hako(ctx)


def _garder_anciennes_bases(point, identite, jour):
    """Avant de changer l'identité d'un disque qui porte déjà des bases : elles sont rangées à part
    (.hako/bases-precedentes/<jour>-<ancien numéro>/), jamais écrasées par l'export suivant. OSError si
    elles n'ont pas pu être rangées (rien n'est alors écrit)."""
    trouvees = []
    for sous, nom in (('immich', 'immich.sql.gz'), ('nextcloud', 'nextcloud.sql.gz')):
        try:
            dossier = ouvrir_dossier(point, [DOSSIER, TECHNIQUE, sous])
        except FileNotFoundError:
            continue
        try:
            mesure = os.stat(nom, dir_fd=dossier, follow_symlinks=False)
        except FileNotFoundError:
            os.close(dossier)
            continue
        except BaseException:
            os.close(dossier)
            raise
        if stat.S_ISREG(mesure.st_mode):
            trouvees.append((dossier, nom))
        else:
            os.close(dossier)
    if not trouvees:
        return
    try:
        ancien = str((identite or {}).get('id', ''))
        base = f'{jour}-{ancien if IDENT_DISQUE.fullmatch(ancien) else "sans-identite"}'
        parent = ouvrir_dossier(point, [DOSSIER, TECHNIQUE, 'bases-precedentes'], creer=True)
        try:
            for numero in range(1, 100):
                rangement = base if numero == 1 else f'{base}-{numero}'
                try:
                    os.mkdir(rangement, 0o755, dir_fd=parent)
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError(errno.EEXIST, 'bases précédentes : trop de rangements')
            cible = os.open(rangement, O_DOSSIER, dir_fd=parent)
        finally:
            os.close(parent)
        try:
            for dossier, nom in trouvees:
                os.rename(nom, nom, src_dir_fd=dossier, dst_dir_fd=cible)
                with contextlib.suppress(OSError):
                    os.fsync(dossier)
            with contextlib.suppress(OSError):
                os.fsync(cible)
        finally:
            os.close(cible)
    finally:
        for dossier, _ in trouvees:
            os.close(dossier)


def _ouvrir(ctx, disque, ecriture):
    """Ouvre le disque ; refuse si ce n'est pas un vrai point de montage. Rend le point."""
    try:
        with _OUVERTURE:
            point = ctx.disques.monter(disque, ecriture)
    except ErreurDisque as erreur:
        ctx.journal(f'copie : disque pas ouvert ({erreur.detail or "sans détail"})')
        raise Refus(409, 'disque', erreur.message) from None
    if not est_monte(str(point)):
        ctx.journal('copie : point de montage absent, rien écrit')
        raise Refus(409, 'disque', PAS_OUVERT)
    return point


def _fermer(ctx, disque):
    """Ferme le disque (tout est écrit) ; vrai s'il est fermé et toujours branché."""
    try:
        with _OUVERTURE:
            ctx.disques.demonter(disque)
    except ErreurDisque as erreur:
        ctx.journal(f'attention : disque pas fermé ({erreur.detail or "sans détail"})')
        return False
    _oublier_regard(disque)
    return _present(ctx, disque)


def _apres_fermeture(ctx, disque, erreur, ferme=None):
    """L'erreur à lever par un travail qui a ouvert le disque, une fois celui-ci fermé (ferme : ce qu'a
    rendu _fermer ; None : le fermer maintenant).

    Disque pas fermé et pas parti (encore branché, ou liste des disques illisible) : la phrase finit par
    FIN_PAS_FERME, sans son conseil « Débranchez-le » (disques.sans_debranchez), la consigne est
    DEBRANCHER_NON ; une erreur qui n'est ni un Refus ni une Interruption (erreur d'E/S, défaut) devient
    un Refus qui le dit. Fermé, ou parti (débranché pendant le travail : DEBRANCHE_COPIE le dit déjà) :
    l'erreur telle quelle.
    """
    if ferme is None:
        ferme = _fermer(ctx, disque)
    if ferme or not isinstance(erreur, Exception) or _parti(ctx, disque):
        return erreur
    if isinstance(erreur, Refus):
        message = f'{disques.sans_debranchez(erreur.message)} {FIN_PAS_FERME}'
        nouvelle = Refus(erreur.statut, erreur.code, message, **erreur.plus)
    elif isinstance(erreur, Interruption):
        nouvelle = Interruption(f'{str(erreur) or PHRASE_ARRETE} {FIN_PAS_FERME}')
    else:
        # Seuls les messages d'Echec sont sûrs (comme travaux) ; les autres peuvent citer un nom de fichier.
        detail = str(erreur) if isinstance(erreur, Echec) else type(erreur).__name__
        ctx.journal(f'copie : travail pas allé au bout ({detail})')
        nouvelle = Refus(500, 'rate', f'{PHRASE_RATE} {FIN_PAS_FERME}')
    return avec_consigne(nouvelle, DEBRANCHER_NON)


def oublier_consigne(ctx, sauf=None):
    """Plus aucun disque branché (sauf, la clé de celui qu'on vient de débrancher, ne compte pas) : la
    consigne de fin des travaux de ce module ne vaut plus (travaux.oublier_consigne).

    Un autre disque encore branché la garde : la consigne ne dit pas de quel disque elle parle, et mieux
    vaut un « Ne débranchez pas encore » de trop qu'un disque ouvert débranché. Liste illisible
    (montages illisibles compris : disques.liste_ou_rien) : rien.
    """
    if ctx.disques is None:
        return
    branches = disques.liste_ou_rien(ctx.disques)
    if branches is not None and not any(d.cle != sauf for d in branches):
        ctx.travaux.oublier_consigne(SORTES)


def _controler(ctx, disque):
    """Contrôle léger d'un disque débranché en pleine copie (disques.reparer), disque fermé avant."""
    ferme = False
    try:
        with _OUVERTURE:
            ctx.disques.demonter(disque)
            ferme = True
            verdict = ctx.disques.reparer(disque)
    except ErreurDisque as erreur:
        ctx.journal(f'copie : contrôle du disque refusé ({erreur.detail or "sans détail"})')
        # Pas fermé : la phrase (disques.FERMETURE) dit de ne pas le débrancher, la consigne aussi.
        raise avec_consigne(Refus(409, 'disque', erreur.message), None if ferme else DEBRANCHER_NON) from None
    ctx.journal(f'copie : disque contrôlé ({"réparé" if verdict == "repare" else "propre"})')


def _erreur_ecriture(ctx, erreur):
    ctx.journal(f'copie : écriture sur le disque impossible ({errno.errorcode.get(erreur.errno, "inconnu")})')
    if erreur.errno == errno.ENOSPC:
        return Refus(409, 'plein', moteur_copie.PLEIN)
    return Refus(409, 'disque', moteur_copie.PROBLEME)


# Les personnes ---------------------------------------------------------------------------------------

def lire_gens(ctx):
    """(Personne…, comptes de Nextcloud) ; Echec si l'une des deux listes ne se lit pas."""
    gens = lire_comptes(ctx.immich_sql(SQL_COMPTES))
    if not any(not p.retiree for p in gens):
        raise Echec('photos : aucune personne lue')
    sortie = personnes.occ(ctx, 'user:list', '--output=json', quoi='liste des comptes')
    fichiers = lire_comptes_fichiers(sortie)
    return gens, fichiers


def _sources(ctx, systeme):
    try:
        gens, fichiers = lire_gens(ctx)
    except Echec as erreur:
        ctx.journal(f'copie : liste des personnes illisible ({erreur})')
        raise Refus(503, 'personnes', PERSONNES_ILLISIBLES) from None
    # Un retrait dont le compte est encore actif dans Immich (retrait pas allé au bout) ne sort pas la
    # personne de la copie : ses dossiers iraient sinon dans « Anciennes versions ».
    actifs = {p.adresse.lower() for p in gens if not p.retiree}
    retraits = {str(r.get('identifiant', '')).lower() for r in personnes.retraits(ctx)} - actifs
    retraits.discard('')
    dossier = ctx.chemins.immich / 'library' / 'library'
    try:
        with os.scandir(dossier) as lecture:
            noms = [e.name for e in lecture if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        noms = []
    except OSError:
        ctx.journal('copie : dossier des photos illisible')
        raise Refus(503, 'personnes', PERSONNES_ILLISIBLES) from None
    return sources_copie(gens, fichiers, noms, ctx.chemins, systeme, frozenset(retraits))


# Les bases --------------------------------------------------------------------------------------------

def exporter_base(ctx, projet, service, point, parties, nom, arret, quoi):
    """pg_dump d'une base, compressé par gzip dans le service, écrit en « .partiel » puis renommé."""
    try:
        conteneur = ctx.docker.conteneur(projet, service)
    except subprocess.TimeoutExpired:
        raise Echec(f'{quoi} : conteneur introuvable (délai)') from None
    except OSError as erreur:
        raise Echec(f'{quoi} : commande docker impossible ({type(erreur).__name__})') from None
    commande = [getattr(ctx.docker, 'commande', 'docker'), 'exec', '-i', conteneur, 'sh', '-c', SCRIPT_EXPORT]
    dossier = ouvrir_dossier(point, parties, creer=True)
    partiel = nom + '.partiel'
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(partiel, dir_fd=dossier)
        try:
            programme = subprocess.Popen(commande, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
        except OSError as erreur:
            raise Echec(f'{quoi} : commande docker impossible ({type(erreur).__name__})') from None
        minuteur = threading.Timer(DELAI_BASE, programme.kill)
        minuteur.daemon = True
        minuteur.start()
        arrete = fini = False
        try:
            descripteur = os.open(partiel, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o644,
                                  dir_fd=dossier)
            with os.fdopen(descripteur, 'wb') as brut:
                with gzip.GzipFile(filename='', mode='wb', fileobj=brut, mtime=0) as compresse:
                    while bloc := programme.stdout.read(BLOC):
                        compresse.write(bloc)
                        if arret():
                            arrete = True
                            break
                    else:
                        fini = True
                brut.flush()
                os.fsync(brut.fileno())
        finally:
            minuteur.cancel()
            if not fini and programme.poll() is None:
                programme.kill()
            programme.stdout.close()
            code = programme.wait()
        if arrete:
            raise Interruption(moteur_copie.ARRET)
        if code != 0:
            raise Echec(f'{quoi} : export refusé (code {code})')
        os.rename(partiel, nom, src_dir_fd=dossier, dst_dir_fd=dossier)
        partiel = None
        with contextlib.suppress(OSError):
            os.fsync(dossier)
    finally:
        if partiel is not None:
            with contextlib.suppress(OSError):
                os.unlink(partiel, dir_fd=dossier)
        os.close(dossier)


def couper_maintenance(ctx):
    """Sort Nextcloud du mode maintenance ; vrai si c'est fait (sinon noté, et réessayé par la veille)."""
    try:
        personnes.occ(ctx, 'maintenance:mode', '--off', quoi='fin du mode maintenance')
    except Echec as erreur:
        ctx.journal(f'attention : Nextcloud reste en maintenance ({erreur}), nouvel essai dans une minute')
        ctx.reglages.ecrire(CLE_MAINTENANCE, True)
        return False
    if ctx.reglages.lire(CLE_MAINTENANCE) is not None:
        ctx.reglages.retirer(CLE_MAINTENANCE)
    return True


def sauver_bases(ctx, point, arret):
    """Les deux bases sur le disque ; rend le nombre de bases pas copiées (la copie des fichiers suit)."""
    ratees = 0
    try:
        exporter_base(ctx, comptes.PROJET_IMMICH, 'database', point, [DOSSIER, TECHNIQUE, 'immich'],
                      'immich.sql.gz', arret, 'base des photos')
    except Echec as erreur:
        ctx.journal(f'copie : base pas copiée ({erreur})')
        ratees += 1
    try:
        try:
            etat = json.loads(personnes.occ(ctx, 'status', '--output=json', quoi='état') or '{}')
        except ValueError:
            raise Echec('Nextcloud : état illisible') from None
        if not isinstance(etat, dict) or etat.get('maintenance') is not False:
            # Déjà en maintenance (mise à jour en cours ?) : la HAKO n'y touche pas.
            raise Echec('Nextcloud : déjà en maintenance ou état inconnu')
        try:
            # Noté avant : après une coupure de courant pendant l'export, la veille du redémarrage sait
            # que Nextcloud est resté en maintenance à cause de la HAKO, et l'en sort.
            ctx.reglages.ecrire(CLE_MAINTENANCE, True)
            personnes.occ(ctx, 'maintenance:mode', '--on', quoi='mode maintenance')
            exporter_base(ctx, comptes.PROJET_NEXTCLOUD, 'db', point, [DOSSIER, TECHNIQUE, 'nextcloud'],
                          'nextcloud.sql.gz', arret, 'base des fichiers')
        finally:
            couper_maintenance(ctx)
    except Echec as erreur:
        ctx.journal(f'copie : base pas copiée ({erreur})')
        ratees += 1
    return ratees


# La copie ---------------------------------------------------------------------------------------------

def _actuel(ctx, cle):
    """Le disque branché qui a cette clé, ou Refus."""
    disque = next((d for d in _branches(ctx) if d.cle == cle), None)
    if disque is None:
        raise Refus(409, 'debranche', disques.DEBRANCHE)
    return disque


def a_refaire(entree, copie_en_cours):
    """Vrai si la dernière copie de ce disque est à refaire (« en cours » sans copie qui tourne : coupée ;
    ou bases pas copiées en entier)."""
    return entree['etat'] in ('a refaire', 'ratee', 'interrompue') \
        or (entree['etat'] == 'en cours' and not copie_en_cours) \
        or (entree['bases'] is False and not copie_en_cours)


def _copie_en_cours(ctx):
    courant = ctx.travaux.en_cours()
    return courant is not None and courant.get('sorte') == SORTE


def dernier_branchement(entree):
    """Dernière fois que le disque a été vu branché : branchement, ou copie (un disque laissé branché)."""
    dates = [lire_date(entree[cle]) for cle in ('branche', 'copie', 'ajoute') if entree.get(cle)]
    dates = [d for d in dates if d is not None]
    return max(dates) if dates else None


def _verification_due(entree, maintenant):
    verifie = lire_date(entree.get('verifie'))
    return verifie is None or maintenant - verifie >= VERIFICATION


def faire_copie(ctx, disque, entree, avancement, arret, point=None):
    """La copie de secours sur un disque connu ; rend {'phrase', 'nombres'} pour le travail."""
    systeme = _systeme(disque)
    avancement(etape=moteur_copie.ETAPE_PREPARATION, phrase='Préparation de la copie.')
    try:
        sources = _sources(ctx, systeme)
    except Refus as refus:
        if point is None:
            raise
        raise _apres_fermeture(ctx, disque, refus) from None
    if point is None:
        if entree.get('controler'):
            _controler(ctx, disque)
        point = _ouvrir(ctx, disque, True)
        identite = lire_json_sur(point, [DOSSIER, TECHNIQUE], IDENTITE) or {}
        if identite.get('id') != entree['id']:
            raise _apres_fermeture(ctx, disque, Refus(409, 'autre_disque', AUTRE_DISQUE))
    _modifier(ctx, entree['id'], controler=True, etat='en cours')
    ferme, etat = None, 'ratee'
    try:
        try:
            ratees = sauver_bases(ctx, point, arret)
            if not est_monte(str(point)):
                raise Interruption(DEBRANCHE_COPIE)
            bilan = moteur_copie.copie_de_secours(sources, point, systeme, ctx.maintenant(), avancement,
                                                  arret, interruption=Interruption)
            verification = None
            if bilan['etat'] == 'complete' and _verification_due(entree, ctx.maintenant()):
                verification = moteur_copie.verifier_echantillon(point, None, PART_VERIFICATION, ALEA(),
                                                                 avancement, arret, date=ctx.maintenant(),
                                                                 interruption=Interruption)
                if verification['ecarts'] or verification['manquants']:
                    bilan['etat'] = 'a refaire'
            total, libre = moteur_copie.place(point)
        except Interruption:
            etat = 'interrompue'
            if _parti(ctx, disque):
                raise Interruption(DEBRANCHE_COPIE) from None
            raise
        except ErreurCopie as erreur:
            ctx.journal(f'copie : pas allée au bout ({erreur.detail})')
            if _parti(ctx, disque):
                etat = 'interrompue'
                raise Interruption(DEBRANCHE_COPIE) from None
            raise Refus(409, erreur.cause, erreur.message) from None
        except OSError as erreur:
            if _parti(ctx, disque):
                etat = 'interrompue'
                raise Interruption(DEBRANCHE_COPIE) from None
            raise _erreur_ecriture(ctx, erreur) from None
        etat = bilan['etat']
        if ratees and etat == 'complete':
            etat = 'a refaire'      # les bases des photos ou des fichiers manquent : pas une copie complète
    except Exception as erreur:  # noqa: BLE001 : Interruption, Refus, ou erreur inattendue
        ferme = _fermer(ctx, disque)
        raise _apres_fermeture(ctx, disque, erreur, ferme) from None
    finally:
        if ferme is None:
            ferme = _fermer(ctx, disque)
        _modifier(ctx, entree['id'], etat=etat, copie=_date(ctx), **({'controler': False} if ferme else {}))
    maintenant = _date(ctx)
    changes = {'total': total, 'libre': libre, 'bases': ratees == 0}
    if etat == 'complete':
        changes['complete'] = maintenant
    if verification is not None:
        changes['verifie'] = maintenant
    _modifier(ctx, entree['id'], **changes)
    ctx.historique('copie de secours faite', fichiers=bilan['fichiers'], copies=bilan['copies'])
    nombres = {cle: bilan.get(cle, 0) for cle in ('fichiers', 'copies', 'octets', 'de_cote',
                                                   'ecarts_restants', 'trop_gros', 'illisibles', 'duree')}
    nombres['bases_ratees'] = ratees
    if verification is not None:
        nombres['relus'] = verification['relus']
    return {'phrase': phrase_copie(bilan, ratees, verification, ferme), 'nombres': nombres,
            'debrancher': consigne(ferme)}


def lancer_copie(ctx, entree, disque):
    """Lance la copie d'un disque de secours connu, branché (Refus « occupe » si un travail tourne)."""
    cle = disque.cle

    def travail(avancement, arret):
        actuel = _actuel(ctx, cle)
        return faire_copie(ctx, actuel, _connu(ctx, entree['id']) or entree, avancement, arret)

    titre = TITRE_PREMIERE if not entree.get('copie') else TITRE_COPIE
    return ctx.travaux.lancer(SORTE, titre, travail, debrancher=DEBRANCHER)


def lancer_nouveau(ctx, vu, nom, effacer):
    """Fait d'un disque branché un disque de secours (après l'avoir préparé si effacer), puis copie."""

    def travail(avancement, arret):
        avancement(etape=moteur_copie.ETAPE_PREPARATION, phrase='Préparation du disque.')
        if len(connus(ctx)) >= MAX_DISQUES:
            raise Refus(409, 'deux_disques', DEJA_DEUX)
        _sources(ctx, 'exfat')      # rien n'est effacé ni écrit si la liste des personnes ne se lit pas
        if effacer:
            try:
                disque = ctx.disques.preparer(vu, disques.NOM_PARTITION)
            except ErreurDisque as erreur:
                ctx.journal(f'copie : disque pas préparé ({erreur.detail or "sans détail"})')
                with _MEMOIRE:
                    _MONTRES.pop(element_branche(vu), None)   # la page montrera ce qu'il contient vraiment
                raise Refus(409, 'disque', erreur.message) from None
            ctx.historique('disque préparé')
        else:
            disque = _actuel(ctx, vu.cle)
        _oublier_regard(disque)
        point = _ouvrir(ctx, disque, True)
        ancienne = lire_json_sur(point, [DOSSIER, TECHNIQUE], IDENTITE)
        if autre_hako(ctx, ancienne):
            # Lu de nouveau, disque ouvert : la copie d'une autre HAKO n'est jamais remplacée.
            raise _apres_fermeture(ctx, disque, Refus(409, 'autre_hako', AUTRE_HAKO))
        entree = {'id': secrets.token_hex(16), 'cle': disque.cle, 'nom': nom, 'ajoute': _date(ctx),
                  'branche': _date(ctx), 'copie': None, 'complete': None, 'etat': None, 'total': None,
                  'libre': None, 'verifie': None, 'bases': True, 'controler': False}
        try:
            # L'identité change : les bases déjà sur le disque sont rangées à part, jamais écrasées.
            _garder_anciennes_bases(point, ancienne, ctx.maintenant().date().isoformat())
            ecrire_json_sur(point, [DOSSIER, TECHNIQUE], IDENTITE,
                            {'version': 1, 'id': entree['id'], 'hako': numero_hako(ctx),
                             'nom_hako': socket.gethostname(), 'date': entree['ajoute']})
        except OSError as erreur:
            raise _apres_fermeture(ctx, disque, _erreur_ecriture(ctx, erreur)) from None
        with _VERROU:
            liste = connus(ctx)
            if len(liste) >= MAX_DISQUES:
                raise _apres_fermeture(ctx, disque, Refus(409, 'deux_disques', DEJA_DEUX))
            _ecrire_connus(ctx, [*liste, entree])
        ctx.historique('disque de secours ajouté')
        ctx.journal('copie : disque de secours ajouté')
        return faire_copie(ctx, disque, entree, avancement, arret, point=point)

    return ctx.travaux.lancer(SORTE, TITRE_PREMIERE, travail, debrancher=DEBRANCHER)


def lancer_verification(ctx, entree, disque):
    cle = disque.cle

    def travail(avancement, arret):
        actuel = _actuel(ctx, cle)
        if (_connu(ctx, entree['id']) or entree).get('controler'):
            _controler(ctx, actuel)
        point = _ouvrir(ctx, actuel, True)
        ferme = None
        try:
            identite = lire_json_sur(point, [DOSSIER, TECHNIQUE], IDENTITE) or {}
            if identite.get('id') != entree['id']:
                raise Refus(409, 'autre_disque', AUTRE_DISQUE)
            _modifier(ctx, entree['id'], controler=True)
            manifeste = moteur_copie.lire_manifeste(point)
            if not manifeste:
                raise Refus(409, 'vide', PAS_DE_COPIE)
            try:
                resultat = moteur_copie.verifier_echantillon(point, manifeste, PART_VERIFICATION, ALEA(),
                                                             avancement, arret, date=ctx.maintenant(),
                                                             interruption=Interruption)
            except ErreurCopie as erreur:
                ctx.journal(f'copie : vérification pas allée au bout ({erreur.detail})')
                if _parti(ctx, actuel):
                    raise Interruption(DEBRANCHE_TRAVAIL) from None
                raise Refus(409, erreur.cause, erreur.message) from None
        except Exception as erreur:  # noqa: BLE001 : Interruption, Refus, ou erreur inattendue
            ferme = _fermer(ctx, actuel)
            raise _apres_fermeture(ctx, actuel, erreur, ferme) from None
        finally:
            if ferme is None:
                ferme = _fermer(ctx, actuel)
            if ferme:
                _modifier(ctx, entree['id'], controler=False)
        changes = {'verifie': _date(ctx)}
        if resultat['ecarts'] or resultat['manquants']:
            changes['etat'] = 'a refaire'
        _modifier(ctx, entree['id'], **changes)
        ctx.historique('copie de secours vérifiée', relus=resultat['relus'],
                       ecarts=resultat['ecarts'] + resultat['manquants'])
        return {'phrase': phrase_verification(resultat, ferme), 'nombres': resultat,
                'debrancher': consigne(ferme)}

    return ctx.travaux.lancer(SORTE_VERIFICATION, TITRE_VERIFICATION, travail, debrancher=DEBRANCHER)


# La remise --------------------------------------------------------------------------------------------

def remettre_fichiers(ctx, point, nom, uid, date, avancement, arret):
    """Fichiers/<nom> du disque → « Remis depuis la copie du … » de la personne ; rend le bilan du moteur."""
    base = ctx.chemins.nextcloud / 'html' / 'data' / uid / 'files'
    try:
        mesure = os.lstat(base)
    except OSError:
        return None
    if not stat.S_ISDIR(mesure.st_mode):
        return None
    try:
        os.close(ouvrir_dossier(point, [DOSSIER, FICHIERS, nom]))
    except OSError:
        return None
    dossier = dossier_remise(date)
    bilan = moteur_copie.copier_vers_hako(point / DOSSIER / FICHIERS / nom, base / dossier, avancement, arret,
                                          interruption=Interruption,
                                          proprietaire=(mesure.st_uid, mesure.st_gid),
                                          noms=exports_fichiers.nom_pour_nextcloud,
                                          tient=moteur_copie.garde_place(
                                              lambda: moteur_copie.libre(ctx.chemins.nextcloud)))
    try:
        personnes.occ(ctx, 'files:scan', f'--path=/{uid}/files/{dossier}', quoi='analyse des fichiers remis')
    except Echec as erreur:
        ctx.journal(f'copie : fichiers remis pas encore vus par Nextcloud ({erreur})')
    return bilan


def remettre_photos(ctx, point, nom, id_compte, avancement, arret):
    try:
        os.close(ouvrir_dossier(point, [DOSSIER, PHOTOS, nom]))
    except OSError:
        return None
    envoi = _envoi()
    fichiers = envoi.lister_medias(point / DOSSIER / PHOTOS / nom, arret)
    return envoi.envoyer(ctx, id_compte, fichiers, avancement, arret, nom='remise',
                         tient=moteur_copie.garde_place(lambda: moteur_copie.libre(ctx.chemins.immich)))


def lancer_remise(ctx, disque, vu, choix):
    """choix : {nom du dossier sur le disque : id du compte d'Immich}. Disque ouvert en lecture seule."""
    cle = disque.cle
    date = lire_date(vu.get('date'))

    def travail(avancement, arret):
        avancement(etape=moteur_copie.ETAPE_PREPARATION, phrase='Préparation de la remise.')
        try:
            gens, fichiers = lire_gens(ctx)
        except Echec as erreur:
            ctx.journal(f'copie : liste des personnes illisible ({erreur})')
            raise Refus(503, 'personnes', PERSONNES_ILLISIBLES) from None
        par_id = {p.id: p for p in gens if not p.retiree}
        uids = {uid.lower(): uid for uid in fichiers if composant_sur(uid)}
        actuel = _actuel(ctx, cle)
        point = _ouvrir(ctx, actuel, False)
        nombres = dict.fromkeys(('photos', 'deja_la', 'refusees', 'illisibles', 'fichiers', 'sautes'), 0)
        ferme = None
        try:
            try:
                for nom, ident in choix.items():
                    personne = par_id.get(ident)
                    if personne is None:
                        continue
                    if nom in vu['photos']:
                        rendu = remettre_photos(ctx, point, nom, personne.id, avancement, arret)
                        if rendu:
                            nombres['photos'] += rendu.get('envoyees', 0)
                            for cle_rendu in ('deja_la', 'refusees', 'illisibles'):
                                nombres[cle_rendu] += rendu.get(cle_rendu, 0)
                    uid = uids.get(personne.adresse.lower())
                    if nom in vu['fichiers_dossiers'] and uid is not None:
                        rendu = remettre_fichiers(ctx, point, nom, uid, date, avancement, arret)
                        if rendu:
                            nombres['fichiers'] += rendu.get('copies', 0)
                            nombres['sautes'] += rendu.get('sautes', 0) + rendu.get('illisibles', 0)
            except ErreurCopie as erreur:
                ctx.journal(f'copie : remise pas allée au bout ({erreur.detail})')
                raise Refus(409, erreur.cause, erreur.message) from None
            except Echec as erreur:
                # Immich ne répond plus, la clé de l'envoi n'a pas pu être créée, ou plus de place.
                ctx.journal(f'copie : remise des photos pas allée au bout ({erreur})')
                if str(erreur) == 'photos : plus de place':
                    raise Refus(507, 'place', PHOTOS_SANS_PLACE) from None
                raise Refus(503, 'photos', PHOTOS_PAS_REMISES) from None
            except OSError:
                if _parti(ctx, actuel):
                    raise Interruption(DEBRANCHE_TRAVAIL) from None
                raise
        except Exception as erreur:  # noqa: BLE001 : Interruption, Refus, ou erreur inattendue
            ferme = _fermer(ctx, actuel)
            raise _apres_fermeture(ctx, actuel, erreur, ferme) from None
        finally:
            if ferme is None:
                ferme = _fermer(ctx, actuel)
        ctx.historique('photos et fichiers remis', photos=nombres['photos'], fichiers=nombres['fichiers'])
        return {'phrase': phrase_remise(nombres, ferme), 'nombres': nombres, 'debrancher': consigne(ferme)}

    return ctx.travaux.lancer(SORTE_REMISE, TITRE_REMISE, travail, debrancher=DEBRANCHER)


# Les cartes -------------------------------------------------------------------------------------------

def _etat_carte(liste, ctx):
    maintenant = ctx.maintenant()
    courant = ctx.travaux.en_cours()
    if courant is not None and courant.get('sorte') == SORTE:
        return {'niveau': 'attente', 'phrase': 'Copie en cours.'}
    if not liste:
        return {'niveau': 'attente', 'phrase': 'Pas encore de disque de secours.'}
    completes = [lire_date(e['complete']) for e in liste if e['complete']]
    if not completes:
        return {'niveau': 'attention', 'phrase': 'Aucune copie complète pour l’instant.'}
    derniere = max(completes)
    phrase = f'Dernière copie complète{ESPACE}: {quand(derniere, maintenant)}.'
    if any(a_refaire(e, False) for e in liste):
        return {'niveau': 'attention', 'phrase': phrase + ' Une copie est à refaire.'}
    if maintenant - derniere >= RAPPEL_COPIE:
        return {'niveau': 'attention', 'phrase': phrase}
    return {'niveau': 'ok', 'phrase': phrase}


def _place_conseillee(ctx):
    try:
        mesure = os.statvfs(ctx.chemins.immich)
    except OSError:
        return None
    return moteur_copie.conseil_disque((mesure.f_blocks - mesure.f_bfree) * mesure.f_frsize)


def _champs_remise(gens, vu):
    return [{'id': f'p{rang}', 'type': 'choix',
             'libelle': f'Photos et fichiers de «{ESPACE}{nom}{ESPACE}»{ESPACE}: chez qui{ESPACE}?',
             'options': options_personnes(gens, nom)}
            for rang, nom in enumerate(vu['dossiers'], 1)]


def _action_remettre(gens, vu):
    if not vu or not vu['dossiers'] or gens is None:
        return []
    return [{'id': 'remettre', 'libelle': 'Remettre des photos et des fichiers depuis ce disque',
             'style': 'normal', 'champs': _champs_remise(gens, vu),
             'confirmer': {'titre': 'Remettre des photos et des fichiers dans la HAKO',
                           'texte': ('Les photos vont chez la personne choisie. La HAKO saute celles '
                                     'qu’elle a déjà. Les fichiers vont dans un dossier «' + ESPACE
                                     + dossier_remise(lire_date(vu.get('date'))) + ESPACE + '». Rien '
                                     'n’est effacé ni remplacé dans la HAKO.'),
                           'bouton': 'Remettre'}}]


def _texte_connu(entree, branche, maintenant, copie_en_cours=False, date_dans_la_carte=False):
    """date_dans_la_carte : un seul disque, et l'état de la carte dit déjà sa dernière copie complète."""
    morceaux = ['Branché.' if branche else 'Pas branché.']
    if entree['complete']:
        if not date_dans_la_carte:
            complete = quand(lire_date(entree['complete']), maintenant)
            morceaux.append(f'Dernière copie complète{ESPACE}: {complete}.')
    elif not entree['copie']:
        morceaux.append('Pas encore de copie.')
    if a_refaire(entree, copie_en_cours):
        morceaux.append('La dernière copie est à refaire.')
        if entree['bases'] is False:
            morceaux.append(BASES_RATEES)
    if entree['libre'] is not None:
        morceaux.append(f'Place libre{ESPACE}: {taille_lisible(entree["libre"])}.')
    vu_le = dernier_branchement(entree)
    if not branche and vu_le is not None:
        morceaux.append(f'Dernier branchement{ESPACE}: {quand(vu_le, maintenant)}.')
    return ' '.join(morceaux)


def _actions_connu(ctx, entree, disque, gens):
    oublier = {'id': 'oublier', 'libelle': 'Ne plus utiliser ce disque', 'style': 'danger', 'champs': [],
               'annulable': 'Retrait de ce disque de secours',
               'confirmer': {'titre': 'Ne plus utiliser ce disque',
                             'texte': ('Ce disque ne sera plus le disque de secours. La copie qu’il contient '
                                       'reste dessus, jusqu’à ce que vous l’effaciez.'),
                             'bouton': 'Ne plus l’utiliser'}}
    if disque is None:
        return [oublier]
    refaire = a_refaire(entree, _copie_en_cours(ctx))
    actions = [{'id': 'copier', 'libelle': 'Recommencer la copie' if refaire else 'Copier maintenant',
                'style': 'principal', 'confirmer': None, 'champs': []},
               {'id': 'verifier', 'libelle': 'Vérifier la copie maintenant', 'style': 'normal',
                'confirmer': None, 'champs': []}]
    if not _travail_disque(ctx):
        actions += _action_remettre(gens, regarder(ctx, disque, compter=False))
    actions += [dict(ACTION_DEBRANCHER), oublier]
    return actions


def _element_branche(ctx, disque, gens, plein):
    taille = taille_lisible(disque.taille)
    titre = f'Disque de {taille}' + (f' ({disque.modele})' if getattr(disque, 'modele', '') else '')
    actions = []
    if getattr(disque, 'protege', False):
        return {'id': element_branche(disque), 'titre': titre, 'texte': disques.PROTEGE, 'etat': None,
                'actions': []}
    vu = regarder(ctx, disque) if getattr(disque, 'lisible', False) and not _travail_disque(ctx) else None
    if not getattr(disque, 'lisible', False):
        texte = ('La HAKO ne sait pas lire ce disque. Elle peut le préparer pour en faire son disque de '
                 'secours, mais tout ce qu’il contient sera effacé.')
        contenu = taille
    elif vu is None:
        texte = 'La HAKO n’a pas pu regarder ce que contient ce disque.'
        contenu = taille
    else:
        vus = fichiers_lisibles(vu['fichiers'], vu['complet'])
        texte = f'Ce disque contient {vus}.'
        if autre_hako(ctx, vu.get('identite')):
            texte += ' ' + AUTRE_HAKO
        elif vu['identite']:
            texte += ' Il porte une copie de secours de cette HAKO.'
        contenu = f'{vus}, {taille}'
    reprendre = a_reprendre(ctx, disque) if vu is not None else None
    if reprendre is not None:
        actions.append({'id': 'reprendre', 'libelle': 'C’est mon disque de secours', 'style': 'principal',
                        'champs': [],
                        'confirmer': {'titre': 'Reprendre ce disque de secours',
                                      'texte': (f'Ce disque porte la copie de secours «{ESPACE}'
                                                f'{reprendre["nom"]}{ESPACE}». La HAKO s’en servira de '
                                                'nouveau pour sa copie. Ne le faites que si c’est bien '
                                                'votre disque. ' + SANS_PROTECTION),
                                      'bouton': 'Reprendre ce disque'}})
    elif plein:
        texte += ' ' + DEJA_DEUX
    else:
        champ_nom = {'id': 'nom', 'libelle': 'Nom du disque', 'type': 'texte', 'aide': AIDE_NOM}
        # « Utiliser » réécrirait l'identité et les bases d'une autre HAKO, et rangerait ses photos dans
        # « Anciennes versions » (effaçables) : jamais proposé pour un tel disque (le travail refuse aussi).
        if getattr(disque, 'lisible', False) and not (vu and autre_hako(ctx, vu.get('identite'))):
            actions.append({'id': 'utiliser', 'libelle': 'Utiliser ce disque pour la copie de secours',
                            'style': 'principal', 'champs': [champ_nom],
                            'confirmer': {'titre': 'Utiliser ce disque pour la copie de secours',
                                          'texte': ('La HAKO range sa copie dans un dossier HAKO, à côté de '
                                                    'ce que contient déjà ce disque. Rien n’est effacé. '
                                                    + SANS_PROTECTION),
                                          'bouton': 'Utiliser ce disque'}})
        actions.append({'id': 'preparer', 'libelle': 'Préparer ce disque', 'style': 'danger',
                        'champs': [champ_nom], 'annulable': 'Effacement du disque',
                        'confirmer': {'titre': 'Préparer ce disque',
                                      'texte': (f'Tout ce que contient ce disque sera effacé{ESPACE}: '
                                                f'{contenu}. La HAKO y copiera ensuite vos photos, vos '
                                                'vidéos et vos fichiers. ' + SANS_PROTECTION),
                                      'bouton': 'Effacer et préparer le disque', 'taper': 'EFFACER'}})
    if vu is not None and (vu['identite'] or vu['dossiers']):
        actions += _action_remettre(gens, vu)
    if not _travail_disque(ctx):
        # FIN_PAS_FERME le nomme : un refus (autre HAKO, écriture impossible…) laisse le disque ici.
        actions.append(dict(ACTION_DEBRANCHER))
    return {'id': element_branche(disque), 'titre': titre, 'texte': texte, 'etat': None, 'actions': actions}


def _gens_ou_rien(ctx):
    try:
        return lire_comptes(ctx.immich_sql(SQL_COMPTES))
    except Echec as erreur:
        ctx.journal(f'copie : liste des personnes illisible ({erreur})')
        return None


def cartes(ctx):
    maintenant = ctx.maintenant()
    branches = _branches(ctx)
    gardees = {_signature(d) for d in branches}
    with _MEMOIRE:
        for signature in [s for s in _REGARDS if s not in gardees]:
            del _REGARDS[signature]     # disque parti : regardé de nouveau s'il revient
    liste = connus(ctx)
    par_entree, inconnus = {}, []
    for disque in branches:
        entree = reconnaitre(ctx, disque, compter=not _travail_disque(ctx))
        if entree is not None:
            par_entree[entree['id']] = disque
        else:
            inconnus.append(disque)
    liste = connus(ctx)        # une clé a pu changer
    gens = _gens_ou_rien(ctx) if branches else None
    # Le texte de la rubrique dit déjà à quoi sert la copie : la carte ne le répète que sans disque.
    texte = ''
    if not liste:
        conseil = _place_conseillee(ctx)
        texte = (TEXTE_CARTE + ' Branchez un disque dur externe, qui se branche en USB'
                 + (f', d’au moins {taille_lisible(conseil)}.' if conseil else '.'))
    etat_carte = _etat_carte(liste, ctx)
    seul = len(liste) == 1 and etat_carte['phrase'].startswith('Dernière copie complète')
    elements = [{'id': e['id'], 'titre': e['nom'], 'etat': None,
                 'texte': _texte_connu(e, e['id'] in par_entree, maintenant, _copie_en_cours(ctx), seul),
                 'actions': _actions_connu(ctx, e, par_entree.get(e['id']), gens)} for e in liste]
    lignes = []
    verifiees = [lire_date(e['verifie']) for e in liste if e['verifie']]
    if verifiees:
        lignes.append({'libelle': 'Copie vérifiée', 'valeur': quand(max(verifiees), maintenant)})
    carte = {'id': CARTE_DISQUES, 'rubrique': RUBRIQUE, 'ordre': 10, 'titre': 'Disque de secours',
             'texte': texte, 'etat': etat_carte, 'lignes': lignes,
             'choix': [{'id': 'nuit', 'titre': 'Copier chaque nuit sur le disque de secours',
                        'aide': ('Si le disque est branché, la HAKO copie ce qui a changé, vers 3 heures '
                                 'du matin.'),
                        'valeur': ctx.reglages.lire(CLE_NUIT, True) is not False,
                        'conseil': f'Conseillé. Par défaut{ESPACE}: oui.'},
                       {'id': 'branchement', 'titre': 'Copier dès que je branche le disque de secours',
                        'aide': f'Pratique si vous rangez le disque ailleurs{ESPACE}: branchez-le, la copie '
                                'commence toute seule.',
                        'valeur': ctx.reglages.lire(CLE_BRANCHEMENT, True) is not False,
                        'conseil': f'Conseillé. Par défaut{ESPACE}: oui.'}],
             'actions': [], 'elements': elements}
    resultat = [carte]
    if inconnus:
        plein = len(liste) >= MAX_DISQUES
        elements = [_element_branche(ctx, d, gens, plein) for d in inconnus[:4]]
        with _MEMOIRE:
            # Le disque gardé est celui que la famille a vu la première fois : s'il a changé depuis,
            # preparer() le voit et refuse ; l'entrée est alors oubliée et la vue suivante montre le
            # disque tel qu'il est.
            montres = {element_branche(d): d for d in inconnus[:4]}
            for ident in [i for i in _MONTRES if i not in montres]:
                del _MONTRES[ident]
            for ident, disque in montres.items():
                _MONTRES.setdefault(ident, disque)
        resultat.append({'id': CARTE_BRANCHES, 'rubrique': RUBRIQUE, 'ordre': 20,
                         'titre': 'Disque branché' if len(elements) == 1 else 'Disques branchés',
                         'texte': f'Que voulez-vous faire de ce disque{ESPACE}?',
                         'etat': None, 'lignes': [], 'choix': [], 'actions': [], 'elements': elements})
    return resultat


# Les gestes -------------------------------------------------------------------------------------------

def _choix_remise(champs, vu):
    choix = {}
    for rang, nom in enumerate(vu['dossiers'], 1):
        valeur = champs.get(f'p{rang}', AUCUN)
        if valeur != AUCUN:
            choix[nom] = valeur
    if not choix:
        raise Refus(400, 'rien', 'Choisissez au moins une personne qui reçoit des photos ou des fichiers.')
    return choix


def _nom_disque(ctx, champs):
    nom = ' '.join(str(champs.get('nom', '')).split())[:40]
    if nom:
        return nom
    return 'Deuxième disque de secours' if connus(ctx) else 'Disque de secours'


def agir(ctx, carte, action, element, champs):
    if carte == CARTE_DISQUES:
        return _agir_connu(ctx, action, element, champs)
    if carte == CARTE_BRANCHES:
        return _agir_branche(ctx, action, element, champs)
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


def _agir_connu(ctx, action, element, champs):
    entree = _connu(ctx, element)
    if entree is None:
        raise Refus(409, 'perime', personnes.MESSAGE_PERIME)
    disque = next((d for d in _branches(ctx) if d.cle == entree['cle']), None)
    if action == 'oublier':
        if disque is not None and _travail_disque(ctx):
            raise Refus(409, 'occupe', EN_COURS)
        with _VERROU:
            _ecrire_connus(ctx, [e for e in connus(ctx) if e['id'] != entree['id']])
        ctx.historique('disque de secours retiré')
        return {'message': ('Ce disque n’est plus le disque de secours. La copie qu’il contient reste '
                            'dessus.')}
    if disque is None:
        raise Refus(409, 'debranche', disques.DEBRANCHE)
    if action == 'copier':
        lancer_copie(ctx, entree, disque)
        return {'message': COMMENCE, 'travail': True}
    if action == 'verifier':
        lancer_verification(ctx, entree, disque)
        return {'message': 'La vérification commence.', 'travail': True}
    if action == 'debrancher':
        return {'message': _debrancher(ctx, disque)}
    if action == 'remettre':
        vu = regarder(ctx, disque, compter=False)
        if vu is None:
            raise Refus(409, 'disque', PAS_OUVERT)
        lancer_remise(ctx, disque, vu, _choix_remise(champs, vu))
        return {'message': 'La remise commence.', 'travail': True}
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


def _debrancher(ctx, disque):
    """« Débrancher le disque » : ferme et coupe le disque, puis oublie la consigne ; rend la phrase."""
    if _travail_disque(ctx):
        raise Refus(409, 'occupe', EN_COURS)
    try:
        message = ctx.disques.ejecter(disque)
    except ErreurDisque as erreur:
        ctx.journal(f'copie : disque pas coupé ({erreur.detail or "sans détail"})')
        raise Refus(409, 'disque', erreur.message) from None
    _oublier_regard(disque)
    oublier_consigne(ctx, sauf=disque.cle)    # « Ne débranchez pas encore » ne vaut plus
    return message


def _agir_branche(ctx, action, element, champs):
    with _MEMOIRE:
        vu_disque = _MONTRES.get(element)
    if vu_disque is None:
        raise Refus(409, 'perime', personnes.MESSAGE_PERIME)
    if action == 'debrancher':
        # Le disque tel qu'il est branché maintenant (la clé ne change pas) : parti, rien à fermer.
        actuel = next((d for d in _branches(ctx) if d.cle == vu_disque.cle), None)
        if actuel is None:
            raise Refus(409, 'debranche', disques.DEBRANCHE)
        message = _debrancher(ctx, actuel)
        with _MEMOIRE:
            _MONTRES.pop(element, None)
        return {'message': message}
    if action == 'reprendre':
        entree = reconnaitre(ctx, vu_disque, adopter=True)
        if entree is None:
            raise Refus(409, 'perime', personnes.MESSAGE_PERIME)
        _modifier(ctx, entree['id'], branche=_date(ctx))
        with _MEMOIRE:
            _MONTRES.pop(element, None)
        return {'message': f'C’est fait{ESPACE}: ce disque est de nouveau le disque de secours «{ESPACE}'
                           f'{entree["nom"]}{ESPACE}».'}
    if action in ('utiliser', 'preparer'):
        if len(connus(ctx)) >= MAX_DISQUES:
            raise Refus(409, 'deux_disques', DEJA_DEUX)
        if action == 'utiliser':
            vu = regarder(ctx, vu_disque, compter=False)
            if vu is not None and autre_hako(ctx, vu.get('identite')):
                raise Refus(409, 'autre_hako', AUTRE_HAKO)
        lancer_nouveau(ctx, vu_disque, _nom_disque(ctx, champs), effacer=action == 'preparer')
        return {'message': COMMENCE, 'travail': True}
    if action == 'remettre':
        vu = regarder(ctx, vu_disque, compter=False)
        if vu is None:
            raise Refus(409, 'disque', PAS_OUVERT)
        lancer_remise(ctx, vu_disque, vu, _choix_remise(champs, vu))
        return {'message': 'La remise commence.', 'travail': True}
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


def choisir(ctx, carte, choix, valeur):
    if choix == 'nuit':
        ctx.reglages.ecrire(CLE_NUIT, bool(valeur))
        return {'message': f'C’est fait{ESPACE}: la HAKO copiera chaque nuit.' if valeur
                else f'C’est fait{ESPACE}: la HAKO ne copiera plus la nuit.'}
    if choix == 'branchement':
        ctx.reglages.ecrire(CLE_BRANCHEMENT, bool(valeur))
        return {'message': f'C’est fait{ESPACE}: la copie commencera dès que vous brancherez le disque.'
                if valeur else f'C’est fait{ESPACE}: la HAKO attendra que vous demandiez la copie.'}
    raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')


# Sans session : « À faire », veille, branchement -------------------------------------------------------

def a_faire(ctx):
    liste = connus(ctx)
    if not liste:
        return []
    maintenant = ctx.maintenant()
    cartes_ = []
    courant = ctx.travaux.en_cours()
    dernier = ctx.travaux.dernier(SORTE)
    reussie = lire_date(ctx.travaux.derniere_reussite(SORTE))
    if courant is None and dernier and dernier['resultat'] in ('rate', 'interrompu') \
            and (reussie is None or (lire_date(dernier['fin']) or reussie) > reussie):
        cartes_.append({'id': 'copie-a-refaire', 'niveau': 'attention',
                        'titre': 'La dernière copie de secours n’a pas pu aller au bout.',
                        'texte': ('Rien n’est perdu sur la HAKO. Branchez le disque de secours, puis appuyez '
                                  f'sur «{ESPACE}Recommencer la copie{ESPACE}».'), 'lien': LIEN})
    elif courant is None and any(a_refaire(e, False) for e in liste):
        cartes_.append({'id': 'copie-a-refaire', 'niveau': 'attention',
                        'titre': 'Une partie de la copie de secours est à refaire.',
                        'texte': f'Branchez le disque de secours{ESPACE}: la HAKO la refera.',
                        'lien': LIEN})
    completes = [lire_date(e['complete']) for e in liste if e['complete']]
    if courant is None or courant.get('sorte') != SORTE:
        if not completes:
            cartes_.append({'id': 'copie-ancienne', 'niveau': 'attention',
                            'titre': 'Aucune copie de secours n’est encore allée au bout.',
                            'texte': 'Branchez le disque de secours.', 'lien': LIEN})
        elif maintenant - max(completes) >= RAPPEL_COPIE:
            jours = (maintenant - max(completes)).days
            cartes_.append({'id': 'copie-ancienne', 'niveau': 'attention',
                            'titre': f'La dernière copie de secours date de {jours}{ESPACE}jours.',
                            'texte': 'Branchez le disque de secours.', 'lien': LIEN})
    for entree in liste:
        libre = entree['libre']
        if entree['total'] and libre is not None and libre < entree['total'] * PRESQUE_PLEIN:
            cartes_.append({'id': 'copie-plein', 'niveau': 'attention',
                            'titre': 'Le disque de secours est presque plein.',
                            'texte': (f'Il reste {taille_lisible(libre)} de place. Prenez bientôt un disque '
                                      'plus grand.'), 'lien': LIEN})
            break
    if len(liste) == MAX_DISQUES:
        for entree in liste:
            branche = dernier_branchement(entree)
            if branche is not None and maintenant - branche >= RAPPEL_DISQUE:
                cartes_.append({'id': 'copie-echanger', 'niveau': 'attention',
                                'titre': (f'Un disque de secours n’a pas été branché depuis '
                                          f'{(maintenant - branche).days}{ESPACE}jours.'),
                                'texte': 'Pensez à l’échanger avec l’autre.', 'lien': LIEN})
                break
    return cartes_


def _disque_pour_la_nuit(ctx):
    """Le disque de secours branché et lisible dont la dernière copie est la plus vieille, ou None."""
    liste = connus(ctx)
    choix = []
    for disque in _branches(ctx):
        if not getattr(disque, 'lisible', False):
            continue
        entree = next((e for e in liste if e['cle'] == disque.cle), None)
        if entree is not None:
            choix.append((entree['copie'], entree['id'], entree, disque))
    if not choix:
        return None
    _, _, entree, disque = min(choix, key=lambda c: (_secondes(c[0]), c[1]))
    return entree, disque


def _secondes(date):
    """Date ISO → secondes ; jamais copié : tout au début."""
    lue = lire_date(date)
    return lue.timestamp() if lue is not None else float('-inf')


def _reprendre_branchement(ctx):
    """La copie au branchement sautée parce qu'un autre travail tournait : lancée dès que plus rien ne tourne,
    si le disque est encore branché ; oubliée s'il a été débranché."""
    with _MEMOIRE:
        sautes = dict(_SAUTES)
    cles = set(sautes)
    if not cles:
        return
    branches = {d.cle: d for d in _branches(ctx)}
    with _MEMOIRE:
        for cle in cles - set(branches):
            _SAUTES.pop(cle, None)
    if ctx.travaux.en_cours() is not None:
        return
    for cle in sorted(cles & set(branches)):
        disque = branches[cle]
        if not getattr(disque, 'lisible', False):
            continue            # gardée : le disque peut devenir lisible
        with _MEMOIRE:
            _SAUTES.pop(cle, None)
        entree = next((e for e in connus(ctx) if e['cle'] == cle), None)
        if entree is None or ctx.reglages.lire(CLE_BRANCHEMENT, True) is False:
            continue
        derniere = instant(entree.get('copie'))
        if derniere is not None and derniere > instant(sautes[cle]):
            continue            # le travail en cours était déjà une copie sur ce disque (« Préparer »)
        try:
            lancer_copie(ctx, entree, disque)
        except Refus as refus:
            ctx.journal(f'copie au branchement sautée ({refus.code})')
            continue
        ctx.journal('copie au branchement lancée après le travail en cours')
        return


def veille(ctx, maintenant):
    oublier_consigne(ctx)           # le disque pas fermé a été débranché depuis : rien à attendre
    if ctx.reglages.lire(CLE_MAINTENANCE) and not _travail_disque(ctx):
        couper_maintenance(ctx)     # jamais pendant une copie : sa base est peut-être en cours d'export
    _reprendre_branchement(ctx)
    if ctx.reglages.lire(CLE_NUIT, True) is False or not HEURE_NUIT <= maintenant.hour < FIN_NUIT:
        return
    jour = maintenant.date().isoformat()
    if ctx.reglages.lire(CLE_NUIT_FAITE) == jour:
        return
    ctx.reglages.ecrire(CLE_NUIT_FAITE, jour)
    trouve = _disque_pour_la_nuit(ctx)
    if trouve is None:
        return
    if ctx.travaux.en_cours() is not None:
        ctx.journal('copie de nuit sautée : un autre travail tourne')
        return
    try:
        lancer_copie(ctx, *trouve)
    except Refus as refus:
        ctx.journal(f'copie de nuit sautée ({refus.code})')


def disque_branche(ctx, disque):
    # Rebranché : son contenu a pu changer sur un ordinateur (fichiers comptés avant « Préparer »).
    _oublier_regard(disque)
    if not getattr(disque, 'lisible', False):
        return
    entree = reconnaitre(ctx, disque)
    if entree is None:
        return
    _modifier(ctx, entree['id'], branche=_date(ctx))
    if ctx.premier_tour or ctx.reglages.lire(CLE_BRANCHEMENT, True) is False:
        return
    if ctx.travaux.en_cours() is not None:
        with _MEMOIRE:
            _SAUTES[disque.cle] = _date(ctx)
        ctx.journal('copie au branchement sautée : un autre travail tourne (reprise après)')
        return
    with _MEMOIRE:
        _SAUTES.pop(disque.cle, None)
    try:
        lancer_copie(ctx, entree, disque)
    except Refus as refus:
        ctx.journal(f'copie au branchement sautée ({refus.code})')
