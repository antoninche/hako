"""HakOS : mises à jour à la demande (P13 ; conception P9, décisions des fondateurs mises-a-jour.md).

En root, lancé par systemd, jamais par la page :
  maj.py chercher    hakos-maj-chercher.service (chaque jour par son minuteur, ou à la demande de
                     « Gérer ma HAKO ») : lit l'index public signé, le vérifie, écrit l'état ;
  maj.py appliquer   hakos-maj.service, quand « Gérer ma HAKO » a déposé une demande (le mot de passe
                     de la personne responsable a été vérifié par hakos-gestion) ;
  maj.py reprendre   hakos-maj-reprise.service, à chaque démarrage, avant les applications : une mise
                     à jour coupée en route (courant, plantage) est défaite ;
  maj.py etat        affiche l'état public (pour les essais).

Ce que la box croit, et rien d'autre :
  - l'index (index.json) n'est accepté que signé par une clé de signataires (ssh-keygen -Y verify,
    identité « hako-versions », espace de noms « hakos-maj »), non expiré, publié après le dernier
    index accepté, avec une heure synchronisée ;
  - le manifeste d'une version et l'archive de /opt/box sont vérifiés par leur SHA-256, écrit dans
    l'index signé (le manifeste) et dans le manifeste (l'archive) ;
  - les images sont tirées par leur empreinte (dépôt@sha256:…), puis nommées comme dans versions.env ;
  - une version n'est jamais plus ancienne que la plus haute déjà installée (plus-haute).
Au moindre écart, rien n'est appliqué.

Une mise à jour, étape par étape (une étape = une version de l'index) :
  1. place          assez de place pour les téléchargements et la copie, sinon refus sans rien toucher ;
  2. téléchargement manifeste, archive, images ; les applications tournent encore ;
  3. copie          arrêt des photos et des fichiers, copie à froid de /opt/box (avec les .env), des
                    deux bases Postgres et du code de Nextcloud (pas ses fichiers : html/data) ;
  4. installation   nouveaux fichiers de /opt/box, lignes de versions des .env, paquets figés, images ;
  5. contrôles      toutes les applications saines et aux versions attendues, en 20 minutes au plus ;
  6. fin            « Terminé » : plus de retour arrière, la copie est effacée.
Un échec en 4 ou 5, ou une coupure de courant en 3, 4 ou 5 : retour automatique à la copie.
Les photos et les fichiers ne sont jamais copiés ni touchés : les migrations n'y vont pas.

Le journal (journal.json) dit où en est l'étape en cours ; il est écrit avant chaque geste qui
change la box, en fichier provisoire puis renommé, avec fsync. L'état public (public/etat.json,
que le nginx de l'accueil sert à http://hako.local/api/maj) ne contient ni secret
ni prénom ; « Gérer ma HAKO » y reporte aussi les deux interrupteurs.

Bibliothèque standard de Python seulement. Variables d'essai : HAKOS_BOITE (/opt/box),
HAKOS_MAJ (/var/lib/hakos-maj), HAKOS_MAJ_INDEX
(adresse de l'index), HAKOS_ESSAI=1 (adresses http:// acceptées, pour le serveur d'essai de la VM ;
avec lui, HAKOS_MAJ_DELAI_CONTROLES : secondes laissées aux contrôles).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

INDEX = 'https://antoninche.github.io/hako/hakos/index.json'
IDENTITE = 'hako-versions'
ESPACE_NOMS = 'hakos-maj'
FORMAT = 1
VERSION = re.compile(r'(\d{4})\.(\d{2})\.(\d{1,3})')
EMPREINTE = re.compile(r'sha256:[0-9a-f]{64}')
SHA256 = re.compile(r'[0-9a-f]{64}')
NOM_IMAGE = re.compile(r'[a-z0-9][a-z0-9._/:-]{0,200}')
SOURCE_IMAGE = re.compile(r'[a-z0-9][a-z0-9._/-]{0,200}@sha256:[0-9a-f]{64}')
NOM_PAQUET = re.compile(r'[a-z0-9][a-z0-9+.-]{0,80}')
VERSION_PAQUET = re.compile(r'[0-9A-Za-z.+:~-]{1,80}')

INDEX_MAX = 1024 * 1024
SIGNATURE_MAX = 16 * 1024
MANIFESTE_MAX = 1024 * 1024
ARCHIVE_MAX = 512 * 1024 * 1024
DELAI_RESEAU = 60
DELAI_PULL = 3600
DELAI_CONTROLES = 20 * 60
MARGE = 2 * 1024 ** 3          # octets laissés libres en plus de ce que la mise à jour demande
AVANCE_PERMISE = timedelta(days=1)   # un index « publié » un peu dans le futur (horloges)

APPLICATIONS = ('immich', 'nextcloud')      # arrêtées pendant la copie et l'installation
ACCUEIL = 'home'                            # nginx de la page : arrêté seulement s'il change
# Données de /opt/box que la mise à jour ne copie ni ne remplace jamais (photos, fichiers, bases,
# caches, modèles) : chemins relatifs à /opt/box. Les bases et le code de Nextcloud sont copiés à part.
DONNEES = ('images', 'immich/library', 'immich/postgres', 'immich/cache', 'immich/model-cache',
           'nextcloud/db', 'nextcloud/html')
BASES = (('immich-postgres', 'immich/postgres'), ('nextcloud-db', 'nextcloud/db'))
NEXTCLOUD_CODE = 'nextcloud/html'           # copié sans html/data (les fichiers de la famille)
UNITES = 'systemd'
SERVICES_A_RELANCER = ('hakos-gestion.service', 'hakos-noms.service')

# Les quatre étapes montrées sur la page (maquette) : téléchargement, copie, installation, contrôles.
ETAPES_PAGE = {'telechargement': 1, 'copie': 2, 'copie_faite': 2, 'installation': 3, 'controles': 4,
               'retour': 4}

MESSAGES = {
    'place': ('Il n’y a pas assez de place sur la HAKO pour installer la mise à jour. Supprimez des '
              'vidéos en double, puis réessayez.'),
    'reseau': 'La HAKO n’a pas pu joindre internet. Elle réessaiera demain.',
    'signature': ('La HAKO a reçu une liste de versions qui n’est pas signée par HAKO. Elle l’a '
                  'ignorée : rien n’a été installé.'),
    'expire': ('La liste des versions est trop ancienne. La HAKO réessaiera ; si cela dure, '
               'écrivez-nous.'),
    'heure': 'La HAKO n’est pas sûre de l’heure. Elle réessaiera quand l’heure sera synchronisée.',
    'cles': 'Cette HAKO n’a pas de clé pour vérifier les versions. Écrivez-nous.',
    'invalide': 'La liste des versions est illisible. La HAKO réessaiera demain.',
    'telechargement': ('Le téléchargement n’a pas pu aller au bout, ou ce qui est arrivé n’est pas '
                       'ce qui était annoncé. Rien n’a changé. Réessayez plus tard.'),
    'occupee': 'Une mise à jour est déjà en cours.',
    'aucune': 'Il n’y a pas de mise à jour à installer.',
}


class Echec(Exception):
    """Une étape qui ne peut pas aller au bout. code : clé de MESSAGES ou mot court du journal."""

    def __init__(self, code, detail=''):
        super().__init__(f'{code} {detail}'.strip())
        self.code = code
        self.detail = detail


# --- Outils ---

def maintenant():
    return datetime.now(UTC)


def iso(moment):
    return moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def lire_date(texte):
    if not isinstance(texte, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', texte):
        raise Echec('invalide', 'date')
    return datetime.strptime(texte, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)


def cle_version(texte):
    """(2026, 12, 1) pour « 2026.12.1 » ; Echec si le texte n'est pas une version de HakOS."""
    m = VERSION.fullmatch(texte or '') if isinstance(texte, str) else None
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise Echec('invalide', 'version')
    return tuple(int(x) for x in m.groups())


def ecrire_json(chemin, donnees, mode=0o600):
    """Écrit en fichier provisoire du même dossier, fsync, puis renomme : entier ou pas du tout."""
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    descripteur, provisoire = tempfile.mkstemp(dir=chemin.parent, prefix=f'.{chemin.name}.')
    try:
        with os.fdopen(descripteur, 'w', encoding='utf-8') as fichier:
            json.dump(donnees, fichier, ensure_ascii=False, indent=1, sort_keys=True)
            fichier.write('\n')
            fichier.flush()
            os.fsync(fichier.fileno())
        os.chmod(provisoire, mode)
        os.replace(provisoire, chemin)
        synchroniser_dossier(chemin.parent)
    except BaseException:
        Path(provisoire).unlink(missing_ok=True)
        raise


def lire_json(chemin, defaut=None):
    try:
        return json.loads(Path(chemin).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return defaut


def synchroniser_dossier(dossier):
    descripteur = os.open(dossier, os.O_RDONLY)
    try:
        os.fsync(descripteur)
    finally:
        os.close(descripteur)


def lire_valeurs(texte):
    """Lignes CLÉ=valeur d'un fichier versions.env (dernière valeur gardée)."""
    valeurs = {}
    for ligne in texte.splitlines():
        m = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)=(.*)', ligne.strip())
        if m:
            valeurs[m.group(1)] = m.group(2).strip()
    return valeurs


def remplacer_valeurs(env, nouvelles):
    """Le texte d'un .env où chaque clé de nouvelles prend sa nouvelle valeur ; une clé absente est
    ajoutée à la fin. Les autres lignes (mots de passe de la base…) restent telles quelles."""
    vues, lignes = set(), []
    for ligne in env.splitlines():
        m = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)=.*', ligne.strip())
        if m and m.group(1) in nouvelles:
            lignes.append(f'{m.group(1)}={nouvelles[m.group(1)]}')
            vues.add(m.group(1))
        else:
            lignes.append(ligne)
    lignes.extend(f'{cle}={valeur}' for cle, valeur in nouvelles.items() if cle not in vues)
    return '\n'.join(lignes) + '\n'


def sha256_fichier(chemin):
    calcul = hashlib.sha256()
    with open(chemin, 'rb') as fichier:
        for bloc in iter(lambda: fichier.read(1024 * 1024), b''):
            calcul.update(bloc)
    return calcul.hexdigest()


def chemin_sur(nom):
    """Vrai pour un chemin relatif simple, sans « .. » ni début par « / »."""
    chemin = PurePosixPath(nom)
    return (bool(nom) and not chemin.is_absolute() and '..' not in chemin.parts
            and all(p not in ('', '.') for p in chemin.parts) and '\\' not in nom)


def dans_donnees(relatif):
    return any(relatif == d or relatif.startswith(d + '/') for d in DONNEES)


# --- Lecture de l'index et du manifeste ---

def lire_index(octets):
    """L'index signé, vérifié dans sa forme. Rend {'publie', 'expire', 'versions': [...]}."""
    try:
        index = json.loads(octets)
    except ValueError:
        raise Echec('invalide', 'json') from None
    if not isinstance(index, dict) or index.get('format') != FORMAT:
        raise Echec('invalide', 'format')
    publie, expire = lire_date(index.get('publie')), lire_date(index.get('expire'))
    versions = index.get('versions')
    if not isinstance(versions, list) or len(versions) > 200:
        raise Echec('invalide', 'versions')
    propres = []
    for entree in versions:
        if not isinstance(entree, dict):
            raise Echec('invalide', 'version')
        cle_version(entree.get('version'))
        depuis = entree.get('depuis')
        if not isinstance(depuis, list) or not depuis or len(depuis) > 50:
            raise Echec('invalide', 'depuis')
        for v in depuis:
            cle_version(v)
        manifeste = entree.get('manifeste')
        if not isinstance(manifeste, dict) or not isinstance(manifeste.get('url'), str) \
                or not SHA256.fullmatch(manifeste.get('sha256') or ''):
            raise Echec('invalide', 'manifeste')
        notes = entree.get('notes', '')
        taille = entree.get('taille', 0)
        if not isinstance(notes, str) or len(notes) > 600 or not isinstance(taille, int) or taille < 0:
            raise Echec('invalide', 'notes')
        propres.append({'version': entree['version'], 'depuis': list(depuis),
                        'securite': entree.get('securite') is True, 'notes': notes, 'taille': taille,
                        'manifeste': {'url': manifeste['url'], 'sha256': manifeste['sha256']}})
    return {'publie': publie, 'expire': expire, 'versions': propres}


def lire_manifeste(octets, attendue):
    try:
        manifeste = json.loads(octets)
    except ValueError:
        raise Echec('telechargement', 'manifeste illisible') from None
    if not isinstance(manifeste, dict) or manifeste.get('format') != FORMAT \
            or manifeste.get('version') != attendue:
        raise Echec('telechargement', 'manifeste')
    boite = manifeste.get('boite')
    if not isinstance(boite, dict) or not isinstance(boite.get('url'), str) \
            or not SHA256.fullmatch(boite.get('sha256') or '') or not isinstance(boite.get('taille'), int) \
            or not 0 < boite['taille'] <= ARCHIVE_MAX:
        raise Echec('telechargement', 'archive')
    images = manifeste.get('images', [])
    if not isinstance(images, list):
        raise Echec('telechargement', 'images')
    for image in images:
        if not isinstance(image, dict) or not NOM_IMAGE.fullmatch(image.get('nom') or '') \
                or not SOURCE_IMAGE.fullmatch(image.get('source') or ''):
            raise Echec('telechargement', 'image')
    paquets = manifeste.get('paquets', [])
    if not isinstance(paquets, list):
        raise Echec('telechargement', 'paquets')
    for paquet in paquets:
        if not isinstance(paquet, dict) or not NOM_PAQUET.fullmatch(paquet.get('nom') or '') \
                or not VERSION_PAQUET.fullmatch(paquet.get('version') or ''):
            raise Echec('telechargement', 'paquet')
    controles = manifeste.get('controles', {})
    if not isinstance(controles, dict) or not all(isinstance(v, str) and len(v) < 40
                                                  for v in controles.values()):
        raise Echec('telechargement', 'controles')
    return manifeste


def choisir_chemin(index, actuelle, plus_haute):
    """Les versions à installer, dans l'ordre, depuis actuelle : à chaque pas, la plus haute version
    qui accepte la version du moment (« depuis »). Jamais une version ≤ plus_haute."""
    plancher = max(cle_version(actuelle), cle_version(plus_haute) if plus_haute else (0, 0, 0))
    chemin, courante = [], actuelle
    while len(chemin) < 50:
        candidates = [e for e in index['versions']
                      if courante in e['depuis'] and cle_version(e['version']) > plancher]
        if not candidates:
            break
        suivante = max(candidates, key=lambda e: cle_version(e['version']))
        chemin.append(suivante)
        courante, plancher = suivante['version'], cle_version(suivante['version'])
    return chemin


def proposee_de(chemin):
    """Ce que la page montre d'une suite de versions : la dernière, ses notes, la taille de toutes."""
    derniere = chemin[-1]
    return {'version': derniere['version'], 'notes': derniere['notes'],
            'taille': sum(e['taille'] for e in chemin), 'etapes': len(chemin),
            'securite': any(e['securite'] for e in chemin)}


# --- La box ---

class Box:
    """Tout ce qui touche au système passe par ici : les essais remplacent executer et telecharger."""

    def __init__(self, boite=None, dossier=None, index=None, essai=None,
                 executer=None, telecharger=None, horloge=maintenant, attendre=time.sleep,
                 delai_controles=DELAI_CONTROLES):
        self.boite = Path(boite or os.environ.get('HAKOS_BOITE', '/opt/box'))
        self.dossier = Path(dossier or os.environ.get('HAKOS_MAJ', '/var/lib/hakos-maj'))
        self.index = index or os.environ.get('HAKOS_MAJ_INDEX', INDEX)
        self.essai = (os.environ.get('HAKOS_ESSAI') == '1') if essai is None else essai
        self.executer = executer or self._executer
        self.telecharger = telecharger or self._telecharger
        self.horloge = horloge
        self.attendre = attendre
        self.delai_controles = delai_controles
        if self.essai and os.environ.get('HAKOS_MAJ_DELAI_CONTROLES', '').isdigit():
            # Essai en VM seulement : un contrôle en échec n'attend pas 20 minutes.
            self.delai_controles = int(os.environ['HAKOS_MAJ_DELAI_CONTROLES'])

    # Fichiers de la mise à jour (sur la partition de données : /var/lib/hakos-maj y est monté).
    @property
    def journal(self):
        return self.dossier / 'journal.json'

    @property
    def etat_fichier(self):
        return self.dossier / 'public' / 'etat.json'

    @property
    def demande(self):
        return self.dossier / 'demande.json'

    @property
    def reglages_fichier(self):
        return self.dossier / 'reglages.json'

    @property
    def memoire(self):
        return self.dossier / 'memoire.json'     # plus haute version, dernier index accepté

    @property
    def copies(self):
        return self.dossier / 'copie'

    @property
    def arrivees(self):
        return self.dossier / 'arrivee'

    def ecrire_log(self, texte):
        # Mots fixes, versions et nombres seulement : jamais de prénom ni de secret.
        print(texte, flush=True)

    # --- Système ---

    @staticmethod
    def _executer(arguments, delai=600, entree=None, dossier=None):
        try:
            fini = subprocess.run(arguments, input=entree, capture_output=True, timeout=delai,
                                  cwd=dossier, check=False)
        except FileNotFoundError:
            return 127, b'', b''
        except subprocess.TimeoutExpired:
            return 124, b'', b''
        return fini.returncode, fini.stdout, fini.stderr

    def _telecharger(self, adresse, cible, taille_max):
        """Télécharge adresse dans cible (fichier), taille_max octets au plus. Echec('reseau'…)."""
        if not adresse.startswith('https://') and not (self.essai and adresse.startswith('http://')):
            raise Echec('telechargement', 'adresse')
        requete = urllib.request.Request(adresse, headers={'User-Agent': 'HakOS'})
        try:
            with urllib.request.urlopen(requete, timeout=DELAI_RESEAU) as reponse, open(cible, 'wb') as sortie:
                recu = 0
                while bloc := reponse.read(1024 * 1024):
                    recu += len(bloc)
                    if recu > taille_max:
                        raise Echec('telechargement', 'trop grand')
                    sortie.write(bloc)
        except (urllib.error.URLError, OSError, TimeoutError) as erreur:
            raise Echec('reseau', type(erreur).__name__) from None

    def lire(self, adresse, taille_max):
        with tempfile.TemporaryDirectory(dir=self.dossier) as temp:
            cible = Path(temp) / 'f'
            self.telecharger(adresse, cible, taille_max)
            return cible.read_bytes()

    def version_actuelle(self):
        return lire_valeurs((self.boite / 'versions.env').read_text(encoding='utf-8')).get('HAKOS_VERSION')

    def reglages(self):
        lus = lire_json(self.reglages_fichier, {})
        lus = lus if isinstance(lus, dict) else {}
        return {'chaque_jour': lus.get('chaque_jour') is not False,       # décision 2 : oui par défaut
                'securite_auto': lus.get('securite_auto') is True}        # CRA, préparé : non par défaut

    def heure_sure(self):
        code, sortie, _ = self.executer(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'], 10)
        return code == 0 and sortie.strip() == b'yes'

    # --- État public ---

    def etat(self):
        lu = lire_json(self.etat_fichier, {})
        return lu if isinstance(lu, dict) else {}

    def publier_etat(self, **changements):
        etat = self.etat()
        etat.update(changements)
        etat.update(self.reglages())
        etat['version'] = self.version_actuelle()
        ecrire_json(self.etat_fichier, etat, 0o644)
        return etat

    # --- Vérification de l'index ---

    def verifier_signature(self, donnees, signature):
        signataires = self.boite / 'maj' / 'signataires'
        try:
            cles = [ligne for ligne in signataires.read_text(encoding='utf-8').splitlines()
                    if ligne.strip() and not ligne.lstrip().startswith('#')]
        except OSError:
            cles = []
        if not cles:
            raise Echec('cles')
        with tempfile.TemporaryDirectory(dir=self.dossier) as temp:
            fichier = Path(temp) / 'index.json.sig'
            fichier.write_bytes(signature)
            code, _, _ = self.executer(['ssh-keygen', '-Y', 'verify', '-f', str(signataires), '-I', IDENTITE,
                                        '-n', ESPACE_NOMS, '-s', str(fichier)], 30, entree=donnees)
        if code != 0:
            raise Echec('signature')

    def index_verifie(self):
        """L'index lu sur internet, signé, à jour et plus récent que le dernier accepté."""
        donnees = self.lire(self.index, INDEX_MAX)
        signature = self.lire(self.index + '.sig', SIGNATURE_MAX)
        self.verifier_signature(donnees, signature)
        index = lire_index(donnees)
        if not self.heure_sure():
            raise Echec('heure')
        instant = self.horloge()
        if instant >= index['expire'] or index['publie'] > instant + AVANCE_PERMISE:
            raise Echec('expire')
        memoire = lire_json(self.memoire, {}) or {}
        deja = memoire.get('dernier_index')
        if deja and index['publie'] < lire_date(deja):
            raise Echec('expire', 'plus ancien que le dernier accepté')
        memoire['dernier_index'] = iso(index['publie'])
        ecrire_json(self.memoire, memoire)
        return index

    def plus_haute(self):
        memoire = lire_json(self.memoire, {}) or {}
        return memoire.get('plus_haute')

    # --- Chercher ---

    def chercher(self, manuelle=False):
        """Lit l'index ; rend l'état publié. Le minuteur respecte l'interrupteur « chaque jour »."""
        if not manuelle and not self.reglages()['chaque_jour']:
            self.ecrire_log('recherche : interrupteur coupé, rien demandé')
            return self.publier_etat()
        if self.journal.exists():
            return self.etat()
        instant = iso(self.horloge())
        try:
            index = self.index_verifie()
            chemin = choisir_chemin(index, self.version_actuelle(), self.plus_haute())
        except Echec as echec:
            self.ecrire_log(f'recherche : refus ({echec.code})')
            etat = self.etat().get('etat')
            garde = etat if etat in ('prete', 'revenue', 'refusee') else 'a_jour'
            return self.publier_etat(etat=garde, recherche={'le': instant, 'resultat': echec.code,
                                                            'message': MESSAGES.get(echec.code, '')})
        recherche = {'le': instant, 'resultat': 'ok', 'message': ''}
        if not chemin:
            self.ecrire_log('recherche : à jour')
            return self.publier_etat(etat='a_jour', proposee=None, recherche=recherche)
        derniere = chemin[-1]
        proposee = proposee_de(chemin)
        self.ecrire_log(f'recherche : version {derniere["version"]} proposée ({len(chemin)} étape(s))')
        etat = self.publier_etat(etat='prete', proposee=proposee, recherche=recherche)
        if not manuelle and self.reglages()['securite_auto'] and proposee['securite']:
            # CRA (préparé, coupé par défaut) : un correctif de sécurité s'installe seul, la nuit.
            self.deposer_demande(derniere['version'], 'automatique')
        return etat

    def deposer_demande(self, version, origine):
        ecrire_json(self.demande, {'version': version, 'origine': origine, 'le': iso(self.horloge())})

    # --- Appliquer ---

    def appliquer(self):
        demande = lire_json(self.demande)
        self.demande.unlink(missing_ok=True)
        if not isinstance(demande, dict) or not isinstance(demande.get('version'), str):
            self.ecrire_log('appliquer : aucune demande lisible')
            return self.etat()
        if self.journal.exists():
            self.ecrire_log('appliquer : une mise à jour est déjà en cours')
            return self.etat()
        try:
            index = self.index_verifie()
            chemin = choisir_chemin(index, self.version_actuelle(), self.plus_haute())
        except Echec as echec:
            self.ecrire_log(f'appliquer : index refusé ({echec.code})')
            return self.publier_etat(etat='refusee', message=MESSAGES.get(echec.code, ''))
        voulue = cle_version(demande['version'])
        chemin = [e for e in chemin if cle_version(e['version']) <= voulue]
        if not chemin:
            return self.publier_etat(etat='a_jour', proposee=None, message=MESSAGES['aucune'])
        self.publier_etat(proposee=proposee_de(chemin))
        self.ecrire_log(f'appliquer : {len(chemin)} étape(s), demandée par {demande.get("origine")}')
        for entree in chemin:
            depart = self.version_actuelle()
            try:
                self.etape(entree)
            except Echec as echec:
                if self.journal.exists():
                    revenue = self.retour(echec.code)
                    return revenue
                self.ecrire_log(f'étape {entree["version"]} : refusée avant tout changement ({echec.code})')
                self.nettoyer_arrivee()
                return self.publier_etat(etat='refusee' if echec.code == 'place' else 'prete',
                                         message=MESSAGES.get(echec.code, MESSAGES['telechargement']))
            self.ecrire_log(f'étape {depart} → {entree["version"]} : terminée')
        reste = choisir_chemin(index, self.version_actuelle(), self.plus_haute())
        return self.publier_etat(etat='prete' if reste else 'terminee', message='',
                                 proposee=self.etat().get('proposee') if reste else None,
                                 derniere={'version': self.version_actuelle(), 'le': iso(self.horloge())})

    def ecrire_journal(self, **changements):
        journal = lire_json(self.journal, {}) or {}
        journal.update(changements)
        ecrire_json(self.journal, journal)
        if 'phase' in changements:
            self.publier_etat(etat='en_cours', etape=ETAPES_PAGE.get(changements['phase'], 1),
                              cible=journal.get('vers'))
        return journal

    def etape(self, entree):
        version = entree['version']
        arrivee = self.arrivees / version
        arrivee.mkdir(parents=True, exist_ok=True)
        self.publier_etat(etat='en_cours', etape=1, cible=version, message='')

        # 1-2. Manifeste, place, archive, images : rien ne change encore, les applications tournent.
        manifeste_octets = self.lire(entree['manifeste']['url'], MANIFESTE_MAX)
        if hashlib.sha256(manifeste_octets).hexdigest() != entree['manifeste']['sha256']:
            raise Echec('telechargement', 'empreinte du manifeste')
        manifeste = lire_manifeste(manifeste_octets, version)
        if self.version_actuelle() not in manifeste.get('depuis', []):
            raise Echec('telechargement', 'version de départ')
        self.controler_place(manifeste, entree)
        archive = arrivee / 'boite.tar.gz'
        self.telecharger(manifeste['boite']['url'], archive, manifeste['boite']['taille'])
        if sha256_fichier(archive) != manifeste['boite']['sha256']:
            raise Echec('telechargement', 'empreinte de l’archive')
        nouveaux = arrivee / 'boite'
        self.deballer(archive, nouveaux)
        for image in manifeste['images']:
            self.tirer(image)

        # 3. Copie à froid : à partir d'ici, tout échec ou coupure ramène à la copie.
        depart = self.version_actuelle()
        self.ecrire_journal(phase='copie', de=depart, vers=version, debut=iso(self.horloge()),
                            images_avant=self.images_en_service(),
                            paquets_avant=self.versions_paquets(manifeste['paquets']),
                            accueil_change=self.accueil_change(nouveaux, manifeste))
        self.arreter(APPLICATIONS)
        self.copier(depart)
        self.ecrire_journal(phase='copie_faite')

        # 4. Installation.
        self.ecrire_journal(phase='installation')
        self.installer_fichiers(nouveaux)
        self.mettre_env()
        self.installer_paquets(manifeste['paquets'])
        for image in manifeste['images']:
            self.nommer(image)
        self.installer_unites()
        journal = lire_json(self.journal, {})
        if journal.get('accueil_change'):
            self.compose(ACCUEIL, 'up', '-d', '--force-recreate', '--remove-orphans')
        self.compose_tous('up', '-d', '--remove-orphans')

        # 5. Contrôles.
        self.ecrire_journal(phase='controles')
        self.controler(manifeste.get('controles', {}))

        # 6. Terminé : plus de retour arrière.
        memoire = lire_json(self.memoire, {}) or {}
        memoire['plus_haute'] = version
        ecrire_json(self.memoire, memoire)
        self.journal.unlink()
        synchroniser_dossier(self.dossier)
        self.relancer_services()
        shutil.rmtree(self.copies, ignore_errors=True)
        self.nettoyer_arrivee()
        self.retirer_images(journal.get('images_avant', {}))

    # --- Morceaux d'une étape ---

    def controler_place(self, manifeste, entree):
        """Refus (code « place ») sans rien toucher s'il manque de la place."""
        copie = sum(self.taille(self.boite / d) for _, d in BASES)
        copie += self.taille(self.boite / NEXTCLOUD_CODE, sauf=('data',)) + self.taille_code()
        besoin = manifeste['boite']['taille'] * 3 + entree['taille'] + copie + MARGE
        libre = shutil.disk_usage(self.dossier).free
        self.ecrire_log(f'place : {besoin // 1024 ** 2} Mio demandés, {libre // 1024 ** 2} Mio libres')
        if libre < besoin:
            raise Echec('place')

    def taille(self, dossier, sauf=()):
        total = 0
        for racine, dossiers, fichiers in os.walk(dossier):
            if Path(racine) == Path(dossier):
                dossiers[:] = [d for d in dossiers if d not in sauf]
            for nom in fichiers:
                try:
                    total += os.lstat(os.path.join(racine, nom)).st_size
                except OSError:
                    pass
        return total

    def taille_code(self):
        total = 0
        for fichier in self.fichiers_code():
            try:
                total += (self.boite / fichier).lstat().st_size
            except OSError:
                pass
        return total

    def fichiers_code(self):
        """Fichiers de /opt/box venus de l'image ou d'une mise à jour (maj/fichiers.txt)."""
        try:
            lignes = (self.boite / 'maj' / 'fichiers.txt').read_text(encoding='utf-8').splitlines()
        except OSError:
            return []
        return [ligne for ligne in lignes if chemin_sur(ligne) and not dans_donnees(ligne)]

    def deballer(self, archive, cible):
        """Déballe l'archive de /opt/box dans cible : fichiers et dossiers ordinaires seulement, chemins
        sûrs, jamais dans les données ni de .env ; maj/fichiers.txt doit lister exactement ses fichiers."""
        shutil.rmtree(cible, ignore_errors=True)
        cible.mkdir(parents=True)
        fichiers = set()
        try:
            with tarfile.open(archive, 'r:gz') as tar:
                for membre in tar.getmembers():
                    nom = membre.name.removeprefix('./')
                    if nom in ('', '.') and membre.isdir():
                        continue
                    if not chemin_sur(nom) or dans_donnees(nom) or PurePosixPath(nom).name.startswith('.env') \
                            or not (membre.isfile() or membre.isdir()):
                        raise Echec('telechargement', 'archive : entrée refusée')
                    if membre.isfile():
                        fichiers.add(nom)
                tar.extractall(cible, filter='data')
        except (tarfile.TarError, OSError) as erreur:
            raise Echec('telechargement', f'archive ({type(erreur).__name__})') from None
        liste = cible / 'maj' / 'fichiers.txt'
        try:
            annonces = set(liste.read_text(encoding='utf-8').splitlines()) - {''}
        except OSError:
            raise Echec('telechargement', 'archive sans liste') from None
        if annonces != fichiers:
            raise Echec('telechargement', 'liste des fichiers')
        if not (cible / 'versions.env').is_file():
            raise Echec('telechargement', 'archive sans versions.env')

    def deja_la(self, image):
        """Vrai si l'image du nom voulu est déjà celle de l'empreinte (rien à télécharger). Avec le
        magasin d'images de containerd (Docker 29), l'identifiant d'une image est l'empreinte de son
        index ; sinon, une image tirée par empreinte la garde dans RepoDigests."""
        empreinte = image['source'].split('@', 1)[1]
        code, sortie, _ = self.executer(['docker', 'image', 'inspect', '--format',
                                         '{{.Id}} {{json .RepoDigests}}', image['nom']], 60)
        if code != 0:
            return False
        identifiant, _, empreintes = sortie.decode(errors='replace').strip().partition(' ')
        try:
            empreintes = json.loads(empreintes) or []
        except ValueError:
            empreintes = []
        return identifiant == empreinte or any(isinstance(e, str) and e.endswith('@' + empreinte)
                                               for e in empreintes)

    def tirer(self, image):
        if self.deja_la(image):
            return
        code, _, _ = self.executer(['docker', 'pull', '--quiet', image['source']], DELAI_PULL)
        if code != 0:
            raise Echec('telechargement', 'image')
        # Tirée par empreinte, l'image ne peut être que celle-là ; on le revérifie quand même. Docker
        # écrit « nextcloud@sha256:… » pour docker.io/library/nextcloud : seule l'empreinte compte.
        empreinte = image['source'].split('@', 1)[1]
        code, sortie, _ = self.executer(['docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}',
                                         image['source']], 60)
        try:
            empreintes = json.loads(sortie) if code == 0 else []
        except ValueError:
            empreintes = []
        if not any(isinstance(e, str) and e.endswith('@' + empreinte) for e in empreintes or []):
            raise Echec('telechargement', 'empreinte d’image')

    def nommer(self, image):
        if self.deja_la(image):
            return
        code, _, _ = self.executer(['docker', 'tag', image['source'], image['nom']], 60)
        if code != 0:
            raise Echec('installation', 'docker tag')

    def images_en_service(self):
        """Nom → identifiant des images de versions.env, pour les renommer au retour."""
        valeurs = lire_valeurs((self.boite / 'versions.env').read_text(encoding='utf-8'))
        noms = {v for k, v in valeurs.items() if k.endswith('_IMAGE')}
        if valeurs.get('IMMICH_VERSION'):
            noms |= {f'ghcr.io/immich-app/immich-server:{valeurs["IMMICH_VERSION"]}',
                     f'ghcr.io/immich-app/immich-machine-learning:{valeurs["IMMICH_VERSION"]}'}
        images = {}
        for nom in sorted(noms):
            code, sortie, _ = self.executer(['docker', 'image', 'inspect', '--format', '{{.Id}}', nom], 60)
            if code == 0 and sortie.strip():
                images[nom] = sortie.strip().decode()
        return images

    def versions_paquets(self, paquets):
        versions = {}
        for paquet in paquets:
            code, sortie, _ = self.executer(['dpkg-query', '-W', '-f', '${Version}', paquet['nom']], 30)
            versions[paquet['nom']] = sortie.decode().strip() if code == 0 else ''
        return versions

    def accueil_change(self, nouveaux, manifeste):
        """Vrai si l'image de nginx ou un fichier de home/ change : la page sera relancée."""
        if any(i['nom'].startswith(('nginx:', 'docker.io/library/nginx:')) for i in manifeste['images']):
            return True
        for fichier in nouveaux.rglob('*'):
            relatif = fichier.relative_to(nouveaux).as_posix()
            if fichier.is_file() and relatif.startswith(ACCUEIL + '/') and not relatif.startswith('home/site/'):
                ancien = self.boite / relatif
                if not ancien.is_file() or ancien.read_bytes() != fichier.read_bytes():
                    return True
        return False

    def arreter(self, applications):
        for application in applications:
            code = self.compose(application, 'stop', delai=300)
            if code != 0:
                raise Echec('copie', f'arrêt de {application}')

    def compose(self, application, *arguments, delai=900):
        dossier = self.boite / application
        if not (dossier / 'docker-compose.yml').is_file():
            return 0
        code, _, _ = self.executer(['docker', 'compose', *arguments], delai, dossier=str(dossier))
        return code

    def compose_tous(self, *arguments):
        for application in (*APPLICATIONS, ACCUEIL):
            if self.compose(application, *arguments) != 0:
                raise Echec('installation', f'démarrage de {application}')

    def tar(self, *arguments):
        code, _, erreur = self.executer(['tar', '--numeric-owner', '--xattrs', '--acls', *arguments], 3600)
        if code != 0:
            raise Echec('copie', f'tar ({erreur[-200:].decode(errors="replace").strip()})')

    def copier(self, depart):
        """Copie à froid dans copie/<départ>, d'abord sous un nom provisoire, puis renommée."""
        provisoire = self.copies / '.en-cours'
        shutil.rmtree(provisoire, ignore_errors=True)
        provisoire.mkdir(parents=True, mode=0o700)
        exclus = [f'--exclude=./{d}' for d in DONNEES]
        self.tar('-C', str(self.boite), *exclus, '-cf', str(provisoire / 'boite.tar'), '.')
        for nom, dossier in BASES:
            if (self.boite / dossier).is_dir():
                self.tar('-C', str(self.boite / dossier), '-cf', str(provisoire / f'{nom}.tar'), '.')
        if (self.boite / NEXTCLOUD_CODE).is_dir():
            self.tar('-C', str(self.boite / NEXTCLOUD_CODE), '--exclude=./data', '-cf',
                     str(provisoire / 'nextcloud-html.tar'), '.')
        self.executer(['sync'], 600)
        finale = self.copies / depart
        shutil.rmtree(finale, ignore_errors=True)
        os.replace(provisoire, finale)
        synchroniser_dossier(self.copies)

    def installer_fichiers(self, nouveaux):
        """Pose les fichiers de la nouvelle version et retire ceux que l'ancienne avait en plus."""
        anciens = set(self.fichiers_code())
        venus = set()
        for fichier in sorted(nouveaux.rglob('*')):
            relatif = fichier.relative_to(nouveaux).as_posix()
            cible = self.boite / relatif
            if fichier.is_dir():
                cible.mkdir(parents=True, exist_ok=True)
                os.chmod(cible, 0o755)
                continue
            venus.add(relatif)
            provisoire = cible.with_name(f'.{cible.name}.maj')
            shutil.copyfile(fichier, provisoire)
            os.chmod(provisoire, 0o755 if relatif.endswith('.sh') or os.access(fichier, os.X_OK) else 0o644)
            os.replace(provisoire, cible)
        for relatif in sorted(anciens - venus):
            (self.boite / relatif).unlink(missing_ok=True)
        self.executer(['sync'], 600)

    def mettre_env(self):
        """Les lignes de versions.env dans le .env de chaque application ; les secrets restent."""
        nouvelles = lire_valeurs((self.boite / 'versions.env').read_text(encoding='utf-8'))
        for application in (*APPLICATIONS, ACCUEIL):
            env = self.boite / application / '.env'
            if not env.is_file():
                continue
            texte = remplacer_valeurs(env.read_text(encoding='utf-8'), nouvelles)
            provisoire = env.with_name('.env.maj')
            provisoire.write_text(texte, encoding='utf-8')
            os.chmod(provisoire, 0o600)
            os.replace(provisoire, env)

    def installer_paquets(self, paquets, versions=None):
        if not paquets and not versions:
            return
        voulus = [f'{p["nom"]}={p["version"]}' for p in paquets] if versions is None else \
            [f'{nom}={version}' for nom, version in versions.items() if version]
        if not voulus:
            return
        commun = ['-o', 'DPkg::Lock::Timeout=600', '-o', 'Dpkg::Options::=--force-confold']
        self.executer(['apt-get', *commun, 'update', '-qq'], 1800)
        noms = [v.split('=', 1)[0] for v in voulus]
        self.executer(['apt-mark', 'unhold', *noms], 60)
        code, _, _ = self.executer(['apt-get', *commun, 'install', '-y', '-qq', '--allow-downgrades',
                                    '--no-install-recommends', *voulus], 3600)
        self.executer(['apt-mark', 'hold', *noms], 60)
        if code != 0:
            raise Echec('installation', 'paquets')

    def installer_unites(self):
        """Les unités hakos-* changées de /opt/box/systemd vont dans /etc/systemd/system."""
        source, change = self.boite / UNITES, False
        systeme = Path(os.environ.get('HAKOS_SYSTEMD', '/etc/systemd/system'))
        for unite in sorted(source.glob('hakos-*.service')) + sorted(source.glob('hakos-*.timer')) \
                + sorted(source.glob('hakos-*.path')):
            if unite.name == 'hakos-assistant.service':
                continue   # installée ailleurs et masquée après l'installation
            cible = systeme / unite.name
            if cible.is_file() and cible.read_bytes() != unite.read_bytes():
                shutil.copyfile(unite, cible)
                change = True
        if change:
            self.executer(['systemctl', 'daemon-reload'], 60)

    def relancer_services(self):
        self.executer(['systemctl', 'try-restart', *SERVICES_A_RELANCER], 180)

    def controler(self, attendus, delai=None):
        """Toutes les applications démarrées et saines, aux versions attendues ; Echec sinon."""
        fin = time.monotonic() + (self.delai_controles if delai is None else delai)
        dernier = 'controles'
        while True:
            try:
                self.controler_une_fois(attendus)
                return
            except Echec as echec:
                dernier = echec.detail or echec.code
            if time.monotonic() >= fin:
                raise Echec('controles', dernier)
            self.attendre(15)

    def controler_une_fois(self, attendus):
        for application in (*APPLICATIONS, ACCUEIL):
            dossier = self.boite / application
            if not (dossier / 'docker-compose.yml').is_file():
                continue
            code, sortie, _ = self.executer(['docker', 'compose', 'ps', '--all', '--format', 'json'], 60,
                                            dossier=str(dossier))
            if code != 0:
                raise Echec('controles', f'{application} : docker compose ps')
            for ligne in sortie.decode(errors='replace').splitlines():
                try:
                    conteneur = json.loads(ligne)
                except ValueError:
                    continue
                if conteneur.get('State') != 'running' or conteneur.get('Health') not in ('', 'healthy'):
                    raise Echec('controles', f'{application} : {conteneur.get("Service")} pas prêt')
        if 'immich' in attendus:
            code, sortie, _ = self.executer(['curl', '-fsS', '--max-time', '10',
                                             'http://127.0.0.1:12283/api/server/version'], 20)
            try:
                lue = json.loads(sortie) if code == 0 else {}
                version = f'v{lue["major"]}.{lue["minor"]}.{lue["patch"]}'
            except (ValueError, KeyError, TypeError):
                raise Echec('controles', 'immich : version illisible') from None
            if version != attendus['immich']:
                raise Echec('controles', f'immich : {version} au lieu de {attendus["immich"]}')
        if 'nextcloud' in attendus:
            code, sortie, _ = self.executer(['docker', 'compose', 'exec', '-T', '-u', 'www-data', 'nextcloud',
                                             'php', 'occ', 'status', '--output=json'], 120,
                                            dossier=str(self.boite / 'nextcloud'))
            try:
                statut = json.loads(sortie[sortie.find(b'{'):]) if code == 0 else {}
            except ValueError:
                statut = {}
            if statut.get('installed') is not True or statut.get('maintenance') is not False \
                    or statut.get('needsDbUpgrade') is not False:
                raise Echec('controles', 'nextcloud : pas prêt')
            if statut.get('versionstring') != attendus['nextcloud']:
                raise Echec('controles', f'nextcloud : {statut.get("versionstring")} au lieu de '
                                         f'{attendus["nextcloud"]}')

    def retirer_images(self, images_avant):
        """Après « Terminé », les anciennes images qui ne servent plus libèrent leur place."""
        en_service = set(self.images_en_service().values())
        for identifiant in set(images_avant.values()) - en_service:
            self.executer(['docker', 'image', 'rm', identifiant], 120)

    def nettoyer_arrivee(self):
        shutil.rmtree(self.arrivees, ignore_errors=True)

    # --- Retour arrière ---

    def retour(self, raison):
        """Remet la box comme dans la copie. Reprend sans risque si le courant coupe pendant le retour."""
        journal = lire_json(self.journal, {}) or {}
        depart = journal.get('de')
        if journal.get('phase') == 'copie':
            # Copie pas finie : rien n'a encore été changé, on relance simplement les applications.
            self.ecrire_log(f'retour : copie interrompue ({raison}), rien n’avait changé')
            shutil.rmtree(self.copies / '.en-cours', ignore_errors=True)
            return self.finir_retour(depart, raison, journal)
        self.ecrire_journal(phase='retour', raison=raison)
        copie = self.copies / (depart or '')
        if not depart or not (copie / 'boite.tar').is_file():
            self.ecrire_log('retour : copie introuvable')
            self.publier_etat(etat='erreur', message='La mise à jour a échoué et la copie est introuvable. '
                                                     'Écrivez-nous.')
            raise Echec('retour', 'copie introuvable')
        self.ecrire_log(f'retour vers {depart} ({raison})')
        if journal.get('accueil_change'):
            self.compose(ACCUEIL, 'stop', delai=120)
        for application in APPLICATIONS:
            self.compose(application, 'down', '--remove-orphans', delai=300)
        # Code de la nouvelle version retiré, puis l'ancien remis tel qu'il était (avec ses .env).
        for relatif in self.fichiers_code():
            (self.boite / relatif).unlink(missing_ok=True)
        self.tar('-C', str(self.boite), '-xpf', str(copie / 'boite.tar'))
        for nom, dossier in BASES:
            if (copie / f'{nom}.tar').is_file():
                self.vider(self.boite / dossier)
                self.tar('-C', str(self.boite / dossier), '-xpf', str(copie / f'{nom}.tar'))
        if (copie / 'nextcloud-html.tar').is_file():
            self.vider(self.boite / NEXTCLOUD_CODE, garder=('data',))
            self.tar('-C', str(self.boite / NEXTCLOUD_CODE), '-xpf', str(copie / 'nextcloud-html.tar'))
        for nom, identifiant in (journal.get('images_avant') or {}).items():
            self.executer(['docker', 'tag', identifiant, nom], 60)
        try:
            self.installer_paquets([], versions=journal.get('paquets_avant') or {})
        except Echec:
            self.ecrire_log('retour : paquets d’avant pas remis (versions plus disponibles ?)')
        self.installer_unites()
        self.executer(['sync'], 600)
        return self.finir_retour(depart, raison, journal)

    def vider(self, dossier, garder=()):
        dossier.mkdir(parents=True, exist_ok=True)
        for entree in dossier.iterdir():
            if entree.name in garder:
                continue
            if entree.is_dir() and not entree.is_symlink():
                shutil.rmtree(entree)
            else:
                entree.unlink()

    def finir_retour(self, depart, raison, journal):
        if journal.get('accueil_change'):
            self.compose(ACCUEIL, 'up', '-d', '--force-recreate', '--remove-orphans')
        for application in (*APPLICATIONS, ACCUEIL):
            self.compose(application, 'up', '-d', '--remove-orphans')
        try:
            self.controler({}, delai=self.delai_controles)
            sain = True
        except Echec:
            sain = False
        self.journal.unlink(missing_ok=True)
        synchroniser_dossier(self.dossier)
        self.relancer_services()
        self.nettoyer_arrivee()
        self.ecrire_log(f'retour : fini ({"applications saines" if sain else "applications pas saines"})')
        if not sain:
            return self.publier_etat(etat='erreur', message='La HAKO est revenue à la version d’avant, mais '
                                                            'les photos ou les fichiers ne répondent pas. '
                                                            'Redémarrez-la ; si cela dure, écrivez-nous.')
        return self.publier_etat(etat='revenue', revenue_a=depart or self.version_actuelle(),
                                 raison=raison, message='')

    # --- Reprise au démarrage ---

    def reprendre(self):
        """Au démarrage : une mise à jour coupée en route est défaite ; sinon l'état est republié."""
        self.demande.unlink(missing_ok=True)
        journal = lire_json(self.journal)
        if journal is None:
            if self.journal.exists():
                self.journal.unlink()    # journal abîmé avant toute copie : rien n'avait changé
            self.nettoyer_arrivee()
            etat = self.etat()
            if etat.get('etat') == 'en_cours':
                return self.publier_etat(etat='prete' if etat.get('proposee') else 'a_jour')
            return self.publier_etat()
        self.ecrire_log(f'reprise : mise à jour coupée pendant « {journal.get("phase")} »')
        return self.retour('coupure')


def principal(arguments):
    if len(arguments) != 1 or arguments[0] not in ('chercher', 'rechercher', 'appliquer', 'reprendre', 'etat'):
        print('usage : maj.py chercher|rechercher|appliquer|reprendre|etat', file=sys.stderr)
        return 2
    box = Box()
    box.dossier.mkdir(parents=True, exist_ok=True, mode=0o755)
    action = arguments[0]
    try:
        if action == 'etat':
            print(json.dumps(box.etat(), ensure_ascii=False, indent=1))
        elif action == 'chercher':
            demande = box.dossier / 'demande-recherche'
            manuelle = demande.exists()
            demande.unlink(missing_ok=True)
            box.chercher(manuelle=manuelle)
        elif action == 'rechercher':
            box.chercher(manuelle=True)
        elif action == 'appliquer':
            box.appliquer()
        else:
            box.reprendre()
    except Echec as echec:
        box.ecrire_log(f'{action} : échec ({echec.code})')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(principal(sys.argv[1:]))
