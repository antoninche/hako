#!/usr/bin/env python3
"""HakOS : « Gérer ma HAKO », service hakos-gestion (docs/chantier/conception.md, § 2 à 6).

Sert /api/gestion/ sur un socket Unix, derrière le nginx de l'accueil, une fois la HAKO installée.
Tout en JSON, corps de 16 Kio au plus, réponses « no-store ». Contrôles repris de l'assistant :
Host accepté par hote_accepte ; Origin, s'il est là, égal à http://<même hôte> ; X-Requested-With:
hako sur les POST et les DELETE (un formulaire d'un autre site ne peut pas l'envoyer). Erreurs :
{"erreur": "<code>", "message": "<phrase pour la famille>"} ; le frein (429) ajoute "attente"
(secondes) et l'en-tête Retry-After. Autres méthodes : 405 (sans corps pour HEAD).

  GET    resume    sans session : {"travail", "a_faire" (sans prénom), "changement", "derniere_copie"} ;
                   changement = nombre qui change quand les disques branchés changent, quand un
                   travail commence ou finit, ou quand les cartes « À faire » changent ;
                   derniere_copie = date ISO de la dernière copie de secours complète (rendue par
                   derniere_complete du module « copie »), ou null ; absente tant que la HAKO n'a pas
                   de module « copie »
  POST   session   {"mot_de_passe"} → {"jeton", "prenom", "inactivite", "duree_max"}
  DELETE session   ferme la session (et celle d'Immich)
  GET    vue       {"prenom", "travail", "a_faire", "changement", "rubriques": [{"id", "titre", "texte",
                   "cartes"}]} ; avec l'en-tête X-Hako-Relecture: auto (la page se relit seule parce que
                   « changement » a bougé), la session n'est pas prolongée
  POST   agir      {"carte", "action", "element", "champs"} → {"message", "fiche"?, "travail"?,
                   "telecharger"?} ; carte « travail », action « arreter » : arrête le travail en cours
  POST   choix     {"carte", "choix", "valeur"} → {"message"}
  GET    travail   {"travail", "dernier", "attente"} ; la phrase de fin et les nombres seulement avec
                   la session ; sans elle, « dernier » et « attente » gardent CLES_DERNIER_PUBLIQUES :
                   sorte, fin, resultat, titre et la consigne « debrancher » (mot fixe de
                   travaux.CONSIGNES, ou null) ; « attente » : le dernier résultat en « non »
                   (travaux.attente), ou null
Session : en-tête X-Hako-Session (session.py). Les cartes viennent des modules (modules/__init__.py) ;
le socle vérifie que la carte, l'action, l'élément, le choix et les champs demandés sont bien ceux
que le module montre en ce moment, avant de l'appeler.

Réponse d'une action (reponse_action) : « message » ; « fiche » {"titre", "lignes", "note", "qr"?,
"adresse"?, "unique"?, "secret"?} : qr = lignes de 0 et de 1 (1 = point noir), autant de lignes que de
colonnes, marge comprise, de 21 à 177 ; adresse = texte écrit sous le code ; unique = vrai pour une
fiche que la HAKO ne remontrera pas (un mot de passe : la page demande de la garder) ; secret = vrai
pour un QR code qui vaut un mot de passe (la page ne l'imprime pas, et le ferme sans session) ; « telecharger » {"nom", "texte"} : un
fichier que la page propose d'enregistrer, nom en [a-z0-9.-] (80 au plus), texte de 200 Kio au plus
en UTF-8. Ce qui est hors format n'est pas donné à la page, et le journal le dit (sans le contenu).

Un seul processus, plusieurs fils : le serveur (un fil par requête), le fil des travaux longs
(travaux.py, un seul à la fois), le fil de veille : toutes les 3 s, session expirée et disques USB
branchés (disques.liste() ; module.disque_branche pour un disque nouveau, y compris ceux déjà là au
démarrage, pour un disque déjà vu qui devient lisible (sa partition principale apparaît) ou qui
change de clé) ; chaque minute, module.veille (tâches à heure fixe) et retrait des clés d'API
temporaires restées (dès le premier tour, puis chaque minute tant que la base ne répond pas).
ctx.premier_tour est vrai pour veille et disque_branche pendant le premier tour de veille qui a pu
lire la liste des disques (disques déjà branchés au démarrage, après une coupure par exemple).
À l'arrêt (SIGTERM) : plus aucune requête, veille arrêtée, travail en cours prié de s'arrêter
(20 s au plus, sinon il sera noté « interrompu » au démarrage suivant), disques ouverts par le
service fermés (ce qui reste est écrit : ntfs-3g a fini avant la sortie du service ; 60 s au plus),
session d'Immich rendue. TimeoutStopSec de hakos-gestion.service laisse ce temps.

Journal (journalctl -u hakos-gestion) : jamais de prénom, d'identifiant, de mot de passe, de jeton
ni de nom de fichier ; des mots fixes et des nombres.

Variables (valeurs de la box par défaut ; les essais les changent) :
  HAKOS_BOITE       /opt/box : dossiers immich/ et nextcloud/ (ctx.chemins)
  HAKOS_ETAT        /var/lib/hakos : marqueur « installee » ; gestion/ (réglages, travaux, frein, journal)
  HAKOS_SOCKET      /run/hakos-gestion/api.sock
  HAKOS_IMMICH_URL  http://127.0.0.1:12283
  HAKOS_ASSISTANT   /opt/box/assistant : comptes.py, foyer.py et hote_accepte, importés tels quels
  HAKOS_DISQUES     /run/hakos-disques : points de montage des disques USB
Bibliothèque standard de Python seulement.
"""

import os
import sys
from pathlib import Path

ASSISTANT = os.environ.get('HAKOS_ASSISTANT', '/opt/box/assistant')
for _dossier in (str(Path(__file__).resolve().with_name('modules')), ASSISTANT):
    if _dossier not in sys.path:
        sys.path.append(_dossier)

import ipaddress  # noqa: E402 : après le chemin de l'assistant
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import socketserver  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
from datetime import datetime  # noqa: E402
from http.server import BaseHTTPRequestHandler  # noqa: E402

import comptes  # noqa: E402
import modules as modules_box  # noqa: E402
import oubli  # noqa: E402
from assistant import hote_accepte  # noqa: E402
from bouton import Bouton  # noqa: E402
from contexte import BaseImmich, Chemins, Contexte, Echec, Refus  # noqa: E402
from disques import Disques, ErreurDisque  # noqa: E402
from reglages import Historique, Reglages, nettoyer_provisoires  # noqa: E402
from session import SQL_ADMINS, Frein, Sessions  # noqa: E402
from travaux import PHRASE_COUPE, Travaux  # noqa: E402

PREFIXE = '/api/gestion/'
TAILLE_MAX = 16 * 1024
VIDAGE_MAX = 64 * 1024         # corps refusé encore lu (et jeté) pour garder la connexion propre
ENTETE_SESSION = 'X-Hako-Session'
ENTETE_RELECTURE = 'X-Hako-Relecture'   # « auto » : la page se relit seule, ce n'est pas un geste
ROUTES = {('GET', 'resume'), ('GET', 'vue'), ('GET', 'travail'), ('POST', 'session'),
          ('DELETE', 'session'), ('POST', 'agir'), ('POST', 'choix'), ('POST', 'bouton')}
NIVEAUX = ('probleme', 'attention', 'attente', 'ok')
NOM_MODULE = re.compile(r'[a-z][a-z0-9_]{0,30}')
IDENTIFIANT = re.compile(r'[a-z0-9][a-z0-9_-]{0,79}')
CHOIX = re.compile(r'[a-z0-9_]{1,40}')
LONGUEUR_ELEMENT = 200
LONGUEUR_CHAMP = 200
NOM_FICHIER = re.compile(r'[a-z0-9][a-z0-9.-]{0,79}')   # nom d'un fichier à enregistrer
TEXTE_FICHIER_MAX = 200 * 1024                         # octets, en UTF-8
QR_MIN, QR_MAX = 21, 177                               # lignes d'un QR code, marge comprise
QR_LIGNE = re.compile(r'[01]+')
MODULE_COPIE = 'copie'         # module de la copie de secours (conception, § 7.2)
SORTE_COPIE = 'copie'          # sorte de ses travaux de copie
CARTE_TRAVAIL = 'travail'      # carte du socle : action « arreter »
INTERVALLE_VEILLE = 3
FILS_VUE = 4                   # modules lus en même temps pour GET /vue
# Le dernier résultat sans le mot de passe : des mots fixes, des dates et le titre (jamais de prénom).
CLES_DERNIER_PUBLIQUES = ('sorte', 'fin', 'resultat', 'titre', 'debrancher')
ATTENTE_ARRET = 20             # secondes laissées au travail en cours quand le service s'arrête
ATTENTE_VEILLE = 5             # secondes laissées au tour de veille en cours, avant d'arrêter le travail
ATTENTE_DISQUES = 60           # secondes laissées à la fermeture des disques, après le travail

MESSAGE_FIN = 'Pour continuer, tapez de nouveau le mot de passe de la personne responsable.'
MESSAGE_INCONNU = 'La HAKO ne connaît pas cette demande. Mettez la page à jour, puis recommencez.'
# « Recharger » la page fermerait la session : la page a son bouton « Mettre la page à jour », qui relit tout.
MESSAGE_INVALIDE = 'La HAKO n’a pas compris la demande. Mettez la page à jour, puis recommencez.'
MESSAGE_INTERDIT = 'Ouvrez cette page par l’adresse de votre HAKO, par exemple http://hako.local.'
MESSAGE_PERIME = ('La page n’était plus à jour. Elle vient de se mettre à jour\u00a0: regardez, puis '
                  'recommencez si besoin.')
MESSAGE_LECTURE = 'La HAKO n’a pas pu afficher cette page. Réessayez dans un moment.'
MESSAGE_CARTE = 'La HAKO n’a pas pu afficher cette partie. Réessayez dans un moment.'
MESSAGE_ACTION = 'La HAKO n’a pas pu le faire. Mettez la page à jour pour voir où elle en est.'
MESSAGE_CHOIX_OPTION = 'Choisissez une réponse dans la liste.'
MESSAGE_FAIT = 'C’est fait.'


def journal(texte):
    print(texte, flush=True)


def maintenant():
    return datetime.now().astimezone()


def verifier_modules(liste):
    """Chaque module a un NOM unique (lettres minuscules, chiffres, _), cartes() et agir()."""
    noms = set()
    for module in liste:
        nom = getattr(module, 'NOM', None)
        if not isinstance(nom, str) or not NOM_MODULE.fullmatch(nom) or nom in noms or nom == CARTE_TRAVAIL:
            raise ValueError(f'module sans NOM valable ou en double : {nom!r}')
        if not callable(getattr(module, 'cartes', None)) or not callable(getattr(module, 'agir', None)):
            raise ValueError(f'module {nom} : cartes() et agir() obligatoires')
        noms.add(nom)


def cle_disque(disque):
    return str(getattr(disque, 'cle', '') or getattr(disque, 'nom', ''))


def chercher(liste, ident):
    for objet in liste if isinstance(liste, list) else []:
        if isinstance(objet, dict) and objet.get('id') == ident:
            return objet
    return None


def texte(corps, cle, longueur, vide=False):
    valeur = corps.get(cle)
    if not isinstance(valeur, str) or len(valeur) > longueur or (not vide and not valeur):
        raise Refus(400, 'invalide', MESSAGE_INVALIDE)
    return valeur


def champs_valides(action, champs):
    """Les champs déclarés par l'action, en texte ; une option de la liste pour un champ « choix »."""
    if champs is None:
        champs = {}
    attendus = {c['id']: c for c in action.get('champs') or []
                if isinstance(c, dict) and isinstance(c.get('id'), str)}
    if not isinstance(champs, dict) or set(champs) - set(attendus):
        raise Refus(400, 'invalide', MESSAGE_INVALIDE)
    propres = {}
    for ident, champ in attendus.items():
        valeur = champs.get(ident, '')
        if not isinstance(valeur, str) or len(valeur) > LONGUEUR_CHAMP:
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        if champ.get('type') == 'choix':
            options = {o.get('valeur') for o in champ.get('options') or [] if isinstance(o, dict)}
            if valeur not in options:
                raise Refus(400, 'choix', MESSAGE_CHOIX_OPTION)
        propres[ident] = valeur
    return propres


def qr_valide(lignes):
    """Vrai pour un QR code dessinable : lignes de 0 et de 1, carré (marge comprise), 21 à 177 lignes."""
    return (isinstance(lignes, list) and QR_MIN <= len(lignes) <= QR_MAX
            and all(isinstance(ligne, str) and len(ligne) == len(lignes) and QR_LIGNE.fullmatch(ligne)
                    for ligne in lignes))


def fichier_propre(fichier):
    """{'nom', 'texte'} d'un fichier à enregistrer, ou None s'il est hors format (nom, type, taille)."""
    if not isinstance(fichier, dict):
        return None
    nom, contenu = fichier.get('nom'), fichier.get('texte')
    if not isinstance(nom, str) or not NOM_FICHIER.fullmatch(nom) or not isinstance(contenu, str):
        return None
    try:
        taille = len(contenu.encode('utf-8'))
    except UnicodeEncodeError:   # texte mal décodé (demi-caractère) : il ne s'écrirait pas en réponse
        return None
    return {'nom': nom, 'texte': contenu} if taille <= TEXTE_FICHIER_MAX else None


def reponse_action(reponse):
    """Ce que la page reçoit d'une action : (réponse, écarts).

    La réponse a toujours « message » ; « fiche » si le module en donne une, sans « qr » ni
    « adresse » hors format ; « telecharger » s'il est au format. écarts : mots fixes de ce qui n'est
    pas donné, pour le journal (jamais le contenu).
    """
    reponse = reponse if isinstance(reponse, dict) else {}
    message = reponse.get('message')
    resultat = {'message': message if isinstance(message, str) else MESSAGE_FAIT}
    ecarts = []
    if isinstance(reponse.get('fiche'), dict):
        fiche = dict(reponse['fiche'])
        if 'qr' in fiche and not qr_valide(fiche['qr']):
            del fiche['qr']
            ecarts.append('qr')
        if 'adresse' in fiche and not isinstance(fiche['adresse'], str):
            del fiche['adresse']
            ecarts.append('adresse')
        resultat['fiche'] = fiche
    if 'telecharger' in reponse:
        fichier = fichier_propre(reponse['telecharger'])
        if fichier is None:
            ecarts.append('fichier')
        else:
            resultat['telecharger'] = fichier
    return resultat, ecarts


def lisible(disque):
    """Vrai si la HAKO sait lire le disque (Disque.lisible : partition principale exFAT, FAT ou NTFS)."""
    return bool(getattr(disque, 'lisible', False))


def resultat_public(resultat):
    """Un résultat de travail sans le mot de passe : CLES_DERNIER_PUBLIQUES seulement (None : None)."""
    return None if resultat is None else {cle: resultat.get(cle) for cle in CLES_DERNIER_PUBLIQUES}


class Gestion:
    """Le socle : routes, modules, veille. Tout ce qui parle au système est donné au constructeur."""

    def __init__(self, *, sessions, reglages, historique, travaux, base, docker, nextcloud, disques,
                 chemins, horloge, journal, modules=None, rubriques=None, bouton=None):
        self.sessions = sessions
        self.bouton = bouton            # bouton.Bouton, ou None (essais, box sans bouton)
        self.reglages = reglages
        self.historique = historique
        self.travaux = travaux
        self.base = base
        self.docker = docker
        self.nextcloud = nextcloud
        self.disques = disques
        self.chemins = chemins
        self.horloge = horloge
        self.journal = journal
        self.modules = tuple(modules_box.MODULES if modules is None else modules)
        self.rubriques = tuple(modules_box.RUBRIQUES if rubriques is None else rubriques)
        verifier_modules(self.modules)
        self._fin = threading.Event()
        self._disques_vus = {}          # clé → lisible, au dernier tour de veille
        self._disques_en_panne = False
        self._premier_tour = True
        self._minute = None
        self._cles_nettoyees = False
        self._base_attendue = False
        # « changement » de GET /resume : part d'un nombre tiré au hasard, pour qu'une page restée
        # ouverte pendant un redémarrage du service voie un autre nombre (elle se relit, et apprend que
        # sa session est finie) ; puis grandit de 1 à chaque changement vu.
        self._verrou_changement = threading.Lock()
        self._changement = secrets.randbelow(1 << 30)
        self._signature = None
        self._version_disques = 0

    def contexte(self, session=None, premier_tour=False):
        return Contexte(base=self.base, docker=self.docker, nextcloud=self.nextcloud,
                        reglages=self.reglages, historique=self.historique, travaux=self.travaux,
                        disques=self.disques, chemins=self.chemins, horloge=self.horloge,
                        journal=self.journal, session=session, premier_tour=premier_tour)

    def _changement_vu(self, a_faire):
        """Le compteur « changement », avancé si les disques, les travaux ou « À faire » ont changé.

        Comparé à ce qu'a vu la lecture précédente (resume ou vue, de n'importe quelle page) : deux
        changements entre deux lectures n'avancent le compteur qu'une fois, ce qui suffit à la page.
        Les disques et les travaux ont chacun leur numéro de version : un disque branché puis
        débranché entre deux lectures compte quand même.
        """
        try:
            cartes = json.dumps(a_faire, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            cartes = ''
        with self._verrou_changement:
            signature = (self._version_disques, self.travaux.version(), cartes)
            if signature != self._signature:
                if self._signature is not None:
                    self._changement += 1
                self._signature = signature
            return self._changement

    # --- Appels aux modules ---

    def _appeler(self, module, quoi, message, fonction, *arguments):
        """Appelle un module ; Refus passe tel quel, toute autre erreur devient 500 avec message."""
        try:
            return fonction(*arguments)
        except Refus:
            raise
        except Exception as erreur:  # noqa: BLE001 : un module en panne ne fait pas tomber le service
            # Seuls les messages d'Echec sont sûrs ; les autres peuvent citer un prénom ou un fichier.
            detail = str(erreur) if isinstance(erreur, Echec) else type(erreur).__name__
            self.journal(f'module {module.NOM} : {quoi} en panne ({detail})')
            raise Refus(500, 'interne', message) from None

    def _sans_echec(self, module, quoi, fonction, *arguments):
        try:
            self._appeler(module, quoi, MESSAGE_ACTION, fonction, *arguments)
        except Refus as refus:
            if refus.statut != 500:
                self.journal(f'module {module.NOM} : {quoi} refusé ({refus.code})')

    def _module_de(self, carte):
        for module in self.modules:
            if carte == module.NOM or carte.startswith(module.NOM + '-'):
                return module
        return None

    def _carte_propre(self, module, carte):
        """Carte complétée de ses listes vides, ou None si elle n'appartient pas au module."""
        ids = {r[0] for r in self.rubriques}
        if not isinstance(carte, dict) or not isinstance(carte.get('id'), str) \
                or not IDENTIFIANT.fullmatch(carte['id']) \
                or self._module_de(carte['id']) is not module or carte.get('rubrique') not in ids:
            self.journal(f'module {module.NOM} : carte hors format, pas montrée')
            return None
        propre = dict(carte)
        propre['ordre'] = carte['ordre'] if isinstance(carte.get('ordre'), int) else 100
        for cle in ('titre', 'texte'):
            propre[cle] = carte[cle] if isinstance(carte.get(cle), str) else ''
        propre['etat'] = carte['etat'] if isinstance(carte.get('etat'), dict) else None
        for cle in ('lignes', 'choix', 'actions', 'elements'):
            propre[cle] = carte[cle] if isinstance(carte.get(cle), list) else []
        try:
            # Une valeur qui ne s'écrit pas en JSON (date, chemin, texte mal décodé) ferait tomber
            # tout l'écran au moment de répondre : seule cette carte est écartée.
            json.dumps(propre, ensure_ascii=False).encode()
        except (TypeError, ValueError, RecursionError):
            self.journal(f'module {module.NOM} : carte hors format, pas montrée')
            return None
        return propre

    def _cartes(self, module, ctx, message):
        brutes = self._appeler(module, 'cartes', message, module.cartes, ctx)
        cartes = [self._carte_propre(module, c) for c in (brutes if isinstance(brutes, list) else [])]
        return [c for c in cartes if c is not None]

    def _carte_en_panne(self, module, texte_):
        rubrique = getattr(module, 'RUBRIQUE', None)
        if rubrique not in {r[0] for r in self.rubriques}:
            rubrique = self.rubriques[-1][0]    # « Ma HAKO » : sinon la carte ne serait nulle part
        return {'id': f'{module.NOM}-indisponible', 'rubrique': rubrique, 'ordre': 1000,
                'titre': 'Une partie ne répond pas', 'texte': texte_,
                'etat': {'niveau': 'probleme', 'phrase': 'Ne répond pas pour l’instant.'},
                'lignes': [], 'choix': [], 'actions': [], 'elements': []}

    def _a_faire(self):
        ctx = self.contexte()
        cartes = []
        for module in self.modules:
            fonction = getattr(module, 'a_faire', None)
            if not callable(fonction):
                continue
            try:
                brutes = self._appeler(module, 'a_faire', MESSAGE_LECTURE, fonction, ctx)
            except Refus:
                continue
            for carte in brutes if isinstance(brutes, list) else []:
                if isinstance(carte, dict) and isinstance(carte.get('id'), str) \
                        and carte.get('niveau') in NIVEAUX and isinstance(carte.get('titre'), str):
                    texte_ = carte.get('texte')
                    lien = carte.get('lien')
                    cartes.append({'id': carte['id'], 'niveau': carte['niveau'], 'titre': carte['titre'],
                                   'texte': texte_ if isinstance(texte_, str) else '',
                                   'lien': lien if isinstance(lien, str) else '/gerer/'})
        return sorted(cartes, key=lambda c: NIVEAUX.index(c['niveau']))

    # --- Routes ---

    def _session(self, jeton, signe_de_vie=True):
        session = self.sessions.valider(jeton, signe_de_vie=signe_de_vie)
        if session is None:
            raise Refus(401, 'session', MESSAGE_FIN)
        return session

    def resume(self):
        travail = self.travaux.en_cours()
        a_faire = self._a_faire()
        resume = {'travail': travail, 'a_faire': a_faire, 'changement': self._changement_vu(a_faire),
                  'bouton': self.etat_bouton()}
        # Sans module de copie, rien à dire : la page d'accueil garde sa phrase d'avant.
        copie = next((module for module in self.modules if module.NOM == MODULE_COPIE), None)
        if copie is not None:
            resume['derniere_copie'] = self._derniere_copie(copie)
        return resume

    def _derniere_copie(self, module):
        """Date de la dernière copie complète (une copie allée au bout peut rester « à refaire »), ou None."""
        fonction = getattr(module, 'derniere_complete', None)
        if not callable(fonction):
            return None
        try:
            date = self._appeler(module, 'derniere_complete', MESSAGE_LECTURE, fonction, self.contexte())
        except Refus:
            return None
        return date if isinstance(date, str) else None

    def travail(self, jeton):
        # « attente » : le dernier « Ne débranchez pas encore » pas oublié, même si un autre travail a fini
        # après lui (« dernier ») ; la page le montre en premier.
        dernier, attente = self.travaux.plus_recent(), self.travaux.attente()
        if (dernier is not None or attente is not None) \
                and (not jeton or self.sessions.valider(jeton, signe_de_vie=False) is None):
            # Sans le mot de passe : ni la phrase de fin (elle peut citer un prénom), ni les nombres ;
            # la consigne de débrancher, un mot fixe, reste : la session finit souvent avant le travail.
            dernier, attente = resultat_public(dernier), resultat_public(attente)
        return {'travail': self.travaux.en_cours(), 'dernier': dernier, 'attente': attente}

    def etat_bouton(self):
        """{'ouvert', 'minutes'} : la fenêtre du nouveau mot de passe, ouverte par un appui sur le bouton.

        Sans session : la page du mot de passe oublié le lit. Ne dit rien d'autre qu'un appui récent.
        """
        reste = self.bouton.reste() if self.bouton is not None else 0
        return {'ouvert': reste > 0, 'minutes': -(-reste // 60)}

    def nouveau_mot_bouton(self):
        """POST /bouton : nouveau mot de passe de la personne responsable, fenêtre du bouton ouverte."""
        if self.bouton is None:
            raise Refus(403, 'bouton', oubli.MESSAGE_FERME)
        return oubli.nouveau_mot(self.contexte(), self.bouton,
                                 lambda: self.sessions.fermer_tout('nouveau mot de passe par le bouton'))

    def ouvrir_session(self, corps, appareil=''):
        return self.sessions.ouvrir(corps.get('mot_de_passe'), appareil)

    def fermer_session(self, jeton):
        if not self.sessions.fermer(jeton):
            raise Refus(401, 'session', MESSAGE_FIN)
        return {'message': 'Vous n’agissez plus comme personne responsable.'}

    def vue(self, jeton, auto=False):
        """Tout l'écran. auto : la page se relit seule (« changement » a bougé) ; la session ne dure
        pas plus longtemps pour autant (ce n'est pas un geste de la personne)."""
        session = self._session(jeton, signe_de_vie=not auto)
        ctx = self.contexte(session)

        def lire(module):
            try:
                return self._cartes(module, ctx, MESSAGE_CARTE)
            except Refus as refus:
                return [self._carte_en_panne(module, refus.message)]

        # Les modules sont lus en même temps (contrat de modules/__init__.py) : la page attend le plus
        # lent (Immich, Nextcloud), pas la somme de tous.
        with ThreadPoolExecutor(max_workers=FILS_VUE, thread_name_prefix='vue') as fils:
            lues = list(fils.map(lire, self.modules))
        par_rubrique = {r[0]: [] for r in self.rubriques}
        for cartes in lues:
            for carte in cartes:
                par_rubrique.setdefault(carte['rubrique'], []).append(carte)
        rubriques = []
        for ident, titre, texte_ in self.rubriques:
            cartes = sorted(par_rubrique.get(ident, []), key=lambda c: (c['ordre'], c['id']))
            if cartes:
                rubriques.append({'id': ident, 'titre': titre, 'texte': texte_, 'cartes': cartes})
        travail = self.travaux.en_cours()
        a_faire = self._a_faire()
        return {'prenom': session.prenom, 'travail': travail, 'a_faire': a_faire,
                'changement': self._changement_vu(a_faire), 'rubriques': rubriques}

    def _trouver(self, module, ctx, carte):
        trouvee = chercher(self._cartes(module, ctx, MESSAGE_ACTION), carte)
        if trouvee is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        return trouvee

    def agir(self, jeton, corps):
        session = self._session(jeton)
        carte = texte(corps, 'carte', 80)
        action = texte(corps, 'action', 40)
        element = corps.get('element')
        if element is not None and (not isinstance(element, str) or len(element) > LONGUEUR_ELEMENT):
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        if carte == CARTE_TRAVAIL:
            return self._agir_travail(action)
        module = self._module_de(carte)
        if module is None:
            raise Refus(404, 'inconnu', MESSAGE_INCONNU)
        ctx = self.contexte(session)
        trouvee = self._trouver(module, ctx, carte)
        if element is None:
            actions = trouvee['actions']
        else:
            objet = chercher(trouvee['elements'], element)
            if objet is None:
                raise Refus(409, 'perime', MESSAGE_PERIME)
            actions = objet.get('actions') or []
        declaree = chercher(actions, action)
        if declaree is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        champs = champs_valides(declaree, corps.get('champs'))
        avant = self.travaux.lances()
        try:
            reponse = self._appeler(module, 'agir', MESSAGE_ACTION, module.agir, ctx, carte, action, element,
                                    champs)
        except Refus as refus:
            self.journal(f'action refusée : {module.NOM}/{action} ({refus.code})')
            raise
        resultat, ecarts = reponse_action(reponse)
        for quoi in ecarts:
            self.journal(f'module {module.NOM} : {quoi} hors format, pas donné')
        if (isinstance(reponse, dict) and reponse.get('travail')) or self.travaux.lances() > avant:
            resultat['travail'] = True
        try:
            # Une fiche qui ne s'écrit pas en JSON ferait tomber la réponse après coup, sans rien dire.
            json.dumps(resultat, ensure_ascii=False).encode()
        except (TypeError, ValueError, RecursionError):
            self.journal(f'module {module.NOM} : réponse hors format ({module.NOM}/{action})')
            raise Refus(500, 'interne', MESSAGE_ACTION) from None
        self.journal(f'action faite : {module.NOM}/{action}')
        return resultat

    def _agir_travail(self, action):
        if action != 'arreter':
            raise Refus(404, 'inconnu', MESSAGE_INCONNU)
        if self.travaux.arreter():
            return {'message': 'La HAKO arrête ce travail. Cela peut prendre quelques secondes.'}
        return {'message': 'Il n’y a plus rien en cours.'}

    def choisir(self, jeton, corps):
        session = self._session(jeton)
        carte = texte(corps, 'carte', 80)
        choix = texte(corps, 'choix', 40)
        valeur = corps.get('valeur')
        if not CHOIX.fullmatch(choix) or not isinstance(valeur, bool):
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        module = self._module_de(carte)
        if module is None:
            raise Refus(404, 'inconnu', MESSAGE_INCONNU)
        ctx = self.contexte(session)
        if chercher(self._trouver(module, ctx, carte)['choix'], choix) is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        fonction = getattr(module, 'choisir', None)
        if callable(fonction):
            reponse = self._appeler(module, 'choisir', MESSAGE_ACTION, fonction, ctx, carte, choix, valeur)
            reponse = reponse if isinstance(reponse, dict) else {}
            message = reponse['message'] if isinstance(reponse.get('message'), str) else MESSAGE_FAIT
        else:
            self.reglages.ecrire(f'{module.NOM}.{choix}', valeur)
            message = MESSAGE_FAIT
        self.journal(f'choix : {module.NOM}.{choix} = {"oui" if valeur else "non"}')
        self.historique.ajouter('réglage changé')
        return {'message': message}

    # --- Veille ---

    def veiller(self):
        """Un tour (toutes les 3 s) : session expirée, disques branchés ; une fois par minute, veille.

        Le premier tour (ctx.premier_tour) dure jusqu'à la fin du premier tour qui a pu lire la liste
        des disques : les disques vus alors étaient déjà branchés au démarrage du service.
        """
        self.sessions.expirer()
        lus = self._voir_disques()
        heure = self.horloge()
        minute = heure.replace(second=0, microsecond=0)
        if minute != self._minute:
            self._minute = minute
            self._chaque_minute(heure)
        if lus:
            self._premier_tour = False

    def _voir_disques(self):
        """Annonce aux modules les disques nouveaux ; rend vrai si la liste a pu être lue.

        Nouveau : une clé pas vue au tour d'avant (disque branché, ou dont la clé a changé, après une
        préparation par exemple), ou un disque déjà vu qui devient lisible (sa partition principale
        vient d'apparaître). Un disque débranché puis rebranché est nouveau de nouveau.
        """
        if self.disques is None:
            return True
        try:
            branches = list(self.disques.liste())
        except Exception as erreur:  # noqa: BLE001 : la veille continue
            if not self._disques_en_panne:
                self.journal(f'disques : liste impossible ({type(erreur).__name__})')
            self._disques_en_panne = True
            return False
        self._disques_en_panne = False
        vus = {cle_disque(d): d for d in branches}
        etats = {cle: lisible(d) for cle, d in vus.items()}
        nouveaux = [d for cle, d in vus.items() if cle not in self._disques_vus]
        lisibles = [d for cle, d in vus.items() if etats[cle] and self._disques_vus.get(cle) is False]
        partis = len(set(self._disques_vus) - set(vus))
        if etats != self._disques_vus:
            with self._verrou_changement:
                self._version_disques += 1
        self._disques_vus = etats
        if partis:
            self.journal(f'disque débranché ({partis})')
        if nouveaux:
            self.journal(f'disque branché ({len(nouveaux)})')
        if lisibles:
            self.journal(f'disque devenu lisible ({len(lisibles)})')
        if nouveaux or lisibles:
            ctx = self.contexte(premier_tour=self._premier_tour)
            for disque in nouveaux + lisibles:
                for module in self.modules:
                    fonction = getattr(module, 'disque_branche', None)
                    if callable(fonction):
                        self._sans_echec(module, 'disque_branche', fonction, ctx, disque)
        return True

    def _chaque_minute(self, heure):
        try:
            self._nettoyer_cles()
        except Exception as erreur:  # noqa: BLE001 : la veille des modules (copie de nuit) passe quand même
            self.journal(f"clés d'API temporaires : erreur ({type(erreur).__name__})")
        ctx = self.contexte(premier_tour=self._premier_tour)
        for module in self.modules:
            fonction = getattr(module, 'veille', None)
            if callable(fonction):
                self._sans_echec(module, 'veille', fonction, ctx, heure)

    def _nettoyer_cles(self):
        """Clés d'API « hakos-… » restées d'un passage précédent : réessayé chaque minute jusqu'au succès."""
        if self._cles_nettoyees and not self.base.cles_en_attente:
            return
        try:
            retirees = self.base.retirer_cles_restees()
        except Echec as erreur:
            if not self._base_attendue:
                self.journal(f"clés d'API temporaires : nouvel essai dans une minute ({erreur})")
            self._base_attendue = True
            return
        self._cles_nettoyees = True
        if retirees:
            self.journal(f"clés d'API temporaires restées, retirées : {retirees}")

    def boucle_veille(self, intervalle=INTERVALLE_VEILLE):
        while True:
            try:
                self.veiller()
            except Exception as erreur:  # noqa: BLE001 : la veille ne s'arrête jamais sur une erreur
                self.journal(f'veille : erreur ({type(erreur).__name__})')
            if self._fin.wait(intervalle):
                return

    def arreter(self):
        self._fin.set()


class Gestionnaire(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'HakOS'
    sys_version = ''

    def address_string(self):
        return 'nginx'

    def log_message(self, format, *args):  # noqa: A002 : signature de BaseHTTPRequestHandler
        pass  # pas de journal d'accès : le nginx n'envoie ni adresse ni jeton à journaliser

    def _sans_corps(self):
        """Vrai si la requête n'annonce aucun corps : rien à lire avant de répondre."""
        return not self.headers.get('Content-Length') and not self.headers.get('Transfer-Encoding')

    def _vider_corps(self):
        """Corps refusé sans être lu : lu et jeté s'il est petit, sinon la connexion sera fermée."""
        try:
            longueur = int(self.headers.get('Content-Length', ''))
        except ValueError:
            return
        if not self.headers.get('Transfer-Encoding') and 0 <= longueur <= VIDAGE_MAX:
            self.rfile.read(longueur)
            self._corps_lu = True

    def _repondre(self, statut, corps, entetes=None):
        if not self._corps_lu:
            self._vider_corps()
        donnees = json.dumps(corps, ensure_ascii=False, separators=(',', ':')).encode()
        self.send_response(statut)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(donnees)))
        self.send_header('Cache-Control', 'no-store')
        for nom, valeur in (entetes or {}).items():
            self.send_header(nom, valeur)
        if not self._corps_lu:
            # Le reste du corps serait lu comme une autre requête : la connexion s'arrête là.
            self.send_header('Connection', 'close')
            self.close_connection = True
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(donnees)

    def _route(self):
        chemin = self.path.split('?', 1)[0]
        return chemin[len(PREFIXE):] if chemin.startswith(PREFIXE) else None

    def _controler(self, methode):
        hote = self.headers.get('Host', '')
        if not hote_accepte(hote):
            raise Refus(403, 'interdit', MESSAGE_INTERDIT)
        origine = self.headers.get('Origin')
        if origine is not None and origine != f'http://{hote}':
            raise Refus(403, 'interdit', MESSAGE_INTERDIT)
        if methode in ('POST', 'DELETE') and self.headers.get('X-Requested-With') != 'hako':
            raise Refus(403, 'interdit', MESSAGE_INTERDIT)

    def _lire_corps(self):
        if not (self.headers.get('Content-Type') or '').lower().startswith('application/json'):
            raise Refus(415, 'invalide', MESSAGE_INVALIDE)
        if self.headers.get('Transfer-Encoding'):
            raise Refus(411, 'invalide', MESSAGE_INVALIDE)
        try:
            longueur = int(self.headers.get('Content-Length', ''))
        except ValueError:
            raise Refus(411, 'invalide', MESSAGE_INVALIDE) from None
        if not 0 <= longueur <= TAILLE_MAX:
            raise Refus(413, 'trop_long', MESSAGE_INVALIDE)
        donnees = self.rfile.read(longueur)
        self._corps_lu = True
        try:
            corps = json.loads(donnees or b'{}')
        except ValueError:
            raise Refus(400, 'invalide', MESSAGE_INVALIDE) from None
        if not isinstance(corps, dict):
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        return corps

    def _appareil(self):
        """Adresse IPv4 de l'appareil, que nginx met dans X-Real-IP pour /api/gestion/session seulement
        (accueil.conf) ; '' si elle manque ou n'est pas une adresse. Sert au frein, jamais écrite."""
        texte = (self.headers.get('X-Real-IP') or '').strip()
        try:
            return str(ipaddress.IPv4Address(texte))
        except ValueError:
            return ''

    def _traiter(self, methode):
        gestion = self.server.gestion
        self._corps_lu = self._sans_corps()
        try:
            self._controler(methode)
            route = self._route()
            if route is None or route not in {r for _, r in ROUTES}:
                raise Refus(404, 'inconnu', MESSAGE_INCONNU)
            if (methode, route) not in ROUTES:
                raise Refus(405, 'methode', MESSAGE_INCONNU)
            jeton = self.headers.get(ENTETE_SESSION)
            auto = (self.headers.get(ENTETE_RELECTURE) or '').strip().lower() == 'auto'
            if methode == 'GET':
                reponse = {'resume': gestion.resume, 'vue': lambda: gestion.vue(jeton, auto=auto),
                           'travail': lambda: gestion.travail(jeton)}[route]()
            elif methode == 'DELETE':
                reponse = gestion.fermer_session(jeton)
            else:
                corps = self._lire_corps()
                if route == 'session':
                    reponse = gestion.ouvrir_session(corps, self._appareil())
                elif route == 'agir':
                    reponse = gestion.agir(jeton, corps)
                elif route == 'bouton':
                    reponse = gestion.nouveau_mot_bouton()
                else:
                    reponse = gestion.choisir(jeton, corps)
            self._repondre(200, reponse)
        except Refus as refus:
            attente = refus.plus.get('attente')
            entetes = {'Retry-After': str(attente)} if isinstance(attente, int) and attente > 0 else None
            corps = {'erreur': refus.code, 'message': refus.message, **refus.plus}
            self._repondre(refus.statut, corps, entetes)
        except Exception as erreur:  # noqa: BLE001 : la page reçoit une erreur lisible
            gestion.journal(f'erreur interne ({type(erreur).__name__})')
            self._repondre(500, {'erreur': 'interne', 'message': MESSAGE_LECTURE})

    def do_GET(self):  # noqa: N802 : nom imposé par BaseHTTPRequestHandler
        self._traiter('GET')

    def do_POST(self):  # noqa: N802
        self._traiter('POST')

    def do_DELETE(self):  # noqa: N802
        self._traiter('DELETE')

    def _refuser_methode(self):
        self._corps_lu = self._sans_corps()
        self._repondre(405, {'erreur': 'methode', 'message': MESSAGE_INCONNU})

    do_PUT = do_PATCH = do_OPTIONS = do_HEAD = _refuser_methode  # noqa: N815


class Serveur(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, chemin, gestion):
        self.gestion = gestion
        super().__init__(chemin, Gestionnaire)

    def get_request(self):
        requete, _ = super().get_request()
        requete.settimeout(30)
        return requete, ('nginx', 0)


def fabriquer(chemins, *, docker, immich, disques, base=None, nextcloud=None, horloge=maintenant,
              horloge_session=time.monotonic, horloge_frein=time.time, modules=None, journal=journal,
              bouton=None):
    """Le socle complet ; les essais donnent leurs propres docker, immich, disques, horloges, modules."""
    base = base or BaseImmich(docker, journal)
    frein = Frein(chemins.gestion / 'frein.json', horloge_frein, journal)
    sessions = Sessions(lambda: [ligne[0] for ligne in base.lire(SQL_ADMINS) if ligne], immich, frein,
                        journal, horloge=horloge_session)
    return Gestion(sessions=sessions, reglages=Reglages(chemins.gestion / 'reglages.json', journal),
                   historique=Historique(chemins.gestion / 'journal.json', horloge, journal),
                   travaux=Travaux(chemins.gestion / 'travaux.json', horloge, journal), base=base,
                   docker=docker, nextcloud=nextcloud if nextcloud is not None else comptes.Nextcloud(docker),
                   disques=disques, chemins=chemins, horloge=horloge, journal=journal, modules=modules,
                   bouton=bouton)


def fermer_disques(gestion, monte=os.path.ismount):
    """Ferme les disques USB que le service a ouverts (point de montage monté) ; rend leur nombre.

    disques.demonter écrit ce qui reste (sync) puis ferme : pour un disque NTFS, le programme
    ntfs-3g a fini d'écrire quand umount rend la main (FUSE en mode bloc envoie DESTROY et l'attend,
    d'après le code du noyau ; non vérifié sur la box). Il le faut avant la sortie du service : avec
    KillMode=mixed, systemd tue d'un coup ce qui reste dans l'unité (ntfs-3g compris) dès que le
    processus principal a fini. monte : os.path.ismount (changé par les essais).
    """
    disques = gestion.disques
    if disques is None or not callable(getattr(disques, 'demonter', None)):
        return 0
    try:
        branches = list(disques.liste())
    except Exception as erreur:  # noqa: BLE001 : l'arrêt continue
        gestion.journal(f"disques : liste impossible à l'arrêt ({type(erreur).__name__})")
        return 0
    fermes = 0
    for disque in branches:
        try:
            ouvert = monte(str(disques.point(disque)))
        except (OSError, TypeError, ValueError):
            ouvert = False
        if not ouvert:
            continue
        try:
            disques.demonter(disque)
        except ErreurDisque as erreur:
            gestion.journal(f"attention : disque pas fermé à l'arrêt ({erreur.detail or 'sans détail'})")
        except Exception as erreur:  # noqa: BLE001 : les autres disques passent quand même
            gestion.journal(f"attention : disque pas fermé à l'arrêt ({type(erreur).__name__})")
        else:
            fermes += 1
    if fermes:
        gestion.journal(f"disques fermés à l'arrêt : {fermes}")
    return fermes


def arreter_service(gestion, serveur, chemin_socket, attente=ATTENTE_ARRET, veille=None,
                    attente_disques=ATTENTE_DISQUES, monte=os.path.ismount):
    """Arrêt propre du service, dans cet ordre.

    Plus aucune requête acceptée (une requête déjà reçue finit dans son fil), veille arrêtée (son
    tour en cours fini, 5 s au plus : une copie de nuit qu'elle lancerait serait sinon coupée net),
    travail en cours prié de s'arrêter (attente en secondes), disques ouverts fermés (attente_disques
    en secondes : un disque qui n'a pas fini est laissé, et le journal le dit), session d'Immich
    rendue. Un travail lancé malgré tout pendant l'arrêt est noté « interrompu » au démarrage suivant.
    Au plus 5 + 20 + 60 s, plus la déconnexion d'Immich (10 s) : TimeoutStopSec=120s dans l'unité.
    """
    serveur.shutdown()
    serveur.server_close()
    try:
        os.unlink(chemin_socket)
    except FileNotFoundError:
        pass
    gestion.arreter()
    if veille is not None:
        veille.join(ATTENTE_VEILLE)
    # Personne ne l'a demandé depuis la page : la phrase de fin le dit (sauf si le travail a la sienne).
    if gestion.travaux.arreter(PHRASE_COUPE) and not gestion.travaux.attendre(attente):
        gestion.journal("attention : le travail en cours ne s'est pas arrêté à temps "
                        '(noté « interrompu » au démarrage suivant)')
    # Dans un fil, pour borner l'attente : un disque lent ne doit pas faire dépasser TimeoutStopSec.
    fil = threading.Thread(target=fermer_disques, args=(gestion, monte), name='disques', daemon=True)
    fil.start()
    fil.join(attente_disques)
    if fil.is_alive():
        gestion.journal("attention : un disque n'a pas fini de se fermer à temps")
    gestion.sessions.fermer_tout()


def main():
    boite = Path(os.environ.get('HAKOS_BOITE', '/opt/box'))
    etat = Path(os.environ.get('HAKOS_ETAT', '/var/lib/hakos'))
    chemin_socket = os.environ.get('HAKOS_SOCKET', '/run/hakos-gestion/api.sock')
    chemins = Chemins.depuis(boite, etat, os.environ.get('HAKOS_DISQUES', '/run/hakos-disques'))
    if not (etat / 'installee').exists():
        journal('HAKO pas encore installée : rien à faire.')
        return 0
    chemins.gestion.mkdir(mode=0o700, parents=True, exist_ok=True)
    provisoires = nettoyer_provisoires(chemins.gestion)
    if provisoires:
        journal(f'fichiers provisoires laissés par une coupure, retirés : {provisoires}')

    docker = comptes.Docker()
    immich = comptes.Immich(os.environ.get('HAKOS_IMMICH_URL', 'http://127.0.0.1:12283'), docker)
    bouton = Bouton(journal)
    gestion = fabriquer(chemins, docker=docker, immich=immich, disques=Disques(points=chemins.disques),
                        bouton=bouton)

    fin = threading.Event()
    bouton.demarrer(fin)
    for numero in (signal.SIGTERM, signal.SIGINT):
        signal.signal(numero, lambda *_: fin.set())
    if os.path.exists(chemin_socket):
        os.unlink(chemin_socket)
    serveur = Serveur(chemin_socket, gestion)
    # Le nginx (conteneur, utilisateur nginx) doit pouvoir s'y connecter ; le dossier reste à root.
    os.chmod(chemin_socket, 0o666)
    threading.Thread(target=serveur.serve_forever, name='http', daemon=True).start()
    veille = threading.Thread(target=gestion.boucle_veille, name='veille', daemon=True)
    veille.start()
    journal(f'« Gérer ma HAKO » prêt ({len(gestion.modules)} modules).')
    while not fin.wait(1):
        pass
    journal('arrêt du service demandé')
    arreter_service(gestion, serveur, chemin_socket, veille=veille)
    journal('service arrêté')
    return 0


if __name__ == '__main__':
    socket.setdefaulttimeout(None)
    sys.exit(main())
