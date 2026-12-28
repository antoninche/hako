"""Liste fixe des modules et rubriques de l'écran : ce que le socle accepte au démarrage."""

import unittest

from commun import GESTION
from modules_essai import ModuleAutre, ModuleEssai

import gestion
import modules


class LaListe(unittest.TestCase):
    def test_liste_de_la_box_acceptee(self):
        gestion.verifier_modules(modules.MODULES)
        self.assertEqual(gestion.modules_box.MODULES, modules.MODULES)
        self.assertEqual(modules.__file__, str(GESTION / 'modules' / '__init__.py'))

    def test_rubriques_dans_l_ordre(self):
        self.assertEqual([r[0] for r in modules.RUBRIQUES],
                         ['copie', 'personnes', 'photos', 'fichiers', 'hako'])
        for ident, titre, phrase in modules.RUBRIQUES:
            self.assertTrue(gestion.IDENTIFIANT.fullmatch(ident))
            self.assertTrue(titre and phrase.endswith('.'))
            self.assertNotIn("'", titre + phrase)

    def test_modules_refuses(self):
        class SansAgir:
            NOM = 'photos'

            def cartes(self, ctx):
                return []

        class Nom:
            def __init__(self, nom):
                self.NOM = nom

            def cartes(self, ctx):
                return []

            def agir(self, ctx, carte, action, element, champs):
                return {}

        gestion.verifier_modules([ModuleEssai(), ModuleAutre()])
        for liste in ([SansAgir()], [ModuleEssai(), ModuleEssai()], [Nom('travail')], [Nom('Photos')],
                      [Nom('photos-cadre')], [Nom(None)]):
            with self.subTest(liste=liste), self.assertRaises(ValueError):
                gestion.verifier_modules(liste)


if __name__ == '__main__':
    unittest.main()
