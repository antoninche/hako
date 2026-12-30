"""Tests de la carte « Mises à jour » de « Gérer ma HAKO » (gestion/modules/mises_a_jour.py)."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

BOITE = Path(__file__).resolve().parents[2] / 'rootfs' / 'opt' / 'box'
GESTION = BOITE / 'gestion'
for dossier in (BOITE / 'assistant', GESTION / 'modules', GESTION):
    sys.path.insert(0, str(dossier))

import mises_a_jour  # noqa: E402
from contexte import Refus  # noqa: E402


class Carte(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix='hakos-carte-'))
        self.lignes = []
        self.ctx = SimpleNamespace(immich=object(), chemins=SimpleNamespace(etat=self.temp),
                                   historique=lambda mot, **n: self.lignes.append(mot))
        (self.temp / 'maj' / 'public').mkdir(parents=True)
        self.avant = os.environ.get('HAKOS_MAJ')
        os.environ['HAKOS_MAJ'] = str(self.temp / 'maj')

    def tearDown(self):
        if self.avant is None:
            os.environ.pop('HAKOS_MAJ', None)
        else:
            os.environ['HAKOS_MAJ'] = self.avant
        shutil.rmtree(self.temp)

    def etat(self, **valeurs):
        (self.temp / 'maj' / 'public' / 'etat.json').write_text(json.dumps(valeurs))

    def carte(self):
        cartes = mises_a_jour.cartes(self.ctx)
        self.assertEqual(len(cartes), 1)
        json.dumps(cartes)
        return cartes[0]

    def test_sans_session_rien(self):
        self.ctx.immich = None
        self.assertEqual(mises_a_jour.cartes(self.ctx), [])

    def test_a_jour(self):
        self.etat(etat='a_jour', version='2026.12.1')
        carte = self.carte()
        self.assertEqual(carte['etat']['niveau'], 'ok')
        self.assertEqual([a['id'] for a in carte['actions']], ['chercher'])
        self.assertEqual({c['id']: c['valeur'] for c in carte['choix']}, {'chaque_jour': True, 'securite_auto': False})

    def test_prete_puis_installer(self):
        self.etat(etat='prete', version='2026.12.1',
                  proposee={'version': '2027.01.1', 'notes': 'Correctifs.', 'taille': 420_000_000})
        carte = self.carte()
        self.assertEqual(carte['actions'][0]['id'], 'installer')
        self.assertIn('420', carte['texte'])
        reponse = mises_a_jour.agir(self.ctx, 'mises_a_jour', 'installer', None, {})
        self.assertIn('commence', reponse['message'])
        demande = json.loads((self.temp / 'maj' / 'demande.json').read_text())
        self.assertEqual((demande['version'], demande['origine']), ('2027.01.1', 'responsable'))
        self.assertEqual(self.lignes, ['mise à jour lancée'])
        with self.assertRaises(Refus) as refus:
            mises_a_jour.agir(self.ctx, 'mises_a_jour', 'installer', None, {})
        self.assertEqual(refus.exception.statut, 409)

    def test_rien_a_installer(self):
        self.etat(etat='a_jour', version='2026.12.1')
        with self.assertRaises(Refus):
            mises_a_jour.agir(self.ctx, 'mises_a_jour', 'installer', None, {})

    def test_pendant_une_installation(self):
        self.etat(etat='en_cours', cible='2027.01.1', proposee={'version': '2027.01.1'})
        self.assertEqual(self.carte()['actions'], [])
        with self.assertRaises(Refus):
            mises_a_jour.agir(self.ctx, 'mises_a_jour', 'chercher', None, {})

    def test_chercher_maintenant(self):
        self.etat(etat='a_jour')
        mises_a_jour.agir(self.ctx, 'mises_a_jour', 'chercher', None, {})
        self.assertTrue((self.temp / 'maj' / 'demande-recherche').exists())

    def test_choix_reporte_tout_de_suite(self):
        self.etat(etat='a_jour', chaque_jour=True)
        mises_a_jour.choisir(self.ctx, 'mises_a_jour', 'chaque_jour', False)
        self.assertIs(json.loads((self.temp / 'maj' / 'reglages.json').read_text())['chaque_jour'], False)
        self.assertIs(json.loads((self.temp / 'maj' / 'public' / 'etat.json').read_text())['chaque_jour'], False)
        self.assertEqual((self.temp / 'maj' / 'public' / 'etat.json').stat().st_mode & 0o777, 0o644)
        with self.assertRaises(Refus):
            mises_a_jour.choisir(self.ctx, 'mises_a_jour', 'autre', True)

    def test_revenue(self):
        self.etat(etat='revenue', revenue_a='2026.12.1', proposee={'version': '2027.01.1', 'notes': ''})
        carte = self.carte()
        self.assertEqual(carte['etat']['niveau'], 'attention')
        self.assertIn('2026.12.1', carte['etat']['phrase'])
        self.assertEqual(carte['actions'][0]['id'], 'installer')


if __name__ == '__main__':
    unittest.main()
