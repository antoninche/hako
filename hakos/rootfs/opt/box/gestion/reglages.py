"""Ce que « Gérer ma HAKO » garde sur le disque : réglages, historique des actions, fichiers JSON.

Fichiers (dossier /var/lib/hakos/gestion, 0700 root) :
  reglages.json   choix de la famille et état durable des modules, clés « <module>.<nom> » ;
                  aucun secret (rien ne l'empêche ici : c'est la règle des modules)
  journal.json    historique des actions montré dans « Ma HAKO » : date, mot fixe, nombres ;
                  les 100 dernières lignes, jamais de prénom ni de nom de fichier
Chaque écriture est entière ou n'a pas lieu : fichier provisoire du même dossier, fsync, renommage
(comptes.ecrire_atomique), puis fsync du dossier, pour que le renommage survive à une coupure.

Aucune variable d'essai : les chemins des fichiers et l'horloge sont donnés au constructeur.
Bibliothèque standard de Python seulement. Le dossier de l'assistant (comptes.py) doit être dans
sys.path : gestion.py l'y met (variable HAKOS_ASSISTANT), les essais aussi (tests/gestion/commun.py).
"""

import copy
import json
import os
import re
import threading
from pathlib import Path

import comptes

LIGNES_HISTORIQUE = 100
CLE = re.compile(r'[a-z][a-z0-9_]*\.[a-z0-9_][a-z0-9_.-]{0,80}')
MOT_MAX = 80
PROVISOIRE = re.compile(r'\.(reglages|journal|travaux|frein)\.json\.[0-9a-f]{8}')


def ecrire_json(chemin, donnees):
    """Écrit un fichier JSON en entier ou pas du tout, lisible par root seulement, puis fsync du dossier."""
    chemin = Path(chemin)
    texte = json.dumps(donnees, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
    comptes.ecrire_atomique(chemin, texte, mode=0o600)
    descripteur = os.open(chemin.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descripteur)
    finally:
        os.close(descripteur)


def lire_json(chemin, defaut, journal=None):
    """Contenu d'un fichier JSON, ou defaut s'il manque. Illisible : mis de côté (.illisible), defaut."""
    chemin = Path(chemin)
    try:
        brut = chemin.read_bytes()
    except FileNotFoundError:
        return copy.deepcopy(defaut)
    try:
        # UnicodeDecodeError (octets coupés par une panne du disque) est aussi une ValueError.
        donnees = json.loads(brut.decode('utf-8'))
        if isinstance(donnees, type(defaut)):
            return donnees
    except ValueError:
        pass
    # Jamais réécrit par-dessus : la famille pourrait y perdre ses réglages. L'équipe peut le relire.
    os.replace(chemin, chemin.with_name(chemin.name + '.illisible'))
    if journal:
        journal(f'attention : {chemin.name} illisible, mis de côté et remplacé')
    return copy.deepcopy(defaut)


def nettoyer_provisoires(dossier):
    """Retire les fichiers provisoires laissés par une coupure en pleine écriture ; rend leur nombre."""
    retires = 0
    for chemin in Path(dossier).iterdir():
        if PROVISOIRE.fullmatch(chemin.name):
            chemin.unlink(missing_ok=True)
            retires += 1
    return retires


class Reglages:
    """reglages.json : un objet JSON à plat, clé « <module>.<nom> » → valeur JSON."""

    def __init__(self, fichier, journal=None):
        self.fichier = Path(fichier)
        self._verrou = threading.Lock()
        self._valeurs = lire_json(self.fichier, {}, journal)

    def lire(self, cle, defaut=None):
        with self._verrou:
            if cle not in self._valeurs:
                return defaut
            return copy.deepcopy(self._valeurs[cle])

    def ecrire(self, cle, valeur):
        if not isinstance(cle, str) or not CLE.fullmatch(cle):
            raise ValueError('clé de réglage hors format (<module>.<nom>)')
        json.dumps(valeur)  # TypeError tout de suite pour une valeur qui ne s'écrit pas en JSON
        with self._verrou:
            nouvelles = dict(self._valeurs)
            nouvelles[cle] = copy.deepcopy(valeur)
            ecrire_json(self.fichier, nouvelles)
            self._valeurs = nouvelles

    def retirer(self, cle):
        with self._verrou:
            if cle not in self._valeurs:
                return
            nouvelles = dict(self._valeurs)
            del nouvelles[cle]
            ecrire_json(self.fichier, nouvelles)
            self._valeurs = nouvelles


class Historique:
    """journal.json : ce qui s'est passé, du plus ancien au plus récent, 100 lignes au plus."""

    def __init__(self, fichier, horloge, journal=None):
        self.fichier = Path(fichier)
        self._horloge = horloge        # rend un datetime avec fuseau
        self._verrou = threading.Lock()
        lignes = lire_json(self.fichier, [], journal)
        self._lignes = [ligne for ligne in lignes if isinstance(ligne, dict)][-LIGNES_HISTORIQUE:]

    def ajouter(self, mot, **nombres):
        """mot : texte fixe (« personne ajoutée ») ; nombres : entiers ou décimaux seulement."""
        if not isinstance(mot, str) or not mot.strip() or len(mot) > MOT_MAX:
            raise ValueError('historique : mot fixe attendu (80 caractères au plus)')
        for nom, valeur in nombres.items():
            if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
                raise TypeError(f'historique : {nom} doit être un nombre')
        ligne = {'date': self._horloge().isoformat(timespec='seconds'), 'mot': mot.strip(),
                 'nombres': dict(nombres)}
        with self._verrou:
            nouvelles = (self._lignes + [ligne])[-LIGNES_HISTORIQUE:]
            ecrire_json(self.fichier, nouvelles)
            self._lignes = nouvelles

    def dernieres(self, nombre=20):
        """Les dernières lignes, la plus récente en premier."""
        with self._verrou:
            return copy.deepcopy(list(reversed(self._lignes[-nombre:])))
