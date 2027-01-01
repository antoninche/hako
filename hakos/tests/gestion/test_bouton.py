"""Bouton de la box : lecture de la touche KEY_POWER, fenêtre de 10 minutes, nouveau mot de passe de la
personne responsable sans session (bouton.py, oubli.py, route POST /bouton)."""

import contextlib
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from commun import ADRESSE, ID_RESPONSABLE, PRENOM, DisquesEssai, DockerEssai, Horloge, HorlogeMur, ImmichEssai

import bouton
import gestion
import oubli
import personnes
from contexte import Chemins, Echec, Refus

# Masque de capabilities/key du bouton d'un Pi 5 : seule KEY_POWER (116 = bit 52 du deuxième mot).
MASQUE_POWER = '10000000000000 0'
MASQUE_CLAVIER = 'ffffffffffffffff fffffffffffffffe'


def evenement(genre, code, valeur):
    return bouton.EVENEMENT.pack(0, 0, genre, code, valeur)


class Touche(unittest.TestCase):
    def test_masque_du_bouton(self):
        self.assertTrue(bouton.a_la_touche(MASQUE_POWER))
        self.assertTrue(bouton.a_la_touche(MASQUE_CLAVIER))
        self.assertFalse(bouton.a_la_touche('0'))
        self.assertFalse(bouton.a_la_touche('ffffffffffffffff'))   # un seul mot : codes 0 à 63
        self.assertFalse(bouton.a_la_touche(''))
        self.assertFalse(bouton.a_la_touche('zz 0'))

    def test_appuis_comptes_sans_relache_ni_repetition(self):
        donnees = (evenement(bouton.EV_KEY, bouton.KEY_POWER, 1) + evenement(0, 0, 0)
                   + evenement(bouton.EV_KEY, bouton.KEY_POWER, 0) + evenement(bouton.EV_KEY, bouton.KEY_POWER, 2)
                   + evenement(bouton.EV_KEY, 30, 1))
        self.assertEqual(bouton.appuis(donnees), 1)
        self.assertEqual(bouton.appuis(donnees + b'\0' * 5), 1)   # morceau coupé : ignoré
        self.assertEqual(bouton.appuis(b''), 0)

    def test_peripheriques_par_la_touche_seulement(self):
        with tempfile.TemporaryDirectory() as dossier:
            racine = Path(dossier)
            for nom, masque in (('event0', MASQUE_CLAVIER), ('event1', '0'), ('event2', MASQUE_POWER)):
                cles = racine / nom / 'device' / 'capabilities'
                cles.mkdir(parents=True)
                (cles / 'key').write_text(masque + '\n')
            (racine / 'event3').mkdir()                      # sans capabilities : ignoré
            self.assertEqual(bouton.peripheriques(racine), ['/dev/input/event0', '/dev/input/event2'])
        self.assertEqual(bouton.peripheriques(Path('/nulle/part')), [])


class Fenetre(unittest.TestCase):
    def setUp(self):
        self.horloge = Horloge(500.0)
        self.lignes = []
        self.bouton = bouton.Bouton(self.lignes.append, horloge=self.horloge)

    def test_fermee_sans_appui(self):
        self.assertFalse(self.bouton.ouverte())
        self.assertEqual(self.bouton.reste(), 0)

    def test_dix_minutes_puis_fermee(self):
        self.bouton.appuyer()
        self.assertEqual(self.bouton.reste(), 600)
        self.horloge.t += 599
        self.assertTrue(self.bouton.ouverte())
        self.horloge.t += 1
        self.assertFalse(self.bouton.ouverte())
        self.assertEqual(len(self.lignes), 1)
        self.assertNotIn(PRENOM, self.lignes[0])

    def test_nouvel_appui_repart_et_consommer_ne_ferme_que_le_sien(self):
        self.bouton.appuyer()
        vu = self.bouton.appui()
        self.horloge.t += 300
        self.bouton.appuyer()
        self.assertEqual(self.bouton.reste(), 600)
        self.bouton.consommer(vu)                 # ancien appui : la nouvelle fenêtre reste
        self.assertTrue(self.bouton.ouverte())
        self.bouton.consommer(self.bouton.appui())
        self.assertFalse(self.bouton.ouverte())

    def test_lit_un_vrai_fichier_d_evenements(self):
        with tempfile.TemporaryDirectory() as dossier:
            racine = Path(dossier)
            cles = racine / 'event0' / 'device' / 'capabilities'
            cles.mkdir(parents=True)
            (cles / 'key').write_text(MASQUE_POWER)
            lecture, ecriture = os.pipe()
            fin = threading.Event()
            lu = bouton.Bouton(self.lignes.append, horloge=self.horloge, racine=racine)
            with mock.patch.object(bouton, 'peripheriques', return_value=['tube']), \
                    mock.patch.object(bouton.os, 'open', return_value=lecture):
                fil = lu.demarrer(fin)
                os.write(ecriture, evenement(bouton.EV_KEY, bouton.KEY_POWER, 1))
                for _ in range(50):
                    if lu.ouverte():
                        break
                    threading.Event().wait(0.05)
                fin.set()
                fil.join(3)
            os.close(ecriture)
            self.assertTrue(lu.ouverte())
            self.assertFalse(fil.is_alive())


class Ctx:
    """Le contexte sans session que « Gérer ma HAKO » donne à oubli.nouveau_mot."""

    def __init__(self, lignes=None):
        self.lignes = [[ID_RESPONSABLE, PRENOM, 'lea']] if lignes is None else lignes
        self.journaux, self.historiques, self.cles = [], [], []

    def immich_sql(self, requete, *valeurs, **nommees):
        return self.lignes

    @contextlib.contextmanager
    def immich_cle(self, id_compte, permissions, nom='gestion'):
        self.cles.append((id_compte, tuple(permissions), nom))
        yield 'secret-essai'

    def journal(self, ligne):
        self.journaux.append(ligne)

    def historique(self, mot, **nombres):
        self.historiques.append(mot)


class NouveauMot(unittest.TestCase):
    def setUp(self):
        oubli._suspens.clear()
        self.horloge = Horloge(100.0)
        self.bouton = bouton.Bouton(lambda _ligne: None, horloge=self.horloge)
        self.ctx = Ctx()
        self.occ, self.photos, self.fermees = [], [], []
        self.code_photos = 200
        self.correctifs = [
            mock.patch.object(personnes, 'comptes_fichiers', return_value={ADRESSE}),
            mock.patch.object(personnes, 'occ', side_effect=lambda ctx, *a, mot=None, quoi='': self.occ.append((a, mot))),
            mock.patch.object(personnes, '_garder_appareils', return_value=True),
            mock.patch.object(oubli, 'appel_cle', side_effect=self.appel_cle),
        ]
        for correctif in self.correctifs:
            correctif.start()
            self.addCleanup(correctif.stop)

    def appel_cle(self, cle, methode, chemin, corps=None):
        self.photos.append((cle, methode, chemin, corps))
        return self.code_photos, {}

    def donner(self):
        return oubli.nouveau_mot(self.ctx, self.bouton, lambda: self.fermees.append(True))

    def test_refus_sans_appui(self):
        with self.assertRaises(Refus) as refus:
            self.donner()
        self.assertEqual((refus.exception.statut, refus.exception.code), (403, 'bouton'))
        self.assertEqual(self.occ, [])
        self.assertEqual(self.photos, [])

    def test_refus_apres_dix_minutes(self):
        self.bouton.appuyer()
        self.horloge.t += 600
        with self.assertRaises(Refus):
            self.donner()

    def test_fichiers_puis_photos_puis_fenetre_fermee(self):
        self.bouton.appuyer()
        reponse = self.donner()
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in reponse['fiche']['lignes']}
        mot = lignes['Mot de passe']
        self.assertEqual(lignes['Identifiant'], ADRESSE)
        self.assertEqual(self.occ, [(('user:resetpassword', '--password-from-env', ADRESSE), mot)])
        self.assertEqual(self.photos, [('secret-essai', 'PATCH', f'/api/admin/users/{ID_RESPONSABLE}',
                                        {'password': mot, 'shouldChangePassword': False})])
        self.assertEqual(self.ctx.cles, [(ID_RESPONSABLE, ('adminUser.update',), 'bouton')])
        self.assertFalse(self.bouton.ouverte())
        self.assertEqual(self.fermees, [True])
        self.assertTrue(reponse['fiche']['unique'])
        self.assertIn('Gérer ma HAKO', reponse['fiche']['note'])
        # Ni le mot de passe, ni le prénom au journal ou dans l'historique.
        for texte in self.ctx.journaux + self.ctx.historiques:
            self.assertNotIn(mot, texte)
            self.assertNotIn(PRENOM, texte)
        with self.assertRaises(Refus):
            self.donner()                            # une fois par appui

    def test_photos_refusees_puis_meme_mot_au_nouvel_essai(self):
        self.bouton.appuyer()
        self.code_photos = 500
        with self.assertRaises(Refus) as refus:
            self.donner()
        self.assertEqual(refus.exception.code, 'a_moitie')
        self.assertTrue(self.bouton.ouverte())
        premier = self.occ[0][1]
        self.code_photos = 200
        reponse = self.donner()
        self.assertEqual(len(self.occ), 1)           # Nextcloud n'est pas refait
        self.assertEqual(self.photos[-1][3]['password'], premier)
        self.assertIn(premier, str(reponse['fiche']))

    def test_fichiers_refuses_rien_de_change(self):
        self.bouton.appuyer()
        with mock.patch.object(personnes, 'occ', side_effect=Echec('Nextcloud : occ refusé')):
            with self.assertRaises(Refus) as refus:
                self.donner()
        self.assertEqual(refus.exception.code, 'echec')
        self.assertEqual(self.photos, [])
        self.assertTrue(self.bouton.ouverte())

    def test_responsable_introuvable(self):
        self.bouton.appuyer()
        self.ctx.lignes = []
        with self.assertRaises(Refus) as refus:
            self.donner()
        self.assertEqual(refus.exception.statut, 503)


class Route(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        racine = Path(self.dossier.name)
        chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        chemins.gestion.mkdir(parents=True)
        self.horloge = Horloge(100.0)
        self.bouton = bouton.Bouton(lambda _ligne: None, horloge=self.horloge)
        self.gestion = gestion.fabriquer(chemins, docker=DockerEssai(), immich=ImmichEssai(),
                                         disques=DisquesEssai(), horloge=HorlogeMur(),
                                         horloge_session=Horloge(), horloge_frein=Horloge(1_766_930_000.0),
                                         modules=(), journal=lambda _ligne: None, bouton=self.bouton)

    def test_resume_dit_la_fenetre(self):
        self.assertEqual(self.gestion.resume()['bouton'], {'ouvert': False, 'minutes': 0})
        self.bouton.appuyer()
        self.horloge.t += 61
        self.assertEqual(self.gestion.resume()['bouton'], {'ouvert': True, 'minutes': 9})

    def test_route_connue_et_refus_sans_appui(self):
        self.assertIn(('POST', 'bouton'), gestion.ROUTES)
        with self.assertRaises(Refus) as refus:
            self.gestion.nouveau_mot_bouton()
        self.assertEqual(refus.exception.statut, 403)

    def test_sans_bouton(self):
        self.gestion.bouton = None
        self.assertEqual(self.gestion.resume()['bouton'], {'ouvert': False, 'minutes': 0})
        with self.assertRaises(Refus):
            self.gestion.nouveau_mot_bouton()


if __name__ == '__main__':
    unittest.main()
