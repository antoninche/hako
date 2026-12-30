"""Rapatrier les photos de Google Photos ou d'iCloud (exports_photos.py, modules/photos_demenager.py).

Les exports sont reconstitués d'après le code d'immich-go v0.32.0 et ses fichiers d'essai (noms des
fiches de Google, colonnes des CSV d'Apple) : ce ne sont pas de vrais exports. Immich est un petit
serveur HTTP d'essai (ServeurDemenageur) qui répond comme Immich v4.0.1 d'après son code : envoi,
lieu (PATCH /api/assets/{id}), albums. Le disque est un dossier provisoire, comme dans
test_photos_import.py.
"""

import email.parser
import email.policy
import http.server
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from test_envoi_photos import ID_LEA, ID_MARC, DockerSql, FilEssai, SessionEssai, contexte_essai, disque_essai, ecrire

import exports_photos as ex
import photos_demenager as dem
import photos_import
from contexte import Refus
from travaux import Interruption

ID_CLE_SQL = '0b8e7c2a-0000-4000-8000-0000000000aa'


def toujours(_):
    return True


# Exports reconstitués --------------------------------------------------------------------------------

def fiche(titre, secondes, **plus):
    contenu = {'title': titre, 'description': '', 'photoTakenTime': {'timestamp': str(secondes)}}
    contenu.update(plus)
    return json.dumps(contenu).encode()


def takeout(chemin, prefixe='Takeout/Google Photos/', autres=()):
    """Une archive de Google : album « Vacances » (2 photos, dont une aussi dans 2023), une photo
    retouchée, un nom long coupé, une vidéo, une photo de la corbeille, une photo sans fiche."""
    with zipfile.ZipFile(chemin, 'w') as archive:
        def mettre(nom, contenu):
            archive.writestr(prefixe + nom, contenu)
        mettre('Vacances/métadonnées.json', json.dumps({'title': 'Vacances', 'description': ''}))
        mettre('Vacances/IMG_0001.jpg', b'photo 1')
        mettre('Vacances/IMG_0001.jpg.json', fiche('IMG_0001.jpg', 1690884000,
                                                   geoData={'latitude': 43.2965, 'longitude': 5.3698}))
        mettre('Vacances/IMG_0002(1).jpg', b'photo 2')
        mettre('Vacances/IMG_0002.jpg.supplemental-metadata(1).json', fiche('IMG_0002.jpg', 1690990200,
                                                                            favorited=True))
        mettre('Photos from 2023/IMG_0001.jpg', b'photo 1')        # la même que dans l'album
        mettre('Photos from 2023/IMG_0001.jpg.supplemental-metadata.json', fiche('IMG_0001.jpg', 1690884000))
        mettre('Photos from 2023/IMG_0003.jpg', b'photo 3')
        mettre('Photos from 2023/IMG_0003-modifié.jpg', b'photo 3 retouchee')
        mettre('Photos from 2023/IMG_0003.jpg.supplemental-me.json', fiche('IMG_0003.jpg', 1684054800))
        long = 'PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL.jpg'
        mettre(f'Photos from 2023/{long}', b'photo longue')
        mettre(f'Photos from 2023/{(long + ".supplemental-metadata")[:46]}.json', fiche(long, 1691000000))
        mettre('Photos from 2023/VID_0004.mp4', b'video 4')
        mettre('Photos from 2023/VID_0004.mp4.supplemental-metadata.json', fiche('VID_0004.mp4', 1687373100,
                                                                                 archived=True))
        mettre('Photos from 2023/IMG_0005.jpg', b'photo 5 corbeille')
        mettre('Photos from 2023/IMG_0005.jpg.supplemental-metadata.json', fiche('IMG_0005.jpg', 1687000000,
                                                                                 trashed=True))
        mettre('Photos from 2023/IMG_0006.jpg', b'photo 6 sans fiche')
        archive.writestr('Takeout/archive_browser.html', b'<html></html>')
        for nom, contenu in autres:
            archive.writestr(nom, contenu)


DETAILS = ('imgName,fileChecksum,favorite,hidden,deleted,originalCreationDate,viewCount,importDate\n'
           'IMG_0101.HEIC,x1,yes,no,no,"Monday December 25,2023 9:15 AM GMT",0,"Monday December 25,2023 9:15 AM GMT"\n'
           'IMG_0102.JPG,x2,no,yes,no,"Monday December 25,2023 6:40 PM GMT",0,x\n'
           'IMG_0103.JPG,x3,no,no,yes,"Sunday March 10,2024 2:05 PM GMT",0,x\n')


def icloud(chemin, partie=(1, 1)):
    """Une archive d'Apple : photo animée (HEIC et MOV), une photo cachée, une supprimée, un album."""
    racine = f'iCloud Photos Part {partie[0]} of {partie[1]}/'
    with zipfile.ZipFile(chemin, 'w') as archive:
        archive.writestr(racine + 'Photos/IMG_0101.HEIC', b'heic 101')
        archive.writestr(racine + 'Photos/IMG_0101.MOV', b'mov 101')
        archive.writestr(racine + 'Photos/IMG_0102.JPG', b'jpg 102')
        archive.writestr(racine + 'Photos/IMG_0103.JPG', b'jpg 103')
        archive.writestr(racine + 'Photos/Photo Details.csv', DETAILS)
        archive.writestr(racine + 'Albums/Noël.csv', 'Images\nIMG_0101.HEIC\nIMG_0102.JPG\n')
        archive.writestr(racine + 'Memories/1. April 2025.csv', 'Images\nIMG_0102.JPG\n')


class ServeurDemenageur:
    """Immich d'essai : POST /api/assets (multipart), PATCH /api/assets/{id}, GET et POST /api/albums,
    PUT /api/albums/{id}/assets. connus : SHA-1 déjà dans le compte ; albums : ceux qui existent."""

    def __init__(self):
        self.recus, self.lieux, self.ajouts, self.creations = [], [], [], []
        self.connus = {}
        self.albums = []            # [{'id', 'albumName', 'ownerId'}]
        self.code_cle = None
        self.panne_apres = None     # nombre d'envois après lequel le serveur ne répond plus
        serveur = self

        class Requete(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _repondre(self, code, corps):
                donnees = json.dumps(corps).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(donnees)))
                self.end_headers()
                self.wfile.write(donnees)

            def _corps(self):
                return self.rfile.read(int(self.headers.get('Content-Length') or 0))

            def do_GET(self):
                if self.path == '/api/albums?isOwned=true':
                    # Comme Immich v4.0.1 : pas de ownerId, le propriétaire en tête de albumUsers.
                    return self._repondre(200, [
                        {'id': a['id'], 'albumName': a['albumName'],
                         'albumUsers': [{'role': 'owner', 'user': {'id': a['ownerId']}}]}
                        for a in serveur.albums])
                return self._repondre(404, {})

            def do_PATCH(self):
                corps = json.loads(self._corps())
                serveur.lieux.append((self.path, corps))
                return self._repondre(200, {'id': self.path.rsplit('/', 1)[1]})

            def do_PUT(self):
                corps = json.loads(self._corps())
                serveur.ajouts.append((self.path, corps['ids']))
                return self._repondre(200, [{'id': i, 'success': True} for i in corps['ids']])

            def do_POST(self):
                corps = self._corps()
                if self.path == '/api/assets/bulk-upload-check':
                    demande = json.loads(corps)['assets']
                    return self._repondre(200, {'results': [
                        {'id': a['id'], 'action': 'reject', 'reason': 'duplicate',
                         'assetId': serveur.connus[a['checksum']]}
                        if a['checksum'] in serveur.connus else {'id': a['id'], 'action': 'accept'}
                        for a in demande]})
                if self.path == '/api/albums':
                    donnees = json.loads(corps)
                    ident = f'b{len(serveur.albums):07d}-0000-4000-8000-000000000000'
                    serveur.albums.append({'id': ident, 'albumName': donnees['albumName'], 'ownerId': ID_MARC})
                    serveur.creations.append(donnees['albumName'])
                    return self._repondre(201, {'id': ident})
                message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    b'Content-Type: ' + self.headers['Content-Type'].encode() + b'\r\n\r\n' + corps)
                champs, fichier = {}, None
                for partie in message.iter_parts():
                    nom = partie.get_param('name', header='content-disposition')
                    if nom == 'assetData':
                        fichier = partie.get_payload(decode=True)
                    else:
                        champs[nom] = partie.get_payload(decode=True).decode()
                serveur.recus.append({'empreinte': self.headers['x-immich-checksum'], 'champs': champs,
                                      'fichier': fichier})
                if serveur.panne_apres is not None and len(serveur.recus) > serveur.panne_apres:
                    self.close_connection = True
                    self.connection.close()
                    return None
                if serveur.code_cle:
                    return self._repondre(serveur.code_cle, {'message': 'Invalid API key'})
                empreinte = self.headers['x-immich-checksum']
                if empreinte in serveur.connus:
                    return self._repondre(200, {'id': serveur.connus[empreinte], 'status': 'duplicate'})
                ident = f'a{len(serveur.recus):07d}-0000-4000-8000-000000000000'
                serveur.connus[empreinte] = ident
                return self._repondre(201, {'id': ident, 'status': 'created'})

        self.http = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Requete)
        self.base = f'http://127.0.0.1:{self.http.server_address[1]}'
        self.fil = threading.Thread(target=self.http.serve_forever, args=(0.05,), daemon=True)
        self.fil.start()

    def arreter(self):
        self.http.shutdown()
        self.http.server_close()

    def par_nom(self):
        return {r['champs']['filename']: r for r in self.recus}


# Reconnaître et lire -----------------------------------------------------------------------------------

class Reconnaitre(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.racine = Path(self.dossier.name)

    def test_archives_par_leur_nom(self):
        takeout(self.racine / 'takeout-20261229T120000Z-001.zip')
        (self.racine / 'Apple').mkdir()
        icloud(self.racine / 'Apple' / 'iCloud Photos Part 1 of 3.zip', (1, 3))
        icloud(self.racine / 'Apple' / 'iCloud Photos Part 3 of 3 (1).zip', (3, 3))
        trouve = ex.reconnaitre(self.racine)
        self.assertEqual([(s.sorte, s.genre) for s in trouve.sources],
                         [('apple', 'zip'), ('apple', 'zip'), ('google', 'zip')])
        self.assertEqual(trouve.sortes(), ['google', 'apple'])
        self.assertEqual(trouve.manquantes(), [(2, 3)])
        resume = trouve.resume()
        self.assertEqual((resume['archives'], resume['dossiers'], resume['manquantes']), (3, 0, [[2, 3]]))
        self.assertNotIn('takeout', json.dumps(resume))         # aucun nom de fichier

    def test_archive_renommee_reconnue_par_son_contenu(self):
        takeout(self.racine / 'photos de maman.zip')
        icloud(self.racine / 'apple.zip')
        with zipfile.ZipFile(self.racine / 'autre.zip', 'w') as archive:
            archive.writestr('notes/a.txt', b'rien')
        trouve = ex.reconnaitre(self.racine)
        self.assertEqual(sorted((s.sorte, s.chemin) for s in trouve.sources),
                         [('apple', 'apple.zip'), ('google', 'photos de maman.zip')])

    def test_dossiers_decompresses(self):
        ecrire(self.racine / 'Export' / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'a.jpg', b'x')
        ecrire(self.racine / 'iCloud Photos Part 1 of 1' / 'Photos' / 'Photo Details.csv', DETAILS.encode())
        trouve = ex.reconnaitre(self.racine)
        self.assertEqual(sorted((s.sorte, s.genre, s.chemin) for s in trouve.sources),
                         [('apple', 'dossier', 'iCloud Photos Part 1 of 1'),
                          ('google', 'dossier', 'Export/Takeout')])

    def test_tgz_compte_et_carte_sans_export(self):
        ecrire(self.racine / 'takeout-20261229T120000Z-001.tgz', b'x')
        trouve = ex.reconnaitre(self.racine)
        self.assertTrue(trouve.vide())
        self.assertEqual(trouve.tgz, 1)

    def test_rien_sur_une_carte_ordinaire(self):
        ecrire(self.racine / 'DCIM' / '100CANON' / 'IMG_0001.JPG', b'x')
        ecrire(self.racine / 'cassee.zip', b'pas une archive')
        self.assertTrue(ex.reconnaitre(self.racine).vide())

    def test_lien_symbolique_pas_suivi(self):
        ailleurs = self.racine.parent / (self.racine.name + '-ailleurs')
        ailleurs.mkdir()
        self.addCleanup(lambda: __import__('shutil').rmtree(ailleurs))
        takeout(ailleurs / 'takeout-20261229T120000Z-001.zip')
        os.symlink(ailleurs / 'takeout-20261229T120000Z-001.zip', self.racine / 'takeout-20261229T120000Z-002.zip')
        os.symlink(ailleurs, self.racine / 'Takeout')
        self.assertTrue(ex.reconnaitre(self.racine).vide())

    def test_arret(self):
        takeout(self.racine / 'takeout-20261229T120000Z-001.zip')
        with self.assertRaises(Interruption):
            ex.reconnaitre(self.racine, lambda: True)


class ArchivesPiegees(unittest.TestCase):
    """Une clé branchée est lue seule : ni tube nommé qui bloque, ni répertoire central énorme."""

    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.racine = Path(self.dossier.name)

    def tearDown(self):
        self.dossier.cleanup()

    def archive(self, nom, entrees, zip64=False):
        chemin = self.racine / nom
        with zipfile.ZipFile(chemin, 'w', allowZip64=True) as archive:
            for rang in range(entrees):
                archive.writestr(f'Takeout/Google Photos/{rang}.jpg', b'')
        if zip64:
            # Comme une grosse archive de Google : la fin ordinaire renvoie vers la fin ZIP64. zipfile
            # ne l'écrit qu'au-delà de 65 535 entrées : la limite est baissée le temps de la réécrire.
            with unittest.mock.patch.object(zipfile, 'ZIP_FILECOUNT_LIMIT', 1):
                with zipfile.ZipFile(chemin, 'a', allowZip64=True) as archive:
                    archive._didModify = True
        return chemin

    def test_taille_annoncee(self):
        with open(self.archive('a.zip', 3), 'rb') as fichier:
            self.assertEqual(ex.taille_annoncee(fichier)[0], 3)
        with open(self.archive('b.zip', 3, zip64=True), 'rb') as fichier:
            self.assertEqual(fichier.read().count(b'PK\x06\x06'), 1)
            self.assertEqual(ex.taille_annoncee(fichier)[0], 3)

    def test_trop_d_entrees_refuse_avant_lecture(self):
        chemin = self.archive('takeout-1.zip', 5)
        with unittest.mock.patch.object(ex, 'ENTREES_MAX', 4):
            with self.assertRaises(zipfile.BadZipFile), \
                    unittest.mock.patch.object(zipfile.ZipFile, '_RealGetContents') as lecture:
                ex._zip(str(chemin))
            lecture.assert_not_called()
        with ex._zip(str(chemin)) as archive:
            self.assertEqual(len(archive.infolist()), 5)

    def test_tube_nomme_refuse_sans_bloquer(self):
        tube = self.racine / 'takeout-1.zip'
        os.mkfifo(tube)
        with self.assertRaises(OSError):
            ex._zip(str(tube))


class Fiches(unittest.TestCase):
    def test_associer(self):
        fiches = {
            'IMG_0001.jpg.json': {'title': 'IMG_0001.jpg'},
            'IMG_0002.jpg.supplemental-metadata(1).json': {'title': 'IMG_0002.jpg'},
            'IMG_0002.jpg.supplemental-metadata.json': {'title': 'IMG_0002.jpg', 'n': 0},
            'IMG_0003.jpg.supplemental-me.json': {'title': 'IMG_0003.jpg'},
            'PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGI.json':
                {'title': 'PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL.jpg'},
            # Même début de nom coupé, mais le titre dit que c'est une autre photo : pas prise.
            'PXL_20230809_203449253.LONG_EXPOSURE-02.ORIG(1).json':
                {'title': 'PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL.png'},
            'renommee.json': {'title': 'Ma photo.jpg'},
        }
        noms = ['IMG_0001.jpg', 'IMG_0002.jpg', 'IMG_0002(1).jpg', 'IMG_0003.jpg', 'IMG_0003-edited.jpg',
                'PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL.jpg', 'Ma photo.jpg', 'IMG_0010.jpg']
        rendu = ex.associer(noms, fiches)
        self.assertIs(rendu['IMG_0001.jpg'], fiches['IMG_0001.jpg.json'])
        self.assertIs(rendu['IMG_0002.jpg'], fiches['IMG_0002.jpg.supplemental-metadata.json'])
        self.assertIs(rendu['IMG_0002(1).jpg'], fiches['IMG_0002.jpg.supplemental-metadata(1).json'])
        self.assertIs(rendu['IMG_0003.jpg'], fiches['IMG_0003.jpg.supplemental-me.json'])
        self.assertIs(rendu['IMG_0003-edited.jpg'], fiches['IMG_0003.jpg.supplemental-me.json'])
        self.assertIs(rendu['PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL.jpg'],
                      fiches['PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGI.json'])
        self.assertIs(rendu['Ma photo.jpg'], fiches['renommee.json'])
        self.assertNotIn('PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL(1).jpg',
                         ex.associer(['PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL(1).jpg'], fiches))
        self.assertNotIn('IMG_0010.jpg', rendu)

    def test_debut_de_nom_court_pas_pris(self):
        # « IMG_1.jpg.json » n'est pas la fiche de « IMG_10.jpg ».
        self.assertEqual(ex.associer(['IMG_10.jpg'], {'IMG_1.jpg.json': {'title': 'IMG_1.jpg'}}), {})

    def test_lire_fiche(self):
        self.assertEqual(ex.lire_fiche(json.dumps({'title': 'Été 2023'}).encode())[0], 'album')
        self.assertEqual(ex.lire_fiche(json.dumps({'albumData': {'title': 'Noël'}}).encode()), ('album', 'Noël'))
        self.assertEqual(ex.lire_fiche(fiche('a.jpg', 12))[0], 'photo')
        self.assertEqual(ex.lire_fiche(b'{pas du json'), (None, None))
        self.assertEqual(ex.lire_fiche(json.dumps({'title': ''}).encode()), (None, None))
        self.assertEqual(ex.lire_fiche(b'[1, 2]'), (None, None))

    def test_date_et_lieu(self):
        self.assertEqual(ex._date_google({'photoTakenTime': {'timestamp': '1690884000'}}), 1690884000)
        self.assertIsNone(ex._date_google({'photoTakenTime': {'timestamp': '0'}}))
        self.assertIsNone(ex._date_google({'photoTakenTime': {'timestamp': 'abc'}}))
        self.assertEqual(ex._lieu_google({'geoData': {'latitude': 0.0, 'longitude': 0.0},
                                          'geoDataExif': {'latitude': 1.5, 'longitude': 2.5}}), (1.5, 2.5))
        self.assertEqual(ex._lieu_google({'geoData': {'latitude': 0.0, 'longitude': 0.0}}), (None, None))
        self.assertEqual(ex._lieu_google({'geoData': {'latitude': 95, 'longitude': 2}}), (None, None))

    def test_date_apple(self):
        def iso(texte):
            secondes = ex.date_apple(texte)
            return None if secondes is None else __import__('datetime').datetime.fromtimestamp(
                secondes, __import__('datetime').timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        self.assertEqual(iso('Saturday June 4,2022 12:11 PM GMT'), '2022-06-04 12:11:00')
        self.assertEqual(iso('Monday December 25,2023 6:40 PM GMT'), '2023-12-25 18:40:00')
        self.assertEqual(iso('Monday December 25,2023 12:05 AM GMT'), '2023-12-25 00:05:00')
        self.assertEqual(iso('Monday December 25,2023 18:30 PM GMT'), '2023-12-25 18:30:00')
        self.assertEqual(iso('Monday December 25, 2023 9:15:07 AM GMT'), '2023-12-25 09:15:07')
        self.assertIsNone(iso('lundi 25 décembre 2023'))
        self.assertIsNone(iso('Monday February 30,2023 9:15 AM GMT'))


class Catalogue(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.racine = Path(self.dossier.name)

    def lire(self):
        trouve = ex.reconnaitre(self.racine)
        ouvertes = ex.ouvrir(self.racine, trouve.sources)
        self.addCleanup(ex.fermer, ouvertes)
        return ex.catalogue(ouvertes), ouvertes

    def test_google(self):
        takeout(self.racine / 'takeout-20261229T120000Z-001.zip')
        cat, _ = self.lire()
        par_chemin = {m.chemin.split('Google Photos/')[1]: m for m in cat.medias}
        self.assertEqual(sorted(par_chemin), sorted([
            'Vacances/IMG_0001.jpg', 'Vacances/IMG_0002(1).jpg', 'Photos from 2023/IMG_0001.jpg',
            'Photos from 2023/IMG_0003.jpg', 'Photos from 2023/IMG_0003-modifié.jpg',
            'Photos from 2023/PXL_20230809_203449253.LONG_EXPOSURE-02.ORIGINAL.jpg',
            'Photos from 2023/VID_0004.mp4', 'Photos from 2023/IMG_0006.jpg']))
        un = par_chemin['Vacances/IMG_0001.jpg']
        self.assertEqual((un.date, un.latitude, un.longitude, un.albums), (1690884000, 43.2965, 5.3698,
                                                                           ('Vacances',)))
        self.assertTrue(par_chemin['Vacances/IMG_0002(1).jpg'].favori)
        self.assertEqual(par_chemin['Photos from 2023/IMG_0003-modifié.jpg'].date, 1684054800)
        video = par_chemin['Photos from 2023/VID_0004.mp4']
        self.assertTrue(video.video and video.archive)
        self.assertEqual(par_chemin['Photos from 2023/IMG_0001.jpg'].albums, ())
        self.assertIsNone(par_chemin['Photos from 2023/IMG_0006.jpg'].date)
        self.assertEqual((cat.albums, cat.corbeille, cat.sans_fiche), (['Vacances'], 1, 1))
        self.assertEqual(cat.compte(), (7, 1))

    def test_dossiers_particuliers_de_google(self):
        g = 'Takeout/Google Fotos/'
        with zipfile.ZipFile(self.racine / 'takeout-20250702T074142Z-1-001.zip', 'w') as archive:
            archive.writestr(g + 'Photos from 2012/metadata.json', json.dumps({'title': 'Photos from 2012'}))
            archive.writestr(g + 'Photos from 2012/A.jpg', b'a')
            archive.writestr(g + 'Sans titre(9)/métadonnées.json',
                             json.dumps({'title': '', 'access': '', 'date': {'timestamp': '0'}}))
            archive.writestr(g + 'Sans titre(9)/B.jpg', b'b')
            archive.writestr(g + 'Sans titre(9)/B.mp4', b'b anime')
            archive.writestr(g + 'Corbeille/C.jpg', b'c')
            archive.writestr(g + 'Archiver/D.jpg', b'd')
            archive.writestr(g + 'Locked Folder/E.jpg', b'e')
        cat, _ = self.lire()
        par_nom = {m.nom: m for m in cat.medias}
        self.assertEqual(sorted(par_nom), ['A.jpg', 'B.jpg', 'B.mp4', 'D.jpg'])
        self.assertEqual(par_nom['A.jpg'].albums, ())
        self.assertEqual(par_nom['B.jpg'].albums, ('Sans titre(9)',))
        self.assertEqual(par_nom['B.mp4'].albums, ())           # vidéo d'une photo animée
        self.assertTrue(par_nom['D.jpg'].archive)
        self.assertEqual((cat.albums, cat.corbeille, cat.verrouillees), (['Sans titre(9)'], 1, 1))

    def test_takeout_2_du_mac_et_takeout_de_drive(self):
        ecrire(self.racine / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'A.jpg', b'a')
        ecrire(self.racine / 'Takeout 2' / 'Google Photos' / 'Photos from 2023' / 'A.jpg.json',
               fiche('A.jpg', 1690884000))
        ecrire(self.racine / 'Takeout 2' / 'Google Photos' / 'Photos from 2023' / 'B.jpg', b'b')
        ecrire(self.racine / 'Autre' / 'Takeout' / 'Drive' / 'scan.jpg', b'scan')
        trouve = ex.reconnaitre(self.racine)
        self.assertEqual(sorted(s.chemin for s in trouve.sources), ['Takeout', 'Takeout 2'])
        cat, _ = self.lire()
        self.assertEqual(sorted((m.nom, m.date) for m in cat.medias), [('A.jpg', 1690884000), ('B.jpg', None)])
        # Le rangement ordinaire saute Google Photos, pas le Takeout de Drive.
        _, ignorer = ex.hors_rangement_ordinaire(self.racine, trouve)
        import envoi_photos
        ordinaires = [p.relative_to(self.racine).as_posix()
                      for p in envoi_photos.lister_medias(self.racine, ignorer=ignorer)]
        self.assertEqual(ordinaires, ['Autre/Takeout/Drive/scan.jpg'])

    def test_apple_a_plat_avec_ses_albums(self):
        ecrire(self.racine / 'Photos' / 'Photo Details.csv', DETAILS.encode())
        ecrire(self.racine / 'Photos' / 'IMG_0101.HEIC', b'heic')
        ecrire(self.racine / 'Albums' / 'Noël.csv', 'Images\nIMG_0101.HEIC\n'.encode())
        ecrire(self.racine / 'DCIM' / '100CANON' / 'IMG_9.JPG', b'appareil')
        trouve = ex.reconnaitre(self.racine)
        self.assertEqual([s.chemin for s in trouve.sources], [''])
        cat, _ = self.lire()
        self.assertEqual([(m.nom, m.albums) for m in cat.medias], [('IMG_0101.HEIC', ('Noël',))])
        _, ignorer = ex.hors_rangement_ordinaire(self.racine, trouve)
        import envoi_photos
        self.assertEqual([p.name for p in envoi_photos.lister_medias(self.racine, ignorer=ignorer)], ['IMG_9.JPG'])

    def test_sans_reconnaissance_regle_par_le_nom_limitee(self):
        ecrire(self.racine / 'Takeout' / 'Google Photos' / 'a.jpg', b'a')
        ecrire(self.racine / 'a' / 'b' / 'c' / 'd' / 'Takeout' / 'Google Photos' / 'b.jpg', b'b')
        _, ignorer = ex.hors_rangement_ordinaire(self.racine, None)
        import envoi_photos
        self.assertEqual([p.name for p in envoi_photos.lister_medias(self.racine, ignorer=ignorer)], ['b.jpg'])

    def test_autres_produits_de_google_pas_pris(self):
        with zipfile.ZipFile(self.racine / 'takeout-20261229T120000Z-001.zip', 'w') as archive:
            archive.writestr('Takeout/Google Photos/Photos from 2023/A.jpg', b'a')
            archive.writestr('Takeout/Drive/Mes documents/scan.jpg', b'scan')
            archive.writestr('Takeout/Drive/Trash/vieux.jpg', b'vieux')
            archive.writestr('Takeout/YouTube et YouTube Music/vidéos/film.mp4', b'film')
        cat, _ = self.lire()
        self.assertEqual([m.nom for m in cat.medias], ['A.jpg'])
        self.assertEqual(cat.corbeille, 0)

    def test_conteneur_d_une_langue_inconnue(self):
        with zipfile.ZipFile(self.racine / 'takeout-20261229T120000Z-001.zip', 'w') as archive:
            archive.writestr('Takeout/Google Kuvat/Photos from 2023/A.jpg', b'a')
            archive.writestr('Takeout/Drive/scan.jpg', b'scan')
        cat, _ = self.lire()
        self.assertEqual([m.nom for m in cat.medias], ['A.jpg'])

    def test_photo_d_avant_1970_et_album_nomme_archive(self):
        with zipfile.ZipFile(self.racine / 'takeout-20261229T120000Z-001.zip', 'w') as archive:
            archive.writestr('Takeout/Google Photos/Archive/metadata.json', json.dumps({'title': 'Archive'}))
            archive.writestr('Takeout/Google Photos/Archive/scan.jpg', b'scan')
            archive.writestr('Takeout/Google Photos/Archive/scan.jpg.json',
                             json.dumps({'title': 'scan.jpg', 'photoTakenTime': {'timestamp': '-315619200'},
                                         'creationTime': {'timestamp': '1690884000'}}))
        cat, _ = self.lire()
        scan = cat.medias[0]
        self.assertEqual((scan.date, scan.archive, scan.albums), (-315619200, False, ('Archive',)))

    def test_fiche_dans_une_autre_partie(self):
        with zipfile.ZipFile(self.racine / 'takeout-20261229T120000Z-001.zip', 'w') as archive:
            archive.writestr('Takeout/Google Photos/Noël/IMG_0001.jpg', b'photo')
        with zipfile.ZipFile(self.racine / 'takeout-20261229T120000Z-002.zip', 'w') as archive:
            archive.writestr('Takeout/Google Photos/Noël/metadata.json', json.dumps({'title': 'Noël'}))
            archive.writestr('Takeout/Google Photos/Noël/IMG_0001.jpg.json', fiche('IMG_0001.jpg', 1703495700))
        cat, _ = self.lire()
        self.assertEqual([(m.nom, m.date, m.albums) for m in cat.medias], [('IMG_0001.jpg', 1703495700, ('Noël',))])

    def test_apple(self):
        icloud(self.racine / 'iCloud Photos Part 1 of 1.zip')
        cat, _ = self.lire()
        par_nom = {m.nom: m for m in cat.medias}
        self.assertEqual(sorted(par_nom), ['IMG_0101.HEIC', 'IMG_0101.MOV', 'IMG_0102.JPG'])
        heic, mov, cachee = par_nom['IMG_0101.HEIC'], par_nom['IMG_0101.MOV'], par_nom['IMG_0102.JPG']
        self.assertEqual((heic.date, heic.favori, heic.albums), (1703495700, True, ('Noël',)))
        self.assertEqual(mov.date, heic.date)                    # la vidéo de la photo animée
        self.assertTrue(cachee.archive)
        self.assertEqual(cachee.albums, ('Noël',))
        self.assertEqual((cat.albums, cat.corbeille), (['Noël'], 1))

    def test_apple_meme_nom_dates_differentes(self):
        icloud(self.racine / 'iCloud Photos Part 1 of 2.zip', (1, 2))
        autre = DETAILS.replace('Monday December 25,2023 9:15 AM', 'Tuesday January 2,2024 9:15 AM')
        with zipfile.ZipFile(self.racine / 'iCloud Photos Part 2 of 2.zip', 'w') as archive:
            archive.writestr('Photos/IMG_0101.HEIC', b'une autre photo')
            archive.writestr('Photos/Photo Details-1.csv', autre)
        cat, _ = self.lire()
        # Chaque partie a sa ligne : chaque photo prend celle de sa partie.
        dates = [m.date for m in cat.medias if m.nom == 'IMG_0101.HEIC']
        self.assertEqual(dates, [1703495700, 1704186900])

    def test_apple_meme_nom_sans_ligne_dans_sa_partie(self):
        icloud(self.racine / 'iCloud Photos Part 1 of 3.zip', (1, 3))
        autre = DETAILS.replace('Monday December 25,2023 9:15 AM', 'Tuesday January 2,2024 9:15 AM')
        with zipfile.ZipFile(self.racine / 'iCloud Photos Part 2 of 3.zip', 'w') as archive:
            archive.writestr('Photos/Photo Details-1.csv', autre)
        with zipfile.ZipFile(self.racine / 'iCloud Photos Part 3 of 3.zip', 'w') as archive:
            archive.writestr('Photos/IMG_0101.HEIC', b'une autre photo')
        cat, _ = self.lire()
        sans_ligne = [m for m in cat.medias if m.nom == 'IMG_0101.HEIC' and m.source == 2]
        self.assertEqual([(m.date, m.favori, m.albums) for m in sans_ligne], [(None, False, ())])
        self.assertEqual(cat.masquees, 1)                       # IMG_0102, masquée chez Apple

    def test_bombe_refusee(self):
        icloud(self.racine / 'iCloud Photos Part 1 of 1.zip')
        cat, ouvertes = self.lire()
        media = next(m for m in cat.medias if m.nom == 'IMG_0102.JPG')
        entree = next(e for e in ouvertes[media.source].entrees(lambda: False) if e.chemin == media.chemin)
        entree.taille = 3        # l'archive annonce moins que ce qu'elle rend
        with self.assertRaises(ex.LectureTropLongue):
            with ouvertes[media.source].ouvrir(entree) as flux:
                flux.read(1000)


# Le module ---------------------------------------------------------------------------------------------

class Rapatrier(unittest.TestCase):
    def setUp(self):
        photos_import._LECTURES.clear()
        dem._EN_COURS.clear()
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.serveur = ServeurDemenageur()
        self.addCleanup(self.serveur.arreter)
        docker = DockerSql()
        docker.reponses.append(('INSERT INTO api_key', [[ID_CLE_SQL]]))
        docker.reponses.append(('DELETE FROM api_key', [[ID_CLE_SQL]]))
        self.docker = docker
        self.fil = FilEssai()
        self.ctx = contexte_essai(self.dossier.name, docker=docker, session=SessionEssai(), fil=self.fil)
        (Path(self.dossier.name) / 'box' / 'immich').mkdir(parents=True, exist_ok=True)
        self.disque = disque_essai(cle='cle-export')
        self.ctx.disques.branches = [self.disque]
        self.point = Path(self.dossier.name) / 'export'
        self.point.mkdir()
        self.ctx.disques.points[self.disque.cle] = self.point

    def lire_disque(self):
        vue = photos_import.lire_disque(self.ctx, self.disque, lambda: False, monte=toujours)
        photos_import._noter(self.disque.cle, **vue)
        return vue

    def rapatrier(self, qui=ID_MARC, arret=lambda: False):
        etapes = []
        resultat = dem.rapatrier(self.ctx, self.disque, qui, 'Marc', lambda **a: etapes.append(a), arret,
                                 monte=toujours, base=self.serveur.base)
        return resultat, etapes

    def test_carte_a_la_place_du_rangement_ordinaire(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        vue = self.lire_disque()
        self.assertEqual(vue['export']['sortes'], ['google'])
        self.assertFalse(photos_import.a_des_photos(vue))
        self.assertEqual(photos_import.cartes(self.ctx), [])
        cartes = dem.cartes(self.ctx)
        self.assertEqual(len(cartes), 1)
        self.assertEqual(cartes[0]['titre'], 'Vous venez de brancher un export de Google Photos.')
        self.assertIn('avec leurs dates et leurs albums', cartes[0]['texte'])
        self.assertEqual([a['id'] for a in cartes[0]['actions']], ['ranger', 'rien', 'debrancher'])
        a_faire = dem.a_faire(self.ctx)
        self.assertEqual(len(a_faire), 1)
        self.assertNotIn('Marc', json.dumps(a_faire))

    def test_carte_ordinaire_sans_export(self):
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_0001.JPG', b'x')
        self.lire_disque()
        self.assertEqual(dem.cartes(self.ctx), [])
        self.assertEqual(len(photos_import.cartes(self.ctx)), 1)

    def test_export_et_autres_photos_sur_le_meme_disque(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_0001.JPG', b'x')
        ecrire(self.point / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'g.jpg', b'g')
        vue = self.lire_disque()
        self.assertEqual((vue['photos'], vue['videos']), (1, 0))   # le DCIM seul, pas l'export
        self.assertEqual(len(photos_import.cartes(self.ctx)), 1)
        self.assertEqual(len(dem.cartes(self.ctx)), 1)

    def test_export_decompresse_seul_pas_de_carte_ordinaire(self):
        ecrire(self.point / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'g.jpg', b'g')
        ecrire(self.point / 'Takeout' / 'Google Photos' / 'Photos from 2023' / 'g.jpg.json',
               fiche('g.jpg', 1690884000))
        vue = self.lire_disque()
        self.assertEqual((vue['photos'], vue['videos']), (0, 0))
        self.assertEqual(photos_import.cartes(self.ctx), [])
        self.assertEqual(len(dem.cartes(self.ctx)), 1)

    def test_apple_a_la_racine_pas_de_carte_ordinaire(self):
        ecrire(self.point / 'Photos' / 'Photo Details.csv', DETAILS.encode())
        ecrire(self.point / 'Photos' / 'IMG_0101.HEIC', b'heic')
        self.lire_disque()
        self.assertEqual(photos_import.cartes(self.ctx), [])
        self.assertEqual(dem.cartes(self.ctx)[0]['titre'], 'Vous venez de brancher un export d’iCloud.')

    def test_tgz_et_photos_ordinaires(self):
        ecrire(self.point / 'takeout-20261229T120000Z-001.tgz', b'x')
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_0001.JPG', b'x')
        self.lire_disque()
        self.assertEqual(len(photos_import.cartes(self.ctx)), 1)     # les photos du DCIM se rangent
        self.assertIn('.tgz', dem.cartes(self.ctx)[0]['texte'])

    def test_carte_previent_du_manque_de_place(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.lire_disque()
        with unittest.mock.patch.object(dem, 'place_libre', return_value=dem.MARGE + 1):
            texte = dem.cartes(self.ctx)[0]['texte']
        self.assertIn('elle range ce qui tient', texte)
        self.assertIn('ranger', [a['id'] for a in dem.cartes(self.ctx)[0]['actions']])

    def test_carte_de_copie_cachee_pendant_le_rangement(self):
        import photos_export
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        with unittest.mock.patch.object(dem, 'rapatrier', return_value={'phrase': 'ok', 'nombres': {}}):
            dem.agir(self.ctx, carte['id'], 'ranger', None, {'qui': ID_MARC})
            self.assertEqual([c for c in photos_export.cartes(self.ctx)], [])
            self.assertEqual(photos_import.cartes(self.ctx), [])
            self.assertEqual(dem.cartes(self.ctx)[0]['actions'], [])
            self.fil.finir()

    def test_rien_pour_l_instant_ne_cache_que_l_export(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        ecrire(self.point / 'DCIM' / '100CANON' / 'IMG_0001.JPG', b'x')
        self.lire_disque()
        dem.agir(self.ctx, dem.cartes(self.ctx)[0]['id'], 'rien', None, {})
        self.assertEqual(dem.cartes(self.ctx), [])
        self.assertEqual(len(photos_import.cartes(self.ctx)), 1)

    def test_recherche_trop_longue(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        with unittest.mock.patch.object(photos_import, 'reconnaitre_export', return_value=None):
            self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        self.assertIn('peut-être', carte['titre'])
        self.assertIn('ranger', [a['id'] for a in carte['actions']])
        fin, _ = self.rapatrier()                                    # le rangement cherche sans limite
        self.assertEqual(fin['nombres']['photos'], 6)

    def test_etat_d_avant_remis(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.lire_disque()
        photos_import._noter(self.disque.cle, etat=photos_import.BEAUCOUP)
        photos_import.marquer_rangement(self.disque.cle, demenagement=True)
        photos_import._remettre(self.disque.cle)
        vue = photos_import.lecture(self.disque)
        self.assertEqual(vue['etat'], photos_import.BEAUCOUP)
        self.assertNotIn('demenagement', vue)

    def test_pleine_mais_deja_dans_immich(self):
        # Deuxième passage avec la HAKO presque pleine : tout est reconnu « déjà là », rien n'est envoyé.
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.rapatrier()
        envoyes = len(self.serveur.recus)
        with unittest.mock.patch.object(dem, 'place_libre', return_value=dem.MARGE + 1):
            fin, _ = self.rapatrier()
        self.assertEqual(len(self.serveur.recus), envoyes)
        self.assertEqual(fin['nombres']['deja_la'], 7)

    def test_masquees_comptees_a_l_envoi(self):
        icloud(self.point / 'iCloud Photos Part 1 of 1.zip')
        fin, _ = self.rapatrier()
        self.assertIn('1 photo masquée chez Apple', fin['phrase'])
        fin, _ = self.rapatrier()
        self.assertNotIn('masquée', fin['phrase'])

    def test_seulement_du_tgz(self):
        ecrire(self.point / 'takeout-20261229T120000Z-001.tgz', b'x')
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        self.assertIn('.tgz', carte['texte'])
        self.assertNotIn('ranger', [a['id'] for a in carte['actions']])

    def test_google_de_bout_en_bout(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        fin, etapes = self.rapatrier()
        recus = self.serveur.par_nom()
        # IMG_0001 est deux fois dans l'export (album et année) : envoyée une fois, dans les deux.
        self.assertEqual(len(self.serveur.recus), 7)
        self.assertEqual(recus['IMG_0001.jpg']['champs']['fileCreatedAt'], '2023-08-01T10:00:00.000+00:00')
        self.assertEqual(recus['IMG_0002(1).jpg']['champs'].get('isFavorite'), 'true')
        self.assertEqual(recus['VID_0004.mp4']['champs'].get('visibility'), 'archive')
        self.assertNotIn('IMG_0005.jpg', recus)
        self.assertEqual(recus['IMG_0003-modifié.jpg']['fichier'], b'photo 3 retouchee')
        self.assertEqual(len(self.serveur.lieux), 1)
        self.assertEqual(self.serveur.lieux[0][1], {'latitude': 43.2965, 'longitude': 5.3698})
        self.assertEqual(self.serveur.creations, ['Vacances'])
        self.assertEqual(len(self.serveur.ajouts), 1)
        self.assertEqual(len(self.serveur.ajouts[0][1]), 2)
        self.assertEqual(fin['nombres'], {'photos': 6, 'videos': 1, 'deja_la': 0, 'refusees': 0, 'illisibles': 0,
                                          'albums': 1, 'corbeille': 1})
        self.assertEqual(fin['phrase'], 'C’est fait\u00a0: 6 photos et 1 vidéo rangées chez Marc, avec 1 album. '
                                        '1 photo de la corbeille a été laissée de côté. '
                                        'Vous pouvez retirer le disque.')
        self.assertEqual(self.ctx.disques.ejectes, ['cle-export'])
        self.assertEqual(self.docker.cles(), (1, 1))
        self.assertIn({'etape': 'Albums', 'phrase': 'La HAKO range les photos dans leurs albums.'}, etapes)
        journal = json.dumps(self.ctx.lignes_journal, ensure_ascii=False)
        self.assertNotIn('IMG_', journal)
        self.assertNotIn('Marc', journal)

    def test_recommencer_ne_range_pas_deux_fois(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.rapatrier()
        fin, _ = self.rapatrier()
        self.assertEqual(fin['nombres']['photos'] + fin['nombres']['videos'], 0)
        self.assertEqual(fin['nombres']['deja_la'], 7)
        self.assertEqual(self.serveur.creations, ['Vacances'])      # l'album existant est repris
        self.assertTrue(fin['phrase'].startswith('Toutes ces photos étaient déjà chez Marc, rangées dans 1 album.'),
                        fin['phrase'])

    def test_apple_de_bout_en_bout(self):
        icloud(self.point / 'iCloud Photos Part 1 of 2.zip', (1, 2))
        fin, _ = self.rapatrier()
        recus = self.serveur.par_nom()
        self.assertEqual(sorted(recus), ['IMG_0101.HEIC', 'IMG_0101.MOV', 'IMG_0102.JPG'])
        self.assertEqual(recus['IMG_0101.HEIC']['champs']['fileCreatedAt'], '2023-12-25T09:15:00.000+00:00')
        self.assertEqual(recus['IMG_0101.MOV']['champs']['fileCreatedAt'], '2023-12-25T09:15:00.000+00:00')
        self.assertEqual(recus['IMG_0102.JPG']['champs'].get('visibility'), 'archive')
        self.assertEqual(self.serveur.creations, ['Noël'])
        self.assertIn('Il manque encore une partie de l’export d’Apple.', fin['phrase'])
        self.assertEqual(fin['nombres']['corbeille'], 1)

    def test_hako_pleine(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        with unittest.mock.patch.object(dem, 'place_libre', return_value=dem.MARGE - 1):
            with self.assertRaises(Refus) as refus:
                self.rapatrier()
        self.assertIn('rien n’a été rangé', refus.exception.message)
        self.assertEqual(refus.exception.statut, 507)
        self.assertEqual(self.serveur.recus, [])
        self.assertEqual(self.ctx.disques.ejectes, ['cle-export'])

    def test_place_regardee_pendant_l_envoi(self):
        # Assez au départ pour 3 photos de 7 octets, puis la place réelle baisse.
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        mesures = iter([dem.MARGE + 30, dem.MARGE + 30, dem.MARGE + 9, dem.MARGE + 2])
        with unittest.mock.patch.object(dem, 'place_libre', side_effect=lambda ctx: next(mesures, dem.MARGE)):
            with self.assertRaises(Refus) as refus:
                self.rapatrier()
        self.assertIn('La HAKO n’a plus de place pour les photos', refus.exception.message)
        self.assertIn('Celles qui sont rangées le restent', refus.exception.message)
        self.assertGreater(len(self.serveur.recus), 0)
        self.assertLess(len(self.serveur.recus), 8)
        self.assertEqual(self.docker.cles(), (1, 1))

    def test_coupure_pendant_le_lieu(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        vrai = dem.envoi_photos.appel_cle

        def appel(cle, methode, chemin, *a, **k):
            if methode == 'PATCH':
                raise dem.Echec('photos : immich ne répond pas')
            return vrai(cle, methode, chemin, *a, **k)
        with unittest.mock.patch.object(dem.envoi_photos, 'appel_cle', side_effect=appel):
            fin, _ = self.rapatrier()
        self.assertEqual(fin['nombres']['photos'], 6)                # rangées quand même, sans lieu

    def test_disque_retire_pendant_la_lecture(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        with unittest.mock.patch.object(photos_import, 'toujours_la', return_value=False):
            with self.assertRaises(Interruption) as interruption:
                self.rapatrier()
        self.assertNotIn('à votre demande', str(interruption.exception))
        self.assertIn('Rien n’a été rangé', str(interruption.exception))

    def test_toutes_les_archives_illisibles(self):
        ecrire(self.point / 'takeout-20261229T120000Z-001.zip', b'PK\x03\x04 abime')
        with self.assertRaises(Refus) as refus:
            self.rapatrier()
        self.assertIn('Téléchargez-les à nouveau', refus.exception.message)

    def test_deux_fois_le_meme_disque(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        with unittest.mock.patch.object(dem, 'rapatrier', return_value={'phrase': 'ok', 'nombres': {}}):
            dem.agir(self.ctx, carte['id'], 'ranger', None, {'qui': ID_MARC})
            with self.assertRaises(Refus) as refus:
                dem.agir(self.ctx, carte['id'], 'ranger', None, {'qui': ID_MARC})
            self.assertEqual(refus.exception.statut, 409)
            self.assertIn(self.disque.cle, dem._EN_COURS)          # le premier rangement reste marqué
            self.assertEqual(photos_import.lecture(self.disque)['etat'], photos_import.RANGEMENT)
            self.fil.finir()
        self.assertEqual(dem._EN_COURS, set())
        self.assertEqual(photos_import.lecture(self.disque)['etat'], photos_import.LUE)

    def test_arret_remplit_quand_meme_les_albums(self):
        # Arrêt juste avant la dernière photo : la copie de IMG_0001 dans « Vacances » est déjà vue.
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        etapes = []

        def arret():
            return any(e.get('fait') == 6 for e in etapes)
        with self.assertRaises(Interruption) as interruption:
            dem.rapatrier(self.ctx, self.disque, ID_MARC, 'Marc', lambda **a: etapes.append(a), arret,
                          monte=toujours, base=self.serveur.base)
        self.assertIn('Le rangement s’est arrêté', str(interruption.exception))
        self.assertEqual(len(self.serveur.recus), 6)
        self.assertEqual(self.serveur.creations, ['Vacances'])
        self.assertEqual(self.docker.cles(), (1, 1))
        self.assertIn('photos rapatriées', Path(self.dossier.name, 'journal.json').read_text())

    def test_cle_refusee(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.serveur.code_cle = 401
        with self.assertRaises(Refus) as refus:
            self.rapatrier()
        self.assertIn('La HAKO n’a pas pu ranger ces photos', refus.exception.message)
        self.assertEqual(self.ctx.disques.ejectes, ['cle-export'])

    def test_immich_ne_repond_plus(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.serveur.panne_apres = 2
        with self.assertRaises(Refus) as refus:
            self.rapatrier()
        self.assertIn('L’application des photos ne répond plus', refus.exception.message)

    def test_archive_abimee(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        ecrire(self.point / 'takeout-20261229T120000Z-002.zip', b'PK\x03\x04 abime')
        fin, _ = self.rapatrier()
        self.assertIn('Un fichier de l’export ne se lit pas', fin['phrase'])

    def test_agir_lance_le_travail(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        with unittest.mock.patch.object(dem, 'rapatrier', return_value={'phrase': 'ok', 'nombres': {}}) as faux:
            reponse = dem.agir(self.ctx, carte['id'], 'ranger', None, {'qui': ID_MARC})
            self.assertEqual(reponse['message'], dem.MESSAGE_COMMENCE)
            self.assertEqual(dem.cartes(self.ctx)[0]['etat']['phrase'], 'Rangement en cours.')
            self.fil.finir()
        self.assertEqual(faux.call_args[0][2:4], (ID_MARC, 'Marc'))
        self.assertEqual(dem._EN_COURS, set())

    def test_agir_personne_inconnue(self):
        takeout(self.point / 'takeout-20261229T120000Z-001.zip')
        self.lire_disque()
        carte = dem.cartes(self.ctx)[0]
        with self.assertRaises(Refus):
            dem.agir(self.ctx, carte['id'], 'ranger', None, {'qui': ID_LEA.replace('7', '8')})


class Textes(unittest.TestCase):
    def test_parties(self):
        self.assertEqual(dem.texte_parties([(2, 3)]), 'Il manque la partie 2 sur 3. ')
        self.assertEqual(dem.texte_parties([(2, 4), (3, 4)]), 'Il manque les parties 2 et 3 sur 4. ')
        self.assertEqual(dem.texte_parties([]), '')

    def test_phrases_de_fin(self):
        fin = dem.phrase_fin({'photos': 1, 'manquantes': 2}, 'Marc', 'oui')
        self.assertIn('Il manque encore 2 parties de l’export d’Apple.', fin)
        self.assertTrue(dem.phrase_fin({'refusees': 2}, 'Marc', 'oui').startswith(
            'Aucune photo n’a pu être rangée chez Marc. 2 fichiers n’ont pas pu être rangés'))
        self.assertIn('1 photo masquée chez Apple est dans l’archive', dem.phrase_fin({'photos': 3, 'masquees': 1},
                                                                                     'Marc', 'oui'))
        carte = dem.texte_carte({'export': {'manquantes': [[2, 4], [3, 4]]}})
        self.assertIn('celles qui manquent pourront', carte)

    def test_titres(self):
        self.assertEqual(dem.titre_carte(['apple']), 'Vous venez de brancher un export d’iCloud.')
        self.assertEqual(dem.titre_carte(['google', 'apple']),
                         'Vous venez de brancher un export de Google Photos et d’iCloud.')


if __name__ == '__main__':
    unittest.main()
