"""Mot de passe de la personne responsable, frein gardé sur le disque, session de 10 et 60 minutes."""

import json
import tempfile
import unittest
from pathlib import Path

from commun import ADRESSE, ID_RESPONSABLE, MOT_RESPONSABLE, PRENOM, DockerEssai, Horloge, ImmichEssai

import comptes
import session
from contexte import BaseImmich, Echec, Refus
from session import Frein, Sessions


class Attente(unittest.TestCase):
    def test_une_minute_puis_le_double_trente_au_plus(self):
        self.assertEqual([session.attente_minutes(n) for n in range(12)],
                         [0, 0, 0, 0, 0, 1, 2, 4, 8, 16, 30, 30])
        # Un compteur énorme lu dans un frein.json abîmé : 30 minutes, tout de suite.
        self.assertEqual(session.attente_minutes(10 ** 12), 30)

    def test_message(self):
        self.assertEqual(session.message_attente(60), 'Trop d’essais à la suite. Par sécurité, attendez '
                                                      '1\u00a0minute avant de réessayer.')
        self.assertIn('attendez 2\u00a0minutes', session.message_attente(61))


class LeFrein(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.fichier = Path(self.dossier.name) / 'frein.json'
        self.horloge = Horloge(1_766_930_000.0)

    def tearDown(self):
        self.dossier.cleanup()

    def test_un_appareil_ne_bloque_que_lui(self):
        frein = Frein(self.fichier, self.horloge)
        for _ in range(5):
            frein.faux('192.168.1.20')
        self.assertEqual(frein.attente('192.168.1.20'), 60)
        self.assertEqual(frein.attente('192.168.1.10'), 0)
        self.horloge.t += 59
        self.assertEqual(frein.attente('192.168.1.20'), 1)
        self.horloge.t += 1
        self.assertEqual(frein.attente('192.168.1.20'), 0)
        frein.bon('192.168.1.20')
        self.assertEqual(frein.faux_de_suite('192.168.1.20'), 0)

    def test_plafond_commun_garde_au_redemarrage_sans_adresse(self):
        frein = Frein(self.fichier, self.horloge)
        # Changer d'adresse à chaque essai : 100 faux, puis plus rien pour personne pendant l'heure.
        for rang in range(session.PLAFOND_HEURE):
            frein.faux(f'10.0.{rang // 250}.{rang % 250}')
        self.assertEqual(frein.attente('192.168.1.10'), 3600)
        self.assertNotIn('10.0.', self.fichier.read_text())
        apres = Frein(self.fichier, self.horloge)
        self.horloge.t += 1800
        self.assertEqual(apres.attente('192.168.1.10'), 1800)
        self.horloge.t += 1800
        self.assertEqual(apres.attente('192.168.1.10'), 0)

    def test_horloge_revenue_en_arriere(self):
        frein = Frein(self.fichier, self.horloge)
        for _ in range(6):
            frein.faux()
        self.horloge.t -= 86_400 * 365
        self.assertEqual(frein.attente(), 120)

    def test_fichier_illisible(self):
        self.fichier.write_text('{"faux": "beaucoup"}')
        self.assertEqual(Frein(self.fichier, self.horloge).attente(), 0)


class LesSessions(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.mur = Horloge(1_766_930_000.0)
        self.horloge = Horloge()
        self.immich = ImmichEssai()
        self.adresses = [ADRESSE]
        self.lignes = []
        self.frein = Frein(Path(self.dossier.name) / 'frein.json', self.mur)
        self.sessions = Sessions(lambda: self.adresses, self.immich, self.frein, self.lignes.append,
                                 horloge=self.horloge)

    def tearDown(self):
        self.dossier.cleanup()

    def refus(self, mot):
        with self.assertRaises(Refus) as refus:
            self.sessions.ouvrir(mot)
        return refus.exception

    def test_bon_mot_de_passe(self):
        reponse = self.sessions.ouvrir(f'  {MOT_RESPONSABLE} ')
        self.assertEqual(set(reponse), {'jeton', 'prenom', 'inactivite', 'duree_max'})
        self.assertGreaterEqual(len(reponse['jeton']), 43)
        self.assertEqual((reponse['prenom'], reponse['inactivite'], reponse['duree_max']),
                         (PRENOM, 600, 3600))
        ouverte = self.sessions.valider(reponse['jeton'])
        self.assertEqual((ouverte.prenom, ouverte.id_compte), (PRENOM, ID_RESPONSABLE))
        self.assertEqual(ouverte.immich.appel('GET', '/api/admin/users'),
                         (200, {'chemin': '/api/admin/users'}))
        self.assertEqual(self.immich.appels[-1], ('GET', '/api/admin/users', 'jeton-immich-1'))
        self.assertIsNone(self.sessions.valider('pas-le-bon'))
        self.assertIsNone(self.sessions.valider(None))
        self.assertEqual(self.lignes, ['session de gestion ouverte'])

    def test_mot_de_passe_faux_sans_dire_si_le_compte_existe(self):
        premier = self.refus('abri-cargo-mesure-tulipe-43')
        self.assertEqual((premier.statut, premier.code, premier.message),
                         (401, 'mot_de_passe', session.MESSAGE_FAUX))
        self.refus('autre')
        self.assertEqual(self.refus('encore').message, session.MESSAGE_FAUX_ENCORE)
        self.assertEqual(self.lignes[-1], 'mot de passe de la personne responsable faux (3 de suite)')

    def test_frein_apres_cinq_faux(self):
        for _ in range(4):
            self.assertEqual(self.refus('non').statut, 401)
        cinquieme = self.refus('non')
        self.assertEqual((cinquieme.statut, cinquieme.code, cinquieme.plus),
                         (429, 'trop_d_essais', {'attente': 60}))
        connexions = len(self.immich.connexions)
        # Pendant l'attente, même le bon mot de passe est refusé, sans rien demander à Immich.
        self.assertEqual(self.refus(MOT_RESPONSABLE).statut, 429)
        self.assertEqual(len(self.immich.connexions), connexions)
        self.mur.t += 60
        self.assertEqual(self.refus('non').plus, {'attente': 120})
        self.mur.t += 120
        self.sessions.ouvrir(MOT_RESPONSABLE)
        self.assertEqual(self.frein.faux_de_suite(), 0)

    def test_un_invite_ne_bloque_pas_la_responsable(self):
        for _ in range(5):
            with self.assertRaises(Refus):
                self.sessions.ouvrir('non', '192.168.1.20')
        with self.assertRaises(Refus) as refus:
            self.sessions.ouvrir(MOT_RESPONSABLE, '192.168.1.20')
        self.assertEqual(refus.exception.statut, 429)
        self.assertEqual(self.sessions.ouvrir(MOT_RESPONSABLE, '192.168.1.10')['prenom'], PRENOM)

    def test_vide_ou_trop_long_ne_compte_pas(self):
        for mot, code in (('', 'mot_de_passe_vide'), ('   ', 'mot_de_passe_vide'), (None, 'invalide'),
                          (42, 'invalide'), ('a' * 201, 'invalide')):
            with self.subTest(mot=mot):
                self.assertEqual((self.refus(mot).statut, self.refus(mot).code), (400, code))
        self.assertEqual(self.frein.faux_de_suite(), 0)
        self.assertEqual(self.immich.connexions, [])

    def test_photos_qui_ne_repondent_pas_ne_comptent_pas(self):
        self.immich.injoignable = True
        self.assertEqual((self.refus(MOT_RESPONSABLE).statut, self.refus('non').code), (503, 'indisponible'))
        self.immich.injoignable = False
        self.immich.code_panne = 502
        self.assertEqual(self.refus('non').statut, 503)
        self.assertEqual(self.frein.faux_de_suite(), 0)

    def test_adresses_introuvables(self):
        self.adresses = []
        self.assertEqual(self.refus(MOT_RESPONSABLE).statut, 503)

        def en_panne():
            raise Echec('base des photos : requête refusée (code 2)')

        sessions = Sessions(en_panne, self.immich, self.frein, self.lignes.append, horloge=self.horloge)
        with self.assertRaises(Refus) as refus:
            sessions.ouvrir(MOT_RESPONSABLE)
        self.assertEqual(refus.exception.statut, 503)
        self.assertIn('personne responsable introuvable : base des photos : requête refusée (code 2)',
                      self.lignes)

    def test_base_des_photos_injoignable(self):
        # Adresses lues comme sur la box (gestion.fabriquer), par le vrai comptes.Docker sans commande
        # docker : « Les photos ne répondent pas » (503), pas une erreur interne, et rien au frein.
        docker = DockerEssai()
        docker.ps_bloque = True
        for base in (BaseImmich(comptes.Docker('/chemin/sans/docker/docker'), self.lignes.append),
                     BaseImmich(docker, self.lignes.append)):
            sessions = Sessions(lambda base=base: [ligne[0] for ligne in base.lire(session.SQL_ADMINS)],
                                self.immich, self.frein, self.lignes.append, horloge=self.horloge)
            with self.subTest(docker=type(base.docker).__name__):
                with self.assertRaises(Refus) as refus:
                    sessions.ouvrir(MOT_RESPONSABLE)
                self.assertEqual((refus.exception.statut, refus.exception.message),
                                 (503, session.MESSAGE_INDISPONIBLE))
        self.assertEqual(self.frein.faux_de_suite(), 0)
        self.assertEqual(self.immich.connexions, [])
        self.assertIn('personne responsable introuvable : base des photos : commande docker impossible '
                      '(FileNotFoundError)', self.lignes)

    def test_trois_administrateurs_au_plus_dans_l_ordre(self):
        self.immich.comptes = {f'admin{n}@hako.local': ('autre', True, f'id{n}', f'A{n}') for n in range(4)}
        self.immich.comptes['admin3@hako.local'] = (MOT_RESPONSABLE, True, 'id3', 'A3')
        self.adresses = [f'admin{n}@hako.local' for n in range(4)]
        self.assertEqual(self.refus(MOT_RESPONSABLE).statut, 401)
        self.assertEqual([a[0] for a in self.immich.connexions], ['POST'] * 3)
        self.immich.comptes['admin1@hako.local'] = (MOT_RESPONSABLE, True, 'id1', 'A1')
        self.assertEqual(self.sessions.ouvrir(MOT_RESPONSABLE)['prenom'], 'A1')
        self.assertEqual(len(self.immich.connexions), 5)

    def test_compte_qui_n_est_plus_administrateur(self):
        self.immich.comptes[ADRESSE] = (MOT_RESPONSABLE, False, ID_RESPONSABLE, PRENOM)
        self.assertEqual(self.refus(MOT_RESPONSABLE).statut, 401)
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1'])

    def test_dix_minutes_sans_rien_faire(self):
        jeton = self.sessions.ouvrir(MOT_RESPONSABLE)['jeton']
        self.horloge.t += 599
        self.assertIsNotNone(self.sessions.valider(jeton))
        self.horloge.t += 599
        self.assertIsNotNone(self.sessions.valider(jeton, signe_de_vie=False))
        self.horloge.t += 1
        self.sessions.expirer()
        self.assertIsNone(self.sessions.valider(jeton))
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1'])
        self.assertEqual(self.lignes[-1], 'session de gestion finie (délai)')

    def test_soixante_minutes_en_tout(self):
        jeton = self.sessions.ouvrir(MOT_RESPONSABLE)['jeton']
        for _ in range(7):
            self.horloge.t += 500
            self.assertIsNotNone(self.sessions.valider(jeton))
        self.horloge.t += 100
        self.assertIsNone(self.sessions.valider(jeton))
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1'])

    def test_une_seule_session_a_la_fois(self):
        premier = self.sessions.ouvrir(MOT_RESPONSABLE)['jeton']
        second = self.sessions.ouvrir(MOT_RESPONSABLE)['jeton']
        self.assertIsNone(self.sessions.valider(premier))
        self.assertIsNotNone(self.sessions.valider(second))
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1'])
        self.assertFalse(self.sessions.fermer(premier))
        self.assertTrue(self.sessions.fermer(second))
        self.assertIsNone(self.sessions.valider(second))
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1', 'jeton-immich-2'])

    def test_journal_sans_prenom_ni_secret(self):
        self.refus('non')
        jeton = self.sessions.ouvrir(MOT_RESPONSABLE)['jeton']
        self.sessions.fermer(jeton)
        self.sessions.fermer_tout()
        for ligne in self.lignes:
            for interdit in (PRENOM, ADRESSE, MOT_RESPONSABLE, jeton, 'jeton-immich'):
                self.assertNotIn(interdit, ligne)


if __name__ == '__main__':
    unittest.main()
