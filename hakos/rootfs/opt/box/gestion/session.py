"""Le mot de passe de la personne responsable et la session de « Gérer ma HAKO » (conception, § 2.2-2.3).

HakOS ne garde rien sur la responsable : la page n'envoie que le mot de passe ; le service lit les
adresses des administrateurs d'Immich dans sa base (3 au plus, la plus ancienne d'abord), essaie
POST /api/auth/login sur 127.0.0.1:12283 pour chacune et garde la première qui répond 201 avec
isAdmin. Le jeton d'Immich reste en mémoire le temps de la session (appels d'administration), puis
POST /api/auth/logout le rend. Immich ne freine rien et le frein de nginx ne couvre pas 127.0.0.1 :
le service freine lui-même (Frein).

Frein, par appareil (l'adresse que nginx voit, passée dans X-Real-IP pour cette seule route) : à partir
de 5 mots de passe faux de suite, refus 429 pendant 1 minute, puis 2, 4, 8… (30 au plus) ; remis à zéro
au premier bon mot de passe. Un invité qui se trompe exprès ne bloque que son appareil, jamais la
personne responsable. Et un plafond commun : 100 mots de passe faux par heure, tous appareils
ensemble, gardé dans frein.json pour qu'un redémarrage ne le remette pas à zéro (changer d'adresse ne
donne donc pas d'essais sans fin). Les adresses restent en mémoire, jamais écrites. Un mot de passe
faux ne dit jamais quel compte existe.

Session : une seule à la fois (une nouvelle ferme l'ancienne) ; jeton secrets.token_urlsafe(32) dans
l'en-tête X-Hako-Session, seule son empreinte SHA-256 en mémoire, comparée par hmac.compare_digest ;
fin après 10 minutes sans rien faire ou 60 minutes en tout. Rien de tout cela n'est écrit sur le disque.
Les messages pour la famille sont ceux de la page (docs/chantier/preparation/page-et-ton.md, § 3.5).

D'après le code d'Immich v4.0.1 (carte-assistant.md, § 5.2 ; non essayé), chaque connexion refusée
écrit l'adresse essayée dans le journal d'Immich : celle de la responsable y passera à chaque mot de
passe faux, jamais le mot de passe.

Aucune variable d'essai : les adresses, Immich, le frein, le journal et l'horloge sont donnés au
constructeur (gestion.fabriquer).
"""

import hashlib
import hmac
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from contexte import ESPACE, Echec, Refus
from reglages import ecrire_json, lire_json

DUREE_INACTIVITE = 10 * 60
DUREE_MAX = 60 * 60
ESSAIS_LIBRES = 5           # mots de passe faux de suite d'un appareil avant sa première attente
PLAFOND_HEURE = 100         # mots de passe faux par heure, tous appareils ensemble
HEURE = 3600
APPAREILS_MAX = 1024        # appareils suivis en mémoire ; au-delà, les plus anciens sont oubliés
ATTENTE_MAX = 30            # minutes
ADMINS_MAX = 3
LONGUEUR_MAX = 200
SQL_ADMINS = 'SELECT email FROM "user" WHERE "isAdmin" AND "deletedAt" IS NULL ORDER BY "createdAt";'

MESSAGE_VIDE = 'Tapez le mot de passe de la personne responsable, tel qu’il est écrit sur votre fiche.'
MESSAGE_FAUX = ('Ce n’est pas ce mot de passe. Comparez avec votre fiche, mot par mot, '
                'sans oublier les tirets (-).')
MESSAGE_FAUX_ENCORE = ('Toujours pas. Le mot de passe a peut-être changé depuis votre fiche. '
                       'Demandez à la personne responsable, ou écrivez-nous.')
MESSAGE_FIN = 'Pour continuer, tapez de nouveau le mot de passe de la personne responsable.'
MESSAGE_INDISPONIBLE = ('Les photos ne répondent pas pour l’instant. La HAKO ne peut pas vérifier '
                        'le mot de passe. Réessayez dans quelques minutes.')


def attente_minutes(faux):
    """Minutes d'attente après « faux » mots de passe faux de suite : 0, puis 1, 2, 4, 8… 30 au plus."""
    if faux < ESSAIS_LIBRES:
        return 0
    # Exposant borné : un compteur énorme (frein.json abîmé) ne doit pas bloquer le service sur 2 ** n.
    return min(ATTENTE_MAX, 2 ** min(faux - ESSAIS_LIBRES, 5))


def message_attente(secondes):
    minutes = max(1, math.ceil(secondes / 60))
    return (f'Trop d’essais à la suite. Par sécurité, attendez {minutes}{ESPACE}minute'
            f'{"s" if minutes > 1 else ""} avant de réessayer.')


def empreinte(jeton):
    return hashlib.sha256(jeton.encode()).digest()


class Frein:
    """Mots de passe faux : compteur par appareil (en mémoire) et plafond commun (frein.json).

    frein.json = {"recents": [secondes, …]} : l'heure des mots de passe faux de la dernière heure.
    """

    def __init__(self, fichier, horloge=time.time, journal=None):
        self.fichier = Path(fichier)
        self._horloge = horloge          # heure du mur (secondes depuis 1970) : gardée sur le disque
        self._verrou = threading.Lock()
        self._appareils = {}             # adresse → [faux de suite, heure du dernier]
        donnees = lire_json(self.fichier, {}, journal)
        recents = donnees.get('recents') if isinstance(donnees, dict) else None
        self._recents = [float(t) for t in recents if isinstance(t, (int, float)) and not isinstance(t, bool)
                         ][-PLAFOND_HEURE:] if isinstance(recents, list) else []

    def faux_de_suite(self, appareil=''):
        with self._verrou:
            return self._appareils.get(appareil, [0, 0.0])[0]

    def _recents_de_l_heure(self, maintenant):
        # Une heure future (horloge revenue en arrière) compte encore : l'attente reste bornée à 1 h.
        return sorted(t for t in self._recents if maintenant - t < HEURE)

    def attente(self, appareil=''):
        """Secondes à attendre avant le prochain essai de cet appareil (0 : permis)."""
        with self._verrou:
            maintenant = self._horloge()
            attente = 0
            faux, dernier = self._appareils.get(appareil, [0, 0.0])
            delai = attente_minutes(faux) * 60
            if delai:
                # Une horloge revenue en arrière n'allonge jamais l'attente.
                attente = math.ceil(min(delai, max(0.0, dernier + delai - maintenant)))
            recents = self._recents_de_l_heure(maintenant)
            if len(recents) >= PLAFOND_HEURE:
                libre = recents[len(recents) - PLAFOND_HEURE] + HEURE
                attente = max(attente, math.ceil(min(HEURE, max(1.0, libre - maintenant))))
            return attente

    def faux(self, appareil=''):
        """Note un mot de passe faux de cet appareil ; rend son nombre de faux de suite."""
        with self._verrou:
            maintenant = self._horloge()
            compte = self._appareils.pop(appareil, [0, 0.0])
            compte[0] += 1
            compte[1] = maintenant
            self._appareils[appareil] = compte          # le plus récent en dernier
            while len(self._appareils) > APPAREILS_MAX:
                del self._appareils[next(iter(self._appareils))]
            self._recents = (self._recents_de_l_heure(maintenant) + [maintenant])[-PLAFOND_HEURE:]
            ecrire_json(self.fichier, {'recents': self._recents})
            return compte[0]

    def bon(self, appareil=''):
        """Bon mot de passe : l'appareil repart de zéro (le plafond commun, lui, reste)."""
        with self._verrou:
            self._appareils.pop(appareil, None)


class ImmichSession:
    """ctx.immich : appels à l'API d'Immich avec le jeton de la personne responsable."""

    def __init__(self, immich, jeton, id_compte):
        self._immich = immich
        self._jeton = jeton
        self.id_compte = id_compte

    @property
    def empreinte(self):
        """Empreinte SHA-256 du jeton (hexadécimal), comme Immich la garde dans sa table session."""
        return hashlib.sha256(self._jeton.encode()).hexdigest()

    def appel(self, methode, chemin, corps=None, delai=60):
        """Rend (code HTTP, corps JSON ou None), comme comptes.Immich.appel."""
        return self._immich.appel(methode, chemin, corps, jeton=self._jeton, delai=delai)

    def deconnecter(self):
        self._immich.appel('POST', '/api/auth/logout', jeton=self._jeton, delai=10)


@dataclass
class Session:
    empreinte: bytes
    immich: ImmichSession
    id_compte: str
    prenom: str
    debut: float
    vu: float = field(default=0.0)


class Sessions:
    """La session de la personne responsable, partagée entre les fils du serveur et la veille."""

    def __init__(self, adresses, immich, frein, journal, horloge=time.monotonic,
                 inactivite=DUREE_INACTIVITE, duree_max=DUREE_MAX):
        self._adresses = adresses        # adresses() → adresses des administrateurs d'Immich
        self._immich = immich            # objet avec appel(methode, chemin, corps, jeton=…, delai=…)
        self.frein = frein
        self._journal = journal
        self._horloge = horloge
        self.inactivite = inactivite
        self.duree_max = duree_max
        self._verrou = threading.Lock()          # l'état de la session
        self._verrou_essai = threading.Lock()    # un essai de mot de passe à la fois
        self._session = None

    # --- Ouvrir ---

    def ouvrir(self, mot_de_passe, appareil=''):
        """Vérifie le mot de passe ; rend {'jeton', 'prenom', 'inactivite', 'duree_max'} ou lève Refus.

        appareil : l'adresse de l'appareil vue par nginx, '' si elle manque (essais, 127.0.0.1).
        """
        if not isinstance(mot_de_passe, str) or len(mot_de_passe) > LONGUEUR_MAX:
            raise Refus(400, 'invalide', MESSAGE_VIDE)
        mot = mot_de_passe.strip()
        if not mot:
            raise Refus(400, 'mot_de_passe_vide', MESSAGE_VIDE)
        with self._verrou_essai:
            attente = self.frein.attente(appareil)
            if attente:
                raise Refus(429, 'trop_d_essais', message_attente(attente), attente=attente)
            connexion = self._connecter(mot)
            if connexion is None:
                faux = self.frein.faux(appareil)
                self._journal(f'mot de passe de la personne responsable faux ({faux} de suite)')
                attente = self.frein.attente(appareil)
                if attente:
                    raise Refus(429, 'trop_d_essais', message_attente(attente), attente=attente)
                raise Refus(401, 'mot_de_passe', MESSAGE_FAUX_ENCORE if faux >= 3 else MESSAGE_FAUX)
            self.frein.bon(appareil)
        jeton = secrets.token_urlsafe(32)
        maintenant = self._horloge()
        nouvelle = Session(empreinte(jeton), ImmichSession(self._immich, connexion['accessToken'],
                                                           str(connexion.get('userId') or '')),
                           str(connexion.get('userId') or ''), str(connexion.get('name') or ''),
                           maintenant, maintenant)
        with self._verrou:
            ancienne, self._session = self._session, nouvelle
        if ancienne is not None:
            self._deconnecter(ancienne)
            self._journal('session de gestion précédente fermée')
        self._journal('session de gestion ouverte')
        return {'jeton': jeton, 'prenom': nouvelle.prenom, 'inactivite': self.inactivite,
                'duree_max': self.duree_max}

    def _connecter(self, mot):
        """Réponse de connexion d'Immich d'un administrateur, None si le mot de passe est faux."""
        try:
            adresses = [a for a in self._adresses() if isinstance(a, str) and a][:ADMINS_MAX]
        except Echec as erreur:
            self._journal(f'personne responsable introuvable : {erreur}')
            raise Refus(503, 'indisponible', MESSAGE_INDISPONIBLE) from None
        if not adresses:
            self._journal('personne responsable introuvable : aucun administrateur dans Immich')
            raise Refus(503, 'indisponible', MESSAGE_INDISPONIBLE)
        indisponible = False
        for adresse in adresses:
            try:
                code, corps = self._immich.appel('POST', '/api/auth/login',
                                                 {'email': adresse, 'password': mot}, delai=20)
            except Echec as erreur:
                self._journal(f'connexion aux photos impossible : {erreur}')
                indisponible = True
                break
            corps = corps if isinstance(corps, dict) else {}
            if code == 201 and corps.get('accessToken'):
                if corps.get('isAdmin') is True:
                    return corps
                # Plus administrateur entre la lecture de la base et la connexion : on rend le jeton.
                self._deconnecter_jeton(corps['accessToken'])
            elif code >= 500:
                indisponible = True
        if indisponible:
            raise Refus(503, 'indisponible', MESSAGE_INDISPONIBLE)
        return None

    # --- Vérifier, fermer ---

    def valider(self, jeton, signe_de_vie=True):
        """La session si le jeton est le bon et qu'elle n'a pas expiré (signe de vie : 10 min de plus)."""
        if not isinstance(jeton, str) or not jeton or len(jeton) > LONGUEUR_MAX:
            self.expirer()
            return None
        expiree = None
        with self._verrou:
            session = self._session
            if session is None or not hmac.compare_digest(empreinte(jeton), session.empreinte):
                session = None
            elif self._expiree(session):
                expiree, self._session, session = session, None, None
            elif signe_de_vie:
                session.vu = self._horloge()
        if expiree is not None:
            self._deconnecter(expiree)
            self._journal('session de gestion finie (délai)')
        return session

    def _expiree(self, session):
        maintenant = self._horloge()
        return maintenant - session.vu >= self.inactivite or maintenant - session.debut >= self.duree_max

    def expirer(self):
        """Ferme la session si son délai est passé (appelé aussi par la veille)."""
        with self._verrou:
            session = self._session
            if session is None or not self._expiree(session):
                return
            self._session = None
        self._deconnecter(session)
        self._journal('session de gestion finie (délai)')

    def fermer(self, jeton):
        """Ferme la session de ce jeton ; vrai si elle était ouverte."""
        session = self.valider(jeton, signe_de_vie=False)
        if session is None:
            return False
        with self._verrou:
            if self._session is not session:
                return False
            self._session = None
        self._deconnecter(session)
        self._journal('session de gestion fermée')
        return True

    def fermer_tout(self, raison='arrêt du service'):
        with self._verrou:
            session, self._session = self._session, None
        if session is not None:
            self._deconnecter(session)
            self._journal(f'session de gestion fermée ({raison})')

    def _deconnecter(self, session):
        try:
            session.immich.deconnecter()
        except Echec as erreur:
            self._journal(f'attention : déconnexion des photos impossible ({erreur})')

    def _deconnecter_jeton(self, jeton):
        self._deconnecter(Session(b'', ImmichSession(self._immich, jeton, ''), '', '', 0.0))
