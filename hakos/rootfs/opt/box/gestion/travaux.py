"""Les travaux longs de « Gérer ma HAKO » (copie de secours, rangement d'une carte…) : un seul à la fois.

Un module lance un travail par ctx.travaux.lancer(sorte, titre, fonction, debrancher=None) :
  - sorte : mot fixe (« copie », « import ») ; le dernier résultat de chaque sorte est gardé ;
  - titre : ce que la page affiche (« Copie de secours »), y compris sans mot de passe sur l'accueil :
    jamais de prénom ;
  - fonction(avancement, arret) tourne dans le fil des travaux et rend {'phrase': …, 'nombres': {…},
    'debrancher': …} ; cette phrase de fin n'est montrée qu'à la personne responsable ; les nombres
    restent des nombres ; « debrancher » (facultatif) est la consigne de fin d'un travail sur un disque,
    un mot fixe de CONSIGNES : DEBRANCHER_OUI (disque fermé, « Vous pouvez débrancher le disque »)
    ou DEBRANCHER_NON (pas fermé, « Ne débranchez pas encore le disque ») ; jamais de prénom, elle
    est donc rendue même sans mot de passe : la phrase, elle, est perdue dès que la session a fini.
    Une Interruption ou un Refus levé par la fonction porte la sienne par avec_consigne ; le module
    l'oublie (oublier_consigne) quand le disque est débranché sans risque ou n'est plus branché ;
    attente() rend le dernier résultat encore en DEBRANCHER_NON, même si un autre a fini après lui ;
    avancement(etape=None, fait=None, total=None, phrase=None, debrancher=None) : publics comme le titre
    (debrancher : nouvelle consigne pendant le travail, '' pour l'ôter) ;
    arret() est vrai quand on demande l'arrêt : la fonction lève alors Interruption ;
  - debrancher : phrase montrée pendant le travail (« Ne débranchez pas le disque. »).
Un second travail est refusé (409 « occupe ») tant que le premier tourne. arreter(phrase=None)
demande l'arrêt ; la phrase de fin est celle de l'Interruption levée, sinon « Arrêté à votre
demande. », ou la phrase donnée (arrêt du service : « La HAKO s'est arrêtée pendant ce travail… »).

travaux.json (0600) garde le travail en cours (sorte, titre, début), le dernier résultat de
chaque sorte (fin, fini / rate / interrompu, titre, phrase, nombres, consigne « debrancher ») et la
date du dernier travail de chaque sorte allé au bout (derniere_reussite : la page d'accueil montre
celle de la copie de secours). version() change à chaque début et à chaque fin de travail
(GET /api/gestion/resume s'en sert pour dire à la page ouverte qu'elle doit se relire). Au démarrage
du service, un travail encore « en cours » dans ce fichier a été coupé (courant, arrêt) : il devient
« interrompu ». Le module qui sait le reprendre le relance (par veille).
Quoi qu'il arrive dans la fonction, même une exception qui n'est pas une Exception, le travail
finit noté et la place est libérée : la HAKO ne reste jamais « occupée » pour rien.

Aucune variable d'essai : le fichier, l'horloge, le journal et la façon de lancer le fil sont
donnés au constructeur.
"""

import copy
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from contexte import ESPACE, Echec, Refus
from reglages import ecrire_json, lire_json

SORTE = re.compile(r'[a-z][a-z0-9_]{0,30}')
PHRASE_FINI = 'C’est fini.'
PHRASE_ARRETE = 'Arrêté à votre demande.'
PHRASE_RATE = 'Ce travail n’a pas pu aller au bout.'
MOTS_RESULTAT = {'fini': 'fini', 'rate': 'raté', 'interrompu': 'interrompu'}  # pour le journal
PHRASE_COUPE = 'La HAKO s’est arrêtée pendant ce travail. Il n’a pas pu aller au bout.'
TOUT_DEBUT = datetime.min.replace(tzinfo=timezone.utc)  # rang d'une date illisible
# Consigne de fin d'un travail sur un disque : des mots fixes, jamais une phrase (la page a les textes).
DEBRANCHER_OUI = 'oui'          # disque fermé : la famille peut le débrancher
DEBRANCHER_NON = 'non'          # disque pas fermé : « Ne débranchez pas encore le disque »
CONSIGNES = (DEBRANCHER_OUI, DEBRANCHER_NON)


class Interruption(Exception):
    """Levée par un travail qui s'arrête (arrêt demandé, disque débranché…) ; message pour la famille."""


def nombres_propres(nombres):
    """Seulement des nombres (jamais un texte qui pourrait être un prénom ou un nom de fichier)."""
    if not isinstance(nombres, dict):
        return {}
    return {str(nom): valeur for nom, valeur in nombres.items()
            if isinstance(valeur, (int, float)) and not isinstance(valeur, bool)}


def consigne(ferme):
    """La consigne de fin d'un travail qui a fermé (ou pas) son disque."""
    return DEBRANCHER_OUI if ferme else DEBRANCHER_NON


def consigne_propre(valeur):
    """Une consigne de CONSIGNES, ou None (valeur absente ou inconnue : rien n'est dit)."""
    return valeur if isinstance(valeur, str) and valeur in CONSIGNES else None


def avec_consigne(erreur, debrancher):
    """Pose la consigne de fin sur une Interruption ou un Refus que lève un travail ; rend l'erreur."""
    erreur.debrancher = consigne_propre(debrancher)
    return erreur


def instant(date):
    """Date ISO 8601 avec fuseau → datetime ; None si ce n'en est pas une.

    Sert à ranger les résultats : comparer les textes se tromperait au changement d'heure
    (« 02:30+02:00 » vient avant « 02:10+01:00 »).
    """
    try:
        lu = datetime.fromisoformat(date) if isinstance(date, str) else None
    except ValueError:
        return None
    return lu if lu is not None and lu.tzinfo is not None else None


def resultat_propre(resultat):
    """Un dernier résultat relu dans travaux.json, complet ; None s'il est abîmé (il est oublié)."""
    if not isinstance(resultat, dict) or resultat.get('resultat') not in MOTS_RESULTAT \
            or instant(resultat.get('fin')) is None:
        return None
    phrase, titre = resultat.get('phrase'), resultat.get('titre')
    return {'fin': resultat['fin'], 'resultat': resultat['resultat'],
            'titre': titre if isinstance(titre, str) else '',
            'phrase': phrase if isinstance(phrase, str) else '',
            'nombres': nombres_propres(resultat.get('nombres')),
            'debrancher': consigne_propre(resultat.get('debrancher'))}


class Travaux:
    """Le travail en cours et les derniers résultats ; partagé entre les fils du service."""

    def __init__(self, fichier, horloge, journal, demarrer_fil=None):
        self.fichier = Path(fichier)
        self._horloge = horloge          # rend un datetime avec fuseau
        self._journal = journal          # journal(texte) : mots fixes et nombres
        self._demarrer_fil = demarrer_fil or self._fil
        self._verrou = threading.Lock()
        self._arret = threading.Event()
        self._libre = threading.Event()
        self._lances = 0  # travaux lancés depuis le démarrage du service
        self._version = 0  # débuts et fins de travail depuis le démarrage du service
        self._libre.set()
        self._courant = None
        self._phrase_arret = PHRASE_ARRETE
        donnees = lire_json(self.fichier, {}, journal)
        derniers = donnees.get('derniers')
        # Chaque entrée est vérifiée : une seule abîmée ferait échouer GET /api/gestion/travail.
        self._derniers = {}
        for sorte, resultat in (derniers.items() if isinstance(derniers, dict) else ()):
            propre = resultat_propre(resultat)
            if SORTE.fullmatch(str(sorte)) and propre is not None:
                self._derniers[str(sorte)] = propre
        ordre = donnees.get('ordre') if isinstance(donnees.get('ordre'), list) else []
        rang = {str(sorte): i for i, sorte in enumerate(ordre)}
        self._derniers = dict(sorted(self._derniers.items(), key=lambda paire: rang.get(paire[0], -1)))
        reussis = donnees.get('reussis')
        self._reussis = {str(sorte): fin for sorte, fin in reussis.items()
                         if instant(fin) is not None} if isinstance(reussis, dict) else {}
        coupe = donnees.get('en_cours')
        if isinstance(coupe, dict) and SORTE.fullmatch(str(coupe.get('sorte', ''))):
            self._derniers.pop(coupe['sorte'], None)
            titre = coupe.get('titre')
            self._derniers[coupe['sorte']] = {'fin': self._date(), 'resultat': 'interrompu',
                                              'titre': titre if isinstance(titre, str) else '',
                                              'phrase': PHRASE_COUPE, 'nombres': {}, 'debrancher': None}
            self._journal(f'travail interrompu par un arrêt de la HAKO : {coupe["sorte"]}')
        if 'en_cours' in donnees:
            self._ecrire()

    def _date(self):
        return self._horloge().isoformat(timespec='seconds')

    def _ecrire(self):
        en_cours = None
        if self._courant:
            en_cours = {cle: self._courant[cle] for cle in ('sorte', 'titre', 'debut')}
        # « ordre » : l'ordre des fins (fichier écrit clés triées), pour plus_recent après un redémarrage.
        ecrire_json(self.fichier, {'en_cours': en_cours, 'derniers': self._derniers,
                                   'ordre': list(self._derniers), 'reussis': self._reussis})

    def _fil(self, cible):
        threading.Thread(target=cible, name='travaux', daemon=True).start()

    def lancer(self, sorte, titre, fonction, debrancher=None):
        if not isinstance(sorte, str) or not SORTE.fullmatch(sorte):
            raise ValueError('sorte de travail hors format')
        with self._verrou:
            if self._courant is not None:
                titre_courant = self._courant['titre']
                titre_courant = titre_courant[:1].lower() + titre_courant[1:]
                raise Refus(409, 'occupe', f'La HAKO termine d’abord un autre travail{ESPACE}: '
                                           f'{titre_courant}. Réessayez quand il sera fini.')
            self._courant = {'sorte': sorte, 'titre': str(titre), 'debut': self._date(), 'etape': None,
                             'fait': None, 'total': None, 'phrase': None,
                             'debrancher': debrancher if isinstance(debrancher, str) else None}
            self._arret.clear()
            self._phrase_arret = PHRASE_ARRETE
            self._libre.clear()
            self._lances += 1
            self._version += 1
            try:
                self._ecrire()
            except BaseException:
                self._courant = None
                self._libre.set()
                raise
            vue = self._vue_courant()
        self._journal(f'travail commencé : {sorte}')
        # Hors du verrou : le travail appelle avancement dès ses premières lignes.
        try:
            self._demarrer_fil(lambda: self._executer(sorte, fonction))
        except BaseException:
            with self._verrou:
                self._courant = None
                self._ecrire()
                self._libre.set()
            raise
        return vue

    def _avancement(self, etape=None, fait=None, total=None, phrase=None, debrancher=None):
        with self._verrou:
            if self._courant is None:
                return
            if isinstance(debrancher, str):     # '' : le disque est fermé, plus de consigne pendant la suite
                self._courant['debrancher'] = debrancher or None
            for cle, valeur, types in (('etape', etape, str), ('fait', fait, int), ('total', total, int),
                                       ('phrase', phrase, str)):
                if valeur is not None and isinstance(valeur, types) and not isinstance(valeur, bool):
                    self._courant[cle] = valeur

    def _executer(self, sorte, fonction):
        # « raté » tant que la fonction n'a pas rendu : vaut aussi pour SystemExit et les autres
        # exceptions qui ne sont pas des Exception, notées par le finally avant de remonter.
        resultat, phrase, nombres, detail, debrancher = 'rate', PHRASE_RATE, {}, None, None
        try:
            rendu = fonction(self._avancement, self._arret.is_set)
            resultat, phrase = 'fini', PHRASE_FINI
            if isinstance(rendu, dict):
                if isinstance(rendu.get('phrase'), str) and rendu['phrase'].strip():
                    phrase = rendu['phrase']
                nombres = nombres_propres(rendu.get('nombres'))
                debrancher = consigne_propre(rendu.get('debrancher'))
        except Interruption as interruption:
            with self._verrou:
                demande = self._phrase_arret
            resultat, phrase = 'interrompu', str(interruption) or demande
            debrancher = consigne_propre(getattr(interruption, 'debrancher', None))
        except Refus as refus:
            phrase = refus.message
            debrancher = consigne_propre(getattr(refus, 'debrancher', None))
        except Exception as erreur:  # noqa: BLE001 : un travail raté ne doit pas tuer le service
            # Seuls les messages d'Echec sont sûrs ; les autres peuvent citer un nom de fichier.
            detail = str(erreur) if isinstance(erreur, Echec) else type(erreur).__name__
        finally:
            self._finir(sorte, resultat, phrase, nombres, detail, debrancher)

    def _finir(self, sorte, resultat, phrase, nombres, detail=None, debrancher=None):
        with self._verrou:
            fin = self._date()
            titre = self._courant['titre'] if self._courant else ''
            self._derniers.pop(sorte, None)     # en dernier : départage deux fins à la même seconde
            self._derniers[sorte] = {'fin': fin, 'resultat': resultat, 'titre': titre, 'phrase': phrase,
                                     'nombres': nombres, 'debrancher': consigne_propre(debrancher)}
            if resultat == 'fini':
                self._reussis[sorte] = fin
            self._courant = None
            self._version += 1
            try:
                self._ecrire()
            except OSError as erreur:
                self._journal(f'attention : résultat du travail pas écrit ({type(erreur).__name__})')
            self._libre.set()
        mesures = detail or ', '.join(f'{nom} {valeur}' for nom, valeur in nombres.items())
        self._journal(f'travail {MOTS_RESULTAT[resultat]} : {sorte}' + (f' ({mesures})' if mesures else ''))

    def _vue_courant(self):
        vue = copy.deepcopy(self._courant)
        vue['arret_demande'] = self._arret.is_set()
        return vue

    def en_cours(self):
        """Le travail en cours, ou None.

        Clés : sorte, titre, debut, etape, fait, total, phrase, debrancher, arret_demande.
        """
        with self._verrou:
            return None if self._courant is None else self._vue_courant()

    def dernier(self, sorte):
        """Dernier résultat d'une sorte, ou None.

        Clés : fin, resultat, titre (public, comme celui du travail), phrase, nombres, debrancher (une
        consigne de CONSIGNES, ou None).
        """
        with self._verrou:
            resultat = self._derniers.get(sorte)
            return copy.deepcopy(resultat) if isinstance(resultat, dict) else None

    def oublier_consigne(self, sortes):
        """Le disque de ces sortes a été débranché sans risque (éjecté, ou plus branché) : leur consigne
        de fin ne vaut plus, elle repasse à None (la phrase de fin, elle, reste). Rend vrai si une
        consigne a été oubliée ; travaux.json n'est écrit que dans ce cas.
        """
        with self._verrou:
            oubliees = [sorte for sorte in sortes
                        if isinstance(self._derniers.get(sorte), dict)
                        and self._derniers[sorte].get('debrancher') is not None]
            if not oubliees:
                return False
            for sorte in oubliees:
                self._derniers[sorte]['debrancher'] = None
            try:
                self._ecrire()
            except OSError as erreur:
                self._journal(f'attention : consigne oubliée pas écrite ({type(erreur).__name__})')
        self._journal(f'consigne de fin oubliée : {", ".join(oubliees)}')
        return True

    def derniere_reussite(self, sorte):
        """Fin du dernier travail de cette sorte allé au bout (« fini »), date ISO 8601 ; None sinon.

        Un travail raté ou interrompu ensuite ne l'efface pas : c'est la dernière copie complète.
        """
        with self._verrou:
            return self._reussis.get(sorte)

    def lances(self):
        """Nombre de travaux lancés depuis le démarrage du service.

        Lu avant et après une action, il dit si elle en a lancé un, même déjà fini.
        """
        with self._verrou:
            return self._lances

    def version(self):
        """Nombre qui change à chaque début et à chaque fin de travail (aussi un travail raté au départ)."""
        with self._verrou:
            return self._version

    def plus_recent(self):
        """Le dernier résultat, toutes sortes confondues, avec sa sorte ; None s'il n'y en a pas."""
        return self._plus_recent(lambda resultat: True)

    def attente(self):
        """Le dernier résultat dont la consigne est DEBRANCHER_NON (disque pas fermé, consigne pas oubliée),
        avec sa sorte ; None s'il n'y en a pas.

        Un travail fini après lui (lecture d'une clé, copie de nuit) ne le cache pas : la page le montre
        avant le plus récent, « Ne débranchez pas encore » ne doit pas disparaître pour ça.
        """
        return self._plus_recent(lambda resultat: resultat.get('debrancher') == DEBRANCHER_NON)

    def _plus_recent(self, garder):
        with self._verrou:
            gardes = [(rang, sorte) for rang, sorte in enumerate(self._derniers)
                      if garder(self._derniers[sorte])]
            if not gardes:
                return None
            # Même seconde de fin (dates à la seconde) : le dernier fini, qui est le dernier de la liste.
            def cle(rang_sorte):
                return instant(self._derniers[rang_sorte[1]]['fin']) or TOUT_DEBUT, rang_sorte[0]

            _, sorte = max(gardes, key=cle)
            return {'sorte': sorte, **copy.deepcopy(self._derniers[sorte])}

    def arreter(self, phrase=None):
        """Demande l'arrêt du travail en cours ; vrai s'il y en avait un.

        phrase : ce que dira la fin du travail s'il n'a pas la sienne (par défaut « Arrêté à votre
        demande. ») ; la première demande compte.
        """
        with self._verrou:
            if self._courant is None:
                return False
            if not self._arret.is_set():
                self._phrase_arret = phrase if isinstance(phrase, str) and phrase else PHRASE_ARRETE
                self._arret.set()
                self._journal(f'arrêt demandé : {self._courant["sorte"]}')
            return True

    def attendre(self, delai=None):
        """Attend qu'aucun travail ne tourne ; vrai si c'est le cas à la fin du délai."""
        return self._libre.wait(delai)
