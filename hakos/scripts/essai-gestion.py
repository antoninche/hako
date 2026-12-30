#!/usr/bin/env python3
"""HakOS : essai de bout en bout de « Gérer ma HAKO », sur une box d'ESSAI déjà installée.

Lancé par « test-sur-boitier.sh --gestion », en root, après l'assistant (--assistant 1, par exemple).
Il DONNE UN NOUVEAU MOT DE PASSE à la personne responsable, ajoute une personne d'essai, range des
photos d'essai et branche des disques d'essai (images dans un dossier temporaire, attachées par
losetup). Jamais sur la box d'une famille ; regraver la box après l'essai.

Ce qui est vérifié, par l'API de la page (http://127.0.0.1/api/gestion/, comme la page) :
 1. session : mot de passe faux refusé, bon mot de passe accepté, cinq rubriques et onze modules ;
    sans session, l'accueil ne montre aucun prénom ;
 2. personnes : ajout (comptes d'Immich et de Nextcloud), nouveau mot de passe (l'ancien est refusé),
    retrait (connexion refusée aux deux, carte « À faire » sans prénom), puis annulation ;
 3. fichiers : le choix de la corbeille change bien trashbin_retention_obligation de Nextcloud ;
 4. carte mémoire (FAT, DCIM) : 6 photos rangées chez la personne responsable, puis 6 « déjà là » ;
 5. clé souvenir : les 6 photos copiées sur la carte, dans « Photos HAKO » ;
 6. disque de secours (exFAT préparé par la HAKO) : copie vérifiée, puis remise des photos chez la
    personne d'essai ; clés temporaires d'Immich retirées ;
 7. album « La famille », cadre photo (page servie par le nom des photos et par le port 2283, album
    lu par la clé du lien, puis cadre coupé) et dépôt des invités (photo déposée par la clé) ;
 8. déménageur : un export de Google (archive takeout-…-001.zip : album, fiches JSON avec date et
    lieu, photo favorite, vidéo archivée, photo de la corbeille, photo de Drive à ne pas ranger) et un
    export d'Apple (« iCloud Photos Part 1 of 1.zip » : Photo Details.csv, album) sur un disque FAT ;
    photos rangées chez la personne responsable avec la date de l'export (photos sans date EXIF), le
    lieu, les albums ; rebranché : tout « déjà là » ; puis un disque avec la partie Drive d'un Takeout,
    un téléchargement de OneDrive et des documents : recopiés dans Mes fichiers, chacun dans son dossier,
    sans les fichiers du système, vus par Nextcloud ; rebranché : rien deux fois ;
 9. Ma HAKO : rapport sans prénom ni identifiant, test du branchement sans problème ;
10. frein : 5 mots de passe faux de suite, refus 429, accepté de nouveau après 1 minute ;
11. aucun prénom ni identifiant dans le journal de hakos-gestion.
HAKOS_ESSAI_SEUL=demenageur ne fait que la session et les déménageurs (essai plus court).
Le service voit les disques en boucle le temps de l'essai (HAKOS_DISQUES_BOUCLE=1, dans
/run/systemd/system/hakos-gestion.service.d, retiré à la fin). Aucun mot de passe n'est affiché.
"""

import base64
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, '/opt/box/assistant')
import comptes  # noqa: E402 : après le chemin de /opt/box/assistant

API = 'http://127.0.0.1/api/gestion/'
IMMICH = 'http://127.0.0.1:12283'
PRENOM = 'Néo'
NOMS_INTERDITS = (PRENOM, 'neo@hako.local', 'Fête d’essai')
SURCHARGE = Path('/run/systemd/system/hakos-gestion.service.d/essai-disques.conf')
RUBRIQUES = ['copie', 'personnes', 'photos', 'fichiers', 'hako']


class Bilan:
    def __init__(self):
        self.reussis = self.echecs = 0

    def verifier(self, condition, libelle):
        if condition:
            self.reussis += 1
            print(f'OK     {libelle}', flush=True)
        else:
            self.echecs += 1
            print(f'ÉCHEC  {libelle}', flush=True)
        return condition

    def note(self, texte):
        print(f'NOTE   {texte}', flush=True)


def http(methode, url, corps=None, entetes=None, delai=60, brut=False):
    donnees = None if corps is None else json.dumps(corps).encode()
    requete = urllib.request.Request(url, data=donnees, method=methode)
    if donnees is not None:
        requete.add_header('Content-Type', 'application/json')
    for nom, valeur in (entetes or {}).items():
        requete.add_header(nom, valeur)
    try:
        with urllib.request.urlopen(requete, timeout=delai) as reponse:
            contenu = reponse.read()
            code = reponse.status
    except urllib.error.HTTPError as erreur:
        contenu, code = erreur.read(), erreur.code
    except OSError:
        return None, None
    if brut:
        return code, contenu
    try:
        return code, json.loads(contenu or b'null')
    except ValueError:
        return code, None


def lancer(*commande, entree=None, delai=120):
    return subprocess.run(commande, input=entree, capture_output=True, text=True, timeout=delai)


class Gestion:
    """La page « Gérer ma HAKO », vue par l'API."""

    def __init__(self, mot):
        self.mot = mot
        self.jeton = None

    def appel(self, methode, chemin, corps=None, jeton=True):
        entetes = {'Host': 'hako.local', 'X-Requested-With': 'hako'}
        if jeton and self.jeton:
            entetes['X-Hako-Session'] = self.jeton
        return http(methode, API + chemin, corps, entetes)

    def ouvrir(self, mot=None):
        code, reponse = self.appel('POST', 'session', {'mot_de_passe': self.mot if mot is None else mot},
                                   jeton=False)
        if code == 200 and mot is None:
            self.jeton = reponse['jeton']
        return code, reponse

    def vue(self):
        code, vue = self.appel('GET', 'vue')
        if code == 401:
            self.ouvrir()
            code, vue = self.appel('GET', 'vue')
        return vue if code == 200 else {'rubriques': [], 'a_faire': []}

    def cartes(self):
        return [c for r in self.vue()['rubriques'] for c in r.get('cartes', [])]

    def carte(self, ident, debut=False):
        return next((c for c in self.cartes() if c['id'] == ident or (debut and c['id'].startswith(ident))),
                    None)

    def agir(self, carte, action, element=None, champs=None):
        corps = {'carte': carte, 'action': action, 'champs': champs or {}}
        if element is not None:
            corps['element'] = element
        code, reponse = self.appel('POST', 'agir', corps)
        return code, reponse if isinstance(reponse, dict) else {}

    def choisir(self, carte, choix, valeur):
        code, reponse = self.appel('POST', 'choix', {'carte': carte, 'choix': choix, 'valeur': valeur})
        self.attendre()
        return code, reponse

    def attendre(self, delai=1800):
        """Attend la fin du travail en cours ; rend le dernier (sorte, résultat, phrase, nombres)."""
        fin = time.monotonic() + delai
        while time.monotonic() < fin:
            code, travail = self.appel('GET', 'travail')
            if code == 200 and not travail.get('travail'):
                return travail.get('dernier') or {}
            time.sleep(2)
        return {}

    def faire(self, carte, action, element=None, champs=None):
        """Une action, puis la fin du travail qu'elle lance s'il y en a un."""
        code, reponse = self.agir(carte, action, element, champs)
        if code == 200 and reponse.get('travail'):
            return code, reponse, self.attendre()
        return code, reponse, {}

    def attendre_carte(self, debut, delai=60, action=None):
        """La carte dont l'identifiant commence par debut ; avec action, une fois qu'elle la propose
        (une carte mémoire se montre d'abord sans action, le temps que la HAKO lise le disque)."""
        fin = time.monotonic() + delai
        while time.monotonic() < fin:
            carte = self.carte(debut, debut=True)
            if carte is not None and (action is None
                                      or any(a.get('id') == action for a in carte.get('actions') or [])):
                return carte
            time.sleep(2)
        return None


def option(action, champ, libelle):
    champ = next(c for c in action['champs'] if c['id'] == champ)
    return next((o['valeur'] for o in champ['options'] if libelle in o['libelle']), None)


def mot_de_la_fiche(reponse):
    lignes = (reponse.get('fiche') or {}).get('lignes', [])
    return next((ligne['valeur'] for ligne in lignes if ligne['libelle'] == 'Mot de passe'), None)


class Applications:
    def __init__(self):
        self.docker = comptes.Docker()
        self.nextcloud = self.docker.conteneur(comptes.PROJET_NEXTCLOUD, 'nextcloud')
        self.base = self.docker.conteneur(comptes.PROJET_IMMICH, 'database')
        self.base_nextcloud = self.docker.conteneur(comptes.PROJET_NEXTCLOUD, 'db')
        self.serveur = self.docker.conteneur(comptes.PROJET_IMMICH, 'immich-server')

    def immich(self, courriel, mot):
        code, reponse = http('POST', IMMICH + '/api/auth/login', {'email': courriel, 'password': mot})
        return code, (reponse or {}).get('accessToken') if isinstance(reponse, dict) else None

    def nextcloud_connexion(self, ident, mot):
        cle = base64.b64encode(f'{ident}:{mot}'.encode()).decode()
        code, _ = http('GET', 'http://127.0.0.1/ocs/v2.php/cloud/user?format=json',
                       entetes={'Host': 'hako-fichiers.local', 'OCS-APIRequest': 'true',
                                'Authorization': f'Basic {cle}'})
        return code

    def occ(self, *arguments):
        resultat = lancer('docker', 'exec', '-u', 'www-data', self.nextcloud, 'php', 'occ', *arguments)
        return resultat.stdout.strip()

    def sql(self, requete):
        resultat = lancer('docker', 'exec', '-i', self.base, 'sh', '-c',
                          'exec psql -X -q -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"', entree=requete)
        return resultat.stdout.strip()

    def photos_de(self, courriel):
        return self.sql('SELECT count(*) FROM asset a JOIN "user" u ON u.id = a."ownerId" '
                        f'WHERE a."deletedAt" IS NULL AND u.email = \'{courriel}\';')

    def jeton_nextcloud(self, ident, mot=None):
        """Un mot de passe d'application, avec le mot de passe de la personne (comme un téléphone connecté
        en le tapant) ou sans (comme le QR code). Le mot passe par l'environnement, pas par la commande."""
        env = dict(os.environ, NC_PASS=mot) if mot else None
        resultat = subprocess.run(['docker', 'exec', '-u', 'www-data', *(['-e', 'NC_PASS'] if mot else []),
                                   self.nextcloud, 'php', 'occ', '--no-interaction', 'user:auth-tokens:add',
                                   *(['--password-from-env'] if mot else []), '--name', 'essai-appareil', ident],
                                  capture_output=True, text=True, timeout=120, env=env)
        lignes = resultat.stdout.strip().splitlines()
        return lignes[-1].strip() if resultat.returncode == 0 and lignes else ''

    def jetons_nextcloud_sql(self, requete):
        resultat = lancer('docker', 'exec', '-i', self.base_nextcloud, 'sh', '-c',
                          'exec psql -X -q -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                          entree=requete)
        return resultat.stdout.split() if resultat.returncode == 0 else None

    def vieillir_jetons_nextcloud(self, ident):
        """Nextcloud ne revérifie le mot de passe gardé par un appareil que 5 minutes après la
        vérification précédente : on fait comme si elles étaient passées. Rend le nombre de jetons."""
        lignes = self.jetons_nextcloud_sql(
            f"UPDATE oc_authtoken SET last_check = 0 WHERE uid = '{ident}' RETURNING id;")
        return -1 if lignes is None else len(lignes)

    def jetons_verifies(self, ident):
        """Nombre de jetons revérifiés depuis vieillir_jetons_nextcloud."""
        lignes = self.jetons_nextcloud_sql(
            f"SELECT count(*) FROM oc_authtoken WHERE uid = '{ident}' AND last_check > 0;")
        return int(lignes[0]) if lignes else -1

    def freiner_nextcloud(self):
        self.occ('security:bruteforce:reset', '127.0.0.1')


class Disques:
    """Images de disques d'essai, dans un dossier temporaire, attachées par losetup."""

    def __init__(self, dossier):
        self.dossier = Path(dossier)
        self.attaches = {}

    def attacher(self, nom):
        resultat = lancer('losetup', '-fP', '--show', str(self.dossier / nom))
        self.attaches[nom] = resultat.stdout.strip()
        lancer('udevadm', 'settle', '--timeout=30')
        return self.attaches[nom]

    def detacher(self, nom):
        appareil = self.attaches.pop(nom, None)
        if appareil:
            lancer('losetup', '-d', appareil)
            lancer('udevadm', 'settle', '--timeout=30')

    def rebrancher(self, nom):
        self.detacher(nom)
        time.sleep(4)
        return self.attacher(nom)

    def carte_memoire(self, photos):
        image = self.dossier / 'carte.img'
        lancer('truncate', '-s', '1G', str(image))
        lancer('parted', '-s', str(image), 'mklabel', 'msdos', 'mkpart', 'primary', 'fat32', '1MiB', '100%')
        appareil = self.attacher('carte.img')
        lancer('mkfs.vfat', '-F', '32', '-n', 'EOS_DIGITAL', f'{appareil}p1')
        point = self.dossier / 'montage'
        point.mkdir(exist_ok=True)
        lancer('mount', f'{appareil}p1', str(point))
        (point / 'DCIM' / '100CANON').mkdir(parents=True)
        for rang, photo in enumerate(photos, 1):
            (point / 'DCIM' / '100CANON' / f'IMG_{rang:04d}.JPG').write_bytes(photo)
        lancer('umount', str(point))
        self.detacher('carte.img')

    def disque_fat(self, nom, fichiers, taille='2G'):
        """Un disque FAT32 (une partition) qui porte fichiers : {chemin relatif: octets}."""
        image = self.dossier / nom
        lancer('truncate', '-s', taille, str(image))
        lancer('parted', '-s', str(image), 'mklabel', 'msdos', 'mkpart', 'primary', 'fat32', '1MiB', '100%')
        appareil = self.attacher(nom)
        lancer('mkfs.vfat', '-F', '32', '-n', 'EXPORT', f'{appareil}p1')
        point = self.dossier / 'montage'
        point.mkdir(exist_ok=True)
        lancer('mount', f'{appareil}p1', str(point))
        for relatif, contenu in fichiers.items():
            (point / relatif).parent.mkdir(parents=True, exist_ok=True)
            (point / relatif).write_bytes(contenu)
        lancer('umount', str(point))
        self.detacher(nom)

    def disque_vide(self):
        lancer('truncate', '-s', '8G', str(self.dossier / 'secours.img'))

    def lire(self, nom, chemin):
        """Les fichiers sous chemin, sur la première partition, montée en lecture seule."""
        appareil = self.attaches[nom]
        point = self.dossier / 'montage'
        point.mkdir(exist_ok=True)
        if lancer('mount', '-o', 'ro', f'{appareil}p1', str(point)).returncode != 0:
            return []
        try:
            return sorted(str(p.relative_to(point)) for p in (point / chemin).rglob('*') if p.is_file())
        finally:
            lancer('umount', str(point))

    def tout_detacher(self):
        for nom in list(self.attaches):
            self.detacher(nom)


def photos_d_essai(applications, rangs=range(1, 7)):
    """Photos JPEG différentes, faites par le ffmpeg du conteneur d'Immich (rien n'est téléchargé)."""
    photos = []
    for rang in rangs:
        lancer('docker', 'exec', applications.serveur, 'ffmpeg', '-loglevel', 'error', '-y', '-f', 'lavfi',
               '-i', f'testsrc=size=640x480:rate=1:duration=1,hue=h={rang * 50}', '-frames:v', '1',
               f'/tmp/hakos-essai-{rang}.jpg')
        resultat = subprocess.run(['docker', 'exec', applications.serveur, 'cat',
                                   f'/tmp/hakos-essai-{rang}.jpg'],
                                  capture_output=True, timeout=60)
        lancer('docker', 'exec', applications.serveur, 'rm', '-f', f'/tmp/hakos-essai-{rang}.jpg')
        photos.append(resultat.stdout)
    return photos


def video_d_essai(applications):
    """Une vidéo MP4 d'une seconde, sans date dans ses données, faite par le ffmpeg d'Immich."""
    lancer('docker', 'exec', applications.serveur, 'ffmpeg', '-loglevel', 'error', '-y', '-f', 'lavfi',
           '-i', 'testsrc=size=320x240:rate=10:duration=1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
           '-map_metadata', '-1', '/tmp/hakos-essai.mp4')
    resultat = subprocess.run(['docker', 'exec', applications.serveur, 'cat', '/tmp/hakos-essai.mp4'],
                              capture_output=True, timeout=60)
    lancer('docker', 'exec', applications.serveur, 'rm', '-f', '/tmp/hakos-essai.mp4')
    return resultat.stdout


def zip_en_memoire(fichiers):
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, 'w') as archive:
        for nom, contenu in fichiers.items():
            archive.writestr(nom, contenu)
    return tampon.getvalue()


def exports_d_essai(applications):
    """(fichiers du disque, attendu) : un export de Google et un d'Apple, photos sans date EXIF."""
    p = photos_d_essai(applications, range(21, 27))
    video = video_d_essai(applications)

    def fiche(titre, secondes, **plus):
        return json.dumps({'title': titre, 'photoTakenTime': {'timestamp': str(secondes)}, **plus}).encode()

    g = 'Takeout/Google Photos/'
    google = zip_en_memoire({
        g + 'Vacances essai/metadata.json': json.dumps({'title': 'Vacances essai'}).encode(),
        g + 'Vacances essai/G1.jpg': p[0],
        g + 'Vacances essai/G1.jpg.supplemental-metadata.json': fiche(
            'G1.jpg', 1690884000, geoData={'latitude': 43.2965, 'longitude': 5.3698}),
        g + 'Vacances essai/G2.jpg': p[1],
        g + 'Vacances essai/G2.jpg.json': fiche('G2.jpg', 1690990200, favorited=True),
        g + 'Photos from 2023/G1.jpg': p[0],
        g + 'Photos from 2023/G1.jpg.supplemental-metadata.json': fiche('G1.jpg', 1690884000),
        g + 'Photos from 2023/GV.mp4': video,
        g + 'Photos from 2023/GV.mp4.supplemental-metadata.json': fiche('GV.mp4', 1687373100, archived=True),
        g + 'Photos from 2023/G3.jpg': p[2],
        g + 'Photos from 2023/G3.jpg.supplemental-metadata.json': fiche('G3.jpg', 1687000000, trashed=True),
        'Takeout/Drive/Documents/D1.jpg': p[5],          # un autre produit de Google : pas rangé
    })
    a = 'iCloud Photos Part 1 of 1/'
    apple = zip_en_memoire({
        a + 'Photos/A1.JPG': p[3],
        a + 'Photos/A2.JPG': p[4],
        a + 'Photos/Photo Details.csv': (
            'imgName,fileChecksum,favorite,hidden,deleted,originalCreationDate,viewCount,importDate\n'
            'A1.JPG,x,no,no,no,"Monday December 25,2023 9:15 AM GMT",0,x\n'
            'A2.JPG,x,no,no,no,"Sunday March 10,2024 2:05 PM GMT",0,x\n').encode(),
        a + 'Albums/Noël essai.csv': 'Images\nA1.JPG\nA2.JPG\n'.encode(),
    })
    fichiers = {'takeout-20261229T120000Z-001.zip': google, 'Apple/iCloud Photos Part 1 of 1.zip': apple}
    attendu = {'G1.jpg': '2023-08-01 10:00', 'G2.jpg': '2023-08-02 15:30', 'GV.mp4': '2023-06-21 18:45',
               'A1.JPG': '2023-12-25 09:15', 'A2.JPG': '2024-03-10 14:05'}
    return fichiers, attendu


def essai_demenageur(bilan, gestion, applications, disques, courriel):
    fichiers, attendu = exports_d_essai(applications)
    disques.disque_fat('export.img', fichiers)
    avant = int(applications.photos_de(courriel) or 0)
    disques.attacher('export.img')
    for passage in (1, 2):
        carte = gestion.attendre_carte('photos_demenager-', action='ranger')
        if not bilan.verifier(carte is not None and 'Google Photos et d’iCloud' in carte.get('titre', ''),
                              f'export de Google et d’Apple reconnu (branchement {passage}) '
                              f'({(carte or {}).get("titre")})'):
            disques.detacher('export.img')
            return
        bilan.verifier(gestion.carte('photos_import-', debut=True) is None,
                       'pas de carte « carte mémoire » pour un export')
        qui = option(carte['actions'][0], 'qui', gestion.vue().get('prenom', ''))
        debut = time.monotonic()
        _, _, fin = gestion.faire(carte['id'], 'ranger', champs={'qui': qui})
        nombres = fin.get('nombres') or {}
        if passage == 1:
            bilan.verifier(nombres.get('photos') == 4 and nombres.get('videos') == 1 and
                           nombres.get('albums') == 2 and nombres.get('corbeille') == 1,
                           f'déménageur : 4 photos et 1 vidéo rangées, 2 albums, 1 de la corbeille laissée '
                           f'({fin.get("resultat")}, {nombres}, {time.monotonic() - debut:.0f} s)')
        else:
            bilan.verifier(nombres.get('deja_la') == 5 and not nombres.get('photos'),
                           f'déménageur rebranché : les 5 « déjà là » ({nombres})')
        disques.rebrancher('export.img')
    bilan.verifier(int(applications.photos_de(courriel) or 0) == avant + 5,
                   'les 5 photos et vidéos sont chez la personne responsable, sans doublon')
    noms = ', '.join(f"'{n}'" for n in attendu)
    requete = ('SELECT a."originalFileName", to_char(e."dateTimeOriginal" AT TIME ZONE \'UTC\', '
               '\'YYYY-MM-DD HH24:MI\'), coalesce(round(e.latitude::numeric, 3)::text, \'\'), '
               'a."isFavorite", a.visibility FROM asset a JOIN "user" u ON u.id = a."ownerId" '
               'LEFT JOIN asset_exif e ON e."assetId" = a.id WHERE a."deletedAt" IS NULL '
               f'AND u.email = \'{courriel}\' AND a."originalFileName" IN ({noms}) ORDER BY 1;')
    lignes = []
    for _ in range(60):             # l'extraction des données tourne après l'envoi
        lignes = [ligne.split('|') for ligne in applications.sql(requete).splitlines()]
        if len(lignes) == len(attendu) and all(ligne[1] for ligne in lignes):
            break
        time.sleep(3)
    dates = {ligne[0]: ligne[1] for ligne in lignes}
    bilan.verifier(dates == attendu, f'dates de l’export gardées ({dates})')
    par_nom = {ligne[0]: ligne for ligne in lignes}
    vide = ['', '', '', '', '']
    bilan.verifier(par_nom.get('G1.jpg', vide)[2] == '43.297', f'lieu de Google écrit ({par_nom.get("G1.jpg")})')
    bilan.verifier(par_nom.get('G2.jpg', vide)[3] == 't', 'photo favorite chez Google : favorite')
    bilan.verifier(par_nom.get('GV.mp4', vide)[4] == 'archive', 'vidéo archivée chez Google : archivée')
    albums = applications.sql('SELECT a."albumName" || \'=\' || count(aa."assetId") FROM album a '
                              'JOIN album_asset aa ON aa."albumId" = a.id '
                              'WHERE a."albumName" IN (\'Vacances essai\', \'Noël essai\') '
                              'GROUP BY a.id, a."albumName" ORDER BY 1;')
    albums = albums.replace('\n', ' ')
    bilan.verifier(albums == 'Noël essai=2 Vacances essai=2', f'albums créés et remplis ({albums})')
    cles = applications.sql("SELECT count(*) FROM api_key WHERE name LIKE 'hakos-%';")
    bilan.verifier(cles == '0', f'clés temporaires d’Immich retirées ({cles})')
    # La question que pose le déménageur quand la place manque : cette photo est-elle déjà là ?
    _, jeton = applications.immich(courriel, gestion.mot)
    empreinte = hashlib.sha1(photos_d_essai(applications, [21])[0]).hexdigest()
    code, reponse = http('POST', IMMICH + '/api/assets/bulk-upload-check',
                         {'assets': [{'id': 'a', 'checksum': empreinte}, {'id': 'b', 'checksum': '0' * 40}]},
                         {'Authorization': f'Bearer {jeton}'})
    actions = [(r.get('action'), bool(r.get('assetId'))) for r in (reponse or {}).get('results', [])]
    bilan.verifier(code == 200 and actions == [('reject', True), ('accept', False)],
                   f'Immich reconnaît une photo déjà rangée à son empreinte ({code}, {actions})')
    disques.detacher('export.img')


def essai_demenageur_fichiers(bilan, gestion, applications, disques, courriel):
    """Un disque avec la partie Drive d'un Takeout, un téléchargement de OneDrive et des documents : tout
    recopié dans Mes fichiers de la personne responsable, vu par Nextcloud ; rebranché, rien deux fois."""
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, 'w') as archive:
        archive.writestr('Takeout/Drive/Factures/facture.pdf', b'%PDF essai')
        archive.writestr('Takeout/archive_browser.html', b'<html></html>')
    onedrive = io.BytesIO()
    with zipfile.ZipFile(onedrive, 'w') as archive:
        archive.writestr('Budget essai.xlsx', b'budget')
    disques.disque_fat('fichiers.img', {'takeout-20261229T130000Z-001.zip': tampon.getvalue(),
                                        'OneDrive_1_29-12-2026.zip': onedrive.getvalue(),
                                        'Documents/lettre essai.txt': b'lettre', 'Documents/.DS_Store': b'x',
                                        'Documents/~$lettre.docx': b'x'})
    uid = courriel.lower()
    files = Path('/opt/box/nextcloud/html/data') / uid / 'files'
    attendus = ['Disque EXPORT/Documents/lettre essai.txt', 'Google Drive/Factures/facture.pdf',
                'OneDrive/Budget essai.xlsx']
    disques.attacher('fichiers.img')
    try:
        for passage in (1, 2):
            carte = gestion.attendre_carte('fichiers_demenager-', action='ranger')
            if not bilan.verifier(carte is not None and 'Google Drive et OneDrive' in carte.get('titre', ''),
                                  f'fichiers de Google Drive et OneDrive reconnus (branchement {passage}) '
                                  f'({(carte or {}).get("titre")})'):
                return
            qui = option(carte['actions'][0], 'qui', gestion.vue().get('prenom', ''))
            _, _, fin = gestion.faire(carte['id'], 'ranger', champs={'qui': qui})
            nombres = fin.get('nombres') or {}
            if passage == 1:
                bilan.verifier(nombres.get('copies') == 3, f'3 fichiers recopiés ({fin.get("resultat")}, {nombres}, '
                                                           f'{fin.get("phrase", "")[:80]})')
            else:
                bilan.verifier(nombres.get('copies') == 0 and nombres.get('deja_la') == 3,
                               f'rebranché : les 3 « déjà là » ({nombres})')
            disques.rebrancher('fichiers.img')
        trouves = sorted(p.relative_to(files).as_posix() for p in files.rglob('*') if p.is_file()
                         and p.relative_to(files).parts[0] in ('Disque EXPORT', 'Google Drive', 'OneDrive'))
        bilan.verifier(trouves == attendus, f'rangés par dossier, sans les fichiers du système ({trouves})')
        proprietaires = {(p.stat().st_uid, p.stat().st_gid) for p in files.rglob('*')
                         if p.relative_to(files).parts[0] in ('Disque EXPORT', 'Google Drive', 'OneDrive')}
        bilan.verifier(proprietaires == {(files.stat().st_uid, files.stat().st_gid)},
                       f'au propriétaire de Nextcloud ({proprietaires})')
        vus = [lancer('docker', 'exec', '-u', 'www-data', applications.nextcloud, 'php', 'occ', 'info:file',
                      f'/{uid}/files/{chemin}').returncode == 0 for chemin in attendus]
        bilan.verifier(all(vus), f'Nextcloud voit les fichiers recopiés ({vus})')
    finally:
        disques.detacher('fichiers.img')
        for dossier in ('Disque EXPORT', 'Google Drive', 'OneDrive'):
            shutil.rmtree(files / dossier, ignore_errors=True)
        lancer('docker', 'exec', '-u', 'www-data', applications.nextcloud, 'php', 'occ', 'files:scan',
               f'--path=/{uid}/files')


def voir_les_disques_en_boucle(oui):
    if oui:
        SURCHARGE.parent.mkdir(parents=True, exist_ok=True)
        SURCHARGE.write_text('[Service]\nEnvironment=HAKOS_DISQUES_BOUCLE=1\n')
    else:
        SURCHARGE.unlink(missing_ok=True)
    lancer('systemctl', 'daemon-reload')
    lancer('systemctl', 'restart', 'hakos-gestion.service')
    for _ in range(30):
        if http('GET', API + 'resume', entetes={'Host': 'hako.local'})[0] == 200:
            return
        time.sleep(1)


def essai_session(bilan, gestion, courriel):
    code, _ = gestion.ouvrir('pas-le-bon-mot-de-passe-11')
    bilan.verifier(code == 401, f'mot de passe faux refusé ({code})')
    code, reponse = gestion.ouvrir()
    bilan.verifier(code == 200 and reponse.get('jeton'),
                   f'session ouverte par la personne responsable ({code})')
    vue = gestion.vue()
    rubriques = [r.get('id') for r in vue['rubriques']]
    bilan.verifier(rubriques == RUBRIQUES, f'cinq rubriques dans l’ordre ({rubriques})')
    code, resume = http('GET', API + 'resume', entetes={'Host': 'hako.local'})
    texte = json.dumps(resume, ensure_ascii=False)
    bilan.verifier(code == 200 and courriel not in texte, 'accueil sans session : aucun identifiant')


def essai_personnes(bilan, gestion, applications):
    code, reponse, _ = gestion.faire('personnes', 'ajouter', champs={'prenom': PRENOM})
    mot = mot_de_la_fiche(reponse)
    bilan.verifier(code == 200 and mot, f'personne d’essai ajoutée ({code})')
    ident = next((ligne['valeur'] for ligne in (reponse.get('fiche') or {}).get('lignes', [])
                  if ligne['libelle'] == 'Identifiant'), '')
    applications.freiner_nextcloud()
    bilan.verifier(applications.immich(ident, mot or '')[0] == 201 and
                   applications.nextcloud_connexion(ident, mot or '') == 200,
                   'la personne ajoutée se connecte à Mes photos et à Mes fichiers')
    element = next(e for e in gestion.carte('personnes')['elements'] if e['titre'] == PRENOM)
    # Deux téléphones déjà connectés à Mes fichiers : l'un par le QR code (mot de passe d'application
    # fait sans le mot de passe de la personne), l'autre en tapant le mot de passe dans l'application.
    # Comme dans Nextcloud, ce second appareil recopie le mot de passe dans le premier : les deux en
    # gardent l'ancien, et seraient refusés sans la mise à jour de « Nouveau mot de passe ».
    sans_mot = applications.jeton_nextcloud(ident)
    avec_mot = applications.jeton_nextcloud(ident, mot)
    debut = time.monotonic()
    code, reponse, _ = gestion.faire('personnes', 'mot_de_passe', element['id'])
    duree = time.monotonic() - debut
    nouveau = mot_de_la_fiche(reponse)
    applications.freiner_nextcloud()
    vieillis = applications.vieillir_jetons_nextcloud(ident)
    restes = [applications.nextcloud_connexion(ident, j) if len(j) == 72 else 0 for j in (sans_mot, avec_mot)]
    verifies = applications.jetons_verifies(ident)
    liste = json.loads(applications.occ('user:auth-tokens:list', '--output=json', ident) or '[]')
    provisoire = any(str(j.get('name', '')).startswith('HAKO, après le nouveau mot de passe') for j in liste)
    bilan.verifier(vieillis == 2 and restes == [200, 200] and verifies == 2 and not provisoire,
                   f'nouveau mot de passe : les téléphones déjà connectés à Mes fichiers le restent '
                   f'({restes}, {verifies} sur {vieillis} revérifiés, geste en {duree:.0f} s)')
    for jeton in liste:
        if jeton.get('name') == 'essai-appareil':
            applications.occ('user:auth-tokens:delete', ident, str(jeton['id']))
    applications.freiner_nextcloud()
    bilan.verifier(code == 200 and nouveau and nouveau != mot and
                   applications.immich(ident, nouveau)[0] == 201 and
                   applications.immich(ident, mot)[0] == 401 and
                   applications.nextcloud_connexion(ident, nouveau) == 200 and
                   applications.nextcloud_connexion(ident, mot) == 401,
                   'nouveau mot de passe : accepté par les deux applications, l’ancien refusé')
    code, reponse, _ = gestion.faire('personnes', 'retirer', element['id'])
    applications.freiner_nextcloud()
    a_faire = json.dumps(gestion.vue()['a_faire'], ensure_ascii=False)
    bilan.verifier(code == 200 and applications.immich(ident, nouveau)[0] == 401 and
                   applications.nextcloud_connexion(ident, nouveau) == 401 and
                   'personnes-retrait' in a_faire and PRENOM not in a_faire,
                   'retrait : connexion refusée aux deux applications, carte « À faire » sans prénom')
    code, reponse, _ = gestion.faire('personnes', 'annuler', element['id'])
    applications.freiner_nextcloud()
    bilan.verifier(code == 200 and applications.immich(ident, nouveau)[0] == 201 and
                   applications.nextcloud_connexion(ident, nouveau) == 200,
                   'retrait annulé : la personne se connecte de nouveau, avec le même mot de passe')
    return element['id'], ident


def essai_telephones(bilan, gestion, applications, ident):
    """Connecter un téléphone : un mot de passe d'application de Nextcloud, son QR code, puis déconnecter."""
    prefixe = 'Téléphone connecté par la HAKO'

    def siens():
        try:
            liste = json.loads(applications.occ('user:auth-tokens:list', '--output=json', ident) or '[]')
        except ValueError:
            return None
        return [j['id'] for j in liste if str(j.get('name', '')).startswith(prefixe)]

    element = next((e for e in gestion.carte('telephones')['elements'] if e['titre'] == PRENOM), None)
    bilan.verifier(element is not None, 'carte « Connecter un téléphone » : la personne d’essai y est')
    if element is None:
        return
    avant = siens() or []
    code, reponse, _ = gestion.faire('telephones', 'connecter', element['id'])
    qr = (reponse.get('fiche') or {}).get('qr') if isinstance(reponse, dict) else None
    apres = siens() or []
    bilan.verifier(code == 200 and isinstance(qr, list) and len(qr) >= 21 and len(apres) == len(avant) + 1,
                   f'QR code donné, mot de passe d’application créé dans Nextcloud ({code})')
    # Un mot de passe d'application fait comme celui du module (sans le mot de passe de la personne)
    # ouvre bien Mes fichiers : le QR code n'en contient pas d'autre.
    sortie = applications.occ('user:auth-tokens:add', '--name', 'essai', ident)
    secret = sortie.splitlines()[-1].strip() if sortie else ''
    applications.freiner_nextcloud()
    bilan.verifier(len(secret) == 72 and applications.nextcloud_connexion(ident, secret) == 200,
                   'un mot de passe d’application sans le mot de passe de la personne ouvre Mes fichiers')
    liste = json.loads(applications.occ('user:auth-tokens:list', '--output=json', ident) or '[]')
    for jeton in liste:
        if jeton.get('name') == 'essai':
            applications.occ('user:auth-tokens:delete', ident, str(jeton['id']))
    element = next(e for e in gestion.carte('telephones')['elements'] if e['titre'] == PRENOM)
    code, reponse, _ = gestion.faire('telephones', 'deconnecter', element['id'])
    bilan.verifier(code == 200 and siens() == [],
                   f'téléphones déconnectés : plus de mot de passe d’application de la HAKO ({code})')
    # Le mot de passe d'application du QR code (72 lettres et chiffres) n'est écrit nulle part par le service.
    textes = lancer('journalctl', '-u', 'hakos-gestion', '-o', 'cat', '--no-pager').stdout
    for fichier in ('journal.json', 'reglages.json'):
        chemin = Path('/var/lib/hakos/gestion') / fichier
        textes += chemin.read_text(encoding='utf-8', errors='replace') if chemin.exists() else ''
    trouves = re.findall(r'(?<![A-Za-z0-9])[A-Za-z0-9]{72}(?![A-Za-z0-9])', textes)
    bilan.verifier(not trouves, f'aucun mot de passe d’application dans le journal ni les réglages ({len(trouves)})')


def essai_fichiers(bilan, gestion, applications):
    valeurs = []
    for choix in (False, True):
        gestion.choisir('fichiers', 'corbeille_30', choix)
        valeurs.append(applications.occ('config:system:get', 'trashbin_retention_obligation'))
    bilan.verifier(valeurs == ['', 'auto, 30'],
                   f'corbeille de Mes fichiers réglée dans les deux sens ({valeurs})')


def essai_carte(bilan, gestion, applications, disques, courriel):
    disques.carte_memoire(photos_d_essai(applications))
    avant = applications.photos_de(courriel)
    disques.attacher('carte.img')
    for passage, attendu in ((1, 'envoyees'), (2, 'deja_la')):
        carte = gestion.attendre_carte('photos_import-', action='ranger')
        if not bilan.verifier(carte is not None, f'carte mémoire vue par la HAKO (branchement {passage})'):
            return
        qui = option(carte['actions'][0], 'qui', gestion.vue().get('prenom', ''))
        _, _, fin = gestion.faire(carte['id'], 'ranger', champs={'qui': qui})
        bilan.verifier((fin.get('nombres') or {}).get(attendu) == 6,
                       f'carte mémoire, branchement {passage} : 6 photos « {attendu} » '
                       f'({fin.get("nombres")})')
        disques.rebrancher('carte.img')
    bilan.verifier(int(applications.photos_de(courriel) or 0) == int(avant or 0) + 6,
                   'les 6 photos sont chez la personne responsable, sans doublon')
    carte = gestion.attendre_carte('photos_export-', action='copier')
    if bilan.verifier(carte is not None, 'clé souvenir proposée pour la carte branchée'):
        quoi = option(carte['actions'][0], 'quoi', gestion.vue().get('prenom', ''))
        _, _, fin = gestion.faire(carte['id'], 'copier', champs={'quoi': quoi})
        copiees = (fin.get('nombres') or {}).get('copiees')
        sur_la_cle = disques.lire('carte.img', 'Photos HAKO')
        bilan.verifier(copiees is not None and copiees >= 6 and len(sur_la_cle) >= 6,
                       f'clé souvenir : photos copiées dans « Photos HAKO » ({copiees})')
    disques.detacher('carte.img')


def element_vide(gestion, delai=60):
    """L'élément du disque vide (secours.img, sans partition) dans « Disques branchés ». La carte peut
    montrer encore un instant le disque d'avant (la carte mémoire, tout juste débranchée) : il est sauté."""
    fin = time.monotonic() + delai
    while time.monotonic() < fin:
        carte = gestion.carte('copie-branches') or {}
        for element in carte.get('elements', []):
            if 'ne sait pas lire ce disque' in element.get('texte', ''):
                return element
        time.sleep(2)
    return None


def essai_secours(bilan, gestion, applications, disques, ident_essai):
    disques.disque_vide()
    disques.attacher('secours.img')
    element = element_vide(gestion)
    if not bilan.verifier(element is not None, 'disque vide vu par la copie de secours'):
        return
    _, _, fin = gestion.faire('copie-branches', 'preparer', element['id'], {'nom': 'Essai'})
    nombres = fin.get('nombres') or {}
    bilan.verifier(fin.get('sorte') == 'copie' and fin.get('resultat') == 'fini' and nombres.get('relus'),
                   f'disque préparé puis copie de secours vérifiée ({fin.get("resultat")}, {nombres})')
    fichiers = disques.lire('secours.img', 'HAKO')
    bilan.verifier('LISEZ-MOI.txt' in [Path(f).name for f in fichiers] and
                   any(f.lower().endswith('.jpg') and '/Photos/' in f for f in fichiers),
                   f'disque de secours : photos et LISEZ-MOI ({len(fichiers)} fichiers, '
                   f'par exemple {next((f for f in fichiers if "/Photos/" in f), "aucune photo")})')
    carte = gestion.carte('copie-disques')
    if not bilan.verifier(carte and (carte.get('etat') or {}).get('niveau') == 'ok' and carte.get('elements'),
                          'carte de la copie : dernière copie complète'):
        disques.detacher('secours.img')
        return
    element = carte['elements'][0]
    action = next(a for a in element['actions'] if a['id'] == 'remettre')
    avant = applications.photos_de(ident_essai)
    champs = {c['id']: (option(action, c['id'], PRENOM) if c['id'] == 'p1' else c['options'][0]['valeur'])
              for c in action['champs'] if c.get('type') == 'choix'}
    _, _, fin = gestion.faire('copie-disques', 'remettre', element['id'], champs)
    apres = applications.photos_de(ident_essai)
    bilan.verifier(fin.get('resultat') == 'fini' and int(apres or 0) > int(avant or 0),
                   f'remise depuis le disque de secours chez la personne d’essai ({fin.get("nombres")})')
    cles = applications.sql("SELECT count(*) FROM api_key WHERE name LIKE 'hakos-%';")
    bilan.verifier(cles == '0', f'clés temporaires d’Immich retirées ({cles})')
    disques.detacher('secours.img')


def essai_partage(bilan, gestion, applications, courriel, dossier):
    code, _ = gestion.choisir('photos_famille', 'album', True)
    carte = gestion.carte('photos_famille')
    bilan.verifier(code == 200 and (carte.get('etat') or {}).get('niveau') == 'ok',
                   'album « La famille » créé et partagé')
    _, jeton = applications.immich(courriel, gestion.mot)
    entetes = {'Authorization': f'Bearer {jeton}'}
    _, albums = http('GET', IMMICH + '/api/albums', entetes=entetes)
    album = next((a for a in albums or [] if a.get('albumName') == 'La famille'), None)
    _, trouve = http('POST', IMMICH + '/api/search/metadata', {'size': 20}, entetes)
    ids = [a['id'] for a in ((trouve or {}).get('assets') or {}).get('items', [])]
    if album and ids:
        http('PUT', IMMICH + f'/api/albums/{album["id"]}/assets', {'ids': ids}, entetes)
    carte = gestion.carte('photos_cadre')
    action = carte['actions'][0] if carte and carte['actions'] else None
    if not bilan.verifier(action is not None, 'cadre photo : albums proposés'):
        return
    champs = {c['id']: c['options'][0]['valeur'] for c in action['champs'] if c.get('type') == 'choix'}
    champs['album'] = option(action, 'album', 'La famille')
    code, reponse, _ = gestion.faire('photos_cadre', 'faire', champs=champs)
    adresse = (reponse.get('fiche') or {}).get('adresse') or ''
    cle = adresse.split('#', 1)[1] if '#' in adresse else ''
    pages = [http('GET', url, entetes=h, brut=True)[0] for url, h in
             (('http://127.0.0.1/cadre/', {'Host': 'hako-photos.local'}),
              ('http://127.0.0.1:2283/cadre/', {}))]
    _, lien = http('GET', 'http://127.0.0.1:2283/api/shared-links/me', entetes={'x-immich-share-key': cle})
    _, vues = http('POST', 'http://127.0.0.1:2283/api/search/metadata',
                   {'filter': {'albumIds': {'any': [((lien or {}).get('album') or {}).get('id', '')]}},
                    'size': 50},
                   {'x-immich-share-key': cle})
    vues = len(((vues or {}).get('assets') or {}).get('items', []))
    bilan.verifier(code == 200 and cle and pages == [200, 200] and vues == len(ids) > 0,
                   f'cadre photo : page servie ({pages}), album lu par la clé du lien ({vues} photos)')
    # Lien d'un an au plus (jamais sans fin), et prolongé par PATCH comme « Prolonger d'un an ».
    fin = (lien or {}).get('expiresAt') or ''
    bilan.verifier(fin[:4].isdigit() and int(fin[:4]) - int(time.strftime('%Y')) == 1,
                   f'cadre photo : lien valable un an ({fin or "sans fin"})')
    ident_lien = (lien or {}).get('id') or ''
    nouvelle = f'{int(fin[:4]) + 1 if fin[:4].isdigit() else 2099}-01-01T22:59:00.000Z'
    code_maj, _ = http('PATCH', IMMICH + f'/api/shared-links/{ident_lien}', {'expiresAt': nouvelle}, entetes)
    _, relu = http('GET', 'http://127.0.0.1:2283/api/shared-links/me', entetes={'x-immich-share-key': cle})
    bilan.verifier(code_maj == 200 and ((relu or {}).get('expiresAt') or '').startswith(nouvelle[:10]),
                   f'cadre photo : lien prolongé, même clé (PATCH {code_maj})')
    element = next((e for e in gestion.carte('photos_cadre')['elements']), None)
    if element:
        couper = next((a['id'] for a in element['actions'] if a['id'] == 'couper'), None)
        gestion.faire('photos_cadre', couper, element['id'])
    bilan.verifier(http('GET', 'http://127.0.0.1:2283/api/shared-links/me',
                        entetes={'x-immich-share-key': cle})[0] in (401, 403),
                   'cadre coupé : la clé est refusée')
    code, reponse, _ = gestion.faire('photos_invites', 'ouvrir', champs={'nom': 'Fête d’essai', 'duree': '1'})
    fiche = reponse.get('fiche') or {}
    cle = (fiche.get('adresse') or '').rsplit('/share/', 1)[-1]
    bilan.verifier(code == 200 and cle and len(fiche.get('qr') or []) >= 21,
                   f'dépôt des invités ouvert, adresse et QR code ({code})')
    photo = Path(dossier) / 'invite.jpg'
    photo.write_bytes(photos_d_essai(applications, [7])[0])
    envoi = [lancer('curl', '-s', '-o', '/dev/null', '-w', '%{http_code}', '-H', 'Host: hako-photos.local',
                    *(['-H', f'x-immich-share-key: {cle}'] if avec_cle else []), '-F', f'assetData=@{photo}',
                    '-F', 'deviceAssetId=essai', '-F', 'deviceId=essai',
                    '-F', 'fileCreatedAt=2026-01-01T12:00:00Z', '-F', 'fileModifiedAt=2026-01-01T12:00:00Z',
                    'http://127.0.0.1/api/assets').stdout
             for avec_cle in (False, True)]
    dans_l_album = applications.sql('SELECT count(*) FROM album_asset aa JOIN album a ON a.id = aa."albumId" '
                                    'WHERE a."albumName" = \'Fête d’essai\';')
    bilan.verifier(envoi == ['401', '201'] and dans_l_album == '1',
                   f'dépôt des invités : refusé sans la clé, photo rangée dans l’album avec '
                   f'({envoi}, {dans_l_album})')


def essai_hako(bilan, gestion, noms):
    _, reponse, _ = gestion.faire('boitier-rapport', 'preparer')
    texte = (reponse.get('telecharger') or {}).get('texte', '')
    bilan.verifier(texte and not any(n.lower() in texte.lower() for n in noms),
                   f'rapport sans prénom ni identifiant ({len(texte)} caractères)')
    _, _, fin = gestion.faire('boitier-test', 'tester')
    lignes = gestion.carte('boitier-test')['lignes']
    justes = ('bon', 'trouvée', 'trouvé', 'oui', 'elles répondent', 'ils répondent', 'juste')
    a_regarder = [ligne['libelle'] for ligne in lignes if not ligne['valeur'].startswith(justes)]
    bilan.verifier(fin.get('resultat') == 'fini',
                   f'test du branchement fini ; à regarder : {a_regarder or "rien"}')


def essai_frein(bilan, gestion):
    codes = [gestion.ouvrir(f'faux-{rang}-faux-faux-11')[0] for rang in range(5)]
    code_bon = gestion.ouvrir()[0]
    bilan.verifier(codes[:4] == [401] * 4 and codes[4] == 429 and code_bon == 429,
                   f'frein : 5 mots de passe faux, puis refus même du bon ({codes}, {code_bon})')
    time.sleep(62)
    bilan.verifier(gestion.ouvrir()[0] == 200, 'frein : accepté de nouveau après 1 minute')


def main():
    if os.geteuid() != 0:
        sys.exit('Erreur : lancer en root, sur une box d’essai.')
    if not Path('/var/lib/hakos/installee').exists():
        sys.exit('Erreur : la box n’est pas installée (lancer d’abord test-sur-boitier.sh --assistant 1).')
    bilan = Bilan()
    mot = 'essai-' + secrets.token_hex(10)
    applications = Applications()
    courriel = comptes.Immich('http://127.0.0.1:12283', applications.docker)._reprendre_admin(mot)
    gestion = Gestion(mot)
    with tempfile.TemporaryDirectory(prefix='hakos-essai-gestion-', dir='/var/tmp') as dossier:
        disques = Disques(dossier)
        voir_les_disques_en_boucle(True)
        try:
            essai_session(bilan, gestion, courriel)
            if os.environ.get('HAKOS_ESSAI_SEUL') == 'demenageur':
                essai_demenageur(bilan, gestion, applications, disques, courriel)
                essai_demenageur_fichiers(bilan, gestion, applications, disques, courriel)
                print(f'Bilan : {bilan.reussis} contrôles réussis, {bilan.echecs} échec(s).')
                return 1 if bilan.echecs else 0
            _, ident_essai = essai_personnes(bilan, gestion, applications)
            essai_telephones(bilan, gestion, applications, ident_essai)
            essai_fichiers(bilan, gestion, applications)
            essai_carte(bilan, gestion, applications, disques, courriel)
            essai_secours(bilan, gestion, applications, disques, ident_essai)
            essai_partage(bilan, gestion, applications, courriel, dossier)
            essai_demenageur(bilan, gestion, applications, disques, courriel)
            essai_demenageur_fichiers(bilan, gestion, applications, disques, courriel)
            noms = [*NOMS_INTERDITS, courriel, gestion.vue().get('prenom') or courriel]
            essai_hako(bilan, gestion, noms)
            essai_frein(bilan, gestion)
            journal = lancer('journalctl', '-u', 'hakos-gestion', '-o', 'cat', '--no-pager').stdout
            trouves = [n for n in noms if n and n in journal]
            bilan.verifier(not trouves,
                           f'journal de hakos-gestion sans prénom ni identifiant ({len(trouves)})')
        finally:
            disques.tout_detacher()
            voir_les_disques_en_boucle(False)
    print(f'Bilan : {bilan.reussis} contrôles réussis, {bilan.echecs} échec(s).')
    return 1 if bilan.echecs else 0


if __name__ == '__main__':
    sys.exit(main())
