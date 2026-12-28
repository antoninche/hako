"""Travaux longs : un seul à la fois, avancement, arrêt, échec, travail coupé par un arrêt de la HAKO."""

import json
import tempfile
import threading
import unittest
from pathlib import Path

from commun import HorlogeMur

FIN = '2026-12-28T14:00:05+01:00'

import travaux
from contexte import Refus
from travaux import Interruption, Travaux


class Bloque:
    """Fonction de travail qui avance, puis attend qu'on la laisse finir (ou qu'on l'arrête)."""

    def __init__(self, fin=None):
        self.suite = threading.Event()
        self.partie = threading.Event()
        self.fin = fin or (lambda: {'phrase': 'Copie terminée. Vous pouvez débrancher le disque.',
                                    'nombres': {'fichiers': 1204, 'prenom': 'Léa'}})

    def __call__(self, avancement, arret):
        avancement(etape='Copie des photos', fait=2140, total=12431,
                   phrase='2 140 photos copiées sur 12 431.')
        avancement(fait='beaucoup', total=True)
        self.partie.set()
        while not self.suite.wait(0.01):
            if arret():
                raise Interruption()
        return self.fin()


class LesTravaux(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.fichier = Path(self.dossier.name) / 'travaux.json'
        self.lignes = []
        self.horloge = HorlogeMur()
        self.travaux = Travaux(self.fichier, self.horloge, self.lignes.append)

    def tearDown(self):
        self.dossier.cleanup()

    def lancer(self, fonction, sorte='copie'):
        self.travaux.lancer(sorte, 'Copie de secours', fonction, debrancher='Ne débranchez pas le disque.')

    def test_avancement_puis_fini(self):
        bloque = Bloque()
        self.lancer(bloque)
        self.assertTrue(bloque.partie.wait(5))
        self.assertEqual(self.travaux.en_cours(), {
            'sorte': 'copie', 'titre': 'Copie de secours', 'debut': FIN,
            'etape': 'Copie des photos', 'fait': 2140, 'total': 12431,
            'phrase': '2 140 photos copiées sur 12 431.', 'debrancher': 'Ne débranchez pas le disque.',
            'arret_demande': False})
        self.assertEqual(json.loads(self.fichier.read_text())['en_cours'],
                         {'sorte': 'copie', 'titre': 'Copie de secours', 'debut': FIN})
        bloque.suite.set()
        self.assertTrue(self.travaux.attendre(5))
        self.assertIsNone(self.travaux.en_cours())
        self.assertEqual(self.travaux.dernier('copie'), {
            'fin': FIN, 'resultat': 'fini',
            'phrase': 'Copie terminée. Vous pouvez débrancher le disque.', 'nombres': {'fichiers': 1204}})
        self.assertEqual(self.travaux.plus_recent()['sorte'], 'copie')
        self.assertIsNone(self.travaux.dernier('import'))
        self.assertEqual(self.lignes, ['travail commencé : copie', 'travail fini : copie (fichiers 1204)'])

    def test_un_seul_travail_a_la_fois(self):
        bloque = Bloque()
        self.lancer(bloque)
        with self.assertRaises(Refus) as refus:
            self.travaux.lancer('import', 'Rangement d’une carte', lambda avancement, arret: None)
        self.assertEqual((refus.exception.statut, refus.exception.code), (409, 'occupe'))
        self.assertEqual(refus.exception.message, 'La HAKO termine d’abord un autre travail\u00a0: '
                                                  'copie de secours. Réessayez quand il sera fini.')
        bloque.suite.set()
        self.assertTrue(self.travaux.attendre(5))
        self.travaux.lancer('import', 'Rangement d’une carte', lambda avancement, arret: None)
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('import')['phrase'], travaux.PHRASE_FINI)

    def test_le_plus_recent_a_la_meme_seconde_est_le_dernier_fini(self):
        # L'horloge d'essai ne bouge pas : toutes les fins tombent à la même seconde (vu dans la VM :
        # lecture d'une carte puis rangement fini dans la même seconde).
        for sorte in ('lecture_disque', 'import', 'lecture_disque'):
            self.travaux.lancer(sorte, 'Travail', lambda avancement, arret: None)
            self.assertTrue(self.travaux.attendre(5))
            self.assertEqual(self.travaux.plus_recent()['sorte'], sorte)
        self.travaux.lancer('import', 'Travail', lambda avancement, arret: None)
        self.assertTrue(self.travaux.attendre(5))
        relu = Travaux(self.fichier, self.horloge, [].append)
        self.assertEqual(relu.plus_recent()['sorte'], 'import')

    def test_version_a_chaque_debut_et_fin(self):
        self.assertEqual(self.travaux.version(), 0)
        bloque = Bloque()
        self.lancer(bloque)
        self.assertEqual(self.travaux.version(), 1)
        bloque.suite.set()
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.version(), 2)
        # Un travail refusé (un autre tourne) ne compte pas.
        bloque = Bloque()
        self.lancer(bloque)
        with self.assertRaises(Refus):
            self.lancer(Bloque())
        self.assertEqual(self.travaux.version(), 3)
        self.assertTrue(self.travaux.arreter())
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.version(), 4)

    def test_arret_demande(self):
        bloque = Bloque()
        self.assertFalse(self.travaux.arreter())
        self.lancer(bloque)
        self.assertTrue(bloque.partie.wait(5))
        self.assertTrue(self.travaux.arreter())
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('copie')['resultat'], 'interrompu')
        self.assertEqual(self.travaux.dernier('copie')['phrase'], travaux.PHRASE_ARRETE)
        self.assertIn('arrêt demandé : copie', self.lignes)

    def test_travail_rate_sans_detail_au_journal(self):
        def rate(avancement, arret):
            raise OSError('/opt/box/immich/library/lea/IMG_0001.jpg : Léa')

        self.lancer(rate)
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('copie')['resultat'], 'rate')
        self.assertEqual(self.travaux.dernier('copie')['phrase'], travaux.PHRASE_RATE)
        self.assertIn('travail raté : copie (OSError)', self.lignes)
        self.assertFalse(any('Léa' in ligne or 'IMG' in ligne for ligne in self.lignes))

    def test_refus_du_travail(self):
        def trop_petit(avancement, arret):
            raise Refus(409, 'place', 'Le disque est trop petit : il manque 120 Go.')

        self.lancer(trop_petit)
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('copie')['phrase'],
                         'Le disque est trop petit : il manque 120 Go.')

    def test_travail_coupe_par_un_arret_de_la_hako(self):
        bloque = Bloque()
        self.lancer(bloque)
        self.assertTrue(bloque.partie.wait(5))
        lignes = []
        apres = Travaux(self.fichier, HorlogeMur(), lignes.append)
        self.assertIsNone(apres.en_cours())
        self.assertEqual(apres.dernier('copie'), {'fin': FIN, 'resultat': 'interrompu',
                                                  'phrase': travaux.PHRASE_COUPE, 'nombres': {}})
        self.assertIsNone(json.loads(self.fichier.read_text())['en_cours'])
        self.assertEqual(lignes, ['travail interrompu par un arrêt de la HAKO : copie'])
        bloque.suite.set()
        self.assertTrue(self.travaux.attendre(5))

    def test_sortie_brutale_du_travail(self):
        def sortie(avancement, arret):
            raise SystemExit(3)

        self.lancer(sortie)
        self.assertTrue(self.travaux.attendre(5))
        self.assertIsNone(self.travaux.en_cours())
        self.assertEqual(self.travaux.dernier('copie')['resultat'], 'rate')
        self.assertIsNone(json.loads(self.fichier.read_text())['en_cours'])
        # La place est libre : un autre travail peut commencer.
        self.travaux.lancer('import', 'Rangement d’une carte', lambda avancement, arret: None)
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('import')['resultat'], 'fini')

    def test_derniere_copie_allee_au_bout(self):
        self.assertIsNone(self.travaux.derniere_reussite('copie'))
        self.lancer(lambda avancement, arret: None)
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.derniere_reussite('copie'), FIN)
        self.horloge.avancer(86400)
        bloque = Bloque()
        self.lancer(bloque)
        self.assertTrue(bloque.partie.wait(5))
        self.assertTrue(self.travaux.arreter())
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('copie')['fin'], '2026-12-29T14:00:05+01:00')
        self.assertEqual(self.travaux.derniere_reussite('copie'), FIN)
        # Gardée dans le fichier : le service redémarré la retrouve.
        apres = Travaux(self.fichier, self.horloge, [].append)
        self.assertEqual(apres.derniere_reussite('copie'), FIN)
        self.assertIsNone(apres.derniere_reussite('import'))
        self.assertEqual(apres.lances(), 0)
        self.assertEqual(self.travaux.lances(), 2)

    def test_fichier_abime(self):
        self.fichier.write_text(json.dumps({'derniers': [1],
                                            'reussis': {'copie': 3, 'import': '2026-12-01T03:00:00+01:00'}}))
        lu = Travaux(self.fichier, self.horloge, [].append)
        self.assertIsNone(lu.dernier('copie'))
        self.assertIsNone(lu.derniere_reussite('copie'))
        self.assertEqual(lu.derniere_reussite('import'), '2026-12-01T03:00:00+01:00')

    def test_resultats_abimes_oublies(self):
        # JSON valable, entrées abîmées (disque, main de l'équipe) : GET /travail ne doit pas planter.
        bon = {'fin': '2026-12-01T03:00:00+01:00', 'resultat': 'fini', 'phrase': 'C’est fini.',
               'nombres': {'fichiers': 3, 'prenom': 'Léa'}}
        self.fichier.write_text(json.dumps({'derniers': {
            'copie': {'fin': 3, 'resultat': 'fini'}, 'import': {'phrase': 'sans date'},
            'nuit': {'fin': '2026-12-02T03:00:00', 'resultat': 'fini'},
            'cadre': {'fin': '2026-12-03', 'resultat': 'perdu'}, 'Avec Léa': bon, 'sante': bon}}))
        lu = Travaux(self.fichier, self.horloge, [].append)
        for sorte in ('copie', 'import', 'nuit', 'cadre', 'Avec Léa'):
            self.assertIsNone(lu.dernier(sorte), sorte)
        self.assertEqual(lu.plus_recent(), {'sorte': 'sante', **bon, 'nombres': {'fichiers': 3}})

    def test_le_plus_recent_au_changement_d_heure(self):
        # 31 octobre 2027, retour à l'heure d'hiver : 02:30+02:00 (00:30 UTC) vient avant 02:10+01:00
        # (01:10 UTC), alors que le texte le range après.
        resultats = {'copie': {'fin': '2027-10-31T02:30:00+02:00', 'resultat': 'fini'},
                     'import': {'fin': '2027-10-31T02:10:00+01:00', 'resultat': 'rate'}}
        self.fichier.write_text(json.dumps({'derniers': resultats}))
        self.assertEqual(Travaux(self.fichier, self.horloge, [].append).plus_recent()['sorte'], 'import')

    def test_arret_par_le_service(self):
        bloque = Bloque()
        self.lancer(bloque)
        self.assertTrue(bloque.partie.wait(5))
        self.assertTrue(self.travaux.arreter(travaux.PHRASE_COUPE))
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('copie')['phrase'], travaux.PHRASE_COUPE)
        # Arrêté d'abord depuis la page : c'est cette demande qui compte.
        bloque = Bloque()
        self.lancer(bloque)
        self.assertTrue(bloque.partie.wait(5))
        self.assertTrue(self.travaux.arreter())
        self.assertTrue(self.travaux.arreter(travaux.PHRASE_COUPE))
        self.assertTrue(self.travaux.attendre(5))
        self.assertEqual(self.travaux.dernier('copie')['phrase'], travaux.PHRASE_ARRETE)

    def test_sorte_hors_format(self):
        with self.assertRaises(ValueError):
            self.travaux.lancer('Copie de Léa', 'Copie', lambda avancement, arret: None)

    def test_nombres_seulement(self):
        propres = travaux.nombres_propres({'fichiers': 3, 'taille': 1.5, 'nom': 'Léa', 'vu': True})
        self.assertEqual(propres, {'fichiers': 3, 'taille': 1.5})
        self.assertEqual(travaux.nombres_propres(None), {})


if __name__ == '__main__':
    unittest.main()
