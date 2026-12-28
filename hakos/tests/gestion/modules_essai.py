"""Petits modules définis pour les essais du socle (ce ne sont pas des modules de la box)."""

import threading
import time

import commun  # noqa: F401 : chemin du code de la box

from contexte import Refus
from travaux import Interruption

# Un QR code d'essai de 21 lignes (un cadre) : il a la forme attendue, il ne mène nulle part.
QR_CADRE = ['1' * 21] + ['1' + '0' * 19 + '1'] * 19 + ['1' * 21]
RAPPORT = 'HakOS essai\nPhotos : 4.0.1\nFichiers : 35.0.4\n'


class ModuleEssai:
    """Carte de copie avec un choix, des actions, un élément ; cartes à écarter ; « À faire »."""

    NOM = 'essai'
    RUBRIQUE = 'hako'

    def __init__(self):
        self.agis = []
        self.minutes = []
        self.branches = []
        self.premiers = []          # (clé du disque, ctx.premier_tour) à chaque disque_branche
        self.jours = 32             # âge de la dernière copie, dans la carte « À faire »
        self.premiers_minutes = []  # ctx.premier_tour à chaque veille
        self.panne = None
        self.panne_disque = None
        self.suite = threading.Event()

    def cartes(self, ctx):
        if self.panne:
            raise self.panne
        return [
            {'id': 'essai', 'rubrique': 'hako', 'ordre': 5, 'titre': 'Ma carte'},
            {'id': 'essai-disques', 'rubrique': 'copie', 'ordre': 10, 'titre': 'Disque de secours',
             'texte': 'Une deuxième copie de vos photos et de vos fichiers, sur un disque à vous.',
             'etat': {'niveau': 'ok', 'phrase': 'Dernière copie : cette nuit, complète.'},
             'choix': [{'id': 'nuit', 'titre': 'Copier chaque nuit sur le disque de secours',
                        'valeur': ctx.reglages.lire('essai.nuit', True)}],
             'actions': [{'id': 'copier', 'libelle': 'Copier maintenant', 'style': 'principal',
                          'confirmer': None, 'champs': []},
                         {'id': 'nommer', 'libelle': 'Donner un nom', 'champs': [
                             {'id': 'nom', 'libelle': 'Nom', 'type': 'texte'},
                             {'id': 'qui', 'libelle': 'Chez qui', 'type': 'choix',
                              'options': [{'valeur': 'lea', 'libelle': 'Léa'}]}]},
                         {'id': 'casser', 'libelle': 'Casser', 'champs': []}],
             'elements': [{'id': 'disque-1', 'titre': 'Disque de 1 To',
                           'actions': [{'id': 'ejecter', 'libelle': 'Débrancher'}]}]},
            {'id': 'essai-ma-hako', 'rubrique': 'hako', 'ordre': 1, 'titre': 'Santé',
             'actions': [{'id': 'rapport', 'libelle': 'Préparer le rapport'},
                         {'id': 'qr', 'libelle': 'Créer le QR code'},
                         {'id': 'abime', 'libelle': 'Réponse hors format'},
                         {'id': 'objet', 'libelle': 'Fiche qui ne s’écrit pas'}]},
            {'id': 'autre-chose', 'rubrique': 'hako', 'titre': 'Pas à ce module'},
            {'id': 'essai-perdue', 'rubrique': 'reglages', 'titre': 'Rubrique inconnue'},
            {'id': 'essai-Léa', 'rubrique': 'hako', 'titre': 'Identifiant hors format'},
        ]

    def agir(self, ctx, carte, action, element, champs):
        self.agis.append((carte, action, element, champs, ctx.responsable))
        if action == 'copier':
            ctx.travaux.lancer('copie', 'Copie de secours', self._copier,
                               debrancher='Ne débranchez pas le disque.')
            return {'message': 'La copie commence.'}
        if action == 'nommer':
            return {'message': 'C’est fait.', 'fiche': {'titre': champs['nom'], 'lignes': [], 'note': ''}}
        if action == 'casser':
            raise RuntimeError('Léa : /opt/box/immich/library/lea/IMG_0001.jpg')
        if action == 'rapport':
            return {'message': 'Le rapport est prêt.',
                    'telecharger': {'nom': 'rapport-hako-2026-12-28.txt', 'texte': RAPPORT}}
        if action == 'qr':
            return {'message': 'Le QR code est prêt.',
                    'fiche': {'titre': 'Dépôt des invités', 'lignes': [], 'note': '', 'qr': QR_CADRE,
                              'adresse': 'http://hako-photos.local/share/essai'}}
        if action == 'abime':
            return {'message': 'Presque.',
                    'fiche': {'titre': 'Dépôt', 'lignes': [], 'qr': QR_CADRE[:-1], 'adresse': 7},
                    'telecharger': {'nom': 'Rapport de Léa.txt', 'texte': RAPPORT}}
        if action == 'objet':
            # Une date Python dans la fiche : elle ne s'écrirait pas en JSON.
            return {'message': 'Fiche.', 'fiche': {'lignes': [{'valeur': ctx.maintenant()}]}}
        return {'message': 'Vous pouvez débrancher le disque.'}

    def _copier(self, avancement, arret):
        avancement(etape='Copie des photos', fait=0, total=10)
        while not self.suite.wait(0.01):
            if arret():
                raise Interruption()
        return {'phrase': 'Copie terminée chez Léa.', 'nombres': {'fichiers': 10}}

    def a_faire(self, ctx):
        return [{'id': 'essai-rappel', 'niveau': 'attention', 'titre': 'Branchez le disque de secours.',
                 'texte': f'La dernière copie date de {self.jours} jours.', 'lien': '/gerer/#copie'},
                {'id': 'essai-sante', 'niveau': 'probleme', 'titre': 'Le disque de la HAKO a des erreurs.',
                 'texte': 'Faites une copie de secours tout de suite.', 'lien': '/gerer/#hako'},
                {'id': 'essai-rouge', 'niveau': 'rouge', 'titre': 'Niveau inconnu'}]

    def veille(self, ctx, maintenant):
        self.minutes.append(maintenant)
        self.premiers_minutes.append(ctx.premier_tour)

    def disque_branche(self, ctx, disque):
        if self.panne_disque:
            raise self.panne_disque
        self.branches.append(disque.cle)
        self.premiers.append((disque.cle, ctx.premier_tour))


class ModuleAutre:
    """Un module qui range lui-même ses choix (choisir) et qui refuse une action."""

    NOM = 'autre'

    def __init__(self):
        self.choisis = []

    def cartes(self, ctx):
        return [{'id': 'autre', 'rubrique': 'personnes', 'titre': 'Album de la famille',
                 'choix': [{'id': 'album', 'valeur': False}],
                 'actions': [{'id': 'retirer', 'champs': []}]}]

    def agir(self, ctx, carte, action, element, champs):
        raise Refus(409, 'responsable', 'La personne responsable ne peut pas être retirée.')

    def choisir(self, ctx, carte, choix, valeur):
        self.choisis.append((carte, choix, valeur))
        return {'message': 'C’est fait : tout le monde voit l’album de la famille.'}


class ModuleDate:
    """Une carte avec une date Python (oubli de l'écrire en texte) à côté d'une carte juste."""

    NOM = 'date'

    def cartes(self, ctx):
        return [{'id': 'date-copie', 'rubrique': 'copie', 'titre': 'Dernière copie',
                 'lignes': [{'libelle': 'Date', 'valeur': ctx.maintenant()}]},
                {'id': 'date-place', 'rubrique': 'copie', 'titre': 'Place libre',
                 'lignes': [{'libelle': 'Place libre sur le disque', 'valeur': '612 Go'}]}]

    def agir(self, ctx, carte, action, element, champs):
        return {}


class ModulePerdu:
    """Un module dont la rubrique n'existe pas, et dont les cartes ne répondent pas."""

    NOM = 'perdu'
    RUBRIQUE = 'reglages'

    def cartes(self, ctx):
        raise OSError('/run/hakos-disques/lea')

    def agir(self, ctx, carte, action, element, champs):
        return {}


class ModuleNuit:
    """Sa veille lance une copie de nuit, un peu après le début du tour (comme si elle lisait le disque)."""

    NOM = 'nuit'

    def __init__(self):
        self.dans_la_veille = threading.Event()

    def cartes(self, ctx):
        return []

    def agir(self, ctx, carte, action, element, champs):
        return {}

    def veille(self, ctx, maintenant):
        self.dans_la_veille.set()
        time.sleep(0.2)
        ctx.travaux.lancer('copie', 'Copie de secours', self._copier,
                           debrancher='Ne débranchez pas le disque.')

    def _copier(self, avancement, arret):
        while not arret():
            time.sleep(0.01)
        raise Interruption()


class ModuleCopie:
    """Le module « copie » : sa présence fait donner la date de la dernière copie à l'accueil."""

    NOM = 'copie'
    RUBRIQUE = 'copie'

    def __init__(self):
        self.suite = threading.Event()
        self.fin = {'phrase': 'Copie terminée. Vous pouvez débrancher le disque.', 'nombres': {'fichiers': 3}}

    def cartes(self, ctx):
        return [{'id': 'copie-disques', 'rubrique': 'copie', 'titre': 'Disque de secours',
                 'actions': [{'id': 'copier', 'libelle': 'Copier maintenant'}]}]

    def agir(self, ctx, carte, action, element, champs):
        ctx.travaux.lancer('copie', 'Copie de secours', self._copier,
                           debrancher='Ne débranchez pas le disque.')
        return {'message': 'La copie commence.'}

    def _copier(self, avancement, arret):
        while not self.suite.wait(0.01):
            if arret():
                raise Interruption('Le disque a été débranché pendant la copie.')
        return self.fin
