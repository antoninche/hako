"""Étiquette de rangement des photos dans Immich : la partie de l'identifiant avant « @ ».

Identifiants de cas-household.json (voir test_foyer.py), listes acceptées par la page seulement,
et comptes tirés par foyer.creer_comptes.
"""

import json
import re
import unittest
from pathlib import Path

from commun import mots_essai

import comptes
import foyer

CAS = json.loads((Path(__file__).with_name('cas-household.json')).read_text(encoding='utf-8'))
ETIQUETTE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')


class EtiquettesDeRangement(unittest.TestCase):
    def test_partie_avant_l_arobase(self):
        self.assertEqual(comptes.etiquette_rangement('helene@hako.local'), 'helene')
        self.assertEqual(comptes.etiquette_rangement('zoe2@hako.local'), 'zoe2')
        self.assertEqual(comptes.etiquette_rangement('anne-sophie@hako.local'), 'anne-sophie')

    def test_distinctes_et_sans_caractere_special_pour_chaque_foyer_accepte(self):
        acceptes = [cas for cas in CAS if not cas['erreurs']]
        self.assertTrue(acceptes)
        for cas in acceptes:
            with self.subTest(entree=cas['entree']):
                etiquettes = [comptes.etiquette_rangement(i) for i in cas['identifiants']]
                self.assertEqual(len(set(etiquettes)), len(etiquettes))
                for etiquette in etiquettes:
                    self.assertRegex(etiquette, ETIQUETTE)

    def test_comptes_du_foyer(self):
        tires = foyer.creer_comptes(['Hélène', 'Marc', 'Marc', 'Anne-Sophie'], mots_essai())
        self.assertEqual([comptes.etiquette_rangement(c.identifiant) for c in tires],
                         ['helene', 'marc', 'marc2', 'anne-sophie'])


if __name__ == '__main__':
    unittest.main()
