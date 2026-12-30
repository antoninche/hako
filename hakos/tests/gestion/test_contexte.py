"""Base d'Immich par psql (valeurs par -v, jamais dans le texte) et clés d'API temporaires."""

import hashlib
import re
import tempfile
import unittest
from pathlib import Path

from commun import ID_CLE, ID_RESPONSABLE, DockerEssai, HorlogeMur

import comptes
import contexte
from contexte import BaseImmich, Chemins, Contexte, Echec


class SortieDePsql(unittest.TestCase):
    # Sorties écrites d'après la documentation de psql (-A -t -0 -F <US>) : à remplacer par des
    # sorties relevées dans la VM.
    def test_lignes_et_colonnes(self):
        self.assertEqual(contexte.lire_lignes('lea@hako.local\x1fLéa\0marc@hako.local\x1f\0'),
                         [['lea@hako.local', 'Léa'], ['marc@hako.local', '']])
        self.assertEqual(contexte.lire_lignes('\0'), [['']])

    def test_secrets_tous_differents(self):
        tires = {contexte.secret_cle() for _ in range(200)}
        self.assertEqual(len(tires), 200)
        for secret in tires:
            self.assertTrue(re.fullmatch(r'[A-Za-z0-9]{32,43}', secret), secret)

    def test_aucune_ligne(self):
        for sortie in (None, ''):
            self.assertEqual(contexte.lire_lignes(sortie), [], sortie)


class LaBase(unittest.TestCase):
    def setUp(self):
        self.docker = DockerEssai()
        self.lignes = []
        self.base = BaseImmich(self.docker, self.lignes.append, passage='a1b2c3')

    def test_valeurs_passees_par_psql(self):
        dangereux = "lea@hako.local'; DROP TABLE \"user\"; --"
        requete = 'SELECT email FROM "user" WHERE email = :\'v1\' AND "isAdmin" = :\'admin\';'
        self.assertEqual(self.base.sql(requete, dangereux, admin='true'), [['lea@hako.local']])
        arguments, entree = self.docker.lancements[-1]
        self.assertEqual(arguments[:7],
                         ('exec', '-i', 'base-immich', 'sh', '-c', contexte.SCRIPT_PSQL, 'sh'))
        self.assertEqual(arguments[7:12], ('-v', 'ON_ERROR_STOP=1', '-0', '-F', '\x1f'))
        self.assertEqual(self.docker.valeurs(), {'ON_ERROR_STOP': '1', 'v1': dangereux, 'admin': 'true'})
        self.assertEqual(entree, requete + '\n')
        self.assertNotIn('DROP', entree)

    def test_lecture_seulement(self):
        self.assertEqual(self.base.lire('SELECT email FROM "user";'), [['lea@hako.local']])
        self.assertEqual(self.docker.lancements[-1][1],
                         'SET default_transaction_read_only = on;\nSELECT email FROM "user";\n')

    def test_noms_de_valeurs_refuses(self):
        for nommees in ({'v1': 'x'}, {'Nom': 'x'}, {'nom-x': 'x'}, {'1nom': 'x'}):
            with self.subTest(nommees=nommees), self.assertRaises(ValueError):
                self.base.sql('SELECT 1;', 'premier', **nommees)
        with self.assertRaises(ValueError):
            self.base.sql('SELECT 1;', 'a\0b')
        self.assertEqual(self.docker.lancements, [])

    def test_requete_refusee_sans_detail(self):
        self.docker.code = 3
        with self.assertRaises(Echec) as echec:
            self.base.sql("SELECT 1 WHERE :'v1' = 'x';", 'Léa')
        self.assertEqual(str(echec.exception), 'base des photos : requête refusée (code 3)')
        self.docker.code = 0
        self.docker.delai_depasse = True
        with self.assertRaises(Echec):
            self.base.sql('SELECT 1;')

    def test_conteneur_trop_long_a_trouver(self):
        # « docker ps » bloqué (démon Docker qui ne répond plus) : un Echec, pas une autre exception.
        self.docker.ps_bloque = True
        with self.assertRaises(Echec) as echec:
            self.base.lire('SELECT email FROM "user";')
        self.assertEqual(str(echec.exception), 'base des photos : délai dépassé')

    def test_commande_docker_absente(self):
        # Le vrai comptes.Docker, avec une commande qui n'existe pas : subprocess lève FileNotFoundError.
        base = BaseImmich(comptes.Docker('/chemin/sans/docker/docker'), self.lignes.append)
        with self.assertRaises(Echec) as echec:
            base.sql('SELECT 1;')
        self.assertEqual(str(echec.exception),
                         'base des photos : commande docker impossible (FileNotFoundError)')


    def test_fermer_sessions_garde_celle_de_la_page(self):
        garder = hashlib.sha256(b'jeton-de-la-page').hexdigest()
        self.assertEqual(self.base.fermer_sessions(ID_RESPONSABLE.upper(), garder), 1)
        self.assertEqual(self.docker.valeurs(), {'ON_ERROR_STOP': '1', 'compte': ID_RESPONSABLE,
                                                 'garder': garder})
        self.assertEqual(self.docker.lancements[-1][1], contexte.SQL_SESSIONS_FERMER + '\n')
        for compte, empreinte in (('pas-un-identifiant', garder), (ID_RESPONSABLE, ''),
                                  (ID_RESPONSABLE, "x' OR '1'='1")):
            with self.subTest(compte=compte, empreinte=empreinte), self.assertRaises(ValueError):
                self.base.fermer_sessions(compte, empreinte)
        self.assertEqual(len(self.docker.lancements), 1)


class CleTemporaire(unittest.TestCase):
    def setUp(self):
        self.docker = DockerEssai()
        self.lignes = []
        self.base = BaseImmich(self.docker, self.lignes.append, passage='a1b2c3')

    def test_empreinte_seulement_puis_retiree(self):
        with self.base.cle(ID_RESPONSABLE.upper(), ['asset.upload', 'asset.read'], 'import') as secret:
            valeurs = self.docker.valeurs()
            self.assertEqual(valeurs['empreinte'], hashlib.sha256(secret.encode()).hexdigest())
            self.assertEqual((valeurs['nom'], valeurs['compte'], valeurs['permissions']),
                             ('hakos-import-a1b2c3', ID_RESPONSABLE, 'asset.upload,asset.read'))
            # Format d'Immich (api-immich.md, partie 11) : base64 de 32 octets sans « + », « / », « = ».
            self.assertRegex(secret, r'\A[A-Za-z0-9]{32,43}\Z')
            self.assertEqual(len(self.docker.lancements), 1)
        self.assertEqual(len(self.docker.lancements), 2)
        self.assertEqual(self.docker.valeurs(), {'ON_ERROR_STOP': '1', 'id': ID_CLE})
        self.assertEqual(self.docker.lancements[-1][1], contexte.SQL_CLE_RETIRER + '\n')
        for arguments, entree in self.docker.lancements:
            self.assertFalse(any(secret in a for a in arguments))
            self.assertNotIn(secret, entree)

    def test_retiree_meme_si_le_travail_echoue(self):
        with self.assertRaises(OSError), self.base.cle(ID_RESPONSABLE, ['asset.upload']):
            raise OSError('disque débranché')
        self.assertIn('DELETE FROM api_key', self.docker.lancements[-1][1])

    def test_retrait_manque_puis_repris(self):
        self.docker.refuser_retrait = True
        with self.base.cle(ID_RESPONSABLE, ['asset.upload']):
            pass
        self.assertTrue(self.base.cles_en_attente)
        self.assertEqual(self.lignes, ["attention : clé d'API temporaire pas retirée (base des photos : "
                                       "requête refusée (code 2)), nouvel essai plus tard"])
        self.docker.refuser_retrait = False
        self.assertEqual(self.base.retirer_cles_restees(), 1)
        self.assertFalse(self.base.cles_en_attente)
        self.assertEqual(self.docker.valeurs(-2), {'ON_ERROR_STOP': '1', 'garder': 'hakos-%-a1b2c3'})

    def test_demandes_hors_format(self):
        for compte, permissions, nom in (('pas-un-identifiant', ['asset.upload'], 'import'),
                                         (ID_RESPONSABLE, [], 'import'),
                                         (ID_RESPONSABLE, ['asset.upload; DROP'], 'import'),
                                         (ID_RESPONSABLE, ['asset.upload'], 'Import de Léa')):
            with self.subTest(compte=compte, permissions=permissions, nom=nom):
                with self.assertRaises(ValueError), self.base.cle(compte, permissions, nom):
                    pass
        self.assertEqual(self.docker.lancements, [])


class LeContexte(unittest.TestCase):
    def test_sans_session(self):
        with tempfile.TemporaryDirectory() as dossier:
            racine = Path(dossier)
            chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
            self.assertEqual(chemins.immich, racine / 'box' / 'immich')
            self.assertEqual(chemins.gestion, racine / 'etat' / 'gestion')
            docker = DockerEssai()
            horloge = HorlogeMur()
            ctx = Contexte(base=BaseImmich(docker, print), docker=docker, nextcloud=None, reglages=None,
                           historique=None, travaux=None, disques=None, chemins=chemins, horloge=horloge,
                           journal=print)
            self.assertIsNone(ctx.immich)
            self.assertIsNone(ctx.responsable)
            self.assertIs(ctx.premier_tour, False)
            self.assertEqual(ctx.maintenant(), horloge.heure)
            self.assertEqual(ctx.immich_sql('SELECT email FROM "user";'), [['lea@hako.local']])
            self.assertTrue(docker.lancements[-1][1].startswith('SET default_transaction_read_only = on;\n'))


if __name__ == '__main__':
    unittest.main()
