"""Réglages et historique de « Gérer ma HAKO » : écriture entière, droits, fichier illisible."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from commun import HorlogeMur

import reglages
from reglages import Historique, Reglages, ecrire_json, nettoyer_provisoires


class Ecriture(unittest.TestCase):
    def test_fichier_entier_lisible_par_root_seulement(self):
        with tempfile.TemporaryDirectory() as dossier:
            chemin = Path(dossier) / 'reglages.json'
            ecrire_json(chemin, {'copie.nuit': True, 'prénom': 'non'})
            ecrire_json(chemin, {'copie.nuit': False})
            self.assertEqual(json.loads(chemin.read_text(encoding='utf-8')), {'copie.nuit': False})
            self.assertEqual(os.stat(chemin).st_mode & 0o777, 0o600)
            self.assertEqual([p.name for p in Path(dossier).iterdir()], ['reglages.json'])

    def test_provisoires_laisses_par_une_coupure(self):
        with tempfile.TemporaryDirectory() as dossier:
            noms = ('.reglages.json.0a1b2c3d', '.travaux.json.ffffffff', 'reglages.json', '.autre.0a1b2c3d')
            for nom in noms:
                (Path(dossier) / nom).write_text('{}')
            self.assertEqual(nettoyer_provisoires(dossier), 2)
            self.assertEqual(sorted(p.name for p in Path(dossier).iterdir()),
                             ['.autre.0a1b2c3d', 'reglages.json'])


class LesReglages(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.fichier = Path(self.dossier.name) / 'reglages.json'
        self.lignes = []

    def tearDown(self):
        self.dossier.cleanup()

    def test_valeur_par_defaut_puis_gardee_au_redemarrage(self):
        premiers = Reglages(self.fichier, self.lignes.append)
        self.assertIsNone(premiers.lire('copie.nuit'))
        self.assertTrue(premiers.lire('copie.nuit', True))
        premiers.ecrire('copie.nuit', False)
        premiers.ecrire('copie.disques', [{'id': 'a1', 'vu': '2026-12-28'}])
        suivants = Reglages(self.fichier, self.lignes.append)
        self.assertFalse(suivants.lire('copie.nuit', True))
        self.assertEqual(suivants.lire('copie.disques'), [{'id': 'a1', 'vu': '2026-12-28'}])
        suivants.retirer('copie.nuit')
        self.assertTrue(Reglages(self.fichier).lire('copie.nuit', True))

    def test_les_valeurs_rendues_sont_des_copies(self):
        valeurs = Reglages(self.fichier)
        valeurs.ecrire('copie.disques', [{'id': 'a1'}])
        valeurs.lire('copie.disques').append({'id': 'b2'})
        self.assertEqual(valeurs.lire('copie.disques'), [{'id': 'a1'}])

    def test_cle_ou_valeur_refusee_sans_rien_ecrire(self):
        valeurs = Reglages(self.fichier)
        for cle in ('nuit', 'Copie.nuit', 'copie.', '.nuit', 'copie nuit.x', 7):
            with self.subTest(cle=cle), self.assertRaises(ValueError):
                valeurs.ecrire(cle, True)
        with self.assertRaises(TypeError):
            valeurs.ecrire('copie.quand', object())
        self.assertFalse(self.fichier.exists())

    def test_fichier_illisible_mis_de_cote(self):
        self.fichier.write_text('{"copie.nuit": tr', encoding='utf-8')
        valeurs = Reglages(self.fichier, self.lignes.append)
        self.assertIsNone(valeurs.lire('copie.nuit'))
        cote = Path(self.dossier.name) / 'reglages.json.illisible'
        self.assertEqual(cote.read_text(), '{"copie.nuit": tr')
        self.assertEqual(self.lignes, ['attention : reglages.json illisible, mis de côté et remplacé'])
        self.fichier.write_text('[1, 2]', encoding='utf-8')
        self.assertIsNone(Reglages(self.fichier).lire('copie.nuit'))

    def test_octets_qui_ne_sont_pas_du_texte(self):
        # Une coupure au mauvais moment, un disque abîmé : le service démarre quand même.
        self.fichier.write_bytes(b'{"copie.nuit": "\xff\xfe"}')
        valeurs = Reglages(self.fichier, self.lignes.append)
        self.assertIsNone(valeurs.lire('copie.nuit'))
        self.assertEqual(self.lignes, ['attention : reglages.json illisible, mis de côté et remplacé'])
        self.assertTrue((Path(self.dossier.name) / 'reglages.json.illisible').exists())


class LHistorique(unittest.TestCase):
    def test_cent_lignes_au_plus_la_plus_recente_en_premier(self):
        with tempfile.TemporaryDirectory() as dossier:
            fichier = Path(dossier) / 'journal.json'
            horloge = HorlogeMur()
            historique = Historique(fichier, horloge)
            for rang in range(reglages.LIGNES_HISTORIQUE + 5):
                historique.ajouter('copie finie', fichiers=rang)
                horloge.avancer(60)
            relu = Historique(fichier, horloge)
            dernieres = relu.dernieres()
            self.assertEqual(len(dernieres), 20)
            self.assertEqual(dernieres[0], {'date': '2026-12-28T15:44:05+01:00', 'mot': 'copie finie',
                                            'nombres': {'fichiers': 104}})
            self.assertEqual(len(relu.dernieres(500)), reglages.LIGNES_HISTORIQUE)
            self.assertEqual(relu.dernieres(500)[-1]['nombres'], {'fichiers': 5})

    def test_seulement_des_mots_fixes_et_des_nombres(self):
        with tempfile.TemporaryDirectory() as dossier:
            historique = Historique(Path(dossier) / 'journal.json', HorlogeMur())
            with self.assertRaises(TypeError):
                historique.ajouter('personne ajoutée', prenom='Léa')
            with self.assertRaises(TypeError):
                historique.ajouter('personne ajoutée', ajoutee=True)
            for mot in ('', '   ', 'x' * 81, None):
                with self.subTest(mot=mot), self.assertRaises(ValueError):
                    historique.ajouter(mot)
            historique.ajouter('personne ajoutée', personnes=3, place=1.5)
            self.assertEqual(historique.dernieres()[0]['nombres'], {'personnes': 3, 'place': 1.5})


if __name__ == '__main__':
    unittest.main()
