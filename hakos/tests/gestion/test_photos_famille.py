"""Essais du module photos_famille (album « La famille », PH2) et petits outils communs aux essais des photos.

Les outils (ImmichPhotos, DockerPhotos, AppelCle, contexte) servent aussi à test_photos_invites et
test_photos_cadre. Aucun faux objet de bibliothèque : chaque objet est donné au Contexte à la place
d'Immich, de docker ou d'envoi_photos.appel_cle, et note ce qu'on lui demande. Les réponses d'Immich
sont reconstituées d'après la spécification et le code d'Immich v4.0.1 (docs/chantier/preparation/
api-immich.md, parties 3, 4 et 11), non relevées ; celles de psql d'après le format « -A -t -0 -F <US> »
(contexte.lire_lignes), reconstituées, non relevées.
"""

import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

import commun
from commun import ID_CLE, ID_RESPONSABLE, PRENOM

import photos_famille
from contexte import BaseImmich, Chemins, Contexte, Refus
from reglages import Historique, Reglages
from session import ImmichSession, Session

ID_ALBUM = '3f2a9c1e-5b7d-4e8f-9a0b-1c2d3e4f5a6b'
ID_LUC = '9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d'
ID_NINA = '1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e'
ID_RETIRE = '5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b'
ID_AUTRE_RESPONSABLE = '2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e6f'


class ImmichPhotos:
    """Comme comptes.Immich.appel : réponse préparée par (méthode, chemin) ; 404 sinon."""

    def __init__(self):
        self.reponses = {}
        self.appels = []

    def appel(self, methode, chemin, corps=None, jeton=None, delai=60):
        self.appels.append((methode, chemin, corps))
        return self.reponses.get((methode, chemin), (404, {'message': 'Not Found', 'statusCode': 404}))

    def faits(self, methode):
        return [(chemin, corps) for m, chemin, corps in self.appels if m == methode]


class DockerPhotos:
    """Comme comptes.Docker pour psql : lignes rendues selon la requête (sql : requête → lignes)."""

    def __init__(self):
        self.sql = {}
        self.lancements = []
        self.code = 0

    def conteneur(self, projet, service):
        return 'base-immich'

    def lancer(self, *arguments, env=None, entree=None, delai=180):
        texte = entree or ''
        self.lancements.append((arguments, texte))
        sortie = ''
        if 'INSERT INTO api_key' in texte or 'DELETE FROM api_key' in texte:
            sortie = f'{ID_CLE}\0'
        else:
            for requete, lignes in self.sql.items():
                if requete in texte:
                    sortie = ''.join('\x1f'.join(ligne) + '\0' for ligne in lignes)
                    break
        return subprocess.CompletedProcess(arguments, self.code, sortie, '')

    def cles(self):
        """Valeurs « -v » des créations de clé d'API (nom, permissions, compte)."""
        cles = []
        for arguments, texte in self.lancements:
            if 'INSERT INTO api_key' in texte:
                cles.append(dict(arguments[i + 1].split('=', 1)
                                 for i, a in enumerate(arguments) if a == '-v'))
        return cles

    def retraits(self):
        return sum('DELETE FROM api_key' in texte for _, texte in self.lancements)


class AppelCle:
    """Comme envoi_photos.appel_cle(cle, methode, chemin, corps) : note l'appel, rend la réponse préparée."""

    def __init__(self, code=200, donnees=None):
        self.code = code
        self.donnees = donnees
        self.appels = []

    def __call__(self, cle, methode, chemin, corps=None):
        self.appels.append((cle, methode, chemin, corps))
        return self.code, self.donnees


def contexte(dossier, immich=None, docker=None, session=True, premier_tour=False,
             responsable=ID_RESPONSABLE):
    """Un vrai Contexte sur les fichiers d'un dossier provisoire ; rend ctx, journal, historique, horloge."""
    dossier = Path(dossier)
    chemins = Chemins.depuis(dossier / 'box', dossier / 'etat', dossier / 'disques')
    chemins.gestion.mkdir(parents=True)
    horloge = commun.HorlogeMur()
    journal = []
    historique = Historique(chemins.gestion / 'journal.json', horloge)
    docker = docker or DockerPhotos()
    sess = None
    if session:
        sess = Session(empreinte=b'', immich=ImmichSession(immich or ImmichPhotos(), 'jeton', responsable),
                       id_compte=responsable, prenom=PRENOM, debut=0.0)
    ctx = Contexte(base=BaseImmich(docker, journal.append), docker=docker, nextcloud=None,
                   reglages=Reglages(chemins.gestion / 'reglages.json'), historique=historique, travaux=None,
                   disques=None, chemins=chemins, horloge=horloge, journal=journal.append, session=sess,
                   premier_tour=premier_tour)
    return ctx, journal, historique, horloge


def sans_donnee_personnelle(cas, journal, *interdits):
    """Le journal n'a ni prénom, ni identifiant, ni nom, ni clé."""
    texte = '\n'.join(journal)
    for interdit in (PRENOM, ID_RESPONSABLE, *interdits):
        cas.assertNotIn(interdit, texte)


UTILISATEURS = [  # GET /api/admin/users (UserAdminResponseDto), reconstituée, non relevée
    {'id': ID_RESPONSABLE, 'email': 'lea@hako.local', 'name': PRENOM, 'isAdmin': True, 'deletedAt': None},
    {'id': ID_LUC, 'email': 'luc@hako.local', 'name': 'Luc', 'isAdmin': False, 'deletedAt': None},
    {'id': ID_RETIRE, 'email': 'tom@hako.local', 'name': 'Tom', 'isAdmin': False,
     'deletedAt': '2026-12-27T10:00:00.000Z'},
]


class Base(unittest.TestCase):
    def setUp(self):
        photos_famille._DERNIERE['veille'] = None
        self._dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self._dossier.cleanup)
        self.immich = ImmichPhotos()
        self.docker = DockerPhotos()

    def ctx(self, **options):
        ctx, self.journal, self.historique, self.horloge = contexte(self._dossier.name, self.immich,
                                                                     self.docker, **options)
        return ctx

    def mots(self):
        return [ligne['mot'] for ligne in reversed(self.historique.dernieres(100))]


class FonctionsPures(unittest.TestCase):
    def test_lit_l_etat_de_l_album(self):
        self.assertEqual(photos_famille.lire_etat([['12', '2']]), (12, 2))
        self.assertIsNone(photos_famille.lire_etat([]))
        self.assertIsNone(photos_famille.lire_etat([['douze', '2']]))

    def test_garde_seulement_les_identifiants_valables(self):
        self.assertEqual(photos_famille.lire_ids([[ID_LUC], ['pas-un-id'], [], [ID_NINA]]), [ID_LUC, ID_NINA])

    def test_relit_l_album_garde(self):
        self.assertEqual(photos_famille.lire_album({'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'x': 1}),
                         {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.assertIsNone(photos_famille.lire_album({'id': 'abime'}))
        self.assertIsNone(photos_famille.lire_album(None))


class Partager(Base):
    def test_cree_l_album_avec_les_autres_personnes_en_editeur(self):
        self.immich.reponses[('GET', '/api/admin/users')] = (200, UTILISATEURS)
        self.immich.reponses[('POST', '/api/albums')] = (201, {'id': ID_ALBUM, 'albumName': 'La famille'})
        ctx = self.ctx()
        reponse = photos_famille.choisir(ctx, 'photos_famille', 'album', True)
        (chemin, corps), = self.immich.faits('POST')
        self.assertEqual(corps['albumName'], 'La famille')
        self.assertEqual(corps['albumUsers'], [{'userId': ID_LUC, 'role': 'editor'}])
        self.assertIn('partagé avec 1\u00a0personne', reponse['message'])
        self.assertTrue(photos_famille.actif(ctx))
        self.assertEqual(photos_famille.album(ctx), {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.assertEqual(self.mots(), ['album de la famille partagé'])
        sans_donnee_personnelle(self, self.journal, ID_ALBUM, ID_LUC)

    def test_un_refus_d_immich_ne_change_rien(self):
        self.immich.reponses[('GET', '/api/admin/users')] = (200, UTILISATEURS)
        self.immich.reponses[('POST', '/api/albums')] = (500, None)
        ctx = self.ctx()
        with self.assertRaises(Refus) as refus:
            photos_famille.choisir(ctx, 'photos_famille', 'album', True)
        self.assertEqual(refus.exception.message, photos_famille.MESSAGE_RATE)
        self.assertFalse(photos_famille.actif(ctx))
        self.assertIsNone(photos_famille.album(ctx))
        self.assertEqual(self.mots(), [])

    def test_reprend_l_album_qui_existe_encore(self):
        ctx = self.ctx()
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_ALBUM] = [['4', '1']]
        self.docker.sql[photos_famille.SQL_MANQUANTS] = [[ID_NINA]]
        self.immich.reponses[('PUT', f'/api/albums/{ID_ALBUM}/users')] = (200, {'id': ID_ALBUM})
        photos_famille.choisir(ctx, 'photos_famille', 'album', True)
        self.assertEqual(self.immich.faits('POST'), [])
        (chemin, corps), = self.immich.faits('PUT')
        self.assertEqual(corps, {'albumUsers': [{'userId': ID_NINA, 'role': 'editor'}]})
        self.assertTrue(photos_famille.actif(ctx))

    def test_carte_dit_avec_combien_de_personnes(self):
        ctx = self.ctx()
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_ALBUM] = [['1204', '3']]
        carte, = photos_famille.cartes(ctx)
        self.assertEqual(carte['rubrique'], 'photos')
        self.assertEqual(carte['etat'], {'niveau': 'ok', 'phrase': 'Partagé avec 3\u00a0personnes.'})
        self.assertEqual(carte['lignes'][0]['valeur'], '1\u202f204')
        self.assertTrue(carte['choix'][0]['valeur'])

    def test_carte_dit_que_l_album_a_ete_efface(self):
        ctx = self.ctx()
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        carte, = photos_famille.cartes(ctx)
        self.assertEqual(carte['etat']['niveau'], 'attention')

    def test_sans_session_pas_de_carte(self):
        self.assertEqual(photos_famille.cartes(self.ctx(session=False)), [])


class Arreter(Base):
    def test_retire_le_partage_sans_rien_effacer(self):
        ctx = self.ctx()
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_ALBUM] = [['4', '2']]
        self.docker.sql[photos_famille.SQL_MEMBRES] = [[ID_LUC], [ID_NINA]]
        for ident in (ID_LUC, ID_NINA):
            self.immich.reponses[('DELETE', f'/api/albums/{ID_ALBUM}/user/{ident}')] = (204, None)
        reponse = photos_famille.choisir(ctx, 'photos_famille', 'album', False)
        self.assertEqual([c for c, _ in self.immich.faits('DELETE')],
                         [f'/api/albums/{ID_ALBUM}/user/{ID_LUC}', f'/api/albums/{ID_ALBUM}/user/{ID_NINA}'])
        self.assertNotIn(('DELETE', f'/api/albums/{ID_ALBUM}'), [(m, c) for m, c, _ in self.immich.appels])
        self.assertIn('Rien n’est effacé', reponse['message'])
        self.assertFalse(photos_famille.actif(ctx))
        self.assertEqual(photos_famille.album(ctx)['id'], ID_ALBUM)   # l'album est gardé pour plus tard
        self.assertEqual(self.mots(), ['album de la famille plus partagé'])

    def test_agit_avec_la_cle_du_proprietaire_si_ce_n_est_pas_lui(self):
        ctx = self.ctx(responsable=ID_AUTRE_RESPONSABLE)
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_ALBUM] = [['4', '2']]
        self.docker.sql[photos_famille.SQL_MEMBRES] = [[ID_LUC]]
        appel = AppelCle(204)
        photos_famille.choisir(ctx, 'photos_famille', 'album', False, appel=appel)
        self.assertEqual(self.immich.appels, [])
        (_, methode, chemin, _), = appel.appels
        self.assertEqual((methode, chemin), ('DELETE', f'/api/albums/{ID_ALBUM}/user/{ID_LUC}'))
        cle, = self.docker.cles()
        self.assertEqual(cle['compte'], ID_RESPONSABLE)
        self.assertEqual(cle['permissions'], 'albumUser.delete')
        self.assertEqual(self.docker.retraits(), 1)

    def test_un_refus_garde_le_partage(self):
        ctx = self.ctx()
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_ALBUM] = [['4', '2']]
        self.docker.sql[photos_famille.SQL_MEMBRES] = [[ID_LUC]]
        with self.assertRaises(Refus):
            photos_famille.choisir(ctx, 'photos_famille', 'album', False)
        self.assertTrue(photos_famille.actif(ctx))


    def test_album_efface_dans_mes_photos_le_choix_passe_quand_meme_a_non(self):
        # PHRASE_EFFACE demande « Non » puis « Oui » : « Non » ne doit pas buter sur un album disparu.
        ctx = self.ctx()
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_MEMBRES] = [[ID_LUC]]   # lignes restées, album plus là
        reponse = photos_famille.choisir(ctx, 'photos_famille', 'album', False)
        self.assertEqual(self.immich.faits('DELETE'), [])
        self.assertIn('Rien n’est effacé', reponse['message'])
        self.assertFalse(photos_famille.actif(ctx))


class Veille(Base):
    def preparer(self, **options):
        ctx = self.ctx(session=False, **options)
        ctx.reglages.ecrire('photos_famille.actif', True)
        ctx.reglages.ecrire('photos_famille.album', {'id': ID_ALBUM, 'proprietaire': ID_RESPONSABLE})
        self.docker.sql[photos_famille.SQL_MANQUANTS] = [[ID_NINA]]
        return ctx

    def test_met_les_nouvelles_personnes_dans_l_album(self):
        ctx = self.preparer()
        appel = AppelCle(200, {'id': ID_ALBUM})
        photos_famille.veille(ctx, self.horloge(), appel=appel)
        (cle, methode, chemin, corps), = appel.appels
        self.assertEqual((methode, chemin), ('PUT', f'/api/albums/{ID_ALBUM}/users'))
        self.assertEqual(corps, {'albumUsers': [{'userId': ID_NINA, 'role': 'editor'}]})
        self.assertEqual(self.docker.cles()[0]['permissions'], 'albumUser.create')
        self.assertEqual(self.docker.retraits(), 1)
        self.assertEqual(self.mots(), ['personne mise dans l’album de la famille'])
        sans_donnee_personnelle(self, self.journal, ID_NINA, ID_ALBUM, cle)

    def test_regarde_toutes_les_cinq_minutes(self):
        ctx = self.preparer()
        appel = AppelCle(200, {'id': ID_ALBUM})
        photos_famille.veille(ctx, self.horloge(), appel=appel)
        photos_famille.veille(ctx, self.horloge() + timedelta(minutes=2), appel=appel)
        self.assertEqual(len(appel.appels), 1)
        photos_famille.veille(ctx, self.horloge() + timedelta(minutes=6), appel=appel)
        self.assertEqual(len(appel.appels), 2)

    def test_rien_si_le_choix_est_non(self):
        ctx = self.preparer()
        ctx.reglages.ecrire('photos_famille.actif', False)
        appel = AppelCle()
        photos_famille.veille(ctx, self.horloge(), appel=appel)
        self.assertEqual(appel.appels, [])
        self.assertEqual(self.docker.lancements, [])

    def test_un_refus_est_reessaye_plus_tard(self):
        ctx = self.preparer()
        photos_famille.veille(ctx, self.horloge(), appel=AppelCle(400, {'message': 'Not found'}))
        self.assertEqual(self.mots(), [])
        self.assertTrue(any('nouvel essai plus tard' in ligne for ligne in self.journal))
        self.assertEqual(self.docker.retraits(), 1)    # la clé temporaire est retirée quand même


if __name__ == '__main__':
    unittest.main()
