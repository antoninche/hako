"""Copier des photos sur un disque, en dossiers (modules/photos_export.py).

La bibliothèque d'Immich est un dossier provisoire (box/immich/library), le disque USB un autre. Les
lignes de psql sont reconstituées d'après les colonnes d'asset lues dans le code d'Immich v4.0.1
(docs/chantier/preparation/api-immich.md, partie 11), non relevées. Un dossier ordinaire n'est pas un
point de montage : exporter() reçoit monte= ; par agir(), le module refuse d'écrire, ce qui est vérifié.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_envoi_photos import (ID_ALBUM, ID_LEA, ID_MARC, DockerSql, FilEssai, SessionEssai, contexte_essai,
                               disque_essai, ecrire)

import photos_export
import photos_import
from contexte import Refus
from disques import FERMETURE, OUVERTURE, PROTEGE
from moteur_copie import LIMITE_FAT32
from photos_export import Choix
from travaux import PHRASE_RATE, Interruption

ID_LEA2 = '7c6b5a49-3e2d-4f1a-9b8c-0d1e2f3a4b5c'   # une deuxième Léa
NOEL = 1798189200          # 2026-12-25 09:00:00 UTC
ETE = 1752656400           # 2025-07-16 09:00:00 UTC


def toujours(_):
    return True


def ligne(ident, chemin, nom, date=NOEL, annee=2026, empreinte=None):
    """Une ligne de SQL_PERSONNE (id, date, année, empreinte, originalPath, originalFileName)."""
    return [ident, str(date), str(annee), empreinte or ident.replace('-', '')[:40], chemin, nom]


class Lectures(unittest.TestCase):
    def test_chemin_de_l_original(self):
        lire = photos_export.parties_original
        self.assertEqual(lire('/data/library/lea/2026/2026-12-25/IMG_0001.jpg'),
                         ('library', 'lea', '2026', '2026-12-25', 'IMG_0001.jpg'))
        self.assertEqual(lire('/data/upload/7d4c/7d/4c/abc.jpg'), ('upload', '7d4c', '7d', '4c', 'abc.jpg'))
        for mauvais in ('/mnt/externe/IMG.jpg', '/data/../etc/shadow', '/data/library//x.jpg', '/data/',
                        'data/library/x.jpg', None):
            self.assertIsNone(lire(mauvais), mauvais)

    def test_photos_sans_doublon(self):
        photos = photos_export.lire_photos([
            ligne('a1', '/data/library/lea/IMG_1.jpg', 'IMG_1.jpg', empreinte='aa'),
            ligne('a2', '/data/library/marc/IMG_1.jpg', 'IMG_1.jpg', empreinte='aa'),
            ligne('a3', '/data/library/lea/x.jpg', 'nom\x1favec séparateur.jpg', empreinte='bb'),
            ligne('a4', '/etc/passwd', 'passwd', empreinte='cc'),
            ['a5', 'pas un nombre', '2026', 'dd', '/data/x.jpg', 'x.jpg'],
            ['court']])
        self.assertEqual([(p.parties[-1], p.nom) for p in photos],
                         [('IMG_1.jpg', 'IMG_1.jpg'), ('x.jpg', 'nom\x1favec séparateur.jpg')])

    def test_albums_et_annees(self):
        self.assertEqual(photos_export.lire_albums([[ID_ALBUM, '12', 'Noël'], [ID_LEA, '0', 'Vide'],
                                                    ['pas-un-id', '3', 'X'], [ID_MARC, '4', 'a\x1fb']]),
                         [(ID_ALBUM, 'Noël', 12), (ID_MARC, 'a\x1fb', 4)])
        self.assertEqual(photos_export.lire_annees([['2026', '1204'], ['1601', '3'], ['', '2'],
                                                    ['2025', '0']]),
                         [(2026, 1204)])

    def test_choix(self):
        self.assertEqual(photos_export.lire_choix(f'personne-{ID_LEA}'), ('personne', ID_LEA))
        self.assertEqual(photos_export.lire_choix(f'album-{ID_ALBUM}'), ('album', ID_ALBUM))
        self.assertEqual(photos_export.lire_choix('annee-2024'), ('annee', '2024'))
        for mauvais in ('annee-24', 'album-x', f'personne-{ID_LEA}x', '', None):
            self.assertIsNone(photos_export.lire_choix(mauvais), mauvais)

    def test_phrases(self):
        nombres = {'copiees': 1204, 'deja_la': 0, 'trop_grandes': 0, 'illisibles': 0}
        self.assertEqual(photos_export.phrase_fin(nombres, 'la clé', True),
                         '1\u202f204 photos copiées. Vous pouvez débrancher la clé.')
        nombres = {'copiees': 1, 'deja_la': 2, 'trop_grandes': 1, 'illisibles': 1}
        texte = photos_export.phrase_fin(nombres, 'le disque', True)
        self.assertEqual(texte, '1 photo copiée. 2 étaient déjà sur le disque. 1 vidéo est trop grande '
                                'pour ce disque\u00a0: elle n’a pas été copiée. 1 photo ne se lit pas sur '
                                'la HAKO. Si cela revient, écrivez-nous. Vous pouvez débrancher le disque.')
        self.assertEqual(photos_export.mot_disque(disque_essai(taille=64 * 10 ** 9)), 'la clé')
        self.assertEqual(photos_export.mot_disque(disque_essai(taille=2 * 10 ** 12)), 'le disque')


class Copie(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        base = Path(self.dossier.name)
        self.bibliotheque = base / 'box' / 'immich' / 'library'
        self.cible = base / 'cle'
        self.cible.mkdir()
        ecrire(self.bibliotheque / 'library' / 'lea' / '2026' / 'IMG_0001.jpg', b'noel 1')
        ecrire(self.bibliotheque / 'library' / 'lea' / '2026' / 'img_0001+1.jpg', b'noel 2')
        ecrire(self.bibliotheque / 'library' / 'lea' / '2025' / 'été?.jpg', b'ete')
        self.lignes = [ligne('a1', '/data/library/lea/2026/IMG_0001.jpg', 'IMG_0001.jpg'),
                       ligne('a2', '/data/library/lea/2026/img_0001+1.jpg', 'img_0001.JPG'),
                       ligne('a3', '/data/library/lea/2025/été?.jpg', 'été?.jpg', date=ETE, annee=2025)]
        self.docker = DockerSql()
        self.docker.reponses.append(('WHERE a."ownerId" = :\'compte\'', self.lignes))
        self.ctx = contexte_essai(base, self.docker)
        self.disque = disque_essai(taille=64 * 10 ** 9)
        self.ctx.disques.branches = [self.disque]
        self.ctx.disques.points[self.disque.cle] = self.cible
        self.choix = Choix('personne', ID_LEA, ('Léa',), True)
        self.avancements = []

    def exporter(self, arret=lambda: False, monte=toujours):
        return photos_export.exporter(self.ctx, self.disque, self.choix,
                                      lambda **v: self.avancements.append(v), arret, monte=monte)

    def fichiers(self):
        return sorted(p.relative_to(self.cible).as_posix() for p in self.cible.rglob('*') if p.is_file())

    def test_copie_en_dossiers_puis_rien_en_double(self):
        fin = self.exporter()
        self.assertEqual(fin['phrase'], '3 photos copiées. Vous pouvez débrancher la clé.')
        self.assertEqual(fin['debrancher'], 'oui')
        self.assertEqual(self.fichiers(), ['Photos HAKO/Léa/2025/été_.jpg',
                                           'Photos HAKO/Léa/2026/IMG_0001.jpg',
                                           'Photos HAKO/Léa/2026/img_0001 (2).JPG'])
        copie = self.cible / 'Photos HAKO' / 'Léa' / '2026' / 'IMG_0001.jpg'
        self.assertEqual(copie.read_bytes(), b'noel 1')
        self.assertEqual(int(copie.stat().st_mtime), NOEL)
        self.assertEqual(self.ctx.disques.montes, [('cle-carte', True)])
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])
        self.assertEqual(self.docker.valeurs(0), {'ON_ERROR_STOP': '1', 'compte': ID_LEA})
        # La même copie, une seconde fois : rien n'est doublé.
        fin = self.exporter()
        self.assertEqual(fin['phrase'], '0 photo copiée. 3 étaient déjà sur la clé. Vous pouvez débrancher '
                                        'la clé.')
        self.assertEqual(len(self.fichiers()), 3)
        historique = Path(self.dossier.name, 'journal.json').read_text()
        self.assertIn('photos copiées sur un disque', historique)
        self.assertNotIn('Léa', historique)

    def test_rien_n_est_remplace(self):
        ecrire(self.cible / 'Photos HAKO' / 'Léa' / '2026' / 'IMG_0001.jpg', b'a moi')
        ecrire(self.cible / 'Photos HAKO' / 'Léa' / '2026' / f'.{"0" * 16}.hako-partiel', b'reste')
        self.exporter()
        dossier = self.cible / 'Photos HAKO' / 'Léa' / '2026'
        self.assertEqual((dossier / 'IMG_0001.jpg').read_bytes(), b'a moi')
        self.assertEqual((dossier / 'IMG_0001 (2).jpg').read_bytes(), b'noel 1')
        self.assertFalse((dossier / f'.{"0" * 16}.hako-partiel').exists())

    def test_aucun_lien_suivi_ni_d_un_cote_ni_de_l_autre(self):
        dehors = Path(self.dossier.name) / 'dehors'
        ecrire(dehors / 'secret.jpg', b'hors de la bibliotheque')
        os.symlink(dehors / 'secret.jpg', self.bibliotheque / 'library' / 'lea' / 'lien.jpg')
        os.symlink(dehors, self.bibliotheque / 'library' / 'marc')
        self.lignes += [ligne('a4', '/data/library/lea/lien.jpg', 'lien.jpg'),
                        ligne('a5', '/data/library/marc/secret.jpg', 'secret.jpg')]
        os.symlink(dehors, self.cible / 'Photos HAKO')
        fin = self.exporter()
        self.assertEqual(fin['nombres']['illisibles'], 2)
        self.assertEqual(sorted(os.listdir(dehors)), ['secret.jpg'])
        self.assertTrue((self.cible / 'Photos HAKO (2)' / 'Léa' / '2026' / 'IMG_0001.jpg').is_file())

    def test_pas_assez_de_place(self):
        self.ctx.disques.libre = 1000
        with self.assertRaises(Refus) as refus:
            self.exporter()
        self.assertEqual(refus.exception.code, 'place')
        self.assertTrue(refus.exception.message.startswith(
            'Il n’y a pas assez de place sur la clé\u00a0: il faut '))
        self.assertTrue(refus.exception.message.endswith('Vous pouvez débrancher la clé.'))
        self.assertEqual(refus.exception.debrancher, 'oui')
        self.assertEqual(self.fichiers(), [])

    def test_disque_pas_ouvert(self):
        with self.assertRaises(Refus) as refus:
            self.exporter(monte=lambda _: False)
        self.assertTrue(refus.exception.message.startswith(OUVERTURE))
        self.assertEqual(self.fichiers(), [])
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])

    def test_disque_de_secours(self):
        ecrire(self.cible / 'HAKO' / '.hako' / 'disque.json', b'{}')
        with self.assertRaises(Refus) as refus:
            self.exporter()
        self.assertEqual(refus.exception.code, 'secours')

    def test_video_trop_grande_pour_fat32(self):
        grande = self.bibliotheque / 'library' / 'lea' / '2026' / 'film.mov'
        with open(grande, 'wb') as fichier:
            fichier.truncate(LIMITE_FAT32 + 1)          # fichier creux : rien n'est écrit
        self.lignes.append(ligne('a6', '/data/library/lea/2026/film.mov', 'film.mov'))
        self.disque = disque_essai(systeme='vfat', taille=64 * 10 ** 9)
        fin = self.exporter()
        self.assertEqual(fin['nombres']['trop_grandes'], 1)
        self.assertNotIn('Photos HAKO/Léa/2026/film.mov', self.fichiers())

    def test_arret(self):
        with self.assertRaises(Interruption) as arret:
            self.exporter(arret=lambda: True)
        self.assertEqual(str(arret.exception), 'La copie s’est arrêtée. 0 photo copiée sur 3. Les '
                                               'photos déjà copiées restent sur le disque. Vous pouvez '
                                               'débrancher la clé.')
        self.assertEqual(arret.exception.debrancher, 'oui')
        self.assertEqual(self.ctx.disques.ejectes, ['cle-carte'])

    def test_disque_pas_ferme_la_consigne_dit_de_ne_pas_debrancher(self):
        self.ctx.disques.panne_ejection = FERMETURE
        fin = self.exporter()
        self.assertIn('Ne le débranchez pas encore.', fin['phrase'])
        self.assertEqual(fin['debrancher'], 'non')
        self.assertTrue(fin['phrase'].endswith('appuyez sur «\u00a0Débrancher la clé\u00a0».'), fin['phrase'])

    def test_arret_ou_refus_disque_pas_ferme_la_consigne_le_dit(self):
        # Avant : rien n'était dit (consigne None) ; le disque, encore branché, n'est pas fermé.
        self.ctx.disques.panne_ejection = FERMETURE
        with self.assertRaises(Interruption) as arret:
            self.exporter(arret=lambda: True)
        self.assertIn('Ne le débranchez pas encore.', str(arret.exception))
        self.assertEqual(arret.exception.debrancher, 'non')
        with self.assertRaises(Refus) as refus:
            self.exporter(monte=lambda _: False)
        # OUVERTURE dit « Débranchez-le, attendez 10 secondes » : retiré, il contredirait la suite.
        self.assertEqual(refus.exception.message, 'La HAKO n’a pas pu ouvrir ce disque.'
                         + photos_import.pas_ferme('la clé'))
        self.assertTrue(OUVERTURE.startswith('La HAKO n’a pas pu ouvrir ce disque. Débranchez-le,'))
        self.assertEqual(refus.exception.debrancher, 'non')
        # Plus dans la liste des disques : parti, rien à attendre.
        self.ctx.disques.branches = []
        with self.assertRaises(Interruption) as arret:
            self.exporter(arret=lambda: True)
        self.assertNotIn('débranch', str(arret.exception))
        self.assertIsNone(arret.exception.debrancher)

    def test_erreur_inattendue_disque_pas_ferme_la_consigne_le_dit(self):
        self.ctx.disques.panne_ejection = FERMETURE
        with mock.patch.object(photos_export, 'planifier', side_effect=ValueError('IMG_Léa')), \
                self.assertRaises(Refus) as refus:
            self.exporter()
        self.assertEqual((refus.exception.message, refus.exception.debrancher),
                         (PHRASE_RATE + photos_import.pas_ferme('la clé'), 'non'))

    def test_disque_ejecte_oublie_par_la_lecture(self):
        photos_import._noter(self.disque.cle, etat='lue', photos=2, videos=0, carte=True, libre=10 ** 9)
        self.exporter()
        self.assertIsNone(photos_import.lecture(self.disque))
        self.assertEqual(photos_import.a_faire(self.ctx), [])

    def test_aucune_photo(self):
        self.lignes.clear()
        self.assertEqual(self.exporter()['phrase'], 'Il n’y a aucune photo à copier.')
        self.assertEqual(self.ctx.disques.montes, [])

    def test_avancement_sans_nom(self):
        self.exporter()
        dernier = self.avancements[-1]
        self.assertEqual((dernier['etape'], dernier['fait'], dernier['total']), ('Copie des photos', 3, 3))
        self.assertEqual(dernier['phrase'], '3 photos copiées sur 3.')


class CartesEtActions(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.docker = DockerSql()
        self.docker.reponses += [('FROM album al LEFT JOIN', [[ID_ALBUM, '12', 'Noël']]),
                                 ('GROUP BY 1', [['2026', '1204'], ['2025', '3']]),
                                 ('WHERE al.id = :\'album\'', [['Noël']])]
        self.fil = FilEssai()
        self.ctx = contexte_essai(self.dossier.name, self.docker, session=SessionEssai(), fil=self.fil)
        self.disque = disque_essai()
        self.ctx.disques.branches = [self.disque]
        self.ctx.disques.points[self.disque.cle] = Path(self.dossier.name)
        photos_import._noter(self.disque.cle, etat='lue', photos=0, videos=0, carte=False, libre=12 * 10 ** 9)
        self.ident = f'photos_export-{photos_import.ident_carte(self.disque.cle)}'

    def test_carte(self):
        carte = photos_export.cartes(self.ctx)[0]
        self.assertEqual((carte['id'], carte['titre']), (self.ident, 'Copier des photos sur ce disque'))
        self.assertEqual(carte['lignes'], [{'libelle': 'Place libre sur le disque', 'valeur': '12\u00a0Go'}])
        options = carte['actions'][0]['champs'][0]['options']
        self.assertEqual([o['valeur'] for o in options],
                         [f'personne-{ID_LEA}', f'personne-{ID_MARC}', f'album-{ID_ALBUM}', 'annee-2026',
                          'annee-2025'])
        self.assertEqual(options[0]['libelle'], 'Toutes les photos de Léa')
        self.assertEqual(options[2]['libelle'], 'L’album «\u00a0Noël\u00a0» (12)')
        self.assertEqual(options[3]['libelle'], 'Les photos de 2026 (1\u202f204)')
        self.assertEqual([a['id'] for a in carte['actions']], ['copier', 'debrancher'])

    def test_deux_personnes_du_meme_prenom_se_distinguent(self):
        self.ctx.immich.utilisateurs.append(
            {'id': ID_LEA2, 'email': 'lea2@hako.local', 'name': 'Léa', 'isAdmin': False,
             'createdAt': '2026-12-20T10:10:00.000Z'})
        options = photos_export.cartes(self.ctx)[0]['actions'][0]['champs'][0]['options']
        self.assertEqual([(o['valeur'], o['libelle']) for o in options[:3]],
                         [(f'personne-{ID_LEA}', 'Toutes les photos de Léa (lea)'),
                          (f'personne-{ID_MARC}', 'Toutes les photos de Marc'),
                          (f'personne-{ID_LEA2}', 'Toutes les photos de Léa (lea2)')])

    def test_pas_de_carte_avant_la_lecture_ni_sans_session(self):
        self.assertEqual(photos_export.cartes(contexte_essai(self.dossier.name)), [])
        photos_import._noter(self.disque.cle, etat='en_cours')
        self.assertEqual(photos_export.cartes(self.ctx), [])

    def test_disque_protege(self):
        self.disque.protege = True
        carte = photos_export.cartes(self.ctx)[0]
        self.assertEqual(carte['texte'], PROTEGE)
        self.assertEqual(carte['actions'], [])
        with self.assertRaises(Refus):
            photos_export.agir(self.ctx, self.ident, 'copier', None, {'quoi': 'annee-2026'})

    def test_copier_un_album(self):
        reponse = photos_export.agir(self.ctx, self.ident, 'copier', None, {'quoi': f'album-{ID_ALBUM}'})
        self.assertEqual(reponse['message'], 'La copie commence. Vous pouvez fermer cette page\u00a0: elle '
                                             'continue.')
        travail = self.ctx.travaux.en_cours()
        self.assertEqual((travail['sorte'], travail['titre'], travail['debrancher']),
                         ('export', 'Copie de photos sur un disque', 'Ne débranchez pas la clé.'))

    def test_par_agir_un_disque_pas_ouvert_n_est_jamais_ecrit(self):
        self.docker.reponses.append(('WHERE a."ownerId" = :\'compte\'',
                                     [ligne('a1', '/data/library/lea/IMG_1.jpg', 'IMG_1.jpg')]))
        photos_export.agir(self.ctx, self.ident, 'copier', None, {'quoi': f'personne-{ID_MARC}'})
        self.fil.finir()
        dernier = self.ctx.travaux.dernier('export')
        self.assertEqual(dernier['resultat'], 'rate')
        self.assertTrue(dernier['phrase'].startswith(OUVERTURE))
        self.assertFalse((Path(self.dossier.name) / 'Photos HAKO').exists())

    def test_choix_perime(self):
        for quoi in ('annee-24', f'personne-{"0" * 8}-0000-4000-8000-{"0" * 12}'):
            with self.subTest(quoi=quoi), self.assertRaises(Refus) as refus:
                photos_export.agir(self.ctx, self.ident, 'copier', None, {'quoi': quoi})
            self.assertEqual(refus.exception.code, 'perime')


if __name__ == '__main__':
    unittest.main()
