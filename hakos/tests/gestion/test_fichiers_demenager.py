"""Recopier dans Mes fichiers les fichiers d'un disque (exports_fichiers.py, modules/fichiers_demenager.py).

Les exports sont reconstitués d'après les pages d'aide des services (noms des archives et des dossiers) :
ce ne sont pas de vrais exports. Nextcloud est un faux occ qui note ses appels ; le dossier « files »
de la personne est un dossier provisoire, comme le disque.
"""

import json
import os
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from test_envoi_photos import ID_MARC, FilEssai, SessionEssai, contexte_essai, disque_essai, ecrire
from test_photos_demenager import takeout

import exports_fichiers as ex
import fichiers_demenager as dem
import photos_import
from contexte import Refus
from travaux import Interruption

ZIP_DATE = (2024, 3, 5, 10, 20, 30)


def toujours(_):
    return True


def archive(chemin, fichiers):
    with zipfile.ZipFile(chemin, 'w') as zip_:
        for nom, contenu in fichiers.items():
            zip_.writestr(zipfile.ZipInfo(nom, ZIP_DATE), contenu)


class NextcloudEssai:
    def __init__(self, comptes=('marc@hako.local',)):
        self.comptes = list(comptes)
        self.appels = []
        self.panne_scan = False

    def occ(self, *arguments, mot=None, quoi='occ', delai=180):
        self.appels.append((arguments, delai))
        if arguments[0] == 'user:list':
            return json.dumps({c: c for c in self.comptes})
        if arguments[0] == 'files:scan' and self.panne_scan:
            raise OSError('panne')
        return ''


def arbre(racine):
    racine = Path(racine)
    return sorted(p.relative_to(racine).as_posix() for p in racine.rglob('*') if p.is_file())


class Reconnaitre(unittest.TestCase):
    def setUp(self):
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        self.racine = Path(dossier.name)

    def lire(self, sans_medias=False):
        trouve = ex.reconnaitre(self.racine)
        rendu = {}
        for sorte, ouverte in ex.ouvrir(self.racine, trouve, None, sans_medias):
            if ouverte is None:
                rendu[sorte] = None
                continue
            rendu.setdefault(sorte, []).extend(e.chemin for e in ouverte.entrees(lambda: False))
            ouverte.fermer()
        return trouve, rendu

    def test_drive_de_takeout_seul(self):
        takeout(self.racine / 'takeout-20261229T120000Z-001.zip', autres=(
            ('Takeout/Drive/Factures/2024.pdf', b'pdf'), ('Takeout/Drive/notes.docx', b'docx'),
            ('Takeout/Google Keep/note.json', b'{}')))
        trouve, rendu = self.lire()
        self.assertEqual(trouve.sortes(), [ex.GOOGLE_DRIVE])
        self.assertEqual(sorted(rendu[ex.GOOGLE_DRIVE]), ['Factures/2024.pdf', 'notes.docx'])
        self.assertEqual(rendu.get(ex.DISQUE, []), [])          # l'archive n'est pas recopiée en plus

    def test_takeout_photos_seules_pas_un_drive(self):
        takeout(self.racine / 'takeout-20261229T120000Z-001.zip')
        trouve, _ = self.lire()
        self.assertEqual(trouve.sources, [])

    def test_takeout_decompresse(self):
        ecrire(self.racine / 'Takeout' / 'Drive' / 'a.txt', b'a')
        ecrire(self.racine / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'p.jpg', b'p')
        trouve, rendu = self.lire()
        self.assertEqual([s.chemin for s in trouve.sources], ['Takeout/Drive'])
        self.assertEqual(rendu[ex.GOOGLE_DRIVE], ['a.txt'])
        # Sans la reconnaissance des photos (None), tout dossier « Takeout » est laissé de côté, par sûreté.
        self.assertEqual(rendu[ex.DISQUE], [])
        photos = ex.exports_photos.reconnaitre(self.racine)
        rendu = [e.chemin for s, o in ex.ouvrir(self.racine, trouve, photos) if s == ex.DISQUE
                 for e in o.entrees(lambda: False)]
        self.assertEqual(rendu, [])                             # Google Photos : au déménageur de photos

    def test_telechargement_de_drive(self):
        archive(self.racine / 'drive-download-20261229T101500Z-001.zip', {'Cours/maths.pdf': b'm'})
        trouve, rendu = self.lire()
        self.assertEqual(trouve.sortes(), [ex.GOOGLE_DRIVE])
        self.assertEqual(rendu[ex.GOOGLE_DRIVE], ['Cours/maths.pdf'])

    def test_icloud_drive_par_parties_et_imbriquee(self):
        archive(self.racine / 'iCloud Drive Part 1 of 2.zip', {'iCloud Drive/Documents/cv.pages': b'cv',
                                                             'iCloud Drive/.Brouillon.txt.icloud': b'x'})
        with tempfile.TemporaryDirectory() as interieur:
            archive(Path(interieur) / 'dedans.zip', {'iCloud Drive/Bureau/plan.key': b'plan'})
            archive(self.racine / 'iCloud_Drive_Part_2_of_2.zip',
                    {'iCloud Drive Part 1 of 1.zip': (Path(interieur) / 'dedans.zip').read_bytes(),
                     'iCloud Drive/Travail/projet.zip': (Path(interieur) / 'dedans.zip').read_bytes()})
        trouve, _ = self.lire()
        self.assertEqual(len(trouve.sources), 2)
        premiere = ex.Archive(self.racine, trouve.sources[0])
        self.assertEqual([e.chemin for e in premiere.entrees(lambda: False)], ['Documents/cv.pages'])
        self.assertEqual(premiere.en_ligne, 1)
        seconde = ex.Archive(self.racine, trouve.sources[1])
        # Un .zip de la famille reste un fichier, dans son dossier ; seule la partie d'Apple est ouverte.
        self.assertEqual([e.chemin for e in seconde.entrees(lambda: False)], ['Travail/projet.zip'])
        self.assertEqual(len(seconde.internes), 1)
        with ex.ouvrir_interne(seconde, seconde.internes[0], self.racine) as sous:
            self.assertEqual([e.chemin for e in sous.entrees(lambda: False)], ['Bureau/plan.key'])
        premiere.fermer()
        seconde.fermer()

    def test_onedrive_et_dossiers_de_synchronisation(self):
        archive(self.racine / 'OneDrive_1_23.11.2026.zip', {'Photos/a.jpg': b'a', 'Budget.xlsx': b'b'})
        ecrire(self.racine / 'Dropbox (Personnel)' / 'Ecole' / 'devoir.odt', b'd')
        ecrire(self.racine / 'Dropbox (Personnel)' / '.dropbox', b'x')
        ecrire(self.racine / 'Sauvegarde' / 'pCloud Drive' / 'x.txt', b'x')
        ecrire(self.racine / 'MEGA' / '.debris' / 'vieux.txt', b'v')
        ecrire(self.racine / 'MEGA' / 'garde.txt', b'g')
        trouve, rendu = self.lire()
        self.assertEqual(trouve.sortes(), [ex.ONEDRIVE, ex.DROPBOX, ex.PCLOUD, ex.MEGA])
        self.assertEqual(sorted(rendu[ex.ONEDRIVE]), ['Budget.xlsx', 'Photos/a.jpg'])
        self.assertEqual(rendu[ex.DROPBOX], ['Ecole/devoir.odt'])
        self.assertEqual(rendu[ex.MEGA], ['garde.txt'])
        self.assertEqual(rendu[ex.DISQUE], [])

    def test_disque_ordinaire_sans_le_systeme(self):
        ecrire(self.racine / 'Documents' / 'lettre.docx', b'l')
        ecrire(self.racine / 'Documents' / '.DS_Store', b'x')
        ecrire(self.racine / 'Documents' / '._lettre.docx', b'x')
        ecrire(self.racine / 'Documents' / '~$lettre.docx', b'x')
        ecrire(self.racine / 'Documents' / 'Thumbs.db', b'x')
        ecrire(self.racine / 'Documents' / 'feuille.gsheet', b'{"url": "x"}')
        ecrire(self.racine / '$RECYCLE.BIN' / 'S-1' / 'x.txt', b'x')
        ecrire(self.racine / 'System Volume Information' / 'x', b'x')
        ecrire(self.racine / '.Spotlight-V100' / 'x', b'x')
        ecrire(self.racine / 'Images' / 'chat.jpg', b'c')
        ecrire(self.racine / 'takeout-20200101T000000Z-001.tgz', b'tgz')
        trouve, rendu = self.lire()
        self.assertEqual(trouve.sources, [])
        self.assertEqual(sorted(rendu[ex.DISQUE]), ['Documents/lettre.docx', 'Images/chat.jpg'])
        _, rendu = self.lire(sans_medias=True)
        self.assertEqual(rendu[ex.DISQUE], ['Documents/lettre.docx'])

    def test_disque_de_windows(self):
        ecrire(self.racine / 'Windows' / 'System32' / 'x.dll', b'x')
        ecrire(self.racine / 'Program Files' / 'App' / 'a.exe', b'x')
        ecrire(self.racine / 'Users' / 'Lea' / 'Documents' / 'a.txt', b'a')
        _, rendu = self.lire()
        self.assertEqual(rendu[ex.DISQUE], ['Users/Lea/Documents/a.txt'])

    def test_compter_pour_la_carte(self):
        ecrire(self.racine / 'Documents' / 'a.txt', b'aaa')
        ecrire(self.racine / 'DCIM' / '100CANON' / 'IMG_1.JPG', b'jj')
        ecrire(self.racine / 'DCIM' / '100CANON' / 'IMG_1.THM', b't')
        ecrire(self.racine / 'Dropbox' / 'b.txt', b'b')
        resume = ex.lire(self.racine, None, lambda: False, lambda: False)
        self.assertEqual(resume, {'sortes': [ex.DROPBOX], 'documents': 1, 'medias': 1, 'octets': 7,
                                  'en_ligne': 0, 'exports': 1, 'internes': 0})

    def test_trop_long(self):
        ecrire(self.racine / 'a.txt', b'a')
        self.assertEqual(ex.lire(self.racine, None, lambda: False, lambda: True), {'incomplet': True})

    def test_takeout_dans_un_dossier_takeout_et_dans_dropbox(self):
        for dossier in ('Takeout', 'Dropbox/Sauvegardes'):
            with zipfile.ZipFile(self.racine / dossier / 'takeout-20261229T120000Z-001.zip'
                                 if (self.racine / dossier).mkdir(parents=True) is None else None, 'w') as zip_:
                zip_.writestr('Takeout/Drive/a.txt', dossier)
        trouve = ex.reconnaitre(self.racine)
        self.assertEqual(sorted(s.chemin for s in trouve.sources if s.sorte == ex.GOOGLE_DRIVE),
                         ['Dropbox/Sauvegardes/takeout-20261229T120000Z-001.zip',
                          'Takeout/takeout-20261229T120000Z-001.zip'])
        photos = ex.exports_photos.reconnaitre(self.racine)
        rendu = {s: [e.chemin for e in o.entrees(lambda: False)] for s, o in ex.ouvrir(self.racine, trouve, photos)}
        self.assertEqual(rendu[ex.DROPBOX], [])                  # l'archive n'est pas recopiée telle quelle

    def test_voisins_d_un_export_d_apple_gardes(self):
        ecrire(self.racine / 'Sauvegarde' / 'Photos' / 'Photo Details.csv', b'imgName\n')
        ecrire(self.racine / 'Sauvegarde' / 'Photos' / 'IMG_1.HEIC', b'h')
        ecrire(self.racine / 'Sauvegarde' / 'Impots' / 'avis.pdf', b'p')
        trouve = ex.reconnaitre(self.racine)
        photos = ex.exports_photos.reconnaitre(self.racine)
        self.assertTrue(photos.sources)
        rendu = [e.chemin for s, o in ex.ouvrir(self.racine, trouve, photos) if s == ex.DISQUE
                 for e in o.entrees(lambda: False)]
        self.assertEqual(rendu, ['Sauvegarde/Impots/avis.pdf'])

    def test_photos_des_dossiers_caches_gardees_sans_medias(self):
        ecrire(self.racine / '.cache' / 'a.jpg', b'a')
        ecrire(self.racine / 'Vacances' / 'b.jpg', b'b')
        trouve = ex.reconnaitre(self.racine)
        (_, ouverte), = [x for x in ex.ouvrir(self.racine, trouve, None, sans_medias=True) if x[0] == ex.DISQUE]
        self.assertEqual([e.chemin for e in ouverte.entrees(lambda: False)], ['.cache/a.jpg'])
        self.assertEqual(ouverte.medias, 1)

    def test_noms_de_dossiers_pris_pour_des_services(self):
        for nom in ('Box', 'Photos Dropbox', 'kDrive vieux', 'MEGA'):
            (self.racine / nom).mkdir()
        self.assertEqual(ex.reconnaitre(self.racine).sortes(), [ex.MEGA])
        (self.racine / 'Photos Dropbox' / '.dropbox').write_text('{}')
        self.assertIn(ex.DROPBOX, ex.reconnaitre(self.racine).sortes())

    def test_zip_d_icloud_point_com(self):
        for nom in ('iCloud Drive.zip', 'iCloudDrive.zip', 'iCloud Drive (Archive).zip', 'iCloud Drive 2.zip'):
            self.assertEqual(ex.sorte_zip(nom), ex.ICLOUD_DRIVE, nom)

    def test_drive_apres_beaucoup_de_photos(self):
        with zipfile.ZipFile(self.racine / 'takeout-20261229T120000Z-001.zip', 'w') as zip_:
            for n in range(4100):
                zip_.writestr(f'Takeout/Google Photos/Photos from 2023/IMG_{n}.jpg', b'')
            zip_.writestr('Takeout/Drive/fin.txt', b'fin')
        trouve, rendu = self.lire()
        self.assertEqual(rendu[ex.GOOGLE_DRIVE], ['fin.txt'])

    def test_photos_d_une_archive_gardees_meme_sans_medias(self):
        archive(self.racine / 'OneDrive_1_29-12-2026.zip', {'Photos/a.jpg': b'a', 'b.txt': b'b'})
        _, rendu = self.lire(sans_medias=True)
        self.assertEqual(sorted(rendu[ex.ONEDRIVE]), ['Photos/a.jpg', 'b.txt'])

    def test_export_de_photos_dans_un_dossier_de_synchronisation(self):
        ecrire(self.racine / 'Dropbox' / 'notes.txt', b'n')
        with zipfile.ZipFile(self.racine / 'Dropbox' / 'iCloud Photos Part 1 of 1.zip', 'w') as zip_:
            zip_.writestr('Photos/Photo Details.csv', 'imgName\n')
            zip_.writestr('Photos/IMG_1.HEIC', b'h')
        trouve = ex.reconnaitre(self.racine)
        photos = ex.exports_photos.reconnaitre(self.racine)
        self.assertEqual(len(photos.sources), 1)
        rendu = [e.chemin for s, o in ex.ouvrir(self.racine, trouve, photos) if s == ex.DROPBOX
                 for e in o.entrees(lambda: False)]
        self.assertEqual(rendu, ['notes.txt'])

    def test_dates_des_archives(self):
        info = zipfile.ZipInfo('a.txt', ZIP_DATE)
        import time
        self.assertEqual(ex.date_zip(info), time.mktime((*ZIP_DATE, 0, 0, -1)))
        import struct
        info.extra = struct.pack('<HHBI', 0x5455, 5, 1, 1_700_000_000)
        self.assertEqual(ex.date_zip(info), 1_700_000_000.0)

    def test_noms_pour_nextcloud(self):
        self.assertEqual(ex.nom_pour_nextcloud('..'), '_')
        self.assertEqual(ex.nom_pour_nextcloud('a/../../..'), 'a_.._.._..')
        self.assertEqual(ex.nom_pour_nextcloud('.htaccess'), 'htaccess.txt')
        self.assertEqual(ex.nom_pour_nextcloud('film.part'), 'film_part')
        self.assertEqual(ex.nom_pour_nextcloud('a\\b\nc.txt'), 'a_b_c.txt')
        self.assertEqual(ex.nom_pour_nextcloud('Été.txt'), 'Été.txt')


class Rangement(unittest.TestCase):
    def setUp(self):
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        self.racine = Path(dossier.name)
        self.source = self.racine / 'disque'
        self.cible = self.racine / 'files'

    def ranger(self, tient=None, arret=lambda: False):
        ouverte = ex.Disque(self.source, ex.exports_photos.Source(ex.DISQUE, ex.DOSSIER, ''))
        entrees = ouverte.entrees(lambda: False)
        rangement = ex.Rangement(lambda **_: None, arret, None, len(entrees), sum(e.taille for e in entrees), tient)
        return vers(rangement, self.cible / 'Disque CLE', ouverte, entrees)

    def test_recopie_puis_rien_deux_fois(self):
        ecrire(self.source / 'A' / 'B' / 'b.txt', b'bb')
        ecrire(self.source / 'A' / 'a.txt', b'a')
        ecrire(self.source / 'z.txt', b'z')
        os.utime(self.source / 'z.txt', (1_600_000_000, 1_600_000_000))
        nombres = self.ranger()
        self.assertEqual((nombres['copies'], nombres['deja_la']), (3, 0))
        self.assertEqual(arbre(self.cible), ['Disque CLE/A/B/b.txt', 'Disque CLE/A/a.txt', 'Disque CLE/z.txt'])
        self.assertEqual(int((self.cible / 'Disque CLE' / 'z.txt').stat().st_mtime), 1_600_000_000)
        nombres = self.ranger()
        self.assertEqual((nombres['copies'], nombres['deja_la']), (0, 3))
        # Un fichier changé depuis : recopié à côté, rien n'est écrasé.
        ecrire(self.source / 'z.txt', b'zz')
        nombres = self.ranger()
        self.assertEqual((nombres['copies'], nombres['deja_la']), (1, 2))
        self.assertEqual((self.cible / 'Disque CLE' / 'z.txt').read_bytes(), b'z')
        self.assertEqual((self.cible / 'Disque CLE' / 'z (2).txt').read_bytes(), b'zz')
        self.assertEqual(self.ranger()['deja_la'], 3)

    def test_plein_et_arret(self):
        for n in range(3):
            ecrire(self.source / f'{n}.txt', b'x')
        with self.assertRaises(ex.Plein):
            self.ranger(tient=lambda taille, vus=[]: vus.append(1) or len(vus) <= 1)
        self.assertEqual(arbre(self.cible), ['Disque CLE/0.txt'])
        with self.assertRaises(Interruption):
            self.ranger(arret=lambda: True)

    def test_archive_puis_dossier_decompresse_une_fois(self):
        # Le même fichier dans un zip et dans le dossier qu'on en a tiré : recopié une seule fois.
        ecrire(self.source / 'doc.txt', b'doc')
        zip_ = self.racine / 'a.zip'
        archive(zip_, {'doc.txt': b'doc'})
        import time
        date = time.mktime((*ZIP_DATE, 0, 0, -1))
        os.utime(self.source / 'doc.txt', (date, date))
        source = ex.Source(ex.ONEDRIVE, ex.ZIP, 'a.zip')
        ouverte = ex.Archive(self.racine, source)
        entrees = ouverte.entrees(lambda: False)
        vers(ex.Rangement(lambda **_: None, lambda: False, None, 1, 3), self.cible / 'Disque CLE', ouverte,
             entrees)
        ouverte.fermer()
        nombres = self.ranger()
        self.assertEqual((nombres['copies'], nombres['deja_la']), (0, 1))

    def test_sans_date_compare_la_taille(self):
        ecrire(self.source / 'a.txt', b'a')
        ouverte = ex.Disque(self.source, ex.exports_photos.Source(ex.DISQUE, ex.DOSSIER, ''))
        entrees = ouverte.entrees(lambda: False)
        for entree in entrees:
            entree.date = None
        for attendu in ((1, 0), (0, 1)):
            nombres = vers(ex.Rangement(lambda **_: None, lambda: False, None, 1, 1),
                           self.cible / 'Disque CLE', ouverte, entrees)
            self.assertEqual((nombres['copies'], nombres['deja_la']), attendu)

    def test_archive_interieure_hako_pleine_et_arret(self):
        with tempfile.TemporaryDirectory() as interieur:
            archive(Path(interieur) / 'p.zip', {'iCloud Drive/a.txt': b'a' * 10})
            archive(self.racine / 'iCloud Drive.zip', {'iCloud Drive Part 1 of 1.zip':
                                                      (Path(interieur) / 'p.zip').read_bytes()})
        source = ex.reconnaitre(self.racine).sources[0]
        ouverte = ex.Archive(self.racine, source)
        ouverte.entrees(lambda: False)
        from moteur_copie import ErreurCopie
        with unittest.mock.patch('tempfile.TemporaryFile', side_effect=OSError(28, 'plein')):
            with self.assertRaises(ErreurCopie):
                with ex.ouvrir_interne(ouverte, ouverte.internes[0], self.racine):
                    pass
        with ex.ouvrir_interne(ouverte, ouverte.internes[0], self.racine) as sous:
            self.assertEqual([e.chemin for e in sous.entrees(lambda: False)], ['a.txt'])
        ouverte.fermer()

    def test_pas_de_lien_suivi(self):
        ecrire(self.source / 'a.txt', b'a')
        (self.cible / 'Disque CLE').mkdir(parents=True)
        dehors = self.racine / 'dehors'
        dehors.mkdir()
        os.symlink(dehors, self.cible / 'Disque CLE' / 'A')
        ecrire(self.source / 'A' / 'x.txt', b'x')
        self.ranger()
        self.assertEqual(list(dehors.iterdir()), [])
        self.assertTrue((self.cible / 'Disque CLE' / 'A (2)' / 'x.txt').is_file())


    def test_noms_qui_se_confondent(self):
        # Deux fichiers différents, même taille, même date, dont les noms nettoyés se confondent.
        ecrire(self.source / 'a\x01.txt', b'AAA')
        ecrire(self.source / 'a_.txt', b'BBB')
        for nom in ('a\x01.txt', 'a_.txt'):
            os.utime(self.source / nom, (1_600_000_000, 1_600_000_000))
        nombres = self.ranger()
        self.assertEqual((nombres['copies'], nombres['deja_la']), (2, 0))
        contenus = sorted(f.read_bytes() for f in (self.cible / 'Disque CLE').iterdir())
        self.assertEqual(contenus, [b'AAA', b'BBB'])
        self.assertEqual(self.ranger()['deja_la'], 2)

    def test_jamais_un_nom_de_reste_de_copie(self):
        ecrire(self.source / '.0123456789abcdef.hako-partiel ', b'garde')
        self.ranger()
        noms = [f.name for f in (self.cible / 'Disque CLE').iterdir()]
        self.assertEqual(noms, ['.0123456789abcdef.hako-partiel_'])
        self.ranger()
        self.assertEqual([f.name for f in (self.cible / 'Disque CLE').iterdir()], noms)

    def test_dossier_remplace_par_un_lien_pendant_la_recopie(self):
        ecrire(self.source / 'a.txt', b'a')
        dehors = self.racine / 'dehors'
        dehors.mkdir()
        self.cible.mkdir(parents=True, exist_ok=True)
        descripteur = ex.ouvrir_dossiers(self.cible.parent, (self.cible.name,))
        try:
            os.rename(self.cible, self.racine / 'ailleurs')
            os.symlink(dehors, self.cible)
            ouverte = ex.Disque(self.source, ex.exports_photos.Source(ex.DISQUE, ex.DOSSIER, ''))
            entrees = ouverte.entrees(lambda: False)
            ex.Rangement(lambda **_: None, lambda: False, None, 1, 1).ranger(descripteur, 'Disque CLE', ouverte,
                                                                            entrees)
        finally:
            os.close(descripteur)
        self.assertEqual(list(dehors.iterdir()), [])
        self.assertTrue((self.racine / 'ailleurs' / 'Disque CLE' / 'a.txt').is_file())
        with self.assertRaises(OSError):
            ex.ouvrir_dossiers(self.cible.parent, (self.cible.name,))

    def test_noms_confondus_d_une_recopie_a_l_autre(self):
        ecrire(self.source / ' a.txt', b'XXXX')
        ecrire(self.source / 'a.txt', b'YYYY')
        for nom in (' a.txt', 'a.txt'):
            os.utime(self.source / nom, (1_600_000_000, 1_600_000_000))
        ouverte = ex.Disque(self.source, ex.exports_photos.Source(ex.DISQUE, ex.DOSSIER, ''))
        premiere = [e for e in ouverte.entrees(lambda: False) if e.chemin == ' a.txt']
        vers(ex.Rangement(lambda **_: None, lambda: False, None, 1, 4), self.cible / 'Disque CLE', ouverte,
             premiere)                                  # recopie coupée après le premier fichier
        nombres = self.ranger()
        self.assertEqual((nombres['copies'], nombres['deja_la']), (1, 1))
        self.assertEqual(sorted(f.read_bytes() for f in (self.cible / 'Disque CLE').iterdir()),
                         [b'XXXX', b'YYYY'])

    def test_nom_raccourci_jamais_en_part(self):
        nom = 'a' * 250 + '.part' + 'b' * 10 + '.txt'
        propre = ex.Rangement(lambda **_: None, lambda: False, None, 0, 0)._nom(nom)
        self.assertEqual(ex.nom_pour_nextcloud(propre), propre)
        self.assertLessEqual(len(propre.encode()), 255)

    def test_descripteur_ferme_si_le_dossier_ne_se_lit_pas(self):
        ecrire(self.source / 'A' / 'a.txt', b'a')
        avant = len(os.listdir('/dev/fd'))
        rangement = ex.Rangement(lambda **_: None, lambda: False, None, 1, 1)
        vrai, appels = rangement._contenu, []
        def contenu(fd):
            appels.append(1)
            if len(appels) == 3:
                raise OSError(5, 'EIO')
            return vrai(fd)
        rangement._contenu = contenu
        ouverte = ex.Disque(self.source, ex.exports_photos.Source(ex.DISQUE, ex.DOSSIER, ''))
        from moteur_copie import ErreurCopie
        with self.assertRaises(ErreurCopie):
            vers(rangement, self.cible / 'Disque CLE', ouverte, ouverte.entrees(lambda: False))
        self.assertEqual(len(os.listdir('/dev/fd')), avant)

    def test_dossier_illisible_compte(self):
        ecrire(self.source / 'ferme' / 'x.txt', b'x')
        ouverte = ex.Disque(self.source, ex.exports_photos.Source(ex.DISQUE, ex.DOSSIER, ''))
        with unittest.mock.patch('os.scandir', side_effect=[os.scandir(self.source), PermissionError()]):
            ouverte.entrees(lambda: False)
        self.assertEqual(ouverte.dossiers_illisibles, 1)


def vers(rangement, cible, ouverte, entrees):
    """Rangement.ranger dans le dossier cible (son parent ouvert, créé au besoin)."""
    cible.parent.mkdir(parents=True, exist_ok=True)
    descripteur = ex.ouvrir_dossiers(cible.parent, ())
    try:
        return rangement.ranger(descripteur, cible.name, ouverte, entrees)
    finally:
        os.close(descripteur)


class Module(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        dem._EN_COURS.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.fil = FilEssai()
        self.ctx = contexte_essai(self.dossier.name, session=SessionEssai(), fil=self.fil)
        self.ctx.nextcloud = NextcloudEssai()
        self.files = Path(self.dossier.name) / 'box' / 'nextcloud' / 'html' / 'data' / 'marc@hako.local' / 'files'
        self.files.mkdir(parents=True)
        self.disque = disque_essai(cle='cle-fichiers')
        self.ctx.disques.branches = [self.disque]
        self.point = Path(self.dossier.name) / 'disque'
        self.point.mkdir()
        self.ctx.disques.points[self.disque.cle] = self.point

    def lire_disque(self):
        vue = photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=toujours)
        photos_import._noter(self.disque.cle, **vue)
        return vue

    def recopier(self, sans_medias=False, arret=lambda: False):
        return dem.recopier(self.ctx, self.disque, 'marc@hako.local', 'Marc', 'Disque CANON', sans_medias,
                            lambda **_: None, arret, monte=toujours)

    def test_carte_et_recopie(self):
        ecrire(self.point / 'Documents' / 'lettre.docx', b'lettre')
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_1.JPG', b'photo')
        archive(self.point / 'OneDrive_1_29-12-2026.zip', {'Budget.xlsx': b'budget'})
        self.lire_disque()
        cartes = dem.cartes(self.ctx)
        self.assertEqual(len(cartes), 1)
        self.assertEqual(cartes[0]['titre'], 'Vous venez de brancher des fichiers de OneDrive.')
        self.assertEqual([a['id'] for a in cartes[0]['actions']], ['ranger', 'rien', 'debrancher'])
        self.assertEqual([c['id'] for c in cartes[0]['actions'][0]['champs']], ['qui', 'quoi'])
        self.assertEqual(len(photos_import.cartes(self.ctx)), 1)        # la carte des photos reste
        self.assertNotIn('Marc', json.dumps(dem.a_faire(self.ctx)))
        recopier = dem.recopier
        with unittest.mock.patch.object(dem, 'recopier', lambda *a: recopier(*a, monte=toujours)):
            dem.agir(self.ctx, cartes[0]['id'], 'ranger', None, {'qui': ID_MARC, 'quoi': dem.DOCUMENTS})
            self.assertEqual(photos_import.cartes(self.ctx), [])            # cachée pendant la recopie
            self.assertEqual(dem.cartes(self.ctx)[0]['etat']['phrase'], 'Recopie en cours.')
            self.fil.finir()
        self.assertEqual(arbre(self.files), ['Disque CANON/Documents/lettre.docx', 'OneDrive/Budget.xlsx'])
        scans = [a for a, _ in self.ctx.nextcloud.appels if a[0] == 'files:scan']
        self.assertEqual(scans, [('files:scan', '--path=/marc@hako.local/files/OneDrive'),
                                 ('files:scan', '--path=/marc@hako.local/files/Disque CANON')])
        self.assertEqual(self.ctx.disques.ejectes, [self.disque.cle])
        travaux = (Path(self.dossier.name) / 'travaux.json').read_text()
        self.assertIn('2 fichiers recopiés dans Mes fichiers de Marc', travaux)
        self.assertIn('1 photo ou vidéo est laissée pour Mes photos', travaux)
        self.assertEqual(photos_import.lecture(self.disque), None)          # éjecté : oublié

    def test_deuxieme_fois_rien_de_recopie(self):
        ecrire(self.point / 'a.txt', b'a')
        fin = self.recopier()
        self.assertIn('1 fichier recopié dans Mes fichiers de Marc', fin['phrase'])
        fin = self.recopier()
        self.assertTrue(fin['phrase'].startswith('Ce fichier était déjà dans Mes fichiers de Marc.'))
        self.assertIn('fichiers recopiés depuis un disque', Path(self.dossier.name, 'journal.json').read_text())

    def test_photos_laissees(self):
        ecrire(self.point / 'a.txt', b'a')
        ecrire(self.point / 'b.jpg', b'b')
        fin = self.recopier(sans_medias=True)
        self.assertIn('1 photo ou vidéo est laissée pour Mes photos.', fin['phrase'])

    def test_carte_d_appareil_seule_sans_carte_des_fichiers(self):
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_1.JPG', b'photo')
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_1.THM', b'vignette')
        self.lire_disque()
        self.assertEqual(dem.cartes(self.ctx), [])

    def test_rien_pour_l_instant(self):
        ecrire(self.point / 'a.txt', b'a')
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_1.JPG', b'photo')
        self.lire_disque()
        dem.agir(self.ctx, dem.cartes(self.ctx)[0]['id'], 'rien', None, {})
        self.assertEqual(dem.cartes(self.ctx), [])
        self.assertEqual(len(photos_import.cartes(self.ctx)), 1)

    def test_personne_sans_mes_fichiers(self):
        ecrire(self.point / 'a.txt', b'a')
        self.files.rmdir()
        with self.assertRaises(Refus) as refus:
            self.recopier()
        self.assertIn('ouvre Mes fichiers une fois', refus.exception.message)

    def test_personne_sans_compte_de_fichiers(self):
        ecrire(self.point / 'a.txt', b'a')
        self.lire_disque()
        self.ctx.nextcloud.comptes = []
        with self.assertRaises(Refus):
            dem.agir(self.ctx, dem.cartes(self.ctx)[0]['id'], 'ranger', None, {'qui': ID_MARC})

    def test_hako_pleine(self):
        for n in range(3):
            ecrire(self.point / f'{n}.txt', b'x')
        mesures = iter([dem.MARGE + 1] + [dem.MARGE] * 10)
        with unittest.mock.patch.object(dem, 'place_libre', lambda ctx: next(mesures)):
            with self.assertRaises(Refus) as refus:
                self.recopier()
        self.assertIn('plus de place pour les fichiers', refus.exception.message)
        self.assertEqual(len(arbre(self.files)), 1)
        self.assertTrue(any(a[0] == 'files:scan' for a, _ in self.ctx.nextcloud.appels))

    def test_arret(self):
        for n in range(3):
            ecrire(self.point / f'{n}.txt', b'x')
        appels = []
        with self.assertRaises(Interruption) as arret:
            self.recopier(arret=lambda: appels.append(1) or len(appels) > 2)
        self.assertIn('Arrêté à votre demande', str(arret.exception))
        self.assertEqual(self.ctx.disques.ejectes, [self.disque.cle])

    def test_nextcloud_ne_voit_pas_encore(self):
        ecrire(self.point / 'a.txt', b'a')
        self.ctx.nextcloud.panne_scan = True
        fin = self.recopier()
        self.assertIn('Mes fichiers ne les montre pas encore', fin['phrase'])

    def test_disque_sans_rien(self):
        ecrire(self.point / '.DS_Store', b'x')
        fin = self.recopier()
        self.assertTrue(fin['phrase'].startswith(dem.MESSAGE_AUCUN))

    def test_nom_du_dossier(self):
        self.assertEqual(dem.nom_dossier_disque(self.disque), 'Disque CANON')
        import dataclasses
        partition = dataclasses.replace(self.disque.principale, etiquette='a/../../..')
        piege = dataclasses.replace(self.disque, principale=partition, partitions=[partition])
        self.assertEqual(dem.nom_dossier_disque(piege), 'Disque a_.._.._..')

    def test_deux_rangements_du_meme_disque_refuses(self):
        ecrire(self.point / 'a.txt', b'a')
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]['id']
        photos_import.marquer_rangement(self.disque.cle, demenagement=True)       # un rangement de photos
        with self.assertRaises(Refus):
            dem.agir(self.ctx, carte, 'ranger', None, {'qui': ID_MARC})
        self.assertTrue(photos_import.lecture(self.disque).get('demenagement'))     # la marque de l'autre reste
        self.assertEqual(dem._EN_COURS, set())

    def test_photos_a_cote_d_un_export_d_apple_recopiees_sans_medias(self):
        ecrire(self.point / 'Sauvegarde iPhone' / 'Photos' / 'IMG_1.JPG', b'p')
        ecrire(self.point / 'Sauvegarde iPhone' / 'Photos' / 'Photo Details.csv', b'imgName\n')
        ecrire(self.point / 'Sauvegarde iPhone' / 'Albums' / 'Vacances.csv', b'x')
        ecrire(self.point / 'Sauvegarde iPhone' / 'WhatsApp' / 'IMG-WA0001.jpg', b'w')
        ecrire(self.point / 'Sauvegarde iPhone' / 'WhatsApp' / 'note.txt', b'n')
        fin = self.recopier(sans_medias=True)
        self.assertEqual(arbre(self.files), ['Disque CANON/Sauvegarde iPhone/WhatsApp/IMG-WA0001.jpg',
                                             'Disque CANON/Sauvegarde iPhone/WhatsApp/note.txt'])
        self.assertNotIn('laissée pour Mes photos', fin['phrase'])

    def test_export_d_apple_avec_son_csv_en_haut_laisse(self):
        ecrire(self.point / 'Photos' / 'IMG_1.JPG', b'p')
        ecrire(self.point / 'Photos' / 'Photo Details.csv', b'imgName\n')
        ecrire(self.point / 'doc.txt', b'd')
        self.recopier()
        self.assertEqual(arbre(self.files), ['Disque CANON/doc.txt'])

    def test_rien_de_lisible_le_dit(self):
        ecrire(self.point / 'Travail' / 'contrat.pdf', b'c')
        vrai = os.scandir
        def scandir(chemin='.'):
            if str(chemin).endswith('Travail'):
                raise PermissionError()
            return vrai(chemin)
        with unittest.mock.patch('os.scandir', scandir):
            fin = self.recopier()
        self.assertIn('Un dossier du disque ne se lit pas', fin['phrase'])
        self.assertEqual(fin['nombres'], {'dossiers_illisibles': 1})

    def test_reste_d_un_takeout_dit(self):
        archive(self.point / 'takeout-20261229T120000Z-001.zip', {'Takeout/Drive/a.txt': b'a',
                                                                 'Takeout/Keep/note.json': b'{}',
                                                                 'Takeout/archive_browser.html': b'<p>'})
        fin = self.recopier()
        self.assertEqual(arbre(self.files), ['Google Drive/a.txt'])
        self.assertIn('Les autres données de Google Takeout', fin['phrase'])

    def test_deux_comptes_onedrive_separes_et_icloud_reuni(self):
        ecrire(self.point / 'OneDrive - Personal' / 'a.txt', b'a')
        ecrire(self.point / 'OneDrive - Travail' / 'b.txt', b'b')
        ecrire(self.point / 'iCloud Drive' / 'c.txt', b'c')
        ecrire(self.point / 'iCloud Drive 2' / 'd.txt', b'd')
        self.recopier()
        self.assertEqual(arbre(self.files), ['OneDrive - Personal/a.txt', 'OneDrive - Travail/b.txt',
                                             'iCloud Drive/c.txt', 'iCloud Drive/d.txt'])

    def test_titre_avec_elision(self):
        self.assertEqual(dem.titre_carte({'fichiers': {'sortes': [ex.ICLOUD_DRIVE]}}),
                         'Vous venez de brancher des fichiers d’iCloud Drive.')

    def test_carte_avec_archives_interieures(self):
        with tempfile.TemporaryDirectory() as interieur:
            archive(Path(interieur) / 'p.zip', {'iCloud Drive/a.txt': b'a'})
            archive(self.point / 'iCloud Drive.zip', {'iCloud Drive Part 1 of 1.zip':
                                                     (Path(interieur) / 'p.zip').read_bytes()})
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        self.assertIn('de fichiers.', carte['texte'])
        self.assertNotIn('0 fichier', carte['texte'])
        fin = self.recopier()
        self.assertIn('1 fichier recopié', fin['phrase'])
        self.assertEqual(arbre(self.files), ['iCloud Drive/a.txt'])


if __name__ == '__main__':
    unittest.main()
