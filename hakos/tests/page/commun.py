"""Outils communs aux tests de la page de la HAKO et de « Gérer ma HAKO » : chemins, page d'essai, horloge.

La page d'essai (scripts/essai-page-gestion.py, nom avec des tirets) est chargée comme un module ;
elle met elle-même le code de la box (assistant/, gestion/) dans sys.path, puisqu'elle importe ses
règles et ses phrases. Aucun faux objet : un vrai serveur sur 127.0.0.1, une horloge injectée.
"""

import importlib.util
import sys
from pathlib import Path

DEPOT = Path(__file__).resolve().parents[2]
BOITE = DEPOT / 'rootfs' / 'opt' / 'box'
SITE = BOITE / 'home' / 'site'
NGINX = BOITE / 'home' / 'nginx'
SCRIPT = DEPOT / 'scripts' / 'essai-page-gestion.py'


def charger_page_essai():
    """Le script de la page d'essai, comme un module (une seule fois)."""
    if 'essai_page_gestion' in sys.modules:
        return sys.modules['essai_page_gestion']
    spec = importlib.util.spec_from_file_location('essai_page_gestion', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules['essai_page_gestion'] = module
    spec.loader.exec_module(module)
    return module


class Horloge:
    """Secondes depuis 1970 (comme time.time), avancées à la main."""

    def __init__(self, t=1_798_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def avancer(self, secondes):
        self.t += secondes
