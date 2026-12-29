"""Ranger les photos d'une carte ou d'une clé (modules/photos_import.py).

Le disque est un dossier provisoire (carte d'appareil photo reconstituée, non relevée) ; ctx.disques
est DisquesPhotos (test_envoi_photos.py) : monter() rend ce dossier. Un dossier ordinaire n'est pas un
point de montage : sans monte= donné, le module refuse donc de lire, ce que vérifient les essais qui
passent par agir(). Immich est le ServeurImmich de test_envoi_photos.py.
"""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from test_envoi_photos import (ID_LEA, ID_MARC, DockerSql, FilEssai, ServeurImmich, SessionEssai, carte_sd,
                               contexte_essai, disque_essai, ecrire)

import photos_export
import photos_import
from contexte import Refus
from disques import DEBRANCHE, EJECTE, FERMETURE, OCCUPE, OUVERTURE, ErreurDisque
from travaux import PHRASE_RATE, Interruption

PAS_FERME = photos_import.pas_ferme('la carte')

ID_LEA2 = '7c6b5a49-3e2d-4f1a-9b8c-0d1e2f3a4b5c'   # une deuxième Léa


def toujours(_):
    return True


class TextesEtFormes(unittest.TestCase):
    def test_disques_de_secours_sous_toutes_les_formes(self):
        lire = photos_import.cles_secours
        self.assertEqual(lire(None), set())
        self.assertEqual(lire(['a', {'cle': 'b'}, {'uuid': 'c', 'nom': 'Disque'}, 7]), {'a', 'b', 'c'})
        self.assertEqual(lire({'d': {'date': '2026-12-28'}, 'e': {'cle': 'f'}}), {'d', 'e', 'f'})

    def test_compte(self):
        self.assertEqual(photos_import.texte_compte(312, 14), '312 photos et 14 vidéos')
        self.assertEqual(photos_import.texte_compte(1, 0), '1 photo')
        self.assertEqual(photos_import.texte_compte(0, 14), '14 vidéos')
        self.assertEqual(photos_import.texte_compte(12431, 1), '12\u202f431 photos et 1 vidéo')

    def test_identifiant_de_carte_stable_et_court(self):
        ident = photos_import.ident_carte('USB-0123456789')
        self.assertRegex(ident, r'^[0-9a-f]{12}$')
        self.assertEqual(ident, photos_import.ident_carte('USB-0123456789'))
        self.assertNotEqual(ident, photos_import.ident_carte('USB-0123456788'))

    def test_phrases_de_fin(self):
        fin = photos_import.phrase_fin
        self.assertEqual(fin({'envoyees': 298, 'deja_la': 14, 'refusees': 0, 'illisibles': 0}, 'Léa',
                             'la carte', 'oui'),
                         '298 photos rangées chez Léa, 14 étaient déjà là. Vous pouvez retirer la carte.')
        self.assertEqual(fin({'envoyees': 0, 'deja_la': 3, 'refusees': 0, 'illisibles': 0}, 'Léa',
                             'la carte', 'oui'),
                         'Toutes ces photos étaient déjà chez Léa. Vous pouvez retirer la carte.')
        texte = fin({'envoyees': 1, 'deja_la': 0, 'refusees': 1, 'illisibles': 1}, 'Léa', 'le disque', 'non')
        self.assertTrue(texte.startswith('1 photo rangée chez Léa. 2 fichiers n’ont pas pu être rangés'),
                        texte)
        self.assertIn('Ne le débranchez pas encore.', texte)
        # Le bouton nommé est celui de la carte, comme pour les photos copiées sur une clé.
        self.assertTrue(texte.endswith('appuyez sur «\u00a0Débrancher le disque\u00a0».'), texte)
        # Disque arraché (consigne None) : rien n'est dit sur le débranchement.
        texte = fin({'envoyees': 1, 'deja_la': 0, 'refusees': 0, 'illisibles': 0}, 'Léa', 'la carte', None)
        self.assertEqual(texte, '1 photo rangée chez Léa.')


class Lecture(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.ctx = contexte_essai(self.dossier.name)
        self.disque = disque_essai()
        self.ctx.disques.branches = [self.disque]
        self.carte = carte_sd(Path(self.dossier.name) / 'carte')
        self.ctx.disques.points[self.disque.cle] = self.carte

    def test_carte_d_appareil_photo(self):
        etats = iter([False, True, True])  # pas ouvert avant ; ouvert après monter() et après le compte
        vue = photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=lambda _: next(etats))
        self.assertEqual(vue.pop('fichiers')['documents'], 1)           # notes.txt ; pas la vignette .THM
        self.assertEqual(vue, {'etat': 'lue', 'photos': 2, 'videos': 1, 'carte': True, 'libre': 10 ** 12})
        self.assertEqual(self.ctx.disques.montes, [('cle-carte', False)])
        self.assertEqual(self.ctx.disques.fermes, ['cle-carte'])

    def test_deja_ouvert_reste_ouvert(self):
        photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=toujours)
        self.assertEqual(self.ctx.disques.fermes, [])

    def test_point_pas_ouvert(self):
        with self.assertRaises(ErreurDisque) as erreur:
            photos_import.lire_disque(self.ctx, self.disque, lambda: False)
        self.assertEqual(erreur.exception.message, OUVERTURE)

    def test_disque_de_secours_par_sa_marque(self):
        ecrire(self.carte / 'HAKO' / '.hako' / 'disque.json', b'{}')
        vue = photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=toujours)
        self.assertEqual(vue['etat'], 'secours')

    def test_marque_derriere_un_lien_pas_suivie(self):
        ailleurs = Path(self.dossier.name) / 'ailleurs'
        ecrire(ailleurs / '.hako' / 'disque.json', b'{}')
        os.symlink(ailleurs, self.carte / 'HAKO')
        vue = photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=toujours)
        self.assertEqual(vue['etat'], 'lue')

    def test_disque_referme_pendant_le_compte(self):
        # Un autre fil (la copie qui regardait ce disque) l'a refermé : le compte ne vaut rien.
        etats = iter([True, True, False])
        with self.assertRaises(photos_import._Referme):
            photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=lambda _: next(etats))

    def test_compte_trop_long(self):
        heures = iter(range(100))
        vue = photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=toujours,
                                        horloge=lambda: next(heures), duree=0)
        self.assertEqual((vue['etat'], vue['photos']), ('beaucoup', 0))

    def test_arret_demande(self):
        with self.assertRaises(Interruption):
            photos_import.lire_disque(self.ctx, self.disque, lambda: True, monte=toujours)


class Branchement(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.fil = FilEssai()
        self.ctx = contexte_essai(self.dossier.name, fil=self.fil)
        self.disque = disque_essai()
        self.ctx.disques.branches = [self.disque]
        self.ctx.disques.points[self.disque.cle] = carte_sd(Path(self.dossier.name) / 'carte')

    def test_lecture_lancee_par_un_travail(self):
        photos_import.disque_branche(self.ctx, self.disque)
        self.assertEqual(photos_import.lecture(self.disque)['etat'], 'en_cours')
        self.assertEqual(self.ctx.travaux.en_cours()['sorte'], 'lecture_disque')
        self.fil.finir()
        # Un dossier ordinaire n'est pas un disque ouvert : rien n'est lu, le disque n'est pas proposé.
        self.assertEqual(photos_import.lecture(self.disque)['etat'], 'illisible')
        self.assertEqual(photos_import.disques_libres(self.ctx), [])
        self.assertIn('photos d’un disque : lecture impossible (lecture : point pas ouvert)',
                      self.ctx.lignes_journal)

    def test_un_autre_travail_d_abord(self):
        self.ctx.travaux.lancer('copie', 'Copie de secours', lambda avancement, arret: {})
        photos_import.disque_branche(self.ctx, self.disque)
        self.assertEqual(photos_import.lecture(self.disque)['etat'], 'a_lire')
        photos_import.veille(self.ctx, self.ctx.maintenant())
        self.assertEqual(photos_import.lecture(self.disque)['etat'], 'a_lire')
        self.fil.finir()
        photos_import.veille(self.ctx, self.ctx.maintenant())
        self.assertEqual(photos_import.lecture(self.disque)['etat'], 'en_cours')

    def test_disque_de_secours_connu(self):
        self.ctx.reglages.ecrire('copie.disques', [{'cle': 'cle-carte', 'date': '2026-12-28'}])
        photos_import.disque_branche(self.ctx, self.disque)
        self.assertIsNone(self.ctx.travaux.en_cours())
        self.assertEqual(photos_import.disques_libres(self.ctx), [])

    def test_disque_illisible_ignore(self):
        disque = disque_essai(cle='autre')
        disque.principale = None
        photos_import.disque_branche(self.ctx, disque)
        self.assertIsNone(photos_import.lecture(disque))
        self.assertIsNone(self.ctx.travaux.en_cours())

    def test_disque_parti_oublie(self):
        photos_import._noter(self.disque.cle, etat='lue', photos=3, videos=0)
        self.ctx.disques.branches = []
        photos_import.veille(self.ctx, self.ctx.maintenant())
        self.assertIsNone(photos_import.lecture(self.disque))


class CartesEtActions(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.session = SessionEssai()
        self.ctx = contexte_essai(self.dossier.name, session=self.session)
        self.disque = disque_essai()
        self.ctx.disques.branches = [self.disque]
        self.carte = carte_sd(Path(self.dossier.name) / 'carte')
        self.ctx.disques.points[self.disque.cle] = self.carte
        photos_import._noter(self.disque.cle, etat='lue', photos=2, videos=1, carte=True, libre=10 ** 9)
        self.ident = f'photos_import-{photos_import.ident_carte(self.disque.cle)}'

    def test_carte_et_choix_de_la_personne(self):
        cartes = photos_import.cartes(self.ctx)
        self.assertEqual(len(cartes), 1)
        carte = cartes[0]
        self.assertEqual((carte['id'], carte['rubrique'], carte['titre']),
                         (self.ident, 'photos', 'Vous venez de brancher une carte mémoire.'))
        self.assertTrue(carte['texte'].startswith('2 photos et 1 vidéo. La HAKO les range'), carte['texte'])
        self.assertIn('La carte n’est pas modifiée.', carte['texte'])
        self.assertEqual([a['id'] for a in carte['actions']], ['ranger', 'rien', 'debrancher'])
        self.assertEqual(carte['actions'][0]['champs'][0]['options'],
                         [{'valeur': ID_LEA, 'libelle': 'Léa'}, {'valeur': ID_MARC, 'libelle': 'Marc'}])

    def test_deux_personnes_du_meme_prenom_se_distinguent(self):
        # Deux « Léa » : sans l'identifiant, le choix « Chez qui » ne dirait pas laquelle.
        self.session.immich.utilisateurs.append(
            {'id': ID_LEA2, 'email': 'lea2@hako.local', 'name': 'Léa', 'isAdmin': False,
             'createdAt': '2026-12-20T10:10:00.000Z'})
        carte = photos_import.cartes(self.ctx)[0]
        self.assertEqual(carte['actions'][0]['champs'][0]['options'],
                         [{'valeur': ID_LEA, 'libelle': 'Léa (lea)'}, {'valeur': ID_MARC, 'libelle': 'Marc'},
                          {'valeur': ID_LEA2, 'libelle': 'Léa (lea2)'}])

    def test_lecture_en_attente_d_un_autre_travail(self):
        photos_import._noter(self.disque.cle, etat='a_lire')
        fil = FilEssai()
        ctx = contexte_essai(self.dossier.name, session=self.session, disques=self.ctx.disques, fil=fil)
        ctx.travaux.lancer('copie', 'Copie de secours', lambda avancement, arret: {})
        carte = photos_import.cartes(ctx)[0]
        self.assertEqual(carte['texte'], photos_import.MESSAGE_ATTENTE)
        self.assertEqual(carte['actions'], [])

    def test_sans_session_rien(self):
        self.assertEqual(photos_import.cartes(contexte_essai(self.dossier.name)), [])

    def test_liste_des_personnes_illisible(self):
        self.session.immich.panne = True
        carte = photos_import.cartes(self.ctx)[0]
        self.assertEqual([a['id'] for a in carte['actions']], ['rien', 'debrancher'])
        self.assertIn('La liste des personnes ne se lit pas', carte['texte'])

    def test_a_faire_sans_prenom(self):
        a_faire = photos_import.a_faire(self.ctx)
        self.assertEqual(a_faire, [{
            'id': self.ident, 'niveau': 'attente', 'titre': 'Vous venez de brancher une carte mémoire.',
            'texte': '2 photos et 1 vidéo. Ouvrez «\u00a0Gérer ma HAKO\u00a0» pour les ranger.',
            'lien': '/gerer/#photos'}])

    def test_rien_pour_l_instant(self):
        reponse = photos_import.agir(self.ctx, self.ident, 'rien', None, {})
        self.assertEqual(reponse['message'], 'D’accord. Vous pouvez débrancher le disque quand vous voulez.')
        self.assertEqual(photos_import.cartes(self.ctx), [])
        self.assertEqual(photos_import.a_faire(self.ctx), [])

    def test_debrancher(self):
        reponse = photos_import.agir(self.ctx, self.ident, 'debrancher', None, {})
        self.assertEqual(reponse, {'message': EJECTE})
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])

    def test_debrancher_oublie_la_consigne_des_photos(self):
        # Une carte pas fermée (rangement, ou copie de photos) puis « Débrancher la carte » réussi : la
        # page ne dit plus « Ne débranchez pas encore ».
        for sorte in photos_import.SORTES_DISQUE:
            self.ctx.travaux.lancer(sorte, 'Photos', lambda avancement, arret: {'debrancher': 'non'})
        self.assertEqual(photos_import.SORTES_DISQUE[:2], ('import', photos_export.SORTE))
        # Un autre disque de photos branché la garde ; un disque de secours ne compte pas.
        autre = disque_essai(cle='cle-autre')
        self.ctx.disques.branches.append(autre)
        photos_import.agir(self.ctx, self.ident, 'debrancher', None, {})
        self.assertEqual(self.ctx.travaux.dernier('import')['debrancher'], 'non')
        self.ctx.reglages.ecrire(photos_import.CLE_SECOURS, [{'cle': 'cle-autre'}])
        self.assertTrue(photos_import.est_secours(self.ctx, autre))
        photos_import.agir(self.ctx, self.ident, 'debrancher', None, {})
        for sorte in photos_import.SORTES_DISQUE:
            self.assertIsNone(self.ctx.travaux.dernier(sorte)['debrancher'], sorte)

    def test_veille_oublie_la_consigne_d_un_disque_parti(self):
        self.ctx.travaux.lancer('import', 'Photos', lambda avancement, arret: {'debrancher': 'non'})
        photos_import.veille(self.ctx, None)
        self.assertEqual(self.ctx.travaux.dernier('import')['debrancher'], 'non')
        self.ctx.disques.branches = []
        photos_import.veille(self.ctx, None)
        self.assertIsNone(self.ctx.travaux.dernier('import')['debrancher'])

    def test_debrancher_pendant_un_travail(self):
        fil = FilEssai()
        ctx = contexte_essai(self.dossier.name, session=self.session, disques=self.ctx.disques, fil=fil)
        ctx.travaux.lancer('copie', 'Copie de secours', lambda avancement, arret: {})
        with self.assertRaises(Refus) as refus:
            photos_import.agir(ctx, self.ident, 'debrancher', None, {})
        self.assertEqual(refus.exception.message, OCCUPE)
        self.assertEqual(self.ctx.disques.ejectes, [])

    def test_disque_debranche_entre_temps(self):
        self.ctx.disques.branches = []
        with self.assertRaises(Refus) as refus:
            photos_import.agir(self.ctx, self.ident, 'rien', None, {})
        self.assertEqual(refus.exception.message, DEBRANCHE)

    def test_personne_inconnue(self):
        for qui in ('lea', '00000000-0000-4000-8000-000000000000'):
            with self.subTest(qui=qui), self.assertRaises(Refus) as refus:
                photos_import.agir(self.ctx, self.ident, 'ranger', None, {'qui': qui})
            self.assertEqual(refus.exception.code, 'perime')

    def test_ranger_refuse_un_disque_pas_ouvert(self):
        reponse = photos_import.agir(self.ctx, self.ident, 'ranger', None, {'qui': ID_MARC})
        self.assertEqual(reponse['message'], 'Le rangement commence. Vous pouvez fermer cette page\u00a0: il '
                                             'continue.')
        dernier = self.ctx.travaux.dernier('import')
        self.assertEqual(dernier['resultat'], 'rate')
        self.assertEqual(dernier['phrase'], OUVERTURE)
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])
        self.assertEqual(self.ctx.docker.cles(), (0, 0))
        for ligne in self.ctx.lignes_journal:
            self.assertNotIn('Marc', ligne)


class Rangement(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.serveur = ServeurImmich()
        self.addCleanup(self.serveur.arreter)
        self.docker = DockerSql()
        self.ctx = contexte_essai(self.dossier.name, self.docker)
        self.disque = disque_essai()
        self.ctx.disques.branches = [self.disque]
        self.carte = carte_sd(Path(self.dossier.name) / 'carte')
        self.ctx.disques.points[self.disque.cle] = self.carte
        self.avancements = []

    def ranger(self, arret=lambda: False):
        return photos_import.ranger(self.ctx, self.disque, ID_MARC, 'Marc', 'la carte',
                                    lambda **v: self.avancements.append(v), arret, monte=toujours,
                                    base=self.serveur.base)

    def test_ranger_puis_ranger_encore(self):
        avant = {p: p.stat().st_mtime_ns for p in self.carte.rglob('*') if p.is_file()}
        fin = self.ranger()
        self.assertEqual(fin['phrase'], '3 photos rangées chez Marc. Vous pouvez retirer la carte.')
        self.assertEqual(fin['debrancher'], 'oui')
        self.assertEqual(fin['nombres'], {'envoyees': 3, 'deja_la': 0, 'refusees': 0, 'illisibles': 0})
        self.assertEqual(self.ctx.disques.montes, [('cle-carte', False)])
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])
        self.assertEqual(self.ranger()['phrase'], 'Toutes ces photos étaient déjà chez Marc. Vous pouvez '
                                                  'retirer la carte.')
        # Rien n'a bougé sur la carte.
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.carte.rglob('*') if p.is_file()}, avant)
        historique = Path(self.dossier.name, 'journal.json').read_text()
        self.assertIn('photos rangées depuis un disque', historique)
        self.assertNotIn('Marc', historique)

    def test_export_du_meme_disque_laisse_au_demenageur(self):
        # La carte porte aussi un Takeout décompressé et un dossier d'Apple : le rangement ordinaire
        # ne prend que les 3 photos du DCIM, sans les dates ni la corbeille de l'export.
        ecrire(self.carte / 'Takeout' / 'Google Photos' / 'Corbeille' / 'jetee.jpg', b'jetee')
        ecrire(self.carte / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'g.jpg', b'g')
        ecrire(self.carte / 'Apple' / 'Photos' / 'Photo Details.csv', b'imgName,deleted\na.jpg,no\n')
        ecrire(self.carte / 'Apple' / 'Photos' / 'a.jpg', b'a')
        fin = self.ranger()
        self.assertEqual(fin['nombres']['envoyees'], 3)

    def test_aucune_photo(self):
        vide = Path(self.dossier.name) / 'vide'
        ecrire(vide / 'notes.txt')
        self.ctx.disques.points[self.disque.cle] = vide
        fin = self.ranger()
        self.assertEqual(fin['phrase'], 'La HAKO n’a trouvé aucune photo sur ce disque. Vous pouvez '
                                        'retirer la carte.')
        self.assertEqual(self.docker.cles(), (0, 0))

    def test_disque_de_secours_jamais_lu(self):
        ecrire(self.carte / 'HAKO' / '.hako' / 'disque.json', b'{}')
        with self.assertRaises(Refus) as refus:
            self.ranger()
        self.assertEqual(refus.exception.code, 'secours')
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])
        self.assertEqual(self.serveur.recus, [])

    def test_disque_qui_ne_s_ouvre_plus(self):
        self.ctx.disques.panne_ouverture = ErreurDisque(DEBRANCHE, 'ouverture : disque absent')
        with self.assertRaises(Refus) as refus:
            self.ranger()
        self.assertEqual(refus.exception.message, DEBRANCHE)

    def test_arret_puis_ejection(self):
        with self.assertRaises(Interruption) as arret:
            self.ranger(arret=lambda: True)
        self.assertTrue(str(arret.exception).endswith('Vous pouvez retirer la carte.'), str(arret.exception))
        self.assertEqual(arret.exception.debrancher, 'oui')
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])

    def test_carte_pas_fermee_la_consigne_dit_de_ne_pas_la_retirer(self):
        self.ctx.disques.panne_ejection = FERMETURE
        fin = self.ranger()
        self.assertTrue(fin['phrase'].endswith(PAS_FERME), fin['phrase'])
        self.assertEqual(fin['debrancher'], 'non')

    def test_arret_ou_refus_carte_pas_fermee_la_consigne_le_dit(self):
        # Avant : rien n'était dit (consigne None) ; la carte, encore branchée, n'est pas fermée.
        self.ctx.disques.panne_ejection = FERMETURE
        with self.assertRaises(Interruption) as arret:
            self.ranger(arret=lambda: True)
        self.assertTrue(str(arret.exception).endswith(PAS_FERME), str(arret.exception))
        self.assertEqual(arret.exception.debrancher, 'non')
        self.docker.reponses.append(('INSERT INTO api_key', []))     # la clé n'est pas écrite
        with self.assertRaises(Refus) as refus:
            self.ranger()
        self.assertEqual(refus.exception.message, photos_import.MESSAGE_SANS_CLE + PAS_FERME)
        self.assertEqual(refus.exception.debrancher, 'non')
        with self.assertRaises(Refus) as refus:
            photos_import.ranger(self.ctx, self.disque, ID_MARC, 'Marc', 'la carte', lambda **v: None,
                                 lambda: False, monte=lambda _: False, base=self.serveur.base)
        # OUVERTURE dit « Débranchez-le, attendez 10 secondes » : retiré, il contredirait la suite.
        self.assertEqual((refus.exception.message, refus.exception.debrancher),
                         ('La HAKO n’a pas pu ouvrir ce disque.' + PAS_FERME, 'non'))
        self.assertTrue(OUVERTURE.startswith('La HAKO n’a pas pu ouvrir ce disque. Débranchez-le,'))
        # Plus dans la liste des disques : partie, rien à attendre.
        self.ctx.disques.branches = []
        with self.assertRaises(Interruption) as arret:
            self.ranger(arret=lambda: True)
        self.assertNotIn('Ne le débranchez pas encore', str(arret.exception))
        self.assertIsNone(arret.exception.debrancher)

    def test_montages_illisibles_la_carte_ne_passe_pas_pour_partie(self):
        # liste() rend [] quand les montages ne se lisent pas, la même cause qui fait rater la fermeture.
        self.ctx.disques.panne_ejection = FERMETURE
        self.ctx.disques.illisible = True
        with self.assertRaises(Interruption) as arret:
            self.ranger(arret=lambda: True)
        self.assertEqual(arret.exception.debrancher, 'non')
        self.assertTrue(str(arret.exception).endswith(PAS_FERME), str(arret.exception))
        # La veille ne l'oublie pas tant qu'on ne sait pas ce qui est branché.
        self.ctx.travaux.lancer('import', 'Photos', lambda avancement, arret: {'debrancher': 'non'})
        self.ctx.travaux.attendre(5)
        photos_import.veille(self.ctx, datetime(2026, 12, 28, 12, tzinfo=timezone.utc))
        self.assertEqual(self.ctx.travaux.dernier('import')['debrancher'], 'non')
        self.ctx.disques.illisible = False
        self.ctx.disques.branches = []
        photos_import.veille(self.ctx, datetime(2026, 12, 28, 12, tzinfo=timezone.utc))
        self.assertIsNone(self.ctx.travaux.dernier('import')['debrancher'])

    def test_erreur_inattendue_carte_pas_fermee_la_consigne_le_dit(self):
        self.ctx.disques.panne_ejection = FERMETURE
        panne = ValueError('IMG_Léa')
        with mock.patch.object(photos_import.envoi_photos, 'lister_medias', side_effect=panne), \
                self.assertRaises(Refus) as refus:
            self.ranger()
        self.assertEqual((refus.exception.message, refus.exception.debrancher),
                         (PHRASE_RATE + PAS_FERME, 'non'))
        # Carte partie : l'erreur telle quelle.
        self.ctx.disques.branches = []
        with mock.patch.object(photos_import.envoi_photos, 'lister_medias', side_effect=ValueError('x')), \
                self.assertRaises(ValueError):
            self.ranger()

    def test_carte_arrachee_pendant_le_rangement(self):
        vus = []

        def monte(_):
            vus.append(True)
            return len(vus) <= 2       # ouverte au début et pour le premier fichier, puis plus rien

        with self.assertRaises(Interruption) as arret:
            photos_import.ranger(self.ctx, self.disque, ID_MARC, 'Marc', 'la carte', lambda **v: None,
                                 lambda: False, monte=monte, base=self.serveur.base)
        texte = str(arret.exception)
        self.assertTrue(texte.startswith('La HAKO ne lit plus la carte. Le rangement s’est arrêté'), texte)
        self.assertIn('1 photo rangée sur 3', texte)
        self.assertEqual(len(self.serveur.recus), 1)
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])
        self.assertEqual(self.docker.cles(), (1, 1))

    def test_base_des_photos_arretee(self):
        self.docker.reponses.append(('INSERT INTO api_key', []))     # la clé n'est pas écrite
        with self.assertRaises(Refus) as refus:
            self.ranger()
        self.assertEqual(refus.exception.message, photos_import.MESSAGE_SANS_CLE + ' Vous pouvez retirer '
                                                                                  'la carte.')
        self.assertEqual(refus.exception.debrancher, 'oui')
        self.assertEqual(self.serveur.recus, [])
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])

    def test_immich_ne_repond_plus(self):
        self.serveur.arreter()
        with self.assertRaises(Refus) as refus:
            self.ranger()
        self.assertIn('L’application des photos ne répond plus.', refus.exception.message)
        self.assertTrue(refus.exception.message.endswith('Vous pouvez retirer la carte.'))
        self.assertEqual(self.docker.cles(), (1, 1))


if __name__ == '__main__':
    unittest.main()
