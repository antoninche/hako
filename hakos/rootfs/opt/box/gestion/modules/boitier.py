"""« Ma HAKO » : ce qui s'est passé, test du branchement (A3), rapport pour l'assistance (A4), éteindre (S10).

Module de « Gérer ma HAKO » (modules/__init__.py ; conception, § 7.3), rubrique « hako ». Quatre cartes :
  boitier-historique  « Ce qui s'est passé » : les 20 dernières lignes de l'historique (journal.json),
                      en phrases (« Hier à 3 h 04 : copie de secours finie, 1 204 fichiers. ») ;
  boitier-test        « Tester le branchement » : un travail court (sorte « test ») qui regarde, une
                      ligne par point : le câble réseau, l'adresse de la HAKO sur le réseau de la
                      maison, les noms hako.local, hako-photos.local, hako-fichiers.local (annoncés par
                      avahi, lus par avahi-resolve), la HAKO jointe par son adresse et par son nom
                      (http://…/api/etat), Mes photos (/api/server/ping d'Immich par hako-photos.local),
                      Mes fichiers (status.php de Nextcloud par hako-fichiers.local), l'heure
                      (timedatectl show -p NTPSynchronized). Le dernier résultat reste en mémoire ;
  boitier-rapport     « Préparer un rapport pour notre équipe » : la réponse porte « telecharger »
                      (rapport-hako-<date>.txt) ; la carte dit ce qu'il contient avant de le donner ;
  boitier-arret       « Éteindre ou redémarrer la HAKO » : confirmation ; refus si un travail tourne ;
                      systemctl poweroff / reboot lancés par un fil qui attend 2 s, après la réponse.

Le rapport ne contient ni prénom, ni identifiant, ni nom de fichier ou de dossier, ni mot de passe, ni
clé, ni adresse : versions (versions.env), état des services (systemctl list-units, colonnes vérifiées
une à une), place libre, santé du disque, chaleur et ventilateur (sante.pour_rapport), dernier test du
branchement, historique (mots fixes et nombres), dernier travail (sorte, résultat, nombres : jamais sa
phrase de fin, qui peut citer un prénom), et les 200 dernières lignes des journaux hakos-*, FILTRÉES
par liste blanche (filtrer_message) : une ligne n'est gardée que si chacun de ses mots est un mot
connu des messages de HakOS (LEXIQUE), un nombre, une date, un nom de la HAKO (hako-photos.local…),
un nom d'exception Python ou un identifiant de module ; sinon elle est retirée et comptée. Les
commandes du rapport ont 2 s en tout (Budget) : ce qui n'a pas eu le temps est noté « pas lu ».

Écrit : l'historique (« test du branchement », « rapport pour l'assistance préparé », « HAKO éteinte
depuis la page », « HAKO redémarrée depuis la page », avec des nombres) ; au journal, des mots fixes.
Rien dans les réglages : le dernier test vit en mémoire (une adresse n'est jamais gardée).

Chaque commande passe par executer(arguments, delai), sans shell et avec un délai (disques.lancer par
défaut : 124 si trop long, 127 si la commande manque). Les requêtes HTTP passent par demander(adresse,
hote, chemin, delai) → (statut, corps) ; l'adresse de la HAKO par adresse() (noms.adresse_ipv4) ; le
fil de l'arrêt par demarrer_fil et attendre : les essais donnent les leurs (classe Boitier).

Lu dans le code source, non vérifié sur la box : sortie d'avahi-resolve « <nom>\\t<adresse> »
(avahi-utils/avahi-resolve.c, dépôt avahi, commit 908e491) ; « systemctl list-units --plain » et
« journalctl -o json --output-fields » (pages de manuel de systemd) ; réponse {"res": "pong"} de
/api/server/ping (Immich) et {"installed", "maintenance"} de status.php (Nextcloud) : d'après leur
documentation, non relues ici à la source. Rien n'a tourné sur un Pi 5 ni dans la VM (non vérifié) :
que le service durci joigne sa propre adresse (IPAddressAllow : réseaux privés), que avahi-resolve et
timedatectl répondent depuis le service (D-Bus), que systemctl poweroff lancé par le service éteigne
proprement la box, ce que montre /sys/class/net/eth0/speed sur le Pi 5, et que la page enregistre le
fichier sur un téléphone.
"""

import http.client
import ipaddress
import json
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import reglages
import sante
from contexte import ESPACE, Refus
from disques import lancer
from sante import majuscule, nombre, quand
from travaux import Interruption

_BOITE = Path(__file__).resolve().parents[2]     # /opt/box
for _dossier in ('etat', 'noms'):
    if str(_BOITE / _dossier) not in sys.path:
        sys.path.append(str(_BOITE / _dossier))

import etat  # noqa: E402 : après le chemin de /opt/box/etat
import noms  # noqa: E402 : après le chemin de /opt/box/noms

NOM = 'boitier'
RUBRIQUE = 'hako'
SORTE_TEST = 'test'
ATTENTE_ARRET = 2                   # secondes entre la réponse à la page et systemctl poweroff / reboot
DELAI_COMMANDE = 5                  # secondes, pour chaque commande du test (un travail)
DELAI_HTTP = 3
BUDGET_RAPPORT = 2.0                # secondes pour toutes les commandes du rapport
LIGNES_JOURNAL = 200
LIGNES_HISTORIQUE = 20
LONGUEUR_MESSAGE = 300              # une ligne de journal plus longue est retirée
VITESSE_BONNE = 1000                # Mbit/s : le port du Pi 5 (« Gigabit Ethernet »)
FICHIER_ETAT = Path('/run/hakos-etat/etat.json')
COMMANDE_NOM = ('busctl', '--system', 'call', 'org.freedesktop.Avahi', '/', 'org.freedesktop.Avahi.Server',
                'GetHostName')
COMMANDE_HEURE = ('timedatectl', 'show', '-p', 'NTPSynchronized')
# Toutes les adresses IPv4 de la box : avahi annonce aussi son nom sur les réseaux internes de Docker
# (vu dans la VM d'essai, avahi sans allow-interfaces), et avahi-resolve peut rendre l'une d'elles.
COMMANDE_ADRESSES = ('ip', '-j', '-4', 'addr', 'show')
COMMANDE_SERVICES = ('systemctl', 'list-units', '--all', '--plain', '--no-legend', '--no-pager', 'hakos-*',
                     'docker.service', 'containerd.service', 'avahi-daemon.service',
                     'systemd-timesyncd.service')
COMMANDE_JOURNAL = ('journalctl', '--no-pager', '--quiet', '-o', 'json',
                    '--output-fields=MESSAGE,_SYSTEMD_UNIT,PRIORITY', '-n', str(LIGNES_JOURNAL),
                    '-u', 'hakos-*')
COMMANDES_ARRET = {'eteindre': ('systemctl', 'poweroff'), 'redemarrer': ('systemctl', 'reboot')}
INTERFACE_CABLE = re.compile(r'(eth|en)[a-z0-9]*')
UNITE = re.compile(r'[a-z][a-z0-9-]{0,60}(@[a-z0-9_.-]{1,40})?\.(service|timer|socket)')
ETAT_UNITE = re.compile(r'[a-z-]{1,20}')
NIVEAUX = ('ok', 'attention', 'probleme')

# Textes pour la famille (docs/chantier/preparation/page-et-ton.md, S10, A3, A4).
TITRE_HISTORIQUE = 'Ce qui s’est passé'
TEXTE_HISTORIQUE = 'Les dernières actions de la HAKO et de la personne responsable.'
TITRE_TEST = 'Tester le branchement'
TEXTE_TEST = 'Utile si les photos s’ouvrent lentement, ou pendant un appel avec notre équipe.'
TITRE_RAPPORT = 'Préparer un rapport pour notre équipe'
TEXTE_RAPPORT = ('Un fichier qui dit comment va votre HAKO : versions, santé du disque, chaleur, '
                 'derniers messages de la HAKO. Il ne contient ni prénom, ni photo, ni nom de fichier, ni '
                 'mot de passe. Lisez-le, puis envoyez-le-nous vous-même si vous le voulez : la HAKO ne '
                 'l’envoie pas.').replace(' :', f'{ESPACE}:')
TITRE_ARRET = 'Éteindre ou redémarrer la HAKO'
TEXTE_ARRET = ('Pour la déplacer ou la débrancher, éteignez-la d’abord : débrancher une HAKO allumée '
               'peut abîmer ce qu’elle est en train d’écrire.').replace(' :', f'{ESPACE}:')
MESSAGES_ARRET = {
    'eteindre': ('La HAKO s’éteint. Attendez une minute, puis débranchez le bloc de la prise électrique. '
                 'Pour la rallumer, rebranchez-le.'),
    'redemarrer': 'La HAKO redémarre. Elle sera de nouveau prête dans quelques minutes.',
}
HISTORIQUE_ARRET = {'eteindre': 'HAKO éteinte depuis la page', 'redemarrer': 'HAKO redémarrée depuis la page'}
MOTS_ARRET = {'eteindre': 'arrêt', 'redemarrer': 'redémarrage'}   # pour le journal

# Les nombres de l'historique : nom → (au singulier, au pluriel) ; le reste : « 3 fichiers », « 1 fichier »
# (nom des nombres donnés à ctx.historique par les modules, sans accent : deja_la, ecarts…).
UNITES = {'usure': ('{} % d’usure', '{} % d’usure'), 'erreurs': ('{} erreur', '{} erreurs'),
          'points': ('{} point', '{} points'), 'a_regarder': ('{} à regarder', '{} à regarder'),
          'deja_la': ('{} déjà là', '{} déjà là'), 'ecarts': ('{} écart', '{} écarts')}
NOMBRES_APRES = {'deja_la': 1, 'erreurs': 2, 'ecarts': 2, 'a_regarder': 2}   # rang après le nombre principal

# Mots que les messages de HakOS emploient (relevés dans les appels à journal() et les messages
# d'Echec de gestion/, etat/, noms/ et assistant/comptes.py, plus ceux de ce module) : tout autre mot
# fait retirer la ligne du rapport. Pas de mot qui soit aussi un prénom courant.
LEXIQUE = frozenset('''
a absent absente action administrateur adresse adresses afficher ajout ajoutée alors annonce annoncer
annulé api applications après arrêt arrêté arrêtée attente attention au aucun aucune aux avahi
avahi-publish avant base bloqué branché carte cartes celui changé choix clé clés code commande commencé
compte comptes confiance connexion conteneur contenu contrôle corbeille coupure cours création créé
créée côté d'api d'immich d'une dans de demandé depuis derniers des devenu devrait différent disque
disques docker domaines donné du débranché déconnexion défait défaite déjà délai démarrage démarré
dépassé effacée empreinte en encore ensuite envois erreur erreurs essai est et faite faits faux fermer
fermeture fermé fermée fermés fichiers fini finie format gardé gestion gérer hako hors identifiant il
illisible illisibles immich impossible injoignable installée interne interrompu introuvable l'arrêt la
laissés lancer le lecture les lisible liste long ma minute minutes mis module modules moitié montages
montré montrée mot mots mount ne nextcloud nginx nom noms non nouveau nouvel nouvelle ou oui ouvert
ouverte ouverture panne par parmi parti partition pas passe pendant personne personnes photos place
plus point points pour prise protégé provisoires précédente préparation préparé prêt qu'il raté
rechargement redémarrage refusé refusée remplacé rapport requête responsable restées retirée retirées
retirés retour retrait rien rouvert rouverts répond réglage réponse résultat s s'est sans santé se
secours service session statistiques suite sur système tard temporaire temporaires temps test
branchement tourne tourner travail trop umount un une usure veille ventilateur à écrit échoué
assistance démarrer hakos-gestion reglages.json travaux.json frein.json journal.json ok octets fichier
photo vidéo vidéos copié copiés copiée copiées rangé rangées vérifié vérifiés sauté sautés copie
import export album cadre invités nuit l'assistance éteinte redémarrée page s'use bonne chaud signalées
ajouté allée autre bout complété contrôlé coupé d'un dossier dépôt envoi faire fait famille ipv4 jours
l'album lien liens maintenance malgré mise mises montage ouverts partage partagé peut-être ports
poursuivi prêts qr regarder remis remise rendu repris reste resté retiré sautée systemctl vide vus
vérification vérifiée écriture éjection état
téléphone téléphones appareil appareils d'application d'occ inattendue sortie relevé relevés toujours là jour provisoire
'''.split())
NOMS_MODULES = frozenset({'copie', 'personnes', 'sante', 'boitier', 'fichiers', 'photos', 'telephones'})
LEXIQUE |= NOMS_MODULES
MOT_NOMBRE = re.compile(r'[0-9]+([.,][0-9]+)?(%|s|ms|°c|ko|mo|go|to|kio|mio|gio|tio)?|0x[0-9a-f]+')
MOT_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}(t[0-9:.+-]+)?|[0-9]{1,2}:[0-9]{2}(:[0-9]{2})?')
MOT_HAKO = re.compile(r'hako(-[0-9]{1,3})?(-photos|-fichiers)?\.local')
MOT_EXCEPTION = re.compile(r'[A-Z][a-z]+([A-Z][a-z]*)*(Error|Exception|Expired|Exit|Interrupt)'
                           r'|ErreurDisque|EchecCreation|Echec|Refus|Interruption')
MOT_MODULE = re.compile(r'(?P<module>[a-z][a-z0-9_]{0,30})[/.][a-z][a-z0-9_-]{0,40}')
# « module/action » et « module.choix » ne sont acceptés que dans les messages du socle qui les
# écrivent (gestion.py) : ailleurs, « photos/lea-anniversaire » serait un nom de dossier.
DEBUTS_MODULE = ('action faite : ', 'action refusée : ', 'module ', 'choix : ')
SYMBOLES = ('-', '—', '=', '+', '/', '…', '?', '→')
BORDS = '()[]{},;:.«»"\u00a0'
TRACE_DEBUT = 'Traceback (most recent call last):'
TRACE_LIGNE = re.compile(r'\s*File "/opt/box/[a-z0-9_/]+\.py", line [0-9]+, in [A-Za-z_][A-Za-z0-9_]*')
SEPARATEUR = '\u2014' * 3


# --- Ce qui s'est passé ---

def nombre_historique(nom, valeur):
    """(« fichiers », 1204) → « 1 204 fichiers » ; 1 → « 1 fichier » ; (« usure », 82) → « 82 % d’usure »."""
    if nom in UNITES:
        singulier, pluriel = UNITES[nom]
        return (singulier if valeur == 1 else pluriel).format(nombre(valeur)).replace(' %', f'{ESPACE}%')
    mot = nom.replace('_', ' ')
    if valeur == 1 and mot.endswith('s'):
        mot = mot[:-1]
    return f'{nombre(valeur)} {mot}'


def phrase_historique(ligne, maintenant):
    """Ligne de journal.json → (« Hier à 3 h 04 », « copie de secours finie, 1 204 fichiers. »), ou None."""
    if not isinstance(ligne, dict) or not isinstance(ligne.get('mot'), str) or not ligne['mot'].strip():
        return None
    moment = quand(ligne.get('date'), maintenant)
    if moment is None:
        return None
    morceaux = [ligne['mot'].strip()]
    nombres = ligne.get('nombres') if isinstance(ligne.get('nombres'), dict) else {}
    # Le journal range les nombres par ordre alphabétique : ce qu'ils complètent passe d'abord
    # (« 6 photos, 2 déjà là, 1 erreur »), et « 0 déjà là » ne dit rien.
    for nom, valeur in sorted(nombres.items(), key=lambda paire: NOMBRES_APRES.get(str(paire[0]), 0)):
        if isinstance(valeur, (int, float)) and not isinstance(valeur, bool):
            if str(nom) == 'deja_la' and valeur == 0:
                continue
            morceaux.append(nombre_historique(str(nom), valeur))
    return majuscule(moment), majuscule(', '.join(morceaux)) + '.'


def regrouper_historique(lignes):
    """Les lignes de suite identiques (même mot, mêmes nombres) → [(la plus récente, combien)], dans l'ordre.

    Vingt « rapport pour l’assistance préparé » à la suite ne cachent pas le reste : une ligne, « 20 fois ».
    """
    groupes = []
    for ligne in lignes:
        if (groupes and isinstance(ligne, dict) and isinstance(groupes[-1][0], dict)
                and (ligne.get('mot'), ligne.get('nombres')) == (groupes[-1][0].get('mot'),
                                                                 groupes[-1][0].get('nombres'))):
            groupes[-1][1] += 1
        else:
            groupes.append([ligne, 1])
    return [(ligne, combien) for ligne, combien in groupes]


def lignes_historique(ctx, combien=LIGNES_HISTORIQUE):
    """Les dernières lignes de l'historique (reglages.Historique.dernieres), la plus récente en premier.

    Le contexte ne donne que l'ajout (ctx.historique) : la lecture passe par son Historique.
    """
    historique = getattr(ctx, '_historique', None)
    dernieres = getattr(historique, 'dernieres', None)
    return dernieres(combien) if callable(dernieres) else []


# --- Test du branchement : fonctions pures ---

def lire_resolution(sortie, nom):
    """Sortie de « avahi-resolve -4 -n <nom> » → adresse IPv4 (texte), ou None."""
    for ligne in (sortie or '').splitlines():
        champs = ligne.split('\t')
        if len(champs) == 2 and champs[0].strip().lower() == nom:
            try:
                return str(ipaddress.IPv4Address(champs[1].strip()))
            except ValueError:
                return None
    return None


def lire_heure(sortie):
    """Sortie de « timedatectl show -p NTPSynchronized » → True, False, ou None si illisible."""
    for ligne in (sortie or '').splitlines():
        cle, _, valeur = ligne.strip().partition('=')
        if cle == 'NTPSynchronized':
            return {'yes': True, 'no': False}.get(valeur.strip())
    return None


def lire_json_corps(corps):
    try:
        donnees = json.loads(corps.decode('utf-8') if isinstance(corps, bytes) else corps or '')
    except ValueError:
        return None
    return donnees if isinstance(donnees, dict) else None


def point(libelle, niveau, valeur):
    return {'libelle': libelle, 'niveau': niveau, 'valeur': valeur}


def point_cable(cable):
    """(branché, vitesse en Mbit/s ou None) → point ; None s'il n'y a pas de prise réseau."""
    if cable is None:
        return None
    branche, vitesse = cable
    if not branche:
        return point('Câble réseau', 'probleme',
                     'pas branché. Vérifiez le câble entre la HAKO et votre box internet.')
    if vitesse is not None and 0 < vitesse < VITESSE_BONNE:
        return point('Câble réseau', 'attention',
                     f'lent ({nombre(vitesse)} Mbit/s). Le câble est peut-être ancien ou abîmé{ESPACE}: '
                     'essayez-en un autre.')
    detail = f' ({nombre(vitesse)} Mbit/s)' if vitesse else ''
    return point('Câble réseau', 'ok', f'bon{detail}')


def lire_adresses(sortie):
    """Sortie JSON de « ip -j -4 addr show » → ensemble des adresses IPv4 de la box (textes)."""
    try:
        interfaces = json.loads(sortie or '[]')
    except ValueError:
        return set()
    adresses = set()
    for interface in interfaces if isinstance(interfaces, list) else ():
        for info in (interface.get('addr_info') or ()) if isinstance(interface, dict) else ():
            if isinstance(info, dict) and info.get('family') == 'inet' and isinstance(info.get('local'), str):
                adresses.add(info['local'])
    return adresses


def point_nom(nom, trouve, adresse, propres=frozenset()):
    """propres : les adresses de la box elle-même ; un nom trouvé ailleurs est celui d'un autre appareil."""
    libelle = f'Nom {nom}'
    if trouve is None:
        return point(libelle, 'probleme', 'pas trouvé. Redémarrez la HAKO. Si cela continue, écrivez-nous.')
    if adresse is not None and trouve != adresse and trouve not in propres:
        return point(libelle, 'attention', 'trouvé, mais pas à l’adresse de cette HAKO. Écrivez-nous.')
    return point(libelle, 'ok', 'trouvé')


def point_joint(libelle, statut):
    if statut == 200:
        return point(libelle, 'ok', 'oui')
    return point(libelle, 'probleme', 'non. Redémarrez la HAKO. Si cela continue, écrivez-nous.')


def point_photos(statut, corps):
    donnees = lire_json_corps(corps) if statut == 200 else None
    if donnees is not None and donnees.get('res') == 'pong':
        return point('Mes photos', 'ok', 'elles répondent')
    return point('Mes photos', 'probleme', 'elles ne répondent pas. Réessayez dans quelques minutes.')


def point_fichiers(statut, corps):
    donnees = lire_json_corps(corps) if statut == 200 else None
    if donnees is not None and donnees.get('installed') is True:
        if donnees.get('maintenance') is True:
            return point('Mes fichiers', 'attention',
                         'en pause pour un moment. Réessayez dans quelques minutes.')
        return point('Mes fichiers', 'ok', 'ils répondent')
    return point('Mes fichiers', 'probleme', 'ils ne répondent pas. Réessayez dans quelques minutes.')


def point_heure(juste):
    if juste:
        return point('Heure de la HAKO', 'ok', 'juste')
    return point('Heure de la HAKO', 'attention',
                 'pas vérifiée. La HAKO n’a pas pu demander l’heure. Si cela continue, écrivez-nous.')


def niveau_global(points):
    return max((p['niveau'] for p in points), key=NIVEAUX.index, default='ok')


def phrase_test(points):
    a_regarder = sum(1 for p in points if p['niveau'] != 'ok')
    if not a_regarder:
        return 'Tout est bon.'
    return f'{a_regarder} point{"s" if a_regarder > 1 else ""} à regarder.'


# --- Rapport : fonctions pures ---

def filtrer_message(message):
    """Le message s'il n'est fait que de mots sûrs (voir l'en-tête), sinon None."""
    if not isinstance(message, str) or not message.strip() or len(message) > LONGUEUR_MESSAGE \
            or any(ord(c) < 32 and c != '\t' for c in message):
        return None
    message = message.rstrip()
    if message == TRACE_DEBUT or TRACE_LIGNE.fullmatch(message):
        return message
    du_socle = message.startswith(DEBUTS_MODULE)
    for brut in message.replace('’', "'").split():
        mot = brut.strip(BORDS)
        if not mot or mot in SYMBOLES:
            continue
        if MOT_EXCEPTION.fullmatch(mot):
            continue
        bas = mot.lower()
        if bas in LEXIQUE or MOT_NOMBRE.fullmatch(bas) or MOT_DATE.fullmatch(bas) or MOT_HAKO.fullmatch(bas):
            continue
        module = MOT_MODULE.fullmatch(mot) if du_socle else None
        nom = module.group('module') if module else ''
        if nom in NOMS_MODULES or nom.startswith('photos_'):
            continue
        return None
    return message


def lire_journal(sortie, fuseau):
    """Sortie de « journalctl -o json » → (lignes gardées, nombre de lignes retirées)."""
    gardees, retirees = [], 0
    for brute in (sortie or '').splitlines():
        if not brute.strip():
            continue
        try:
            entree = json.loads(brute)
        except ValueError:
            retirees += 1
            continue
        if not isinstance(entree, dict):
            retirees += 1
            continue
        message = entree.get('MESSAGE')
        # Octets qui ne sont pas de l'UTF-8 : journalctl les donne en liste de nombres.
        if isinstance(message, list):
            try:
                message = bytes(message).decode('utf-8', errors='replace')
            except (TypeError, ValueError):
                message = None
        propre = filtrer_message(message)
        if propre is None:
            retirees += 1
            continue
        unite = entree.get('_SYSTEMD_UNIT')
        unite = unite if isinstance(unite, str) and UNITE.fullmatch(unite) else '?'
        try:
            date = datetime.fromtimestamp(int(entree.get('__REALTIME_TIMESTAMP')) / 1_000_000, fuseau)
            moment = date.isoformat(timespec='seconds')
        except (TypeError, ValueError, OverflowError, OSError):
            moment = '?'
        gardees.append(f'{moment} {unite} : {propre}')
    return gardees, retirees


def lire_services(sortie):
    """Sortie de « systemctl list-units --plain --no-legend » → lignes « unité : actif (état) »."""
    lignes = []
    for brute in (sortie or '').splitlines():
        champs = brute.split()
        if champs and champs[0] in ('●', '*'):
            champs = champs[1:]
        if len(champs) < 4 or not UNITE.fullmatch(champs[0]) \
                or not all(ETAT_UNITE.fullmatch(c) for c in champs[1:4]):
            continue
        chargee = '' if champs[1] == 'loaded' else f', {champs[1]}'
        lignes.append(f'{champs[0]} : {champs[2]} ({champs[3]}){chargee}')
    return lignes


def octets_lisibles(octets):
    return f'{nombre(round(octets / 1e9, 1))} Go'


class Budget:
    """Secondes laissées aux commandes du rapport (horloge time.monotonic, injectée)."""

    def __init__(self, secondes, horloge):
        self._horloge = horloge
        self._fin = horloge() + secondes

    def delai(self, plafond):
        """Délai à donner à la prochaine commande, ou None s'il ne reste presque plus de temps."""
        reste = self._fin - self._horloge()
        return min(plafond, reste) if reste >= 0.2 else None


# --- Ce qui parle au système, par défaut ---

def lire_court(chemin):
    """Petit fichier de /sys, sans fin de ligne ; None s'il ne se lit pas (lien coupé : EINVAL)."""
    try:
        return Path(chemin).read_text(encoding='ascii', errors='replace').strip()
    except OSError:
        return None


def demander_http(adresse, hote, chemin, delai):
    """GET http://<adresse>:80<chemin> avec l'en-tête Host donné → (statut, corps) ; (None, b'') sinon."""
    connexion = http.client.HTTPConnection(adresse, 80, timeout=delai)
    try:
        connexion.request('GET', chemin, headers={'Host': hote, 'User-Agent': 'hakos-gestion',
                                                  'Accept': 'application/json'})
        reponse = connexion.getresponse()
        return reponse.status, reponse.read(64 * 1024)
    except (OSError, http.client.HTTPException):
        return None, b''
    finally:
        connexion.close()


def _demarrer_fil(cible):
    threading.Thread(target=cible, name='boitier', daemon=True).start()


class Boitier:
    """Le module, avec ce qui parle au système donné au constructeur (les essais donnent le leur)."""

    NOM = NOM
    RUBRIQUE = RUBRIQUE

    def __init__(self, executer=None, demander=None, adresse=None, sysfs=Path('/sys'),
                 fichier_etat=FICHIER_ETAT,
                 module_sante=None, demarrer_fil=None, attendre=None, horloge=None):
        self._executer = executer or lancer
        self._demander = demander or demander_http
        self._adresse = adresse or noms.adresse_ipv4
        self._sysfs = Path(sysfs)
        self._fichier_etat = Path(fichier_etat)
        self._sante = module_sante or sante
        self._demarrer_fil = demarrer_fil or _demarrer_fil
        self._attendre = attendre or time.sleep
        self._horloge = horloge or time.monotonic
        self._verrou = threading.Lock()
        self._test = None          # dernier test : {'date', 'points'}
        self._arret = None         # 'eteindre' ou 'redemarrer' une fois demandé

    # --- Cartes ---

    def cartes(self, ctx):
        maintenant = ctx.maintenant()
        return [self._carte_historique(ctx, maintenant), self._carte_test(maintenant), self._carte_rapport(),
                self._carte_arret(ctx)]

    def _carte_historique(self, ctx, maintenant):
        lignes = []
        # Tout l'historique gardé est lu (100 lignes, en mémoire) : les répétitions regroupées laissent
        # voir celles d'avant, et leur nombre est juste.
        for ligne, combien in regrouper_historique(lignes_historique(ctx, reglages.LIGNES_HISTORIQUE)):
            phrase = phrase_historique(ligne, maintenant)
            if phrase is None:
                continue
            valeur = phrase[1] if combien == 1 else f'{phrase[1][:-1]}, {combien}{ESPACE}fois de suite.'
            lignes.append({'libelle': phrase[0], 'valeur': valeur})
            if len(lignes) == LIGNES_HISTORIQUE:
                break
        texte = TEXTE_HISTORIQUE if lignes else f'{TEXTE_HISTORIQUE} Rien pour le moment.'
        return {'id': 'boitier-historique', 'rubrique': RUBRIQUE, 'ordre': 30, 'titre': TITRE_HISTORIQUE,
                'texte': texte, 'etat': None, 'lignes': lignes, 'choix': [], 'actions': [], 'elements': []}

    def _carte_test(self, maintenant):
        with self._verrou:
            test = self._test
        etat_carte, lignes = None, []
        if test is not None:
            moment = quand(test['date'], maintenant) or 'récemment'
            etat_carte = {'niveau': niveau_global(test['points']),
                          'phrase': f'{phrase_test(test["points"])} Dernier test{ESPACE}: {moment}.'}
            lignes = [{'libelle': p['libelle'], 'valeur': p['valeur']} for p in test['points']]
        return {'id': 'boitier-test', 'rubrique': RUBRIQUE, 'ordre': 40, 'titre': TITRE_TEST,
                'texte': TEXTE_TEST, 'etat': etat_carte, 'lignes': lignes, 'choix': [],
                'actions': [{'id': 'tester', 'libelle': 'Lancer le test', 'style': 'normal',
                             'confirmer': None, 'champs': []}],
                'elements': []}

    def _carte_rapport(self):
        return {'id': 'boitier-rapport', 'rubrique': RUBRIQUE, 'ordre': 50, 'titre': TITRE_RAPPORT,
                'texte': TEXTE_RAPPORT, 'etat': None, 'lignes': [], 'choix': [],
                'actions': [{'id': 'preparer', 'libelle': 'Préparer le rapport', 'style': 'normal',
                             'confirmer': None, 'champs': []}],
                'elements': []}

    def _carte_arret(self, ctx):
        travail = ctx.travaux.en_cours()
        texte = TEXTE_ARRET
        if travail is not None:
            texte += (f' La HAKO termine d’abord un travail{ESPACE}: attendez qu’il soit fini, ou '
                      'arrêtez-le.')
        confirmer = {
            'eteindre': {'titre': 'Éteindre la HAKO ?'.replace(' ?', f'{ESPACE}?'),
                         'texte': 'Les photos et les fichiers ne s’ouvriront plus jusqu’à ce que vous la '
                                  'rebranchiez.',
                         'bouton': 'Éteindre'},
            'redemarrer': {'titre': 'Redémarrer la HAKO ?'.replace(' ?', f'{ESPACE}?'),
                           'texte': 'Les photos et les fichiers ne s’ouvriront pas pendant quelques minutes.',
                           'bouton': 'Redémarrer'},
        }
        return {'id': 'boitier-arret', 'rubrique': RUBRIQUE, 'ordre': 60, 'titre': TITRE_ARRET,
                'texte': texte, 'etat': None, 'lignes': [], 'choix': [],
                'actions': [{'id': 'eteindre', 'libelle': 'Éteindre', 'style': 'danger',
                             'confirmer': confirmer['eteindre'], 'champs': [],
                             'annulable': 'Extinction de la HAKO'},
                            {'id': 'redemarrer', 'libelle': 'Redémarrer', 'style': 'normal',
                             'confirmer': confirmer['redemarrer'], 'champs': [],
                             'annulable': 'Redémarrage de la HAKO'}],
                'elements': []}

    # --- Actions ---

    def agir(self, ctx, carte, action, element, champs):
        if carte == 'boitier-test' and action == 'tester':
            return self._lancer_test(ctx)
        if carte == 'boitier-rapport' and action == 'preparer':
            maintenant = ctx.maintenant()
            texte = self.rapport(ctx)
            ctx.historique('rapport pour l’assistance préparé')
            return {'message': 'Le rapport est prêt. Lisez-le avant de nous l’envoyer.',
                    'telecharger': {'nom': f'rapport-hako-{maintenant:%Y-%m-%d}.txt', 'texte': texte}}
        if carte == 'boitier-arret' and action in COMMANDES_ARRET:
            return self._arreter(ctx, action)
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')

    def _arreter(self, ctx, action):
        travail = ctx.travaux.en_cours()
        if travail is not None:
            titre = travail['titre'][:1].lower() + travail['titre'][1:]
            raise Refus(409, 'occupe', f'La HAKO termine d’abord un travail{ESPACE}: {titre}. Attendez qu’il '
                                       'soit fini, ou arrêtez-le, puis recommencez.')
        with self._verrou:
            deja = self._arret
            if deja is None:
                self._arret = action
        if deja is not None:
            return {'message': MESSAGES_ARRET[deja]}
        ctx.historique(HISTORIQUE_ARRET[action])
        ctx.journal(f'{MOTS_ARRET[action]} demandé depuis la page')
        try:
            self._demarrer_fil(lambda: self._arreter_plus_tard(ctx, action))
        except BaseException:
            with self._verrou:
                self._arret = None
            raise
        return {'message': MESSAGES_ARRET[action]}

    def _arreter_plus_tard(self, ctx, action):
        """Dans un fil à part : la page a reçu sa réponse avant que la HAKO ne s'arrête."""
        try:
            self._attendre(ATTENTE_ARRET)
            resultat = self._executer(COMMANDES_ARRET[action], 30)
            if resultat.returncode != 0:
                ctx.journal(f'{MOTS_ARRET[action]} : systemctl a échoué (code {resultat.returncode})')
                with self._verrou:
                    self._arret = None
        except Exception as erreur:  # noqa: BLE001 : un fil à part, que rien d'autre ne surveille
            ctx.journal(f'{MOTS_ARRET[action]} : erreur ({type(erreur).__name__})')
            with self._verrou:
                self._arret = None

    # --- Test du branchement ---

    def _lancer_test(self, ctx):
        def fonction(avancement, arret):
            points = self.tester(avancement, arret)
            a_regarder = sum(1 for p in points if p['niveau'] != 'ok')
            with self._verrou:
                self._test = {'date': ctx.maintenant().isoformat(timespec='seconds'), 'points': points}
            ctx.historique('test du branchement', points=len(points), a_regarder=a_regarder)
            phrase = phrase_test(points)
            return {'phrase': f'Test fini{ESPACE}: {phrase[:1].lower()}{phrase[1:]}',
                    'nombres': {'points': len(points), 'a_regarder': a_regarder}}

        ctx.travaux.lancer(SORTE_TEST, 'Test du branchement', fonction)
        return {'message': 'Le test commence. Il dure moins d’une minute.'}

    def _sortie(self, arguments, delai=DELAI_COMMANDE):
        resultat = self._executer(arguments, delai)
        return resultat.stdout if resultat.returncode == 0 else None

    def lire_cable(self):
        """(branché, vitesse en Mbit/s ou None) de la première prise réseau (eth0…), ou None sans prise."""
        try:
            interfaces = sorted(d for d in (self._sysfs / 'class' / 'net').iterdir()
                                if INTERFACE_CABLE.fullmatch(d.name))
        except OSError:
            return None
        if not interfaces:
            return None
        dossier = interfaces[0]
        branche = lire_court(dossier / 'carrier') == '1'
        vitesse = lire_court(dossier / 'speed') if branche else None
        vitesse = int(vitesse) if vitesse and vitesse.isdigit() else None
        return branche, vitesse

    def tester(self, avancement, arret):
        """Les points du test, dans l'ordre (voir l'en-tête) ; lève Interruption si on l'arrête."""
        points = []

        def etape(fait, phrase):
            if arret():
                raise Interruption('Test arrêté à votre demande.')
            avancement(etape='Test du branchement', fait=fait, total=8, phrase=phrase)

        etape(0, 'Câble réseau.')
        cable = point_cable(self.lire_cable())
        if cable is not None:
            points.append(cable)
        adresse = self._adresse()
        points.append(point('Adresse de la HAKO sur le réseau de la maison', 'ok', 'trouvée') if adresse else
                      point('Adresse de la HAKO sur le réseau de la maison', 'probleme',
                            'pas trouvée. Vérifiez que la HAKO est reliée à votre box internet.'))
        etape(1, 'Noms de la HAKO.')
        nom = noms.lire_nom_avahi(self._sortie(COMMANDE_NOM)) or 'hako'
        propres = lire_adresses(self._sortie(COMMANDE_ADRESSES))
        trouves = {}
        for rang, cherche in enumerate((f'{nom}.local', *noms.noms_voulus(nom))):
            etape(2 + rang, f'Nom {cherche}.')
            trouves[cherche] = lire_resolution(self._sortie(('avahi-resolve', '-4', '-n', cherche)), cherche)
            points.append(point_nom(cherche, trouves[cherche], adresse, propres))
        etape(5, 'La HAKO se joint elle-même.')
        if adresse:
            points.append(point_joint('La HAKO se joint par son adresse',
                                      self._demander(adresse, adresse, '/api/etat', DELAI_HTTP)[0]))
        cible = trouves[f'{nom}.local']
        points.append(point_joint('La HAKO se joint par son nom',
                                  self._demander(cible, f'{nom}.local', '/api/etat', DELAI_HTTP)[0] if cible
                                  else None))
        etape(6, 'Mes photos et Mes fichiers.')
        photos, fichiers = noms.noms_voulus(nom)
        cible = trouves[photos] or adresse
        points.append(point_photos(*(self._demander(cible, photos, '/api/server/ping', DELAI_HTTP) if cible
                                     else (None, b''))))
        cible = trouves[fichiers] or adresse
        points.append(point_fichiers(*(self._demander(cible, fichiers, '/status.php', DELAI_HTTP) if cible
                                       else (None, b''))))
        etape(7, 'Heure.')
        points.append(point_heure(lire_heure(self._sortie(COMMANDE_HEURE))))
        return points

    # --- Rapport ---

    def rapport(self, ctx):
        """Texte du rapport (voir l'en-tête) : ni prénom, identifiant, nom de fichier, secret ni adresse."""
        maintenant = ctx.maintenant()
        budget = Budget(BUDGET_RAPPORT, self._horloge)
        lignes = ['Rapport de la HAKO pour notre équipe',
                  f'Préparé le {maintenant.isoformat(timespec="seconds")}',
                  'Ce fichier ne contient ni prénom, ni identifiant, ni nom de fichier, ni mot de passe, ni '
                  'adresse.', '']

        lignes += [SEPARATEUR + ' Versions', ]
        versions = ctx.chemins.boite / 'versions.env'
        # « nextcloud:35.0.4-apache » → « 35.0.4 »
        image = etat.lire_valeur(versions, 'NEXTCLOUD_IMAGE') or ''
        nextcloud = image.partition(':')[2].split('-')[0] or None
        for libelle, valeur in (('HakOS', etat.lire_valeur(versions, 'HAKOS_VERSION')),
                                ('Photos (Immich)', etat.lire_valeur(versions, 'IMMICH_VERSION')),
                                ('Fichiers (Nextcloud)', nextcloud)):
            lignes.append(f'{libelle} : {valeur or "?"}')

        lignes += ['', SEPARATEUR + ' La HAKO']
        mesures = self._lire_etat()
        if mesures is None:
            lignes.append('État de la page d’accueil : pas lu.')
        else:
            applications = mesures.get('applications')
            applications = applications if isinstance(applications, dict) else {}
            for nom_app in ('photos', 'fichiers'):
                valeur = applications.get(nom_app)
                valeur = valeur if valeur in ('ok', 'demarrage', 'panne') else '?'
                lignes.append(f'Application des {nom_app} : {valeur}')
            depuis = mesures.get('allumee_depuis')
            if isinstance(depuis, int) and not isinstance(depuis, bool):
                lignes.append(f'Allumée depuis : {nombre(depuis // 3600)} heures')
        place = etat.disque(str(ctx.chemins.boite))
        if place is None:
            lignes.append('Place : pas lue.')
        else:
            lignes.append(f'Place libre : {octets_lisibles(place["total"] - place["utilise"])} sur '
                          f'{octets_lisibles(place["total"])}')

        lignes += ['', SEPARATEUR + ' Santé et chaleur']
        try:
            # Chacune des deux lectures de vcgencmd prend sur le budget (None : la dernière gardée).
            lignes += self._sante.pour_rapport(ctx, budget.delai(0.5))
        except Exception as erreur:  # noqa: BLE001 : le reste du rapport sert quand même
            lignes.append(f'Santé : pas lue ({type(erreur).__name__}).')

        lignes += ['', SEPARATEUR + ' Services']
        delai = budget.delai(2)
        sortie = self._sortie(COMMANDE_SERVICES, delai) if delai else None
        services = lire_services(sortie)
        lignes += services or ['pas lus' + ('' if delai else ' (temps dépassé)') + '.']

        lignes += ['', SEPARATEUR + ' Travaux']
        travail = ctx.travaux.en_cours()
        lignes.append(f'En cours : {travail["sorte"] if travail else "aucun"}')
        dernier = ctx.travaux.plus_recent()
        if dernier:
            details = ', '.join(f'{nom} {valeur}' for nom, valeur in dernier['nombres'].items())
            lignes.append(f'Dernier : {dernier["sorte"]}, {dernier["resultat"]}, fin {dernier["fin"]}'
                          + (f' ({details})' if details else ''))

        lignes += ['', SEPARATEUR + ' Dernier test du branchement']
        with self._verrou:
            test = self._test
        if test is None:
            lignes.append('aucun depuis le démarrage.')
        else:
            lignes.append(f'le {test["date"]}')
            lignes += [f'{p["libelle"]} : {p["niveau"]}' for p in test['points']]

        lignes += ['', SEPARATEUR + ' Ce qui s’est passé']
        for ligne in lignes_historique(ctx):
            mot = ligne.get('mot') if isinstance(ligne, dict) else None
            if isinstance(mot, str) and filtrer_message(mot):
                nombres = ligne.get('nombres') if isinstance(ligne.get('nombres'), dict) else {}
                details = ', '.join(f'{n} {v}' for n, v in nombres.items()
                                    if isinstance(v, (int, float)) and not isinstance(v, bool))
                lignes.append(f'{ligne.get("date", "?")} {mot}' + (f' ({details})' if details else ''))

        lignes += ['', SEPARATEUR + f' Journaux hakos-* ({LIGNES_JOURNAL} dernières lignes, filtrées)']
        delai = budget.delai(2)
        sortie = self._sortie(COMMANDE_JOURNAL, delai) if delai else None
        if sortie is None:
            lignes.append('pas lus' + ('' if delai else ' (temps dépassé)') + '.')
        else:
            gardees, retirees = lire_journal(sortie, maintenant.tzinfo)
            lignes += gardees
            lignes.append(f'{retirees} ligne(s) retirée(s) : elles pouvaient contenir un nom ou une adresse.')
        texte = '\n'.join(lignes) + '\n'
        # Le socle refuse plus de 200 Kio : coupé à 190 Kio, sans couper un caractère en deux.
        return texte.encode('utf-8')[:190 * 1024].decode('utf-8', errors='ignore')

    def _lire_etat(self):
        try:
            donnees = json.loads(self._fichier_etat.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return donnees if isinstance(donnees, dict) else None


# Le module de la box : une seule instance, celle que range modules/__init__.py.
_BOITIER = Boitier()


def cartes(ctx):
    return _BOITIER.cartes(ctx)


def agir(ctx, carte, action, element, champs):
    return _BOITIER.agir(ctx, carte, action, element, champs)
