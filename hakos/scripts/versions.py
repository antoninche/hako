#!/usr/bin/env python3
"""HakOS : fabriquer et publier une version pour les mises à jour à la demande (P13), depuis le Mac.

La procédure complète, avec la signature par une clé FIDO2, est dans docs/mises-a-jour.md. Ce
programme ne publie rien et ne touche à aucune clé privée : il prépare des fichiers et vérifie.

  scripts/versions.py fabriquer --depuis 2026.12.1[,…] --notes "…" [--securite] [--paquets FICHIER]
        Archive de /opt/box (boite-<V>.tar.gz) et manifeste (manifeste.json) de la version
        HAKOS_VERSION de versions.env, dans deploy/versions/<V>/. L'archive est reproductible :
        même dépôt, mêmes octets.
  scripts/versions.py index --ajouter <V> [--jours 90] [--index CHEMIN]
        Ajoute (ou remplace) la version <V> dans l'index (par défaut ../site/public/hakos/index.json),
        avec la date de publication et l'expiration ; l'ancienne signature est retirée.
  scripts/versions.py verifier [--index CHEMIN] [--signataires FICHIER]
        Vérifie l'index comme le fera la box : signature (ssh-keygen -Y verify), forme, expiration,
        puis chaque manifeste et chaque archive de deploy/versions/ par leur SHA-256.
  scripts/versions.py images [--executer]
        Les commandes qui recopient les images de versions.env dans ghcr.io/antoninche, empreinte
        gardée (skopeo copy --all --preserve-digests). Sans --executer, elles sont seulement écrites.

Adresses (décision du 30/12/2026) : index sur la page du site (antoninche.github.io/hako/hakos/),
manifeste et archive en release « hakos-v<V> » du dépôt antoninche/hako, images dans ghcr.io/antoninche.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
SORTIE = RACINE / 'deploy' / 'versions'
INDEX = RACINE.parent / 'site' / 'public' / 'hakos' / 'index.json'
SIGNATAIRES = RACINE / 'rootfs' / 'opt' / 'box' / 'maj' / 'signataires'
DEPOT = 'antoninche/hako'
RELEASES = f'https://github.com/{DEPOT}/releases/download'
REGISTRE = 'ghcr.io/antoninche'
IDENTITE, ESPACE_NOMS = 'hako-versions', 'hakos-maj'
DATE_ARCHIVE = 1_700_000_000       # date fixe des fichiers de l'archive (reproductible)
VERSION = re.compile(r'\d{4}\.\d{2}\.\d{1,3}')
# Fichiers de l'archive qui ne viennent pas de rootfs/opt/box : chemin dans /opt/box → dans le dépôt.
AJOUTS = {'versions.env': 'versions.env', 'test-sur-boitier.sh': 'scripts/test-sur-boitier.sh',
          'essai-assistant.py': 'scripts/essai-assistant.py', 'essai-gestion.py': 'scripts/essai-gestion.py'}
# Images de versions.env : clé de l'étiquette, clé de l'empreinte, nom court dans ghcr.io/antoninche.
IMAGES = (('IMMICH_VALKEY_IMAGE', 'IMMICH_VALKEY_DIGEST', 'hakos-valkey'),
          ('IMMICH_POSTGRES_IMAGE', 'IMMICH_POSTGRES_DIGEST', 'hakos-immich-postgres'),
          ('NEXTCLOUD_IMAGE', 'NEXTCLOUD_DIGEST', 'hakos-nextcloud'),
          ('NEXTCLOUD_POSTGRES_IMAGE', 'NEXTCLOUD_POSTGRES_DIGEST', 'hakos-nextcloud-postgres'),
          ('NGINX_IMAGE', 'NGINX_DIGEST', 'hakos-nginx'))


def erreur(texte):
    print(f'Erreur : {texte}', file=sys.stderr)
    sys.exit(1)


def lire_versions(chemin=RACINE / 'versions.env'):
    valeurs = {}
    for ligne in chemin.read_text(encoding='utf-8').splitlines():
        m = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)=(.*)', ligne.strip())
        if m:
            valeurs[m.group(1)] = m.group(2).strip()
    return valeurs


def sha256(octets):
    return hashlib.sha256(octets).hexdigest()


def iso(moment):
    return moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def liste_boite():
    sortie = subprocess.run(['bash', str(RACINE / 'scripts' / 'fichiers-boite.sh'), str(RACINE)],
                            check=True, capture_output=True, text=True).stdout
    return [ligne for ligne in sortie.splitlines() if ligne]


def archive_boite(liste):
    """tar.gz reproductible des fichiers de la liste, rangés comme dans /opt/box."""
    tampon = io.BytesIO()
    with gzip.GzipFile(fileobj=tampon, mode='wb', compresslevel=9, mtime=DATE_ARCHIVE) as compresse, \
            tarfile.open(fileobj=compresse, mode='w', format=tarfile.PAX_FORMAT) as tar:
        dossiers = sorted({str(p) for f in liste for p in Path(f).parents if str(p) != '.'})
        for dossier in dossiers:
            info = tarfile.TarInfo(dossier)
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, DATE_ARCHIVE
            tar.addfile(info)
        for relatif in liste:
            if relatif == 'maj/fichiers.txt':
                donnees = ''.join(f'{f}\n' for f in liste).encode()
                executable = False
            else:
                source = RACINE / AJOUTS[relatif] if relatif in AJOUTS else RACINE / 'rootfs' / 'opt' / 'box' / relatif
                donnees = source.read_bytes()
                # Mêmes droits que stage-box/02 : les ajouts sont des programmes, sauf versions.env.
                executable = (relatif != 'versions.env') if relatif in AJOUTS else \
                    (relatif.endswith('.sh') or os.access(source, os.X_OK))
            info = tarfile.TarInfo(relatif)
            info.size, info.mtime = len(donnees), DATE_ARCHIVE
            info.mode = 0o755 if executable else 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = 'root'
            tar.addfile(info, io.BytesIO(donnees))
    return tampon.getvalue()


def images_du_manifeste(valeurs, origine=False):
    """Les images de versions.env. origine=True : tirées de leur dépôt d'origine (essai en VM, avant
    toute copie dans ghcr.io/antoninche), même empreinte."""
    images = []
    immich = valeurs['IMMICH_VERSION']
    for nom, cle, court in (('immich-server', 'IMMICH_SERVER_DIGEST', 'hakos-immich-server'),
                            ('immich-machine-learning', 'IMMICH_ML_DIGEST', 'hakos-immich-machine-learning')):
        images.append({'nom': f'ghcr.io/immich-app/{nom}:{immich}',
                       'source': f'{REGISTRE}/{court}@{valeurs[cle]}', 'origine': f'ghcr.io/immich-app/{nom}'})
    for cle, cle_empreinte, court in IMAGES:
        images.append({'nom': valeurs[cle], 'source': f'{REGISTRE}/{court}@{valeurs[cle_empreinte]}',
                       'origine': valeurs[cle].rsplit(':', 1)[0]})
    if origine:
        for image in images:
            image['source'] = f'{image["origine"]}@{image["source"].split("@", 1)[1]}'
    for image in images:
        if not re.fullmatch(r'.+@sha256:[0-9a-f]{64}', image['source']):
            erreur(f'empreinte manquante pour {image["nom"]} dans versions.env')
    return images


def fabriquer(arguments):
    valeurs = lire_versions()
    version = valeurs.get('HAKOS_VERSION', '')
    if not VERSION.fullmatch(version):
        erreur('HAKOS_VERSION de versions.env n’est pas au format AAAA.MM.n')
    depuis = [v.strip() for v in arguments.depuis.split(',') if v.strip()]
    if not depuis or not all(VERSION.fullmatch(v) for v in depuis) or version in depuis:
        erreur('--depuis : une ou plusieurs versions AAAA.MM.n, différentes de la nouvelle')
    if len(arguments.notes) > 600:
        erreur('--notes : 600 caractères au plus')
    paquets = []
    if arguments.paquets:
        for ligne in Path(arguments.paquets).read_text(encoding='utf-8').splitlines():
            ligne = ligne.split('#', 1)[0].strip()
            if ligne:
                nom, _, figee = ligne.partition('=')
                paquets.append({'nom': nom.strip(), 'version': figee.strip()})
    liste = liste_boite()
    archive = archive_boite(liste)
    dossier = Path(arguments.sortie) / version if arguments.sortie else SORTIE / version
    dossier.mkdir(parents=True, exist_ok=True)
    adresse = arguments.adresse.rstrip('/') if arguments.adresse else f'{RELEASES}/hakos-v{version}'
    nom_archive = f'boite-{version}.tar.gz'
    (dossier / nom_archive).write_bytes(archive)
    nextcloud = valeurs['NEXTCLOUD_IMAGE'].rsplit(':', 1)[1].split('-', 1)[0]
    manifeste = {'format': 1, 'version': version, 'depuis': depuis, 'notes': arguments.notes,
                 'boite': {'url': f'{adresse}/{nom_archive}', 'sha256': sha256(archive),
                           'taille': len(archive)},
                 'images': images_du_manifeste(valeurs, arguments.sources == 'origine'), 'paquets': paquets,
                 'controles': {'immich': valeurs['IMMICH_VERSION'], 'nextcloud': nextcloud}}
    texte = json.dumps(manifeste, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
    (dossier / 'manifeste.json').write_text(texte, encoding='utf-8')
    publication = {'securite': arguments.securite, 'taille': arguments.taille}
    (dossier / 'publication.json').write_text(json.dumps(publication) + '\n', encoding='utf-8')
    print(f'Version {version} prête dans {dossier} :')
    print(f'  {nom_archive}  {len(archive)} octets  sha256 {sha256(archive)}')
    print(f'  manifeste.json  sha256 {sha256(texte.encode())}')
    print(f'  {len(liste)} fichiers de /opt/box, {len(manifeste["images"])} images, {len(paquets)} paquet(s)')


def lire_index(chemin):
    try:
        return json.loads(chemin.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'format': 1, 'versions': []}


def index(arguments):
    chemin = Path(arguments.index)
    version = arguments.ajouter
    dossier = SORTIE / version
    manifeste_octets = (dossier / 'manifeste.json').read_bytes()
    manifeste = json.loads(manifeste_octets)
    publication = json.loads((dossier / 'publication.json').read_text(encoding='utf-8'))
    actuel = lire_index(chemin)
    versions = [v for v in actuel.get('versions', []) if v.get('version') != version]
    versions.append({'version': version, 'depuis': manifeste['depuis'], 'notes': manifeste['notes'],
                     'securite': bool(publication.get('securite')),
                     'taille': int(publication.get('taille') or 0) or manifeste['boite']['taille'],
                     'manifeste': {'url': f'{RELEASES}/hakos-v{version}/manifeste.json',
                                   'sha256': sha256(manifeste_octets)}})
    versions.sort(key=lambda v: tuple(int(x) for x in v['version'].split('.')))
    maintenant = datetime.now(UTC).replace(microsecond=0)
    nouvel = {'format': 1, 'publie': iso(maintenant), 'expire': iso(maintenant + timedelta(days=arguments.jours)),
              'versions': versions}
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(json.dumps(nouvel, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    Path(f'{chemin}.sig').unlink(missing_ok=True)
    print(f'{chemin} : {len(versions)} version(s), expire le {nouvel["expire"]}. À signer maintenant :')
    print(f'  ssh-keygen -Y sign -f ~/.ssh/id_ed25519_sk_hakos -n {ESPACE_NOMS} {chemin}')


def verifier(arguments):
    chemin = Path(arguments.index)
    signature = Path(f'{chemin}.sig')
    if not signature.is_file():
        erreur(f'{signature} absent : l’index n’est pas signé')
    with open(chemin, 'rb') as entree:
        fini = subprocess.run(['ssh-keygen', '-Y', 'verify', '-f', arguments.signataires, '-I', IDENTITE,
                               '-n', ESPACE_NOMS, '-s', str(signature)], stdin=entree, capture_output=True, text=True)
    if fini.returncode != 0:
        erreur(f'signature refusée : {fini.stderr.strip() or fini.stdout.strip()}')
    print(f'Signature bonne : {fini.stdout.strip()}')
    lu = json.loads(chemin.read_text(encoding='utf-8'))
    expire = datetime.strptime(lu['expire'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)
    if expire <= datetime.now(UTC) + timedelta(days=14):
        erreur(f'l’index expire le {lu["expire"]} : moins de 14 jours, à republier')
    for entree in lu['versions']:
        dossier = SORTIE / entree['version']
        if not (dossier / 'manifeste.json').is_file():
            print(f'  {entree["version"]} : pas dans deploy/versions/, non revérifiée ici')
            continue
        octets = (dossier / 'manifeste.json').read_bytes()
        if sha256(octets) != entree['manifeste']['sha256']:
            erreur(f'{entree["version"]} : le manifeste ne correspond pas à l’index')
        manifeste = json.loads(octets)
        archive = dossier / manifeste['boite']['url'].rsplit('/', 1)[1]
        if sha256(archive.read_bytes()) != manifeste['boite']['sha256']:
            erreur(f'{entree["version"]} : l’archive ne correspond pas au manifeste')
        print(f'  {entree["version"]} : manifeste et archive conformes (depuis {", ".join(entree["depuis"])})')
    print(f'Index valable jusqu’au {lu["expire"]}.')


def images(arguments):
    commandes = []
    for image in images_du_manifeste(lire_versions()):
        empreinte = image['source'].split('@', 1)[1]
        etiquette = image['nom'].rsplit(':', 1)[1]
        cible = image['source'].split('@', 1)[0]
        commandes.append(['skopeo', 'copy', '--all', '--preserve-digests',
                          f'docker://{image["origine"]}@{empreinte}', f'docker://{cible}:{etiquette}'])
    for commande in commandes:
        print(' '.join(commande))
        if arguments.executer:
            subprocess.run(commande, check=True)
    if not arguments.executer:
        print('(rien n’a été copié : relancer avec --executer, connecté à ghcr.io par « skopeo login ghcr.io »)')


def principal():
    analyse = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    sous = analyse.add_subparsers(dest='action', required=True)
    f = sous.add_parser('fabriquer')
    f.add_argument('--depuis', required=True)
    f.add_argument('--notes', required=True)
    f.add_argument('--securite', action='store_true')
    f.add_argument('--paquets')
    f.add_argument('--taille', type=int, default=0, help='octets à télécharger annoncés (images comprises)')
    # Essai en VM seulement (scripts/essai-maj.py) : jamais pour une vraie version.
    f.add_argument('--sortie', help='essai : dossier où ranger <V>/ (par défaut deploy/versions)')
    f.add_argument('--adresse', help='essai : adresse de l’archive (par défaut la release hakos-v<V>)')
    f.add_argument('--sources', choices=('ghcr', 'origine'), default='ghcr',
                   help='essai : images tirées de leur dépôt d’origine plutôt que de ghcr.io/antoninche')
    i = sous.add_parser('index')
    i.add_argument('--ajouter', required=True)
    i.add_argument('--jours', type=int, default=90)
    i.add_argument('--index', default=str(INDEX))
    v = sous.add_parser('verifier')
    v.add_argument('--index', default=str(INDEX))
    v.add_argument('--signataires', default=str(SIGNATAIRES))
    m = sous.add_parser('images')
    m.add_argument('--executer', action='store_true')
    arguments = analyse.parse_args()
    {'fabriquer': fabriquer, 'index': index, 'verifier': verifier, 'images': images}[arguments.action](arguments)


if __name__ == '__main__':
    principal()
