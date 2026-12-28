"""Veille du socle : disques branchés ou débranchés, une fois par minute, clés restées, modules en panne."""

import tempfile
import threading
import unittest
from pathlib import Path

from commun import DisqueEssai, DisquesEssai, DockerEssai, Horloge, HorlogeMur, ImmichEssai
from modules_essai import ModuleAutre, ModuleEssai

import gestion
from contexte import BaseImmich, Chemins
from disques import Disque, Partition

# Disque reconstitué (non relevé) : une clé USB sans numéro de série. Avant que sa partition ne soit
# lue, la clé du disque est son nom ; ensuite, l'uuid de la partition (disques.py, cle du Disque).
PARTITION = Partition('sdc1', 'exfat', 'CLE', '1A2B-3C4D', 31_000_000_000, '0x7', '8:33')


class LaVeille(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        chemins.gestion.mkdir(parents=True)
        self.docker = DockerEssai()
        self.disques = DisquesEssai()
        self.horloge = HorlogeMur()
        self.lignes = []
        self.essai = ModuleEssai()
        self.gestion = gestion.fabriquer(chemins, docker=self.docker, immich=ImmichEssai(),
                                         disques=self.disques, horloge=self.horloge,
                                         horloge_session=Horloge(),
                                         horloge_frein=Horloge(1_766_930_000.0),
                                         modules=(self.essai, ModuleAutre()), journal=self.lignes.append)

    def tearDown(self):
        self.dossier.cleanup()

    def test_disque_branche_une_seule_fois(self):
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, [])
        un = DisqueEssai('sda', 'usb-Disque_A1')
        self.disques.branches = [un]
        self.gestion.veiller()
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['usb-Disque_A1'])
        # Le même disque, sous un autre nom de périphérique : rien de nouveau.
        self.disques.branches = [DisqueEssai('sdb', 'usb-Disque_A1')]
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['usb-Disque_A1'])
        self.disques.branches = []
        self.gestion.veiller()
        self.disques.branches = [un]
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['usb-Disque_A1', 'usb-Disque_A1'])
        self.assertEqual([ligne for ligne in self.lignes if ligne.startswith('disque')],
                         ['disque branché (1)', 'disque débranché (1)', 'disque branché (1)'])

    def test_disque_devenu_lisible_annonce_de_nouveau(self):
        # Branché, mais la partition principale n'est pas encore lue : annoncé une fois, illisible.
        self.disques.branches = [Disque('sdc', 'usb-Cle_C3', 'Cle USB', 31_000_000_000, [], None)]
        self.gestion.veiller()
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['usb-Cle_C3'])
        # Sa partition apparaît : le même disque est annoncé de nouveau, une seule fois.
        lisible = Disque('sdc', 'usb-Cle_C3', 'Cle USB', 31_000_000_000, [PARTITION], PARTITION)
        self.disques.branches = [lisible]
        self.gestion.veiller()
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['usb-Cle_C3', 'usb-Cle_C3'])
        self.assertIn('disque devenu lisible (1)', self.lignes)
        # Une partition que la HAKO ne sait pas lire (ext4) ne compte pas comme lisible.
        ext4 = Partition('sdc1', 'ext4', '', 'f00d', 31_000_000_000)
        self.disques.branches = [Disque('sdc', 'usb-Cle_C3', 'Cle USB', 31_000_000_000, [ext4], ext4)]
        self.gestion.veiller()
        self.assertEqual(len(self.essai.branches), 2)
        self.disques.branches = [lisible]
        self.gestion.veiller()
        self.assertEqual(len(self.essai.branches), 3)

    def test_disque_qui_change_de_cle(self):
        # Sans numéro de série, la clé passe du nom du disque à l'uuid de sa partition.
        self.disques.branches = [Disque('sdc', 'sdc', 'Cle USB', 31_000_000_000, [], None)]
        self.gestion.veiller()
        self.disques.branches = [Disque('sdc', '1A2B-3C4D', 'Cle USB', 31_000_000_000, [PARTITION],
                                        PARTITION)]
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['sdc', '1A2B-3C4D'])

    def test_premier_tour(self):
        # Disque déjà là au démarrage (après une coupure) : ctx.premier_tour est vrai pour lui seul.
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.gestion.veiller()
        self.horloge.avancer(3)
        self.disques.branches.append(DisqueEssai('sdb', 'usb-Cle_B2'))
        self.gestion.veiller()
        self.assertEqual(self.essai.premiers, [('usb-Disque_A1', True), ('usb-Cle_B2', False)])
        self.horloge.avancer(60)
        self.gestion.veiller()
        self.assertEqual(self.essai.premiers_minutes, [True, False])

    def test_premier_tour_jusqu_a_la_premiere_liste_lue(self):
        self.disques.panne = OSError('/sys/block : pas encore là')
        self.gestion.veiller()
        self.disques.panne = None
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.horloge.avancer(3)
        self.gestion.veiller()
        self.disques.branches.append(DisqueEssai('sdb', 'usb-Cle_B2'))
        self.horloge.avancer(3)
        self.gestion.veiller()
        self.assertEqual(self.essai.premiers, [('usb-Disque_A1', True), ('usb-Cle_B2', False)])
        self.assertEqual(self.essai.premiers_minutes, [True])
        # En dehors de la veille, jamais de premier tour.
        self.assertFalse(self.gestion.contexte().premier_tour)

    def test_disque_deja_branche_au_demarrage(self):
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1'), DisqueEssai('sdb', 'usb-Cle_B2')]
        self.gestion.veiller()
        self.assertEqual(sorted(self.essai.branches), ['usb-Cle_B2', 'usb-Disque_A1'])
        self.assertIn('disque branché (2)', self.lignes)

    def test_disques_illisibles_puis_revenus(self):
        self.disques.panne = OSError('/sys/block/sda : Léa')
        self.gestion.veiller()
        self.gestion.veiller()
        self.assertEqual(self.lignes.count('disques : liste impossible (OSError)'), 1)
        self.disques.panne = None
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.gestion.veiller()
        self.assertEqual(self.essai.branches, ['usb-Disque_A1'])

    def test_module_en_panne_sur_un_disque(self):
        self.essai.panne_disque = RuntimeError('Léa')
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.gestion.veiller()
        self.assertIn('module essai : disque_branche en panne (RuntimeError)', self.lignes)
        self.assertNotIn('Léa', ' '.join(self.lignes))

    def test_une_fois_par_minute(self):
        self.gestion.veiller()
        self.horloge.avancer(3)
        self.gestion.veiller()
        self.assertEqual(len(self.essai.minutes), 1)
        self.horloge.avancer(52)
        self.gestion.veiller()
        self.assertEqual(self.essai.minutes, [HorlogeMur().heure, self.horloge.heure])

    def test_cles_restees_retirees_au_premier_tour(self):
        self.docker.refuser_retrait = True
        self.gestion.veiller()
        self.horloge.avancer(60)
        self.gestion.veiller()
        self.assertEqual([ligne for ligne in self.lignes if 'clés' in ligne],
                         ["clés d'API temporaires : nouvel essai dans une minute "
                          '(base des photos : requête refusée (code 2))'])
        self.docker.refuser_retrait = False
        self.horloge.avancer(60)
        self.gestion.veiller()
        essais = [entree for _, entree in self.docker.lancements if 'DELETE FROM api_key' in entree]
        self.assertEqual(len(essais), 3)
        self.horloge.avancer(60)
        self.gestion.veiller()
        self.assertEqual(len([e for _, e in self.docker.lancements if 'DELETE FROM api_key' in e]), 3)

    def test_veille_des_modules_quand_docker_ne_repond_plus(self):
        # « docker ps » bloqué à 3 h : le retrait des clés attend, la veille des modules passe quand même.
        self.docker.ps_bloque = True
        self.gestion.veiller()
        self.horloge.avancer(60)
        self.gestion.veiller()
        self.assertEqual(len(self.essai.minutes), 2)
        self.assertEqual([ligne for ligne in self.lignes if 'clés' in ligne],
                         ["clés d'API temporaires : nouvel essai dans une minute "
                          '(base des photos : délai dépassé)'])

    def test_veille_des_modules_quand_le_retrait_des_cles_plante(self):
        class BaseCassee(BaseImmich):
            def retirer_cles_restees(self):
                raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'octet invalide')

        dossier = Path(self.dossier.name)
        chemins = Chemins.depuis(dossier / 'box', dossier / 'etat', dossier / 'disques')
        essai = ModuleEssai()
        socle = gestion.fabriquer(chemins, docker=self.docker, immich=ImmichEssai(), disques=self.disques,
                                  base=BaseCassee(self.docker, self.lignes.append), horloge=self.horloge,
                                  horloge_session=Horloge(), horloge_frein=Horloge(1_766_930_000.0),
                                  modules=(essai,), journal=self.lignes.append)
        socle.veiller()
        self.assertEqual(essai.minutes, [self.horloge.heure])
        self.assertIn("clés d'API temporaires : erreur (UnicodeDecodeError)", self.lignes)

    def test_boucle_arretee(self):
        fil = threading.Thread(target=self.gestion.boucle_veille, args=(0.01,))
        fil.start()
        self.gestion.arreter()
        fil.join(5)
        self.assertFalse(fil.is_alive())


if __name__ == '__main__':
    unittest.main()
