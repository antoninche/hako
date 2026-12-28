"""Module « fichiers » de « Gérer ma HAKO » : place prise par chacun, corbeille, choix des 30 jours.

La base de Nextcloud est lue par psql dans son conteneur : DockerFichiers rend des lignes au format
de psql « -A -t -0 -F <US> » (contexte.lire_lignes), reconstituées, non relevées (tables oc_storages
et oc_filecache d'après le code de Nextcloud 35.0.4, non vérifié sur la box). occ et Immich sont les
petites classes de test_personnes.py ; Reglages et Travaux sont les vrais, dans un dossier provisoire.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

from commun import ID_RESPONSABLE, HorlogeMur
from test_personnes import ID_TOM, MaisonImmich, MaisonNextcloud, SessionEssai

import fichiers
from contexte import SEPARATEUR, Chemins, Contexte, Refus
from reglages import Historique, Reglages
from travaux import Travaux


def ligne(*colonnes):
    return SEPARATEUR.join(colonnes) + '\0'


class DockerFichiers:
    """ctx.docker vu du module : le conteneur « db » de Nextcloud et ses réponses préparées."""

    def __init__(self):
        self.sortie = ''
        self.code = 0
        self.lancements = []

    def conteneur(self, projet, service):
        if (projet, service) != ('hakos-nextcloud', 'db'):
            raise AssertionError('conteneur inattendu')
        return 'base-nextcloud'

    def lancer(self, *arguments, env=None, entree=None, delai=180):
        self.lancements.append((arguments, entree))
        return subprocess.CompletedProcess(arguments, self.code, self.sortie, '')

    def valeurs(self):
        arguments = self.lancements[-1][0]
        return dict(arguments[i + 1].split('=', 1) for i, a in enumerate(arguments) if a == '-v')


class Fichiers(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        self.chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        self.chemins.gestion.mkdir(parents=True)
        self.horloge = HorlogeMur()
        self.lignes = []
        self.immich = MaisonImmich()
        self.immich.ajouter(ID_RESPONSABLE, 'lea@hako.local', 'Léa', admin=True, label='lea')
        self.immich.ajouter(ID_TOM, 'tom@hako.local', 'Tom', label='tom')
        self.nextcloud = MaisonNextcloud()
        self.docker = DockerFichiers()
        self.reglages = Reglages(self.chemins.gestion / 'reglages.json')
        self.travaux = Travaux(self.chemins.gestion / 'travaux.json', self.horloge, self.lignes.append,
                               demarrer_fil=lambda cible: cible())

    def tearDown(self):
        self.dossier.cleanup()

    def ctx(self, session=True):
        return Contexte(base=None, docker=self.docker, nextcloud=self.nextcloud, reglages=self.reglages,
                        historique=Historique(self.chemins.gestion / 'journal.json', self.horloge),
                        travaux=self.travaux, disques=None, chemins=self.chemins, horloge=self.horloge,
                        journal=self.lignes.append, session=SessionEssai(self.immich) if session else None)

    def test_carte_place_de_chacun_et_corbeille(self):
        self.docker.sortie = (ligne('home::lea@hako.local', 'files', '2500000000')
                              + ligne('home::lea@hako.local', 'files_trashbin/files', '300000000')
                              + ligne('home::tom@hako.local', 'files', '-1')
                              + ligne('home::tom@hako.local', 'files_trashbin/files', '200000000'))
        carte, = fichiers.cartes(self.ctx())
        self.assertEqual(carte['lignes'], [
            {'libelle': 'Léa', 'valeur': '3\u00a0Go'},
            {'libelle': 'Tom', 'valeur': 'Pas encore calculée'},
            {'libelle': 'Dans la corbeille', 'valeur': '500\u00a0Mo'}])
        # Les identifiants passent par psql -v, jamais dans le texte de la requête.
        arguments, requete = self.docker.lancements[-1]
        self.assertEqual(self.docker.valeurs()['stockages'], 'home::lea@hako.local home::tom@hako.local')
        self.assertNotIn('lea', requete)
        self.assertTrue(requete.startswith('SET default_transaction_read_only = on;'))
        choix, = carte['choix']
        self.assertEqual((choix['id'], choix['valeur']), ('corbeille_30', True))

    def test_carte_deux_personnes_du_meme_prenom(self):
        self.immich.ajouter('0b1c2d3e-4f50-4617-8899-aabbccddeeff', 'lea2@hako.local', 'Léa', label='lea2')
        self.docker.sortie = ligne('home::lea2@hako.local', 'files', '1000000')
        carte, = fichiers.cartes(self.ctx())
        self.assertEqual([l_['libelle'] for l_ in carte['lignes']],
                         ['Léa (lea@hako.local)', 'Tom', 'Léa (lea2@hako.local)', 'Dans la corbeille'])

    def test_carte_quand_la_base_ne_repond_pas(self):
        self.docker.code = 2
        carte, = fichiers.cartes(self.ctx())
        self.assertEqual(carte['lignes'], [])
        self.assertIn('ne se lit pas pour l’instant', carte['texte'])
        self.assertTrue(any('fichiers : place prise illisible' in ligne_ for ligne_ in self.lignes))
        self.assertFalse(any('lea' in ligne_ or 'Léa' in ligne_ for ligne_ in self.lignes))

    def test_pas_de_carte_sans_session(self):
        self.assertEqual(fichiers.cartes(self.ctx(session=False)), [])

    def test_choisir_oui_puis_non(self):
        reponse = fichiers.choisir(self.ctx(), 'fichiers', 'corbeille_30', False)
        self.assertEqual(self.nextcloud.commandes[-1],
                         (('config:system:delete', 'trashbin_retention_obligation'), False))
        self.assertIn('au moins 30', reponse['message'])
        self.assertIs(self.reglages.lire('fichiers.corbeille_30'), False)
        fichiers.choisir(self.ctx(), 'fichiers', 'corbeille_30', True)
        self.assertEqual(self.nextcloud.commandes[-1],
                         (('config:system:set', 'trashbin_retention_obligation', '--value=auto, 30'), False))
        self.assertIs(self.reglages.lire('fichiers.corbeille_appliquee'), True)

    def test_choisir_refuse_par_nextcloud_ne_change_rien(self):
        self.nextcloud.pannes.add('config:system:delete')
        with self.assertRaises(Refus) as refus:
            fichiers.choisir(self.ctx(), 'fichiers', 'corbeille_30', False)
        self.assertEqual(refus.exception.statut, 500)
        self.assertIsNone(self.reglages.lire('fichiers.corbeille_30'))

    def test_veille_pose_le_choix_par_defaut_une_fois(self):
        fichiers.veille(self.ctx(session=False), self.horloge())
        self.assertEqual(self.nextcloud.noms(), ['config:system:set'])
        self.assertEqual(self.travaux.dernier('fichiers')['resultat'], 'fini')
        fichiers.veille(self.ctx(session=False), self.horloge())
        self.assertEqual(self.nextcloud.noms(), ['config:system:set'])

    def test_veille_attend_30_minutes_apres_un_essai_rate(self):
        self.nextcloud.pannes.add('config:system:set')
        fichiers.veille(self.ctx(session=False), self.horloge())
        self.assertEqual(self.travaux.dernier('fichiers')['resultat'], 'rate')
        self.nextcloud.pannes.clear()
        self.horloge.avancer(60)
        fichiers.veille(self.ctx(session=False), self.horloge())
        self.assertEqual(self.nextcloud.noms(), ['config:system:set'])
        self.horloge.avancer(30 * 60)
        fichiers.veille(self.ctx(session=False), self.horloge())
        self.assertEqual(self.nextcloud.noms(), ['config:system:set', 'config:system:set'])
        self.assertIsNone(self.reglages.lire('fichiers.essai_corbeille'))


class FonctionsPures(unittest.TestCase):
    def test_stockage_court_ou_en_md5(self):
        self.assertEqual(fichiers.stockage('lea@hako.local'), 'home::lea@hako.local')
        long = 'a' * 60 + '@hako.local'
        self.assertRegex(fichiers.stockage(long), r'^[0-9a-f]{32}$')

    def test_lire_tailles_ecarte_l_inconnu(self):
        stockages = {'home::lea@hako.local': 'lea@hako.local'}
        lignes = [['home::lea@hako.local', 'files', '10'],
                  ['home::lea@hako.local', 'files_trashbin/files', '-1'],
                  ['home::autre@hako.local', 'files', '99'], ['home::lea@hako.local', 'files', 'x'],
                  ['court']]
        self.assertEqual(fichiers.lire_tailles(lignes, stockages), ({'lea@hako.local': 10}, 0))

    def test_valeur_taille(self):
        self.assertEqual(fichiers.valeur_taille(None), 'Rien pour l’instant')
        self.assertEqual(fichiers.valeur_taille(0), 'Rien pour l’instant')
        self.assertEqual(fichiers.valeur_taille(-1), 'Pas encore calculée')


if __name__ == '__main__':
    unittest.main()
