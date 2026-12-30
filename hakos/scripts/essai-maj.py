#!/usr/bin/env python3
"""HakOS : essai de bout en bout des mises à jour à la demande (P13), sur une box d'ESSAI dans la VM.

À lancer en root dans la VM Colima, sur une box installée par « essai-vm.sh installer » à la version
N-1, après l'assistant (« test-sur-boitier.sh --assistant 1 ») :
  sudo python3 -B scripts/essai-maj.py DOSSIER
DOSSIER contient <V>/manifeste.json et <V>/boite-<V>.tar.gz, fabriqués sur le Mac par
  scripts/versions.py fabriquer --depuis <N-1> --notes … --sortie DOSSIER \\
      --adresse http://127.0.0.1:8765/<V> --sources origine

Les clés de signature sont des clés d'ESSAI ed25519 tirées ici, dans un dossier provisoire effacé à
la fin ; jamais celles des fondateurs (FIDO2, docs/mises-a-jour.md). Le fichier des signataires de
/opt/box est remis tel qu'il était à la fin. L'index est servi sur 127.0.0.1:8765, l'adresse que
essai-vm.sh donne aux unités (HAKOS_MAJ_INDEX). Aucun mot de passe n'est affiché.

Ce qui est vérifié, dans l'ordre (la box reste en N-1 jusqu'au dernier essai) :
 1. sans session, http://hako.local/api/maj ne montre ni prénom ni secret ; la carte n'est pas servie ;
 2. index signé par une clé inconnue : refusé (« signature »), rien proposé ;
 3. index modifié après sa signature : refusé ;
 4. index expiré : refusé (« expire ») ;
 5. disque plein (taille annoncée plus grande que le disque) : la mise à jour lancée depuis la page
    est refusée avant tout changement, la box reste en N-1, ses applications tournent ;
 6. contrôle en échec (version de Nextcloud attendue fausse) : retour automatique à N-1, Nextcloud et
    nginx à leurs versions d'avant, fichier d'essai intact, connexion à Immich bonne ;
 7. coupure pendant l'installation (tous les processus de hakos-maj tués d'un coup), puis reprise
    comme au démarrage (hakos-maj-reprise) : retour à N-1, données intactes ;
 8. N-1 vers N lancé comme par la page (session de la personne responsable, « Installer ») :
    Nextcloud, nginx et la page à N, fichier d'essai intact, puis plus rien de proposé.
"""

import hashlib
import http.server as serveur_http
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

sys.path.insert(0, '/opt/box/assistant')
import comptes  # noqa: E402 : après le chemin de /opt/box/assistant

BOITE = Path('/opt/box')
MAJ = Path('/var/lib/hakos-maj')
SIGNATAIRES = BOITE / 'maj' / 'signataires'
API = 'http://127.0.0.1/api/gestion/'
PAGE = 'http://127.0.0.1/api/maj'
IMMICH = 'http://127.0.0.1:12283'
PORT = 8765
SURCHARGE = 'essai-maj-delai.conf'
UNITES_DELAI = ('hakos-maj.service', 'hakos-maj-reprise.service')
FICHIER_ESSAI = 'essai-maj.txt'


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


def http(methode, url, corps=None, entetes=None, delai=60):
    donnees = None if corps is None else json.dumps(corps).encode()
    requete = urllib.request.Request(url, data=donnees, method=methode)
    if donnees is not None:
        requete.add_header('Content-Type', 'application/json')
    for nom, valeur in (entetes or {}).items():
        requete.add_header(nom, valeur)
    try:
        with urllib.request.urlopen(requete, timeout=delai) as reponse:
            contenu, code = reponse.read(), reponse.status
    except urllib.error.HTTPError as erreur:
        contenu, code = erreur.read(), erreur.code
    except OSError:
        return None, None
    try:
        return code, json.loads(contenu or b'null')
    except ValueError:
        return code, None


def lancer(*commande, delai=600, entree=None):
    return subprocess.run(commande, capture_output=True, text=True, timeout=delai, input=entree)


def iso(moment):
    return moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


class Gestion:
    """« Gérer ma HAKO », vue par l'API, comme la page la voit."""

    def __init__(self, mot):
        self.mot, self.jeton = mot, None

    def appel(self, methode, chemin, corps=None):
        entetes = {'Host': 'hako.local', 'X-Requested-With': 'hako'}
        if self.jeton:
            entetes['X-Hako-Session'] = self.jeton
        return http(methode, API + chemin, corps, entetes)

    def ouvrir(self):
        self.jeton = None
        code, reponse = self.appel('POST', 'session', {'mot_de_passe': self.mot})
        self.jeton = reponse['jeton'] if code == 200 else None
        return code

    def agir(self, action):
        code, reponse = self.appel('POST', 'agir', {'carte': 'mises_a_jour', 'action': action,
                                                    'element': None, 'champs': {}})
        if code == 401 and self.ouvrir() == 200:
            code, reponse = self.appel('POST', 'agir', {'carte': 'mises_a_jour', 'action': action,
                                                        'element': None, 'champs': {}})
        return code, reponse if isinstance(reponse, dict) else {}

    def carte(self):
        code, vue = self.appel('GET', 'vue')
        if code == 401 and self.ouvrir() == 200:
            code, vue = self.appel('GET', 'vue')
        cartes = [c for r in (vue or {}).get('rubriques', []) for c in r.get('cartes', [])] if code == 200 else []
        return next((c for c in cartes if c['id'] == 'mises_a_jour'), None)


class Serveur:
    """L'index et les versions, servis sur 127.0.0.1:8765 depuis un dossier provisoire."""

    def __init__(self, racine):
        class Silencieux(serveur_http.SimpleHTTPRequestHandler):
            def log_message(self, *_):
                pass

        gestionnaire = partial(Silencieux, directory=str(racine))
        self.serveur = serveur_http.ThreadingHTTPServer(('127.0.0.1', PORT), gestionnaire)
        threading.Thread(target=self.serveur.serve_forever, daemon=True).start()

    def arreter(self):
        self.serveur.shutdown()
        self.serveur.server_close()


class Publication:
    """Les fondateurs, en essai : manifestes et index signés par des clés d'essai."""

    def __init__(self, travail, versions):
        self.site = travail / 'site'
        self.site.mkdir()
        self.cles = travail / 'cles'
        self.cles.mkdir(mode=0o700)
        for nom in ('bonne', 'inconnue'):
            fini = lancer('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', f'essai-maj-{nom}',
                          '-f', str(self.cles / nom))
            if fini.returncode != 0:
                raise SystemExit(f'Erreur : clé d’essai impossible ({fini.stderr.strip()})')
        self.versions = versions
        self.cas = 0

    def ligne_signataire(self):
        publique = (self.cles / 'bonne.pub').read_text().split()
        return f'hako-versions namespaces="hakos-maj" {publique[0]} {publique[1]} essai-maj\n'

    def publier(self, version, cle='bonne', publie=None, jours=90, taille=None, controles=None,
                retoucher=False):
        """Un index signé qui propose version (manifeste éventuellement retouché)."""
        self.cas += 1
        source = self.versions / version
        manifeste = json.loads((source / 'manifeste.json').read_text(encoding='utf-8'))
        dossier = self.site / version
        dossier.mkdir(exist_ok=True)
        archive = Path(manifeste['boite']['url']).name
        if not (dossier / archive).exists():
            shutil.copyfile(source / archive, dossier / archive)
        if controles:
            manifeste['controles'].update(controles)
        nom = f'manifeste-{self.cas}.json'
        octets = (json.dumps(manifeste, ensure_ascii=False, indent=1, sort_keys=True) + '\n').encode()
        (dossier / nom).write_bytes(octets)
        publie = publie or datetime.now(UTC).replace(microsecond=0)
        index = {'format': 1, 'publie': iso(publie), 'expire': iso(publie + timedelta(days=jours)),
                 'versions': [{'version': version, 'depuis': manifeste['depuis'], 'securite': False,
                               'notes': manifeste['notes'], 'taille': taille or manifeste['boite']['taille'],
                               'manifeste': {'url': f'http://127.0.0.1:{PORT}/{version}/{nom}',
                                             'sha256': hashlib.sha256(octets).hexdigest()}}]}
        chemin = self.site / 'index.json'
        chemin.write_text(json.dumps(index, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
        Path(f'{chemin}.sig').unlink(missing_ok=True)
        fini = lancer('ssh-keygen', '-q', '-Y', 'sign', '-f', str(self.cles / cle), '-n', 'hakos-maj', str(chemin))
        if fini.returncode != 0:
            raise SystemExit(f'Erreur : signature d’essai impossible ({fini.stderr.strip()})')
        if retoucher:
            index['versions'][0]['notes'] += ' (modifié après la signature)'
            chemin.write_text(json.dumps(index, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')


class Box:
    def __init__(self):
        self.docker = comptes.Docker()

    def etat(self):
        try:
            return json.loads((MAJ / 'public' / 'etat.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def version(self):
        for ligne in (BOITE / 'versions.env').read_text(encoding='utf-8').splitlines():
            if ligne.startswith('HAKOS_VERSION='):
                return ligne.split('=', 1)[1].strip()
        return None

    def nextcloud(self):
        conteneur = self.docker.conteneur(comptes.PROJET_NEXTCLOUD, 'nextcloud')
        fini = lancer('docker', 'exec', '-u', 'www-data', conteneur, 'php', 'occ', 'status', '--output=json')
        try:
            return json.loads(fini.stdout).get('versionstring')
        except ValueError:
            return None

    def image_nginx(self):
        try:
            conteneur = self.docker.conteneur(comptes.PROJET_ACCUEIL, 'nginx')
        except comptes.EchecCreation:
            return None
        return lancer('docker', 'inspect', '--format', '{{.Config.Image}}', conteneur).stdout.strip()

    def sains(self):
        """Les conteneurs des trois projets : tous en marche, et sains quand ils ont un contrôle."""
        lignes = []
        for projet in (comptes.PROJET_IMMICH, comptes.PROJET_NEXTCLOUD, comptes.PROJET_ACCUEIL):
            fini = lancer('docker', 'ps', '-a', '--filter', f'label=com.docker.compose.project={projet}',
                          '--format', '{{.Names}} {{.State}} {{.Status}}')
            lignes += fini.stdout.splitlines()
        mauvais = [ligne for ligne in lignes if ' running ' not in f'{ligne} ' or 'unhealthy' in ligne
                   or 'health: starting' in ligne]
        return bool(lignes) and not mauvais, mauvais

    def attendre_saine(self, delai=900):
        fin = time.monotonic() + delai
        while time.monotonic() < fin:
            sains, _ = self.sains()
            if sains:
                return True
            time.sleep(5)
        return False

    def chercher(self):
        lancer('systemctl', 'start', 'hakos-maj-chercher.service', delai=900)
        return self.etat()

    def attendre_fin(self, delai=5400):
        """Attend que hakos-maj ait fini (plus de journal, état final publié)."""
        fin = time.monotonic() + delai
        time.sleep(3)
        while time.monotonic() < fin:
            actif = lancer('systemctl', 'is-active', 'hakos-maj.service').stdout.strip()
            if actif not in ('active', 'activating') and not (MAJ / 'journal.json').exists() \
                    and not (MAJ / 'demande.json').exists():
                return self.etat()
            time.sleep(3)
        return self.etat()

    def attendre_phase(self, phase, delai=3600):
        fin = time.monotonic() + delai
        while time.monotonic() < fin:
            try:
                if json.loads((MAJ / 'journal.json').read_text()).get('phase') == phase:
                    return True
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        return False


def fichier_essai(box):
    """Un fichier rangé dans « Mes fichiers » de la personne responsable : il ne doit jamais changer."""
    racine = BOITE / 'nextcloud' / 'html' / 'data'
    dossiers = [d for d in racine.iterdir() if (d / 'files').is_dir()] if racine.is_dir() else []
    if not dossiers:
        return None
    chemin = sorted(dossiers)[0] / 'files' / FICHIER_ESSAI
    if not chemin.exists():
        chemin.write_bytes(secrets.token_bytes(4096))
        proprietaire = chemin.parent.stat()
        os.chown(chemin, proprietaire.st_uid, proprietaire.st_gid)
    return chemin


def empreinte(chemin):
    return hashlib.sha256(chemin.read_bytes()).hexdigest() if chemin and chemin.exists() else None


def surcharger_delai(actif):
    for unite in UNITES_DELAI:
        dossier = Path('/run/systemd/system') / f'{unite}.d'
        if actif:
            dossier.mkdir(parents=True, exist_ok=True)
            (dossier / SURCHARGE).write_text('[Service]\nEnvironment=HAKOS_MAJ_DELAI_CONTROLES=180\n')
        else:
            (dossier / SURCHARGE).unlink(missing_ok=True)
    lancer('systemctl', 'daemon-reload')


def verifier_retour(bilan, box, depart, nextcloud, nginx, trace, immich_ok, libelle):
    etat = box.etat()
    bilan.verifier(etat.get('etat') == 'revenue' and etat.get('revenue_a') == depart,
                   f'{libelle} : revenue à {depart} (état {etat.get("etat")}, {etat.get("revenue_a")})')
    bilan.verifier(box.version() == depart, f'{libelle} : versions.env de nouveau en {box.version()}')
    bilan.verifier(box.attendre_saine(), f'{libelle} : toutes les applications saines après le retour')
    bilan.verifier(box.nextcloud() == nextcloud, f'{libelle} : Nextcloud de nouveau en {nextcloud}')
    bilan.verifier(box.image_nginx() == nginx, f'{libelle} : nginx de nouveau en {nginx}')
    bilan.verifier(not (MAJ / 'journal.json').exists(), f'{libelle} : journal retiré, plus rien en cours')
    bilan.verifier(trace(), f'{libelle} : fichier d’essai intact')
    bilan.verifier(immich_ok(), f'{libelle} : connexion à Immich bonne')


def main():
    if os.geteuid() != 0 or len(sys.argv) != 2:
        sys.exit('usage (root, box d’essai) : essai-maj.py DOSSIER_DES_VERSIONS')
    if not Path('/var/lib/hakos/installee').exists():
        sys.exit('Erreur : la box n’est pas installée (lancer d’abord test-sur-boitier.sh --assistant 1).')
    versions = Path(sys.argv[1]).resolve()
    candidates = sorted(d.name for d in versions.iterdir() if (d / 'manifeste.json').is_file())
    if len(candidates) != 1:
        sys.exit(f'Erreur : une seule version attendue dans {versions} ({candidates})')
    cible = candidates[0]
    box = Box()
    depart = box.version()
    manifeste = json.loads((versions / cible / 'manifeste.json').read_text(encoding='utf-8'))
    if depart not in manifeste['depuis']:
        sys.exit(f'Erreur : la box est en {depart}, la version {cible} part de {manifeste["depuis"]}')
    nextcloud_avant, nginx_avant = box.nextcloud(), box.image_nginx()
    nginx_apres = next(i['nom'] for i in manifeste['images'] if i['nom'].startswith('nginx:'))
    print(f'Box en {depart} (Nextcloud {nextcloud_avant}, {nginx_avant}) ; version essayée : {cible}', flush=True)

    bilan = Bilan()
    mot = 'essai-' + secrets.token_hex(10)
    courriel = comptes.Immich(IMMICH, box.docker)._reprendre_admin(mot)
    gestion = Gestion(mot)

    def immich_ok():
        code, _ = http('POST', IMMICH + '/api/auth/login', {'email': courriel, 'password': mot})
        return code == 201

    fichier = fichier_essai(box)
    signature_fichier = empreinte(fichier)
    if fichier is None:
        bilan.note('pas de dossier « Mes fichiers » dans nextcloud/html/data : fichier d’essai absent')

    def trace():
        return fichier is not None and empreinte(fichier) == signature_fichier

    sauvegarde = SIGNATAIRES.read_bytes()
    with tempfile.TemporaryDirectory(prefix='hakos-essai-maj-', dir='/var/tmp') as dossier:
        travail = Path(dossier)
        publication = Publication(travail, versions)
        serveur = Serveur(publication.site)
        surcharger_delai(True)
        try:
            SIGNATAIRES.write_text(sauvegarde.decode() + publication.ligne_signataire(), encoding='utf-8')
            bilan.verifier(gestion.ouvrir() == 200, 'session de la personne responsable ouverte')

            # 1. La page, sans session.
            publication.publier(cible)
            box.chercher()
            code, public = http('GET', PAGE, entetes={'Host': 'hako.local'})
            texte = json.dumps(public, ensure_ascii=False)
            bilan.verifier(code == 200 and public.get('etat') == 'prete'
                           and public.get('proposee', {}).get('version') == cible,
                           f'page sans session : version {cible} proposée ({code}, {(public or {}).get("etat")})')
            bilan.verifier(courriel not in texte and mot not in texte and 'jeton' not in texte,
                           'page sans session : ni adresse, ni mot de passe, ni jeton')
            code, _ = http('GET', API + 'vue', entetes={'Host': 'hako.local', 'X-Requested-With': 'hako'})
            bilan.verifier(code == 401, f'carte « Mises à jour » refusée sans session ({code})')
            carte = gestion.carte()
            bilan.verifier(carte is not None and any(a.get('id') == 'installer' for a in carte.get('actions', [])),
                           'carte « Mises à jour » : « Installer » proposé avec la session')

            # 2 à 4. Index refusés.
            for libelle, reglage, attendu in (
                    ('clé inconnue', {'cle': 'inconnue'}, 'signature'),
                    ('modifié après la signature', {'retoucher': True}, 'signature'),
                    ('expiré', {'publie': datetime.now(UTC).replace(microsecond=0) - timedelta(days=91)},
                     'expire')):
                publication.publier(cible, **reglage)
                etat = box.chercher()
                recherche = etat.get('recherche') or {}
                bilan.verifier(recherche.get('resultat') == attendu and box.version() == depart,
                               f'index {libelle} : refusé ({recherche.get("resultat")}), box en {box.version()}')

            # 5. Disque plein.
            publication.publier(cible, taille=10 ** 14)
            box.chercher()
            code, _ = gestion.agir('installer')
            etat = box.attendre_fin(900)
            bilan.verifier(code == 200 and etat.get('etat') == 'refusee' and 'place' in (etat.get('message') or ''),
                           f'disque plein : refusée avant tout changement ({code}, {etat.get("etat")})')
            bilan.verifier(box.version() == depart and box.attendre_saine(300),
                           f'disque plein : box en {box.version()}, applications saines')

            # 6. Contrôle en échec.
            publication.publier(cible, controles={'nextcloud': '99.0.0'})
            box.chercher()
            debut = time.monotonic()
            code, _ = gestion.agir('installer')
            box.attendre_fin()
            bilan.note(f'contrôle en échec : {round((time.monotonic() - debut) / 60, 1)} min jusqu’au retour')
            verifier_retour(bilan, box, depart, nextcloud_avant, nginx_avant, trace, immich_ok, 'contrôle en échec')

            # 7. Coupure pendant l'installation, puis reprise au démarrage.
            publication.publier(cible)
            box.chercher()
            code, _ = gestion.agir('installer')
            arrivee = box.attendre_phase('installation')
            time.sleep(5)
            lancer('systemctl', 'kill', '--signal=KILL', 'hakos-maj.service')
            time.sleep(2)
            lancer('systemctl', 'reset-failed', 'hakos-maj.service')
            bilan.verifier(arrivee and (MAJ / 'journal.json').exists(),
                           'coupure : hakos-maj tué pendant l’installation, journal resté')
            lancer('systemctl', 'restart', 'hakos-maj-reprise.service', delai=3600)
            verifier_retour(bilan, box, depart, nextcloud_avant, nginx_avant, trace, immich_ok, 'coupure')

            # 8. N-1 vers N, comme par la page.
            publication.publier(cible)
            box.chercher()
            debut = time.monotonic()
            code, reponse = gestion.agir('installer')
            bilan.verifier(code == 200, f'« Installer » accepté par la page ({code})')
            code_bis, _ = gestion.agir('installer')
            bilan.verifier(code_bis == 409, f'deuxième « Installer » refusé pendant la mise à jour ({code_bis})')
            etat = box.attendre_fin()
            bilan.note(f'N-1 vers N : {round((time.monotonic() - debut) / 60, 1)} min')
            bilan.verifier(etat.get('etat') == 'terminee' and box.version() == cible,
                           f'{depart} → {cible} : terminée ({etat.get("etat")}, versions.env en {box.version()})')
            bilan.verifier(box.attendre_saine(), 'après la mise à jour : toutes les applications saines')
            bilan.verifier(box.nextcloud() == manifeste['controles']['nextcloud'],
                           f'Nextcloud en {box.nextcloud()}')
            bilan.verifier(box.image_nginx() == nginx_apres, f'nginx en {box.image_nginx()}')
            bilan.verifier(trace(), 'fichier d’essai intact')
            bilan.verifier(immich_ok(), 'connexion à Immich bonne')
            bilan.verifier(not (MAJ / 'copie').exists(), 'copie à froid effacée après « Terminé »')
            code, public = http('GET', PAGE, entetes={'Host': 'hako.local'})
            bilan.verifier(code == 200 and public.get('version') == cible, f'page : version {(public or {}).get("version")}')
            etat = box.chercher()
            bilan.verifier(etat.get('etat') == 'a_jour', f'ensuite : à jour, rien de proposé ({etat.get("etat")})')
        finally:
            surcharger_delai(False)
            SIGNATAIRES.write_bytes(sauvegarde)
            serveur.arreter()
            gestion.appel('DELETE', 'session')
            if fichier is not None:
                fichier.unlink(missing_ok=True)
    journal = lancer('journalctl', '-u', 'hakos-maj', '-u', 'hakos-maj-chercher', '-u', 'hakos-maj-reprise',
                     '-u', 'hakos-gestion', '--no-pager', '-o', 'cat').stdout
    bilan.verifier(mot not in journal and courriel not in journal,
                   'journaux de hakos-maj et hakos-gestion sans mot de passe ni adresse')
    print(f'\n{bilan.reussis} vérifications réussies, {bilan.echecs} en échec.', flush=True)
    return 1 if bilan.echecs else 0


if __name__ == '__main__':
    sys.exit(main())
