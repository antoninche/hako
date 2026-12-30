"""Envoi de photos dans Immich (envoi_photos.py) : extensions, lecture d'un disque, corps envoyé, réponses.

Immich est remplacé par un petit serveur HTTP d'essai, sur 127.0.0.1 (ServeurImmich ci-dessous) : il lit
le corps multipart reçu et répond comme Immich v4.0.1 d'après son code (201 « created », 200
« duplicate » ; docs/chantier/preparation/api-immich.md, partie 5). Réponses reconstituées, non
relevées sur une vraie HAKO. Les fichiers sont de vrais fichiers, dans des dossiers provisoires.
Les aides d'essai de ce fichier servent aussi à test_photos_import.py et test_photos_export.py.
"""

import email.parser
import email.policy
import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path

from commun import ID_RESPONSABLE, PRENOM, DisqueEssai, DisquesEssai, DockerEssai, HorlogeMur, ImmichEssai

import envoi_photos
from contexte import BaseImmich, Chemins, Contexte
from disques import EJECTE, ErreurDisque, Partition
from reglages import Historique, Reglages
from travaux import Interruption, Travaux

ID_LEA = ID_RESPONSABLE
ID_MARC = '3f2a1b0c-9d8e-4f7a-8b6c-5d4e3f2a1b0c'
ID_ALBUM = '5b6c7d8e-1a2b-4c3d-9e8f-0a1b2c3d4e5f'


# Aides d'essai ----------------------------------------------------------------------------------------

class ServeurImmich:
    """Un serveur HTTP sur 127.0.0.1 qui répond comme POST /api/assets et PUT /api/albums/{id}/assets.

    connus : SHA-1 déjà dans le compte (réponse 200 « duplicate ») ; refuses : noms refusés (400) ;
    code_cle : code rendu à tout envoi (401 pour une clé refusée), ou None.
    """

    def __init__(self):
        self.recus = []
        self.albums = []
        self.connus = {}
        self.refuses = set()
        self.code_cle = None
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

            def do_POST(self):
                corps = self.rfile.read(int(self.headers['Content-Length']))
                message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    b'Content-Type: ' + self.headers['Content-Type'].encode() + b'\r\n\r\n' + corps)
                champs, fichier, nom_partie = {}, None, None
                for partie in message.iter_parts():
                    nom = partie.get_param('name', header='content-disposition')
                    if nom == 'assetData':
                        fichier, nom_partie = partie.get_payload(decode=True), partie.get_filename()
                    else:
                        champs[nom] = partie.get_payload(decode=True).decode()
                serveur.recus.append({'cle': self.headers['x-api-key'],
                                      'empreinte': self.headers['x-immich-checksum'],
                                      'champs': champs, 'fichier': fichier, 'nom_partie': nom_partie,
                                      'longueur': len(corps)})
                if serveur.code_cle:
                    return self._repondre(serveur.code_cle, {'message': 'Invalid API key'})
                if champs.get('filename') in serveur.refuses:
                    return self._repondre(400, {'message': 'Unsupported file type'})
                empreinte = self.headers['x-immich-checksum']
                if empreinte in serveur.connus:
                    return self._repondre(200, {'id': serveur.connus[empreinte], 'status': 'duplicate'})
                ident = f'a{len(serveur.recus):07d}-0000-4000-8000-000000000000'
                serveur.connus[empreinte] = ident
                return self._repondre(201, {'id': ident, 'status': 'created'})

            def do_PUT(self):
                corps = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                serveur.albums.append((self.path, self.headers['x-api-key'], corps))
                self._repondre(200, [{'id': i, 'success': True} for i in corps['ids']])

        self.http = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Requete)
        self.base = f'http://127.0.0.1:{self.http.server_address[1]}'
        self.fil = threading.Thread(target=self.http.serve_forever, args=(0.05,), daemon=True)
        self.fil.start()

    def arreter(self):
        self.http.shutdown()
        self.http.server_close()


class ImmichPersonnes(ImmichEssai):
    """La session : GET /api/admin/users rend Léa (responsable) et Marc (forme lue dans le code v4.0.1)."""

    def __init__(self):
        super().__init__()
        self.utilisateurs = [
            {'id': ID_LEA, 'email': 'lea@hako.local', 'name': PRENOM, 'isAdmin': True, 'storageLabel': 'lea',
             'createdAt': '2026-12-20T10:00:00.000Z'},
            {'id': ID_MARC, 'email': 'marc@hako.local', 'name': 'Marc', 'isAdmin': False, 'storageLabel': 'marc',
             'createdAt': '2026-12-20T10:05:00.000Z'}]
        self.panne = False

    def appel(self, methode, chemin, corps=None, jeton=None, delai=60):
        if chemin.startswith('/api/admin/users'):
            self.appels.append((methode, chemin, jeton))
            return (500, None) if self.panne else (200, self.utilisateurs)
        return super().appel(methode, chemin, corps, jeton, delai)


class SessionEssai:
    def __init__(self, immich=None):
        self.immich = immich or ImmichPersonnes()
        self.id_compte = ID_LEA
        self.prenom = PRENOM


class DockerSql(DockerEssai):
    """DockerEssai, plus des réponses de psql préparées : (morceau de la requête, lignes)."""

    def __init__(self):
        super().__init__()
        self.reponses = []

    def lancer(self, *arguments, env=None, entree=None, delai=180):
        for morceau, lignes in self.reponses:
            if morceau in (entree or ''):
                self.lancements.append((arguments, entree))
                sortie = ''.join('\x1f'.join(ligne) + '\0' for ligne in lignes)
                return subprocess.CompletedProcess(arguments, 0, sortie, '')
        return super().lancer(*arguments, env=env, entree=entree, delai=delai)

    def cles(self):
        """(créées, retirées) : nombre d'INSERT et de DELETE dans api_key."""
        textes = [e or '' for _, e in self.lancements]
        return (sum('INSERT INTO api_key' in t for t in textes),
                sum('DELETE FROM api_key WHERE id' in t for t in textes))


@dataclass
class DisquePhotos(DisqueEssai):
    """Comme disques.Disque : avec protege (loquet d'une carte mémoire)."""

    protege: bool = False


def disque_essai(cle='cle-carte', systeme='exfat', taille=64 * 10 ** 9, protege=False):
    partition = Partition('sda1', systeme, 'CANON', '1234-ABCD', taille)
    return DisquePhotos('sda', cle, 'Lecteur de cartes', taille, [partition], partition, protege)


class DisquesPhotos(DisquesEssai):
    """ctx.disques : monter() rend le dossier provisoire du disque ; ejecter() et place() notent."""

    def __init__(self):
        super().__init__()
        self.montes = []
        self.ejectes = []
        self.libre = 10 ** 12
        self.panne_ouverture = None
        self.panne_ejection = None     # message de l'ErreurDisque levée par ejecter()

    def monter(self, disque, ecriture=False):
        if self.panne_ouverture:
            raise self.panne_ouverture
        self.montes.append((disque.cle, ecriture))
        return self.points[disque.cle]

    def ejecter(self, disque):
        if self.panne_ejection:
            raise ErreurDisque(self.panne_ejection, 'essai')
        self.ejectes.append(disque.cle)
        return EJECTE

    def place(self, point):
        return 2 * 10 ** 12, self.libre


class FilEssai:
    """demarrer_fil de Travaux : garde le travail sans le lancer (lancer() rend aussitôt)."""

    def __init__(self):
        self.cibles = []

    def __call__(self, cible):
        self.cibles.append(cible)

    def finir(self):
        while self.cibles:
            self.cibles.pop(0)()


def contexte_essai(dossier, docker=None, disques=None, session=None, fil=None):
    """Un vrai Contexte : base d'Immich par DockerSql, réglages, historique et travaux dans dossier."""
    dossier = Path(dossier)
    horloge = HorlogeMur()
    lignes = []
    docker = docker or DockerSql()
    travaux = Travaux(dossier / 'travaux.json', horloge, lignes.append, fil or (lambda cible: cible()))
    ctx = Contexte(base=BaseImmich(docker, lignes.append, passage='a1b2c3'), docker=docker, nextcloud=None,
                   reglages=Reglages(dossier / 'reglages.json'),
                   historique=Historique(dossier / 'journal.json', horloge), travaux=travaux,
                   disques=disques or DisquesPhotos(),
                   chemins=Chemins.depuis(dossier / 'box', dossier / 'etat', dossier / 'disques'),
                   horloge=horloge, journal=lignes.append, session=session)
    ctx.lignes_journal = lignes
    return ctx


def ecrire(chemin, contenu=b'photo'):
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_bytes(contenu)
    return chemin


def carte_sd(racine):
    """Une carte d'appareil photo : 2 photos et 1 vidéo, et ce qu'un ordinateur y laisse."""
    racine = Path(racine)
    ecrire(racine / 'DCIM' / '100CANON' / 'IMG_0001.JPG', b'jpeg 1')
    ecrire(racine / 'DCIM' / '100CANON' / 'IMG_0002.CR3', b'raw 2')
    ecrire(racine / 'DCIM' / '100CANON' / 'MVI_0003.MOV', b'video 3')
    ecrire(racine / 'DCIM' / '100CANON' / 'MVI_0003.THM', b'vignette')
    ecrire(racine / 'DCIM' / '100CANON' / '._IMG_0001.JPG', b'macos')
    ecrire(racine / '.Trashes' / '501' / 'IMG_9999.JPG', b'corbeille')
    ecrire(racine / 'System Volume Information' / 'x.jpg', b'windows')
    ecrire(racine / 'notes.txt', b'texte')
    return racine


# Essais ----------------------------------------------------------------------------------------------

class Extensions(unittest.TestCase):
    def test_photos_videos_et_le_reste(self):
        for nom in ('IMG_0001.JPG', 'photo.heic', 'P1000.RW2', 'scan.tiff', 'image.jxl'):
            self.assertTrue(envoi_photos.est_media(nom), nom)
            self.assertFalse(envoi_photos.est_video(nom), nom)
        for nom in ('MVI_0003.MOV', 'clip.mp4', '00001.MTS', 'film.mkv'):
            self.assertTrue(envoi_photos.est_video(nom), nom)
        for nom in ('photo.xmp', 'MVI_0003.THM', 'GL010001.LRV', 'notes.txt', '._IMG_0001.JPG', 'jpg', ''):
            self.assertFalse(envoi_photos.est_media(nom), nom)

    def test_listes_sans_point_commun(self):
        self.assertFalse(envoi_photos.EXTENSIONS_PHOTOS & envoi_photos.EXTENSIONS_VIDEOS)
        for extension in envoi_photos.EXTENSIONS_PHOTOS | envoi_photos.EXTENSIONS_VIDEOS:
            self.assertRegex(extension, r'^\.[a-z0-9]+$')


class LectureDUnDisque(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.racine = carte_sd(Path(self.dossier.name) / 'carte')

    def test_photos_triees_sans_fichiers_caches(self):
        trouves = envoi_photos.lister_medias(self.racine)
        self.assertEqual([p.relative_to(self.racine).as_posix() for p in trouves],
                         ['DCIM/100CANON/IMG_0001.JPG', 'DCIM/100CANON/IMG_0002.CR3',
                          'DCIM/100CANON/MVI_0003.MOV'])
        self.assertEqual(envoi_photos.compter_medias(self.racine), (2, 1))

    def test_aucun_lien_suivi(self):
        dehors = Path(self.dossier.name) / 'dehors'
        ecrire(dehors / 'secret.jpg', b'hors du disque')
        os.symlink(dehors / 'secret.jpg', self.racine / 'lien.jpg')
        os.symlink(dehors, self.racine / 'DCIM' / 'lien-dossier')
        noms = [p.name for p in envoi_photos.lister_medias(self.racine)]
        self.assertNotIn('lien.jpg', noms)
        self.assertNotIn('secret.jpg', noms)
        self.assertEqual(len(noms), 3)

    def test_arret_demande(self):
        with self.assertRaises(Interruption):
            envoi_photos.lister_medias(self.racine, lambda: True)

    def test_disque_vide_ou_absent(self):
        self.assertEqual(envoi_photos.lister_medias(Path(self.dossier.name) / 'rien'), [])
        self.assertEqual(envoi_photos.compter_medias(Path(self.dossier.name) / 'rien'), (0, 0))


class CorpsEnvoye(unittest.TestCase):
    def test_champs_et_nom_de_la_partie(self):
        borne = 'hakos0123'
        tete = envoi_photos.tete_multipart(borne, 'Noël "chez" Léa.JPG', '2026-12-25T10:00:00.000+00:00')
        corps = tete + b'contenu' + envoi_photos.fin_multipart(borne)
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            f'Content-Type: multipart/form-data; boundary={borne}\r\n\r\n'.encode() + corps)
        parties = {p.get_param('name', header='content-disposition'): p for p in message.iter_parts()}
        self.assertEqual(list(parties), ['fileCreatedAt', 'fileModifiedAt', 'filename', 'assetData'])
        self.assertEqual(parties['filename'].get_payload(decode=True).decode(), 'Noël "chez" Léa.JPG')
        self.assertEqual(parties['assetData'].get_filename(), 'No_l _chez_ L_a.JPG')
        self.assertEqual(parties['assetData'].get_payload(decode=True), b'contenu')

    def test_date_folle(self):
        self.assertEqual(envoi_photos.date_iso(0), '1970-01-01T00:00:00.000+00:00')
        self.assertEqual(envoi_photos.date_iso(10 ** 20), '1970-01-01T00:00:00.000+00:00')

    def test_reponses_d_immich(self):
        lire = envoi_photos.lire_reponse
        self.assertEqual(lire(201, {'id': 'x', 'status': 'created'}), ('envoyee', 'x'))
        self.assertEqual(lire(200, {'id': 'y', 'status': 'duplicate'}), ('deja_la', 'y'))
        self.assertEqual(lire(401, {'message': 'Invalid API key'}), ('cle', None))
        self.assertEqual(lire(400, {'message': 'Unsupported file type'}), ('refusee', None))
        self.assertEqual(lire(500, None), ('refusee', None))

    def test_phrases(self):
        self.assertEqual(envoi_photos.photos_rangees(1), '1 photo rangée')
        self.assertEqual(envoi_photos.photos_rangees(2140, 12431),
                         '2\u202f140 photos rangées sur 12\u202f431.')


class Envoi(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.serveur = ServeurImmich()
        self.addCleanup(self.serveur.arreter)
        self.docker = DockerSql()
        self.ctx = contexte_essai(self.dossier.name, self.docker)
        racine = carte_sd(Path(self.dossier.name) / 'carte')
        self.fichiers = envoi_photos.lister_medias(racine)
        self.avancements = []

    def avancement(self, **valeurs):
        self.avancements.append(valeurs)

    def envoyer(self, fichiers=None, arret=lambda: False, album=None):
        return envoi_photos.envoyer(self.ctx, ID_MARC, self.fichiers if fichiers is None else fichiers,
                                    self.avancement, arret, album=album, base=self.serveur.base)

    def test_envoi_doublons_et_illisibles(self):
        deja = hashlib.sha1(b'raw 2', usedforsecurity=False).hexdigest()
        self.serveur.connus[deja] = 'existante-0000'
        manquant = Path(self.dossier.name) / 'carte' / 'DCIM' / 'disparu.jpg'
        resultat = self.envoyer(self.fichiers + [manquant])
        self.assertEqual(resultat, {'envoyees': 2, 'deja_la': 1, 'refusees': 0, 'illisibles': 1})
        recu = self.serveur.recus[0]
        self.assertEqual(recu['fichier'], b'jpeg 1')
        self.assertEqual(recu['champs']['filename'], 'IMG_0001.JPG')
        self.assertEqual(recu['empreinte'], hashlib.sha1(b'jpeg 1', usedforsecurity=False).hexdigest())
        self.assertRegex(recu['champs']['fileCreatedAt'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00$')
        # La clé temporaire : créée pour Marc, empreinte SHA-256 du secret reçu par Immich, retirée.
        self.assertEqual(self.docker.cles(), (1, 1))
        valeurs = self.docker.valeurs(0)
        self.assertEqual(valeurs['compte'], ID_MARC)
        self.assertEqual(valeurs['permissions'], 'asset.upload')
        self.assertEqual(valeurs['nom'], 'hakos-import-a1b2c3')
        self.assertEqual(valeurs['empreinte'], hashlib.sha256(recu['cle'].encode()).hexdigest())
        self.assertEqual({r['cle'] for r in self.serveur.recus}, {recu['cle']})
        self.assertEqual(self.avancements[-1]['phrase'], '4 photos rangées sur 4.')
        for ligne in self.ctx.lignes_journal:
            self.assertNotIn(recu['cle'], ligne)
            self.assertNotIn('IMG_', ligne)

    def test_plus_de_place_l_envoi_s_arrete(self):
        # Un disque rempli jusqu'au bout arrêterait les bases d'Immich et de Nextcloud.
        tailles = []

        def tient(taille):
            tailles.append(taille)
            return len(tailles) < 2
        with self.assertRaises(envoi_photos.EchecEnvoi) as echec:
            envoi_photos.envoyer(self.ctx, ID_MARC, self.fichiers, self.avancement, lambda: False,
                                 base=self.serveur.base, tient=tient)
        self.assertEqual(len(self.serveur.recus), 1)
        self.assertEqual(echec.exception.resultat['envoyees'], 1)
        self.assertTrue(echec.exception.phrase.startswith('La HAKO n’a plus de place pour les photos'))
        self.assertIn('1 photo rangée sur 3.', echec.exception.phrase)
        self.assertEqual(self.docker.cles(), (1, 1))     # la clé temporaire est retirée

    def test_refus_d_immich(self):
        self.serveur.refuses.add('MVI_0003.MOV')
        self.assertEqual(self.envoyer(), {'envoyees': 2, 'deja_la': 0, 'refusees': 1, 'illisibles': 0})

    def test_album(self):
        resultat = self.envoyer(album=ID_ALBUM)
        self.assertEqual(resultat['hors_album'], 0)
        chemin, cle, corps = self.serveur.albums[0]
        self.assertEqual(chemin, f'/api/albums/{ID_ALBUM}/assets')
        self.assertEqual(len(corps['ids']), 3)
        self.assertEqual(cle, self.serveur.recus[0]['cle'])
        self.assertEqual(self.docker.valeurs(0)['permissions'], 'asset.upload,albumAsset.create')

    def test_arret_entre_deux_fichiers(self):
        demandes = iter([False, True])
        with self.assertRaises(Interruption) as arret:
            self.envoyer(arret=lambda: next(demandes, True))
        self.assertIn('1 photo rangée', str(arret.exception))
        self.assertIn('sur 3', str(arret.exception))
        self.assertEqual(self.docker.cles(), (1, 1))

    def test_immich_ne_repond_plus(self):
        self.serveur.arreter()
        with self.assertRaises(envoi_photos.EchecEnvoi) as echec:
            self.envoyer()
        self.assertEqual(str(echec.exception), 'Immich injoignable (POST assets)')
        self.assertIn('ne répond plus', echec.exception.phrase)
        self.assertEqual(echec.exception.resultat['envoyees'], 0)
        self.assertEqual(self.docker.cles(), (1, 1))

    def test_cle_refusee(self):
        self.serveur.code_cle = 401
        with self.assertRaises(envoi_photos.EchecEnvoi) as echec:
            self.envoyer()
        self.assertEqual(str(echec.exception), 'photos : clé refusée (401)')
        self.assertEqual(self.docker.cles(), (1, 1))

    def test_appel_avec_la_cle(self):
        code, corps = envoi_photos.appel_cle('secret', 'PUT', f'/api/albums/{ID_ALBUM}/assets',
                                             {'ids': ['a']}, base=self.serveur.base)
        self.assertEqual((code, corps), (200, [{'id': 'a', 'success': True}]))
        self.assertEqual(self.serveur.albums[0][1], 'secret')

    def test_appel_sans_immich(self):
        base = self.serveur.base
        self.serveur.arreter()
        with self.assertRaises(envoi_photos.Echec):
            envoi_photos.appel_cle('secret', 'GET', '/api/server/ping', base=base)


if __name__ == '__main__':
    unittest.main()
