"""Outils communs aux essais du moteur de la copie : chemin du code de la box, HAKO et disque d'essai.

Aucun faux objet : la HAKO et le disque de secours sont de vrais dossiers provisoires, les fichiers de
vrais fichiers. Le Mac n'a pas d'exFAT monté : le « disque » est un dossier ordinaire, et seules les
règles de noms sont celles d'exFAT. Le dossier provisoire d'un Mac est en général insensible à la
casse, comme exFAT : deux noms qui ne diffèrent que par la casse ne s'y créent pas. Ce cas est essayé
sur la fonction pure attribuer_noms, et de bout en bout seulement sur un dossier sensible à la casse
(dans la VM).
"""

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

GESTION = Path(__file__).resolve().parents[2] / 'rootfs' / 'opt' / 'box' / 'gestion'
sys.path.insert(0, str(GESTION))

import moteur_copie  # noqa: E402 : après le chemin du code de la box
from moteur_copie import Source  # noqa: E402

PARIS = timezone(timedelta(hours=1))
DATE = datetime(2026, 12, 28, 3, 0, 5, tzinfo=PARIS)
LENDEMAIN = DATE + timedelta(days=1)
QUAND = 1_766_000_000           # date posée sur les fichiers d'essai (secondes depuis 1970)
PLUS_TARD = QUAND + 86_400


def ecrire(chemin, contenu, date=QUAND):
    """Un vrai fichier, avec sa date de modification."""
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_bytes(contenu if isinstance(contenu, bytes) else contenu.encode('utf-8'))
    os.utime(chemin, (date, date))
    return chemin


def abimer(chemin):
    """Change le contenu d'un fichier sans changer ni sa taille ni sa date (une copie abîmée)."""
    chemin = Path(chemin)
    mesure = chemin.stat()
    contenu = bytearray(chemin.read_bytes())
    contenu[0] ^= 0xFF
    chemin.write_bytes(bytes(contenu))
    os.utime(chemin, ns=(mesure.st_atime_ns, mesure.st_mtime_ns))


def sensible_a_la_casse(dossier):
    """Vrai si deux noms qui ne diffèrent que par la casse sont deux fichiers dans ce dossier."""
    with tempfile.TemporaryDirectory(dir=dossier) as essai:
        Path(essai, 'casse').write_text('a')
        return not Path(essai, 'CASSE').exists()


def tous_les_fichiers(dossier):
    """Chemins relatifs de tous les fichiers et liens sous dossier, triés."""
    dossier = Path(dossier)
    rendus = []
    for parent, dossiers, fichiers in os.walk(dossier):
        for nom in fichiers + [d for d in dossiers if os.path.islink(os.path.join(parent, d))]:
            rendus.append(Path(parent, nom).relative_to(dossier).as_posix())
    return sorted(rendus)


class Banc:
    """Une HAKO et un disque de secours d'essai, dans un dossier provisoire."""

    def __init__(self):
        self._dossier = tempfile.TemporaryDirectory()
        self.base = Path(self._dossier.name)
        self.box = self.base / 'box'
        self.racine = self.base / 'disque'
        self.photos = self.box / 'immich' / 'library' / 'library' / 'lea'
        self.fichiers = self.box / 'nextcloud' / 'html' / 'data' / 'lea@hako.local' / 'files'
        self.upload = self.box / 'immich' / 'library' / 'upload'
        for dossier in (self.racine, self.photos, self.fichiers, self.upload):
            dossier.mkdir(parents=True)

    def fermer(self):
        self._dossier.cleanup()

    def sources(self):
        return [Source(self.photos, 'Photos/Léa', 'photos'),
                Source(self.fichiers, 'Fichiers/Léa', 'fichiers'),
                Source(self.upload, '.hako/immich/upload', 'technique')]

    def disque(self, chemin=''):
        return self.racine / 'HAKO' / chemin if chemin else self.racine / 'HAKO'

    def plan(self, systeme='exfat', sources=None):
        return moteur_copie.planifier(sources or self.sources(), self.racine, systeme,
                                      moteur_copie.lire_manifeste(self.racine))

    def copier(self, date=DATE, avancement=None, arret=None, systeme='exfat', **options):
        plan = self.plan(systeme, options.pop('sources', None))
        return moteur_copie.copier(plan, date, avancement, arret, horloge=Horloge(date), **options)

    def mesurer(self, capacite):
        """mesurer(racine) pour liberer_place : un disque de capacite octets, rempli par ce qui est dessus."""
        def mesurer(racine):
            utilise = 0
            for parent, _, fichiers in os.walk(racine):
                for nom in fichiers:
                    mesure = os.lstat(os.path.join(parent, nom))
                    utilise += mesure.st_blocks * 512 or mesure.st_size
            return capacite, max(0, capacite - utilise)
        return mesurer


class Horloge:
    """horloge() du moteur : debut au premier appel, puis pas de plus à chaque appel."""

    def __init__(self, debut=DATE, pas=timedelta(minutes=5)):
        self.suivante = debut
        self.pas = pas

    def __call__(self):
        heure, self.suivante = self.suivante, self.suivante + self.pas
        return heure


class Avancement:
    """avancement(etape, fait, total, phrase) d'un travail long : note chaque appel ; quand(appel) en plus."""

    def __init__(self, quand=None):
        self.appels = []
        self.quand = quand

    def __call__(self, etape=None, fait=None, total=None, phrase=None):
        appel = {'etape': etape, 'fait': fait, 'total': total, 'phrase': phrase}
        self.appels.append(appel)
        if self.quand:
            self.quand(appel)

    def etapes(self):
        rendues = []
        for appel in self.appels:
            if appel['etape'] and (not rendues or rendues[-1] != appel['etape']):
                rendues.append(appel['etape'])
        return rendues

    def phrases(self):
        return [appel['phrase'] for appel in self.appels if appel['phrase']]

    def fait(self, etape):
        faits = [appel['fait'] for appel in self.appels
                 if appel['etape'] == etape and appel['fait'] is not None]
        return faits[-1] if faits else 0


class ArretDemande(Exception):
    """Interruption du service, donnée au moteur à la place de la sienne."""
