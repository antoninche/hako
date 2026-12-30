"""Tests des mises à jour (rootfs/opt/box/maj/maj.py), sans réseau ni Docker : la box est un dossier
provisoire, Docker et les contrôles sont simulés, ssh-keygen et tar sont les vrais.

Les clés de signature sont des clés d'essai ed25519 tirées dans un dossier provisoire pour chaque
série, puis effacées avec lui : aucune clé n'est gardée ni versionnée.
"""

import gzip
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

BOITE_DEPOT = Path(__file__).resolve().parents[2] / 'rootfs' / 'opt' / 'box'
sys.path.insert(0, str(BOITE_DEPOT / 'maj'))

import maj  # noqa: E402

ANCIENNE, NOUVELLE = '2026.12.1', '2027.01.1'
SECRET = 'secret-de-la-base-0123456789'


def cle_essai(dossier, nom):
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', nom, '-f', str(dossier / nom)],
                   check=True)
    publique = (dossier / f'{nom}.pub').read_text().split()
    return dossier / nom, f'{maj.IDENTITE} namespaces="{maj.ESPACE_NOMS}" {publique[0]} {publique[1]} {nom}'


def signer(cle, donnees, dossier):
    fichier = dossier / 'a-signer'
    fichier.write_bytes(donnees)
    (dossier / 'a-signer.sig').unlink(missing_ok=True)
    subprocess.run(['ssh-keygen', '-q', '-Y', 'sign', '-f', str(cle), '-n', maj.ESPACE_NOMS, str(fichier)],
                   check=True, capture_output=True)
    return (dossier / 'a-signer.sig').read_bytes()


def archive(fichiers):
    """tar.gz de /opt/box : {chemin: texte} ; maj/fichiers.txt ajouté."""
    liste = sorted([*fichiers, 'maj/fichiers.txt'])
    tampon = io.BytesIO()
    with gzip.GzipFile(fileobj=tampon, mode='wb', mtime=0) as compresse, tarfile.open(fileobj=compresse, mode='w') as tar:
        for relatif in liste:
            donnees = (''.join(f'{f}\n' for f in liste) if relatif == 'maj/fichiers.txt' else fichiers[relatif]).encode()
            info = tarfile.TarInfo(relatif)
            info.size, info.mode = len(donnees), 0o644
            tar.addfile(info, io.BytesIO(donnees))
    return tampon.getvalue()


class FauxSysteme:
    """Docker, curl et systemctl simulés ; tar est le vrai. Les migrations sont simulées au démarrage
    des applications : la base reçoit une ligne, comme quand Immich ou Nextcloud migrent."""

    def __init__(self, boite):
        self.boite = boite
        self.commandes = []
        self.version_immich = 'v4.0.1'
        self.version_nextcloud = '35.0.4'
        self.coupure_a = None          # (mot de la commande) : lève Coupure à ce moment-là
        self.sain = True

    def __call__(self, arguments, delai=600, entree=None, dossier=None):
        self.commandes.append(list(arguments))
        texte = ' '.join(arguments)
        if self.coupure_a and self.coupure_a in texte:
            self.coupure_a = None
            raise Coupure()
        if arguments[0] == 'tar':
            if platform.system() == 'Darwin':
                arguments = [a for a in arguments if a not in ('--xattrs', '--acls')]
            fini = subprocess.run(arguments, capture_output=True)
            return fini.returncode, fini.stdout, fini.stderr
        if arguments[:2] == ['ssh-keygen', '-Y'] or arguments[0] == 'ssh-keygen':
            fini = subprocess.run(arguments, input=entree, capture_output=True)
            return fini.returncode, fini.stdout, fini.stderr
        if arguments[0] == 'timedatectl':
            return 0, b'yes\n', b''
        if arguments[:3] == ['docker', 'compose', 'up']:
            versions = maj.lire_valeurs((self.boite / 'versions.env').read_text())
            self.version_immich = versions.get('IMMICH_VERSION', self.version_immich)
            self.version_nextcloud = versions.get('NEXTCLOUD_IMAGE', '').split(':')[-1].split('-')[0] or self.version_nextcloud
            base = self.boite / 'immich' / 'postgres' / 'base'
            if base.exists():
                base.write_text(base.read_text() + f'migration {self.version_immich}\n')
            return 0, b'', b''
        if arguments[:3] == ['docker', 'compose', 'ps']:
            etat = 'running' if self.sain else 'exited'
            return 0, json.dumps({'Service': 'x', 'State': etat, 'Health': 'healthy'}).encode() + b'\n', b''
        if arguments[0] == 'curl':
            majeure, mineure, correctif = self.version_immich.lstrip('v').split('.')
            return 0, json.dumps({'major': int(majeure), 'minor': int(mineure), 'patch': int(correctif)}).encode(), b''
        if arguments[:3] == ['docker', 'compose', 'exec']:
            return 0, json.dumps({'installed': True, 'maintenance': False, 'needsDbUpgrade': False,
                                  'versionstring': self.version_nextcloud}).encode(), b''
        if arguments[:3] == ['docker', 'image', 'inspect']:
            if '{{.Id}} {{json .RepoDigests}}' in arguments:
                return 1, b'', b''          # image pas encore là
            if '{{json .RepoDigests}}' in arguments:
                return 0, json.dumps([arguments[-1]]).encode(), b''
            return 0, f'sha256:{hashlib.sha256(arguments[-1].encode()).hexdigest()}'.encode(), b''
        return 0, b'', b''


class Coupure(BaseException):
    """Le courant coupe : rien ne rattrape cette exception dans maj.py."""


class Essais(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cles = Path(tempfile.mkdtemp(prefix='hakos-cles-essai-'))
        cls.cle, cls.publique = cle_essai(cls.cles, 'fondateur-essai')
        cls.autre, _ = cle_essai(cls.cles, 'intrus-essai')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.cles)

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix='hakos-maj-'))
        self.boite = self.temp / 'box'
        self.web = self.temp / 'web'
        self.web.mkdir()
        self.boite_v1()
        self.systeme = FauxSysteme(self.boite)
        self.instant = datetime(2027, 1, 10, 12, tzinfo=UTC)
        self.box = maj.Box(boite=self.boite, dossier=self.temp / 'maj', index='https://exemple/index.json',
                           essai=False, executer=self.systeme, telecharger=self.telecharger,
                           horloge=lambda: self.instant, attendre=lambda s: None, delai_controles=0)
        self.box.dossier.mkdir()
        os.environ['HAKOS_SYSTEMD'] = str(self.temp / 'systemd')
        self.publier_version()

    def tearDown(self):
        shutil.rmtree(self.temp)

    # --- Montage de l'essai ---

    def boite_v1(self):
        fichiers = {'versions.env': f'HAKOS_VERSION={ANCIENNE}\nIMMICH_VERSION=v4.0.1\nNEXTCLOUD_IMAGE=nextcloud:35.0.4-apache\n',
                    'maj/signataires': '',
                    'maj/maj.py': 'ancien',
                    'gestion/vieux.py': 'retiré par la version suivante',
                    'immich/docker-compose.yml': 'services: {}\n',
                    'nextcloud/docker-compose.yml': 'services: {}\n'}
        for relatif, texte in fichiers.items():
            (self.boite / relatif).parent.mkdir(parents=True, exist_ok=True)
            (self.boite / relatif).write_text(texte)
        (self.boite / 'maj' / 'fichiers.txt').write_text(''.join(f'{f}\n' for f in sorted([*fichiers, 'maj/fichiers.txt'])))
        (self.boite / 'immich' / '.env').write_text(f'HAKOS_VERSION={ANCIENNE}\nIMMICH_VERSION=v4.0.1\nDB_PASSWORD={SECRET}\n')
        (self.boite / 'nextcloud' / '.env').write_text(f'NEXTCLOUD_IMAGE=nextcloud:35.0.4-apache\nPOSTGRES_PASSWORD={SECRET}\n')
        (self.boite / 'immich' / 'postgres').mkdir()
        (self.boite / 'immich' / 'postgres' / 'base').write_text('base v4.0.1\n')
        (self.boite / 'immich' / 'library').mkdir()
        (self.boite / 'immich' / 'library' / 'photo.jpg').write_text('photo de la famille')
        (self.boite / 'nextcloud' / 'html' / 'data').mkdir(parents=True)
        (self.boite / 'nextcloud' / 'html' / 'config.php').write_text('config 35.0.4')
        (self.boite / 'nextcloud' / 'html' / 'data' / 'fichier.txt').write_text('fichier de la famille')
        (self.boite / 'nextcloud' / 'db').mkdir()
        (self.boite / 'nextcloud' / 'db' / 'base').write_text('base nextcloud')
        self.signataires(self.publique)

    def signataires(self, *lignes):
        (self.boite / 'maj' / 'signataires').write_text('# essai\n' + ''.join(f'{ligne}\n' for ligne in lignes))

    def publier_version(self, immich='v4.0.2', controle_immich=None, depuis=(ANCIENNE,), version=NOUVELLE,
                        publie=None, expire=None, cle=None):
        nouveaux = {'versions.env': f'HAKOS_VERSION={version}\nIMMICH_VERSION={immich}\nNEXTCLOUD_IMAGE=nextcloud:35.0.5-apache\n',
                    'maj/signataires': (self.boite / 'maj' / 'signataires').read_text(),
                    'maj/maj.py': 'nouveau',
                    'immich/docker-compose.yml': 'services: {}\n',
                    'nextcloud/docker-compose.yml': 'services: {}\n'}
        octets = archive(nouveaux)
        (self.web / 'boite.tar.gz').write_bytes(octets)
        empreinte = 'sha256:' + '1' * 64
        manifeste = {'format': 1, 'version': version, 'depuis': list(depuis), 'notes': 'Correctifs.',
                     'boite': {'url': 'https://exemple/boite.tar.gz', 'sha256': hashlib.sha256(octets).hexdigest(),
                               'taille': len(octets)},
                     'images': [{'nom': f'ghcr.io/immich-app/immich-server:{immich}',
                                 'source': f'ghcr.io/antoninche/hakos-immich-server@{empreinte}'}],
                     'paquets': [], 'controles': {'immich': controle_immich or immich, 'nextcloud': '35.0.5'}}
        manifeste_octets = json.dumps(manifeste).encode()
        (self.web / 'manifeste.json').write_bytes(manifeste_octets)
        publie = publie or self.instant - timedelta(days=1)
        expire = expire or publie + timedelta(days=90)
        index = {'format': 1, 'publie': maj.iso(publie), 'expire': maj.iso(expire),
                 'versions': [{'version': version, 'depuis': list(depuis), 'securite': True, 'notes': 'Correctifs.',
                               'taille': 420_000_000,
                               'manifeste': {'url': 'https://exemple/manifeste.json',
                                             'sha256': hashlib.sha256(manifeste_octets).hexdigest()}}]}
        index_octets = json.dumps(index).encode()
        (self.web / 'index.json').write_bytes(index_octets)
        (self.web / 'index.json.sig').write_bytes(signer(cle or self.cle, index_octets, self.temp))

    def telecharger(self, adresse, cible, taille_max):
        source = self.web / adresse.rsplit('/', 1)[1]
        if not source.exists():
            raise maj.Echec('reseau')
        donnees = source.read_bytes()
        if len(donnees) > taille_max:
            raise maj.Echec('telechargement', 'trop grand')
        Path(cible).write_bytes(donnees)

    def etat(self):
        return self.box.etat()

    def demander(self):
        self.box.deposer_demande(NOUVELLE, 'responsable')

    def assert_comme_avant(self):
        self.assertEqual(self.box.version_actuelle(), ANCIENNE)
        self.assertEqual((self.boite / 'maj' / 'maj.py').read_text(), 'ancien')
        self.assertTrue((self.boite / 'gestion' / 'vieux.py').exists())
        self.assertIn('IMMICH_VERSION=v4.0.1', (self.boite / 'immich' / '.env').read_text())
        self.assertIn(SECRET, (self.boite / 'immich' / '.env').read_text())
        self.assertEqual((self.boite / 'immich' / 'postgres' / 'base').read_text().splitlines()[0], 'base v4.0.1')
        self.assertNotIn('migration v4.0.2', (self.boite / 'immich' / 'postgres' / 'base').read_text())
        self.assertEqual((self.boite / 'nextcloud' / 'html' / 'config.php').read_text(), 'config 35.0.4')
        self.assert_donnees_intactes()
        self.assertFalse(self.box.journal.exists())

    def assert_donnees_intactes(self):
        self.assertEqual((self.boite / 'immich' / 'library' / 'photo.jpg').read_text(), 'photo de la famille')
        self.assertEqual((self.boite / 'nextcloud' / 'html' / 'data' / 'fichier.txt').read_text(), 'fichier de la famille')

    # --- Lecture ---

    def test_versions_comparees_par_nombres(self):
        self.assertLess(maj.cle_version('2026.12.1'), maj.cle_version('2027.01.1'))
        self.assertLess(maj.cle_version('2027.01.2'), maj.cle_version('2027.01.10'))
        for faux in ('2027.13.1', '27.01.1', '2027.1', 'v2027.01.1', None):
            with self.assertRaises(maj.Echec):
                maj.cle_version(faux)

    def test_chemin_etape_par_etape_sans_jamais_reculer(self):
        index = {'versions': [
            {'version': '2027.01.1', 'depuis': ['2026.11.2', '2026.12.1'], 'securite': False, 'taille': 1},
            {'version': '2027.05.1', 'depuis': ['2027.01.1'], 'securite': True, 'taille': 1},
            {'version': '2026.12.1', 'depuis': ['2026.11.2'], 'securite': False, 'taille': 1}]}
        self.assertEqual([e['version'] for e in maj.choisir_chemin(index, '2026.11.2', None)],
                         ['2027.01.1', '2027.05.1'])
        self.assertEqual(maj.choisir_chemin(index, '2027.05.1', None), [])
        # Une box revenue d'une version plus haute (plus-haute) ne redescend jamais par l'index.
        self.assertEqual([e['version'] for e in maj.choisir_chemin(index, '2026.11.2', '2027.01.1')], [])

    def test_remplacer_valeurs_garde_les_secrets(self):
        texte = maj.remplacer_valeurs(f'A=1\nDB_PASSWORD={SECRET}\n# note\n', {'A': '2', 'B': '3'})
        self.assertEqual(texte, f'A=2\nDB_PASSWORD={SECRET}\n# note\nB=3\n')

    # --- Recherche ---

    def test_recherche_trouve_la_version_signee(self):
        etat = self.box.chercher()
        self.assertEqual(etat['etat'], 'prete')
        self.assertEqual(etat['proposee']['version'], NOUVELLE)
        self.assertEqual(etat['recherche']['resultat'], 'ok')
        self.assertFalse(self.box.demande.exists())    # rien ne s'installe sans la personne

    def test_signature_fausse_refusee(self):
        self.publier_version(cle=self.autre)
        etat = self.box.chercher()
        self.assertEqual(etat['recherche']['resultat'], 'signature')
        self.assertNotEqual(etat['etat'], 'prete')

    def test_index_modifie_apres_signature_refuse(self):
        donnees = (self.web / 'index.json').read_bytes().replace(b'Correctifs.', b'Autre chose')
        (self.web / 'index.json').write_bytes(donnees)
        self.assertEqual(self.box.chercher()['recherche']['resultat'], 'signature')

    def test_sans_cle_rien_n_est_accepte(self):
        self.signataires()
        self.assertEqual(self.box.chercher()['recherche']['resultat'], 'cles')

    def test_index_expire_refuse(self):
        self.publier_version(publie=self.instant - timedelta(days=100), expire=self.instant - timedelta(days=10))
        self.assertEqual(self.box.chercher()['recherche']['resultat'], 'expire')

    def test_ancien_index_rejoue_refuse(self):
        self.assertEqual(self.box.chercher()['etat'], 'prete')
        self.publier_version(publie=self.instant - timedelta(days=5))
        self.assertEqual(self.box.chercher()['recherche']['resultat'], 'expire')

    def test_heure_pas_sure(self):
        reponse = self.systeme.__call__
        self.box.executer = lambda a, *r, **n: (0, b'no\n', b'') if a[0] == 'timedatectl' else reponse(a, *r, **n)
        self.assertEqual(self.box.chercher()['recherche']['resultat'], 'heure')

    def test_interrupteur_coupe_rien_n_est_demande(self):
        maj.ecrire_json(self.box.reglages_fichier, {'chaque_jour': False})
        self.box.chercher()
        self.assertEqual(self.systeme.commandes, [])
        self.assertIs(self.etat()['chaque_jour'], False)
        self.box.chercher(manuelle=True)    # « Chercher maintenant » passe quand même
        self.assertEqual(self.etat()['etat'], 'prete')

    def test_securite_automatique_coupee_par_defaut(self):
        self.box.chercher()
        self.assertFalse(self.box.demande.exists())
        maj.ecrire_json(self.box.reglages_fichier, {'securite_auto': True})
        self.box.chercher()
        self.assertEqual(maj.lire_json(self.box.demande)['origine'], 'automatique')

    # --- Application ---

    def test_n_moins_1_vers_n(self):
        self.demander()
        etat = self.box.appliquer()
        self.assertEqual(etat['etat'], 'terminee', etat)
        self.assertEqual(self.box.version_actuelle(), NOUVELLE)
        self.assertEqual((self.boite / 'maj' / 'maj.py').read_text(), 'nouveau')
        self.assertFalse((self.boite / 'gestion' / 'vieux.py').exists())
        env = (self.boite / 'immich' / '.env').read_text()
        self.assertIn('IMMICH_VERSION=v4.0.2', env)
        self.assertIn(SECRET, env)
        self.assertIn('NEXTCLOUD_IMAGE=nextcloud:35.0.5-apache', (self.boite / 'nextcloud' / '.env').read_text())
        self.assert_donnees_intactes()
        self.assertFalse(self.box.journal.exists())
        self.assertFalse((self.box.copies).exists())
        self.assertEqual(maj.lire_json(self.box.memoire)['plus_haute'], NOUVELLE)
        self.assertIn(['docker', 'pull', '--quiet', f'ghcr.io/antoninche/hakos-immich-server@sha256:{"1" * 64}'],
                      self.systeme.commandes)
        # Une fois « Terminé », la même version n'est plus proposée.
        self.assertEqual(self.box.chercher()['etat'], 'a_jour')

    def test_controle_en_echec_retour_automatique(self):
        self.publier_version(controle_immich='v9.9.9')
        self.demander()
        etat = self.box.appliquer()
        self.assertEqual(etat['etat'], 'revenue', etat)
        self.assertEqual(etat['revenue_a'], ANCIENNE)
        self.assert_comme_avant()
        self.assertIn(['docker', 'tag', f'sha256:{hashlib.sha256(b"ghcr.io/immich-app/immich-server:v4.0.1").hexdigest()}',
                       'ghcr.io/immich-app/immich-server:v4.0.1'], self.systeme.commandes)

    def test_coupure_pendant_l_installation_puis_reprise(self):
        self.demander()
        self.systeme.coupure_a = 'apt-get'       # n'arrive pas : aucun paquet ; on coupe plus tard
        self.systeme.coupure_a = 'compose up'
        with self.assertRaises(Coupure):
            self.box.appliquer()
        self.assertTrue(self.box.journal.exists())
        self.assertEqual(self.box.version_actuelle(), NOUVELLE)   # à moitié installée
        apres = maj.Box(boite=self.boite, dossier=self.box.dossier, essai=False, executer=self.systeme,
                        telecharger=self.telecharger, horloge=lambda: self.instant, attendre=lambda s: None,
                        delai_controles=0)
        etat = apres.reprendre()
        self.assertEqual(etat['etat'], 'revenue', etat)
        self.assert_comme_avant()

    def test_coupure_pendant_la_copie_rien_n_avait_change(self):
        self.demander()
        self.systeme.coupure_a = 'nextcloud-html.tar'
        with self.assertRaises(Coupure):
            self.box.appliquer()
        etat = self.box.reprendre()
        self.assertEqual(etat['etat'], 'revenue')
        self.assert_comme_avant()
        self.assertFalse((self.box.copies / '.en-cours').exists())

    def test_coupure_pendant_le_retour_puis_reprise(self):
        self.publier_version(controle_immich='v9.9.9')
        self.demander()
        self.systeme.coupure_a = 'nextcloud-db.tar'     # la copie passe ; le retour est coupé, pas la copie
        self.systeme.coupure_a = None
        appels = {'n': 0}
        vrai = self.systeme.__call__

        def coupe_au_retour(arguments, *reste, **nommes):
            if arguments[:2] == ['tar', '--numeric-owner'] and '-xpf' in arguments:
                appels['n'] += 1
                if appels['n'] == 2:
                    raise Coupure()
            return vrai(arguments, *reste, **nommes)
        self.box.executer = coupe_au_retour
        with self.assertRaises(Coupure):
            self.box.appliquer()
        self.box.executer = self.systeme
        etat = self.box.reprendre()
        self.assertEqual(etat['etat'], 'revenue', etat)
        self.assert_comme_avant()

    def test_coupure_pendant_le_telechargement(self):
        self.demander()
        self.systeme.coupure_a = 'docker pull'
        with self.assertRaises(Coupure):
            self.box.appliquer()
        self.assertFalse(self.box.journal.exists())
        etat = self.box.reprendre()
        self.assertEqual(etat['etat'], 'prete')
        self.assert_comme_avant()

    def test_disque_plein_refus_sans_rien_toucher(self):
        self.demander()
        plein = shutil.disk_usage(self.temp)._replace(free=100 * 1024 ** 2)
        with mock.patch.object(maj.shutil, 'disk_usage', return_value=plein):
            etat = self.box.appliquer()
        self.assertEqual(etat['etat'], 'refusee')
        self.assertEqual(etat['message'], maj.MESSAGES['place'])
        self.assert_comme_avant()
        self.assertFalse(any(c[:2] == ['docker', 'pull'] for c in self.systeme.commandes))
        self.assertFalse(any(c[:3] == ['docker', 'compose', 'stop'] for c in self.systeme.commandes))

    def test_archive_differente_du_manifeste(self):
        (self.web / 'boite.tar.gz').write_bytes(archive({'versions.env': 'HAKOS_VERSION=2027.01.1\n'}))
        self.demander()
        etat = self.box.appliquer()
        self.assertEqual(etat['etat'], 'prete')
        self.assertEqual(etat['message'], maj.MESSAGES['telechargement'])
        self.assert_comme_avant()

    def test_archive_qui_vise_les_donnees_refusee(self):
        octets = archive({'versions.env': f'HAKOS_VERSION={NOUVELLE}\n', 'immich/library/photo.jpg': 'écrasée'})
        cible = self.temp / 'a.tar.gz'
        cible.write_bytes(octets)
        with self.assertRaises(maj.Echec):
            self.box.deballer(cible, self.temp / 'deballe')
        octets = archive({'versions.env': 'x', '../hors.txt': 'x'})
        cible.write_bytes(octets)
        with self.assertRaises(maj.Echec):
            self.box.deballer(cible, self.temp / 'deballe')

    def test_version_de_depart_differente(self):
        self.publier_version(depuis=('2026.11.2',))
        self.demander()
        self.assertEqual(self.box.appliquer()['etat'], 'a_jour')
        self.assert_comme_avant()

    def test_demande_pendant_une_mise_a_jour(self):
        maj.ecrire_json(self.box.journal, {'phase': 'installation', 'de': ANCIENNE, 'vers': NOUVELLE})
        self.demander()
        self.box.appliquer()
        self.assertFalse(any(c[:2] == ['docker', 'pull'] for c in self.systeme.commandes))


class Archive(unittest.TestCase):
    def test_archive_du_depot_acceptee_par_la_box(self):
        """L'archive de scripts/versions.py se déballe sans refus, avec sa liste exacte."""
        sys.path.insert(0, str(BOITE_DEPOT.parents[2] / 'scripts'))
        import versions
        temp = Path(tempfile.mkdtemp(prefix='hakos-archive-'))
        try:
            liste = versions.liste_boite()
            (temp / 'boite.tar.gz').write_bytes(versions.archive_boite(liste))
            box = maj.Box(boite=temp / 'box', dossier=temp / 'maj', essai=False)
            box.deballer(temp / 'boite.tar.gz', temp / 'deballe')
            self.assertTrue((temp / 'deballe' / 'maj' / 'maj.py').is_file())
            self.assertEqual(sorted((temp / 'deballe' / 'maj' / 'fichiers.txt').read_text().split()), sorted(liste))
            self.assertTrue(os.access(temp / 'deballe' / 'disque' / 'disposer.sh', os.X_OK))
            self.assertFalse(os.access(temp / 'deballe' / 'versions.env', os.X_OK))
        finally:
            shutil.rmtree(temp)


if __name__ == '__main__':
    unittest.main()
