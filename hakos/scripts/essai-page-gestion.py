#!/usr/bin/env python3
"""HakOS : page d'essai de « Gérer ma HAKO » sur le Mac, sans VM ni box.

Sert le dossier de la page de la HAKO (rootfs/opt/box/home/site/) à la racine, avec les en-têtes
de home/nginx/accueil.conf (même politique de contenu, lue dans le fichier), et une FAUSSE API
/api/gestion/ avec les en-têtes de home/nginx/entetes-page.conf, comme le nginx de la box.
Rien n'y est vrai : ni personne, ni disque, ni copie ; rien n'est écrit sur le disque.
Seulement sur 127.0.0.1.

  python3 scripts/essai-page-gestion.py [--port 8765] [--inactivite 600] [--duree-max 3600]

Puis http://127.0.0.1:8765/ (accueil) et http://127.0.0.1:8765/gerer/ dans un navigateur.
Mot de passe d'essai de la personne responsable : essai-page. Cinq essais faux de suite
freinent la connexion (429) pendant une minute, puis 2, 4… (30 au plus).

La fausse API répond comme le service hakos-gestion (rootfs/opt/box/gestion/gestion.py,
docs/chantier/conception.md § 2.2 et 3) : mêmes routes, mêmes formes de réponse, mêmes contrôles
(Host par hote_accepte de l'assistant, Origin, X-Requested-With: hako sur les POST et les DELETE,
corps JSON de 16 Kio au plus, carte, action, élément, choix et champs comparés à ce que la page a
reçu, sinon 409 « perime »). Les règles et les phrases sont importées du service (gestion.py,
session.py, contexte.py), jamais recopiées : la page s'essaie contre ce que dira la box.
Cinq rubriques et des cartes de tous les types :
états des quatre niveaux, lignes, choix, actions avec et sans confirmation, avec un mot à taper,
champs texte et choix, éléments, fiches à imprimer (l'une avec un QR code : « Les invités déposent
leurs photos ») ; un fichier à enregistrer (« Préparer un rapport pour notre équipe ») ; des faux
travaux (copie de secours et rangement d'une carte mémoire, 20 s, qui finissent bien ;
vérification de la copie, 8 s, qui rate) avec avancement, étape et « Ne débranchez pas »,
arrêtables (carte « travail ») ; des cartes « À faire » ; le nombre « changement » de
GET /resume, qui bouge comme celui du service (carte mémoire ou disque branché, travail commencé
ou fini, « À faire » changé), et la relecture sans geste (X-Hako-Relecture: auto) ; la carte
« Pour l'essai de la page » : fin de session (ou délais ci-dessus), panne de 30 s (réponses 502
de nginx, comme quand le service redémarre), carte mémoire débranchée puis rebranchée 5 s plus
tard (la carte « Vous venez de brancher une carte mémoire » revient seule), prochaine copie qui
finit sans pouvoir fermer le disque (consigne « non » : « Ne débranchez pas encore le disque »),
que « Débrancher le disque » lève (consigne oubliée, comme dans le service).
Les réponses des actions passent par gestion.reponse_action, comme dans le service. Le QR code est
calculé ici (mode octets, correction M, versions 1 à 10, masque 0, d'après la norme ISO/IEC 18004) ;
qu'un téléphone le lise n'est pas vérifié par les essais unitaires.
Le journal (sortie standard) ne donne que la méthode, le chemin et le code de réponse.
Bibliothèque standard de Python seulement.

Variable d'essai : HAKOS_SITE (dossier servi ; par défaut rootfs/opt/box/home/site du dépôt).
"""

import argparse
import hmac
import json
import math
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

RACINE = Path(__file__).resolve().parents[1]
BOITE = RACINE / 'rootfs' / 'opt' / 'box'
SITE = Path(os.environ.get('HAKOS_SITE', str(BOITE / 'home' / 'site')))
NGINX = BOITE / 'home' / 'nginx'
for _dossier in (BOITE / 'assistant', BOITE / 'gestion'):
    sys.path.insert(0, str(_dossier))

# Les règles et les phrases du service, pas des copies.
from assistant import hote_accepte  # noqa: E402 : après le chemin du code de la box
from contexte import ESPACE, Refus  # noqa: E402
from gestion import (  # noqa: E402
    CARTE_TRAVAIL, ENTETE_RELECTURE, LONGUEUR_ELEMENT, MESSAGE_FIN, MESSAGE_INCONNU, MESSAGE_INTERDIT,
    MESSAGE_INVALIDE, MESSAGE_LECTURE, MESSAGE_PERIME, PREFIXE, ROUTES, TAILLE_MAX, champs_valides, chercher,
    reponse_action, resultat_public,
)
from gestion import texte as texte_demande  # noqa: E402
import telephones  # noqa: E402 : modules/ est mis dans sys.path par gestion.py
from session import (  # noqa: E402
    LONGUEUR_MAX, MESSAGE_FAUX, MESSAGE_FAUX_ENCORE, MESSAGE_VIDE, attente_minutes, empreinte,
    message_attente,
)
from disques import EJECTE  # noqa: E402
from travaux import DEBRANCHER_NON, DEBRANCHER_OUI  # noqa: E402

# Après gestion, qui met modules/ dans sys.path : les phrases de fin du module de la copie.
from copie import FIN_DEBRANCHER, FIN_PAS_FERME  # noqa: E402, I001

MOT_ESSAI = 'essai-page'
DELAI_ARRET = 2          # secondes entre la demande d'arrêt et l'arrêt d'un faux travail
DUREE_PANNE = 30         # secondes de réponses 502
DELAI_BRANCHEMENT = 5    # secondes avant que la carte mémoire débranchée soit rebranchée
PERSONNES_MAX = 8
TYPES = {
    '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml', '.woff2': 'font/woff2',
    '.txt': 'text/plain; charset=utf-8', '.ico': 'image/x-icon', '.json': 'application/json',
}
PAGE_502 = (b'<html>\r\n<head><title>502 Bad Gateway</title></head>\r\n<body>\r\n'
            b'<center><h1>502 Bad Gateway</h1></center>\r\n<hr><center>nginx</center>\r\n'
            b'</body>\r\n</html>\r\n')
MOTS = ('pomme', 'lune', 'carte', 'vent', 'sable', 'noyer', 'tulipe', 'rivage', 'orange', 'castor',
        'violon', 'prairie', 'galet', 'cerise', 'nuage', 'phare')

ATTENDRE_TRAVAIL = 'La HAKO termine d’abord un autre travail. Réessayez quand il sera fini.'

# Confirmations des cartes de la copie de secours (la seconde avec un mot à taper).
OUBLIER_DISQUE = {'titre': 'Ne plus utiliser ce disque', 'bouton': 'Ne plus utiliser ce disque',
                  'texte': 'Ce disque ne sera plus le disque de secours. La copie qu’il contient reste '
                           'dessus, jusqu’à ce que vous l’effaciez.'}
PREPARER_DISQUE = {'titre': 'Faire de ce disque le disque de secours',
                   'texte': 'Tout ce que contient ce disque sera effacé : 1 204 fichiers, 380 Go. Ce disque '
                            'n’aura pas de mot de passe : une personne qui l’emporte peut lire vos photos. '
                            'Rangez-le dans un endroit sûr.',
                   'bouton': 'Effacer et préparer le disque', 'taper': 'EFFACER'}


def journal(texte):
    print(texte, flush=True)


def lire_entetes(chemin):
    """Les « add_header Nom "valeur" always; » d'un fichier de nginx, dans l'ordre."""
    motif = re.compile(r'^\s*add_header\s+(\S+)\s+"([^"]*)"\s+always;', re.MULTILINE)
    entetes = motif.findall(chemin.read_text(encoding='utf-8'))
    if not entetes:
        raise SystemExit(f'Aucun en-tête trouvé dans {chemin}.')
    return tuple(entetes)


def nombre(n):
    return f'{n:,}'.replace(',', '\u202f')


def guillemets(mot):
    return f'«{ESPACE}{mot}{ESPACE}»'


# --- QR code (ISO/IEC 18004), mode octets, correction M, versions 1 à 10 ---
# Par version : (points du code sans marge, mots de correction par bloc, [(blocs, mots de données)]),
# et les centres des motifs d'alignement.
QR_VERSIONS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
QR_ALIGNEMENTS = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38],
                  8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
QR_MARGE = 4


def _gf_mul(a, b):
    """Produit dans GF(256), polynôme 0x11D (celui de la norme)."""
    produit = 0
    for _ in range(8):
        if b & 1:
            produit ^= a
        b >>= 1
        a = (a << 1) ^ (0x11D if a & 0x80 else 0)
    return produit


def _correction(donnees, nombre_mots):
    """Mots de correction Reed-Solomon d'un bloc (reste de la division par le polynôme générateur)."""
    generateur = [1]
    racine = 1
    for _ in range(nombre_mots):
        generateur = [c ^ _gf_mul(d, racine) for c, d in zip(generateur + [0], [0] + generateur, strict=True)]
        racine = _gf_mul(racine, 2)
    reste = [0] * nombre_mots
    for octet in donnees:
        facteur = octet ^ reste[0]
        reste = reste[1:] + [0]
        for i in range(nombre_mots):
            reste[i] ^= _gf_mul(generateur[i + 1], facteur)
    return reste


def qr_code(texte):
    """Le QR code de texte : lignes de 0 et de 1 (1 = point noir), marge de 4 points comprise."""
    octets = texte.encode('utf-8')
    def place(v):   # bits de données que la version v peut porter
        return 8 * sum(blocs * mots for blocs, mots in QR_VERSIONS[v][1])

    version = next((v for v in QR_VERSIONS if 4 + (8 if v < 10 else 16) + 8 * len(octets) <= place(v)), None)
    if version is None:
        raise ValueError('texte trop long pour un QR code de version 10')
    nombre_correction, groupes = QR_VERSIONS[version]
    capacite = sum(blocs * mots for blocs, mots in groupes)
    bits_longueur = 8 if version < 10 else 16
    bits = '0100' + format(len(octets), f'0{bits_longueur}b') + ''.join(format(o, '08b') for o in octets)
    bits += '0' * min(4, 8 * capacite - len(bits))
    bits += '0' * (-len(bits) % 8)
    donnees = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    donnees += [(0xEC, 0x11)[i % 2] for i in range(capacite - len(donnees))]
    blocs, debut = [], 0
    for nombre_blocs, mots in groupes:
        for _ in range(nombre_blocs):
            blocs.append(donnees[debut:debut + mots])
            debut += mots
    corrections = [_correction(bloc, nombre_correction) for bloc in blocs]
    mots = [bloc[i] for i in range(max(map(len, blocs))) for bloc in blocs if i < len(bloc)]
    mots += [c[i] for i in range(nombre_correction) for c in corrections]

    cote = 17 + 4 * version
    points = [[False] * cote for _ in range(cote)]
    fixe = [[False] * cote for _ in range(cote)]

    def poser(x, y, noir):
        points[y][x] = noir
        fixe[y][x] = True

    for i in range(cote):                      # lignes de synchronisation
        poser(6, i, i % 2 == 0)
        poser(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (cote - 4, 3), (3, cote - 4)):   # trois carrés de repérage et leur bord
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < cote and 0 <= y < cote:
                    poser(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    centres = QR_ALIGNEMENTS[version]
    for cy in centres:
        for cx in centres:
            if (cx, cy) in ((6, 6), (6, centres[-1]), (centres[-1], 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    poser(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    masque = 0
    format_ = (0 << 3) | masque                # correction M = 00
    reste = format_
    for _ in range(10):
        reste = (reste << 1) ^ ((reste >> 9) * 0x537)
    format_ = ((format_ << 10) | reste) ^ 0x5412
    for i in range(15):
        noir = (format_ >> i) & 1 == 1
        if i < 6:
            poser(8, i, noir)
        elif i < 8:
            poser(8, i + 1, noir)
        elif i == 8:
            poser(7, 8, noir)
        else:
            poser(14 - i, 8, noir)
        if i < 8:
            poser(cote - 1 - i, 8, noir)
        else:
            poser(8, cote - 15 + i, noir)
    poser(8, cote - 8, True)                   # point toujours noir
    if version >= 7:
        reste = version
        for _ in range(12):
            reste = (reste << 1) ^ ((reste >> 11) * 0x1F25)
        numero = (version << 12) | reste
        for i in range(18):
            noir = (numero >> i) & 1 == 1
            poser(cote - 11 + i % 3, i // 3, noir)
            poser(i // 3, cote - 11 + i % 3, noir)

    rang = 0
    total = len(mots) * 8
    droite = cote - 1
    while droite >= 1:
        if droite == 6:
            droite = 5
        for vertical in range(cote):
            for j in range(2):
                x = droite - j
                y = cote - 1 - vertical if (droite + 1) & 2 == 0 else vertical
                if not fixe[y][x]:
                    if rang < total:
                        points[y][x] = (mots[rang >> 3] >> (7 - (rang & 7))) & 1 == 1
                        rang += 1
                    points[y][x] ^= (x + y) % 2 == 0     # masque 0
        droite -= 2
    vide = '0' * (cote + 2 * QR_MARGE)
    marge = '0' * QR_MARGE
    lignes = [marge + ''.join('1' if p else '0' for p in ligne) + marge for ligne in points]
    return [vide] * QR_MARGE + lignes + [vide] * QR_MARGE


def date_iso(secondes):
    """Date comme le service l'écrit (isoformat à la seconde, avec le fuseau)."""
    return datetime.fromtimestamp(secondes).astimezone().isoformat(timespec='seconds')


# Les faux travaux : titre, phrase « Ne débranchez pas », étapes (nom, durée en secondes, compte
# facultatif : total et mot), résultat et phrase de fin, consigne de fin (travaux.CONSIGNES, gardée
# sans session comme dans le service), phrase d'arrêt.
SORTES = {
    'copie': {
        'titre': 'Copie de secours',
        'debrancher': 'Ne débranchez pas le disque.',
        'etapes': (('Préparation', 2, None),
                   ('Copie des photos et des vidéos', 12, (12431, 'photos et vidéos copiées')),
                   ('Copie des fichiers', 4, (1204, 'fichiers copiés')), ('Vérification', 2, None)),
        'resultat': 'fini',
        'fin': 'Copie de secours terminée. Vos photos et vos fichiers sont maintenant sur deux disques. '
               + FIN_DEBRANCHER,
        'consigne': DEBRANCHER_OUI,
        'arret': 'La copie s’est arrêtée. Ce qui est déjà copié reste sur le disque. '
                 'Appuyez sur « Copier maintenant » pour la reprendre.',
    },
    'verification': {
        'titre': 'Vérification de la copie de secours',
        'debrancher': 'Ne débranchez pas le disque.',
        'etapes': (('Relecture de la copie', 8, (2486, 'fichiers relus')),),
        'resultat': 'rate',
        'fin': 'Une partie de la copie de secours ne se relit pas. Vos photos sur la HAKO ne sont pas '
               'touchées. Faites une nouvelle copie sur un autre disque, puis écrivez-nous.',
        'arret': 'La vérification s’est arrêtée avant la fin.',
    },
    'rangement': {
        'titre': 'Rangement des photos de la carte mémoire',
        'debrancher': 'Ne débranchez pas la carte mémoire.',
        'etapes': (('Lecture de la carte', 3, None),
                   ('Rangement des photos', 14, (326, 'photos et vidéos rangées')),
                   ('Vérification', 3, None)),
        'resultat': 'fini',
        'fin': 'C’est fait : 298 photos et 14 vidéos rangées chez {prenom}. 14 étaient déjà dans la '
               'HAKO. Vous pouvez débrancher la carte.',
        'consigne': DEBRANCHER_OUI,
        'arret': 'Le rangement s’est arrêté. Les photos déjà rangées le restent. '
                 'Rebranchez la carte pour finir.',
    },
}


class Maison:
    """Tout l'état de la fausse HAKO, en mémoire, partagé par les fils du serveur (verrou)."""

    def __init__(self, inactivite, duree_max, horloge=time.time):
        self.inactivite = inactivite
        self.duree_max = duree_max
        self.horloge = horloge
        self.verrou = threading.Lock()
        maintenant = horloge()
        self.session = None
        self.essais_faux = 0
        self.dernier_faux = 0.0
        self.panne_jusqua = 0.0
        self.qr_donnes = {}   # id de la personne → QR codes donnés (dates), pour la carte des téléphones
        # Bouton de la box : ici, comme appuyé au lancement (10 minutes), pour essayer « Mot de passe oublié ».
        self.bouton_jusqua = maintenant + 600
        self.personnes = [
            {'id': 'p1', 'prenom': 'Léa', 'identifiant': 'lea@hako.local', 'responsable': True,
             'place': '182 Go', 'derniere': 'hier', 'retard': 0, 'retire': False},
            {'id': 'p2', 'prenom': 'Hugo', 'identifiant': 'hugo@hako.local', 'responsable': False,
             'place': '54 Go', 'derniere': 'il y a 3 jours', 'retard': 0, 'retire': False},
            {'id': 'p3', 'prenom': 'Zoé', 'identifiant': 'zoe@hako.local', 'responsable': False,
             'place': '31 Go', 'derniere': 'il y a 23 jours', 'retard': 23, 'retire': False},
        ]
        self.suivant = 4
        self.choix = {('copie-disque', 'nuit'): True, ('copie-disque', 'branche'): True,
                      ('personnes-album', 'album'): False, ('photos-cadre', 'cadre'): False,
                      ('fichiers-corbeille', 'corbeille'): True}
        self.disque_connu = True
        self.disque_inconnu = True
        self.carte_memoire = True
        self.cadre_album = None
        self.travail = None
        self.derniere_copie = maintenant - 32 * 86400
        # Dernier résultat de chaque sorte, comme travaux.json : fin, resultat, phrase, nombres ; et
        # fin du dernier travail de chaque sorte allé au bout (travaux.derniere_reussite).
        self.derniers = {'copie': {'fin': date_iso(self.derniere_copie), 'resultat': 'fini',
                                   'titre': SORTES['copie']['titre'], 'phrase': SORTES['copie']['fin'],
                                   'nombres': {'fichiers': 13635}, 'debrancher': DEBRANCHER_OUI}}
        self.pas_ferme = False         # la prochaine copie finit sans pouvoir fermer le disque
        self.reussis = {'copie': date_iso(self.derniere_copie)}
        # Comme gestion.Gestion._changement_vu : un nombre tiré au hasard, puis +1 à chaque changement.
        self.changement = secrets.randbelow(1 << 30)
        self.signature = None
        self.version_travaux = 0       # débuts et fins de travail (travaux.version)
        self.branchement_a = None      # heure où la carte mémoire débranchée sera rebranchée
        self.relectures_auto = 0       # GET /vue avec X-Hako-Relecture: auto

    # --- Session de la personne responsable (comme session.py) ---

    def _attente(self):
        delai = attente_minutes(self.essais_faux) * 60
        return max(0, math.ceil(self.dernier_faux + delai - self.horloge())) if delai else 0

    def ouvrir_session(self, mot):
        if not isinstance(mot, str) or len(mot) > LONGUEUR_MAX:
            raise Refus(400, 'invalide', MESSAGE_VIDE)
        mot = mot.strip()
        if not mot:
            raise Refus(400, 'mot_de_passe_vide', MESSAGE_VIDE)
        attente = self._attente()
        if attente:
            raise Refus(429, 'trop_d_essais', message_attente(attente), attente=attente)
        maintenant = self.horloge()
        if not hmac.compare_digest(mot.encode(), MOT_ESSAI.encode()):
            self.essais_faux += 1
            self.dernier_faux = maintenant
            attente = self._attente()
            if attente:
                raise Refus(429, 'trop_d_essais', message_attente(attente), attente=attente)
            raise Refus(401, 'mot_de_passe', MESSAGE_FAUX_ENCORE if self.essais_faux >= 3 else MESSAGE_FAUX)
        self.essais_faux = 0
        jeton = secrets.token_urlsafe(32)
        self.session = {'empreinte': empreinte(jeton), 'debut': maintenant, 'vu': maintenant, 'finie': False}
        return {'jeton': jeton, 'prenom': 'Léa', 'inactivite': self.inactivite, 'duree_max': self.duree_max}

    def session_valide(self, jeton, geste=True):
        """Vrai si le jeton est celui de la session ouverte et qu'elle n'a pas expiré."""
        maintenant = self.horloge()
        session = self.session
        if not isinstance(jeton, str) or session is None \
                or not hmac.compare_digest(empreinte(jeton), session['empreinte']):
            return False
        if (session['finie'] or maintenant - session['vu'] >= self.inactivite
                or maintenant - session['debut'] >= self.duree_max):
            self.session = None
            return False
        if geste:
            session['vu'] = maintenant
        return True

    def verifier_session(self, jeton, geste=True):
        if not self.session_valide(jeton, geste):
            raise Refus(401, 'session', MESSAGE_FIN)

    def fermer_session(self, jeton):
        self.verifier_session(jeton)
        self.session = None
        return {'message': 'Vous n’agissez plus comme personne responsable.'}

    # --- Les faux travaux (comme travaux.py : un seul à la fois) ---

    def lancer(self, sorte, effet=None, prenom=''):
        """Un faux travail ; prenom va dans sa phrase de fin (montrée seulement avec la session)."""
        self.avancer()
        if self.travail is not None:
            raise Refus(409, 'occupe', ATTENDRE_TRAVAIL)
        duree = sum(etape[1] for etape in SORTES[sorte]['etapes'])
        fin, consigne = SORTES[sorte]['fin'].format(prenom=prenom), SORTES[sorte].get('consigne')
        if sorte == 'copie' and self.pas_ferme:
            fin, consigne = fin.replace(FIN_DEBRANCHER, FIN_PAS_FERME), DEBRANCHER_NON
            self.pas_ferme = False
        self.travail = {'sorte': sorte, 'debut': self.horloge(), 'duree': duree, 'arret': None,
                        'effet': effet, 'fin': fin, 'consigne': consigne}
        self.version_travaux += 1

    def _finir(self, resultat, phrase, quand, consigne=None):
        sorte = self.travail['sorte']
        self.derniers[sorte] = {'fin': date_iso(quand), 'resultat': resultat, 'titre': SORTES[sorte]['titre'],
                                'phrase': phrase, 'nombres': {}, 'debrancher': consigne}
        if resultat == 'fini':
            self.reussis[sorte] = date_iso(quand)
            if sorte == 'copie':
                self.derniere_copie = quand
        self.travail = None
        self.version_travaux += 1

    def avancer(self):
        """Le travail en cours tel que le rend le service (sans prénom), ou None ; le finit à son heure."""
        if self.branchement_a is not None and self.horloge() >= self.branchement_a:
            self.branchement_a = None
            self.carte_memoire = True
        travail = self.travail
        if travail is None:
            return None
        maintenant = self.horloge()
        sorte = SORTES[travail['sorte']]
        if travail['arret'] is not None and maintenant - travail['arret'] >= DELAI_ARRET:
            self._finir('interrompu', sorte['arret'], travail['arret'] + DELAI_ARRET)
            return None
        if maintenant - travail['debut'] >= travail['duree']:
            if travail['effet']:
                travail['effet']()
            self._finir(sorte['resultat'], travail['fin'], travail['debut'] + travail['duree'],
                        travail['consigne'])
            return None
        ecoule = maintenant - travail['debut']
        etapes, rang, debut_etape = sorte['etapes'], 0, 0
        while rang < len(etapes) - 1 and ecoule >= debut_etape + etapes[rang][1]:
            debut_etape += etapes[rang][1]
            rang += 1
        nom, duree, compte = etapes[rang]
        vue = {'sorte': travail['sorte'], 'titre': sorte['titre'], 'debut': date_iso(travail['debut']),
               'etape': nom, 'fait': None, 'total': None, 'phrase': None, 'debrancher': sorte['debrancher'],
               'arret_demande': travail['arret'] is not None}
        if compte:
            total, mot = compte
            fait = int(total * min(1.0, (ecoule - debut_etape) / duree))
            vue.update(fait=fait, total=total, phrase=f'{nombre(fait)} {mot} sur {nombre(total)}.')
        return vue

    def dernier(self, avec_session, consigne=None):
        """Le résultat le plus récent (consigne : le plus récent qui a celle-là, comme travaux.attente) ;
        sans session, ni la phrase de fin ni les nombres (comme gestion)."""
        sortes = [s for s in self.derniers
                  if consigne is None or self.derniers[s].get('debrancher') == consigne]
        if not sortes:
            return None
        sorte = max(sortes, key=lambda s: self.derniers[s]['fin'])
        dernier = {'sorte': sorte, **self.derniers[sorte]}
        return dernier if avec_session else resultat_public(dernier)

    def en_cours(self, sorte=None):
        return self.travail is not None and (sorte is None or self.travail['sorte'] == sorte)

    def fin_rangement(self):
        self.carte_memoire = False

    # --- Ce que voit la page ---

    def a_faire(self):
        cartes = [{'id': 'hako-alimentation', 'niveau': 'probleme',
                   'titre': 'L’alimentation est trop faible.',
                   'texte': 'Branchez la HAKO avec le bloc d’alimentation livré avec elle.',
                   'lien': '/gerer/#hako'}]
        jours = int((self.horloge() - self.derniere_copie) // 86400)
        if jours >= 7:
            cartes.append({'id': 'copie-ancienne', 'niveau': 'attention',
                           'titre': f'La dernière copie de secours date de {jours} jours.',
                           'texte': 'Branchez le disque de secours.', 'lien': '/gerer/#copie'})
        if self.disque_inconnu:
            cartes.append({'id': 'copie-nouveau', 'niveau': 'attention',
                           'titre': 'Vous venez de brancher un disque.',
                           'texte': 'Disque de 1 To. Que voulez-vous en faire ?', 'lien': '/gerer/#copie'})
        if self.carte_memoire:
            cartes.append({'id': 'photos-carte', 'niveau': 'attention',
                           'titre': 'Vous venez de brancher une carte mémoire.',
                           'texte': '312 photos et 14 vidéos. Que voulez-vous en faire ?',
                           'lien': '/gerer/#photos'})
        if any(p['retard'] and not p['retire'] for p in self.personnes):
            cartes.append({'id': 'personnes-retard', 'niveau': 'attention',
                           'titre': 'Un téléphone de la maison n’a rien envoyé depuis 23 jours.',
                           'texte': 'La rubrique « Les personnes » dit lequel.', 'lien': '/gerer/#personnes'})
        niveaux = ('probleme', 'attention', 'attente', 'ok')
        return sorted(cartes, key=lambda c: niveaux.index(c['niveau']))

    def changement_vu(self, a_faire):
        """Comme le service : le nombre bouge si les disques, les travaux ou « À faire » ont changé."""
        signature = (self.carte_memoire, self.disque_inconnu, self.disque_connu, self.version_travaux,
                     json.dumps(a_faire, ensure_ascii=False, sort_keys=True))
        if signature != self.signature:
            if self.signature is not None:
                self.changement += 1
            self.signature = signature
        return self.changement

    def resume(self):
        # Comme gestion.resume : derniere_copie = date ISO de la dernière copie allée au bout, ou None.
        travail = self.avancer()
        a_faire = self.a_faire()
        reste = max(0, int(self.bouton_jusqua - self.horloge()))
        return {'travail': travail, 'a_faire': a_faire, 'changement': self.changement_vu(a_faire),
                'derniere_copie': self.reussis.get('copie'),
                'bouton': {'ouvert': reste > 0, 'minutes': -(-reste // 60)}}

    def nouveau_mot_bouton(self):
        # Comme oubli.nouveau_mot : fenêtre du bouton ouverte, puis refermée ; les sessions sont fermées.
        if self.horloge() >= self.bouton_jusqua:
            raise Refus(403, 'bouton', 'La HAKO n’a pas vu d’appui sur son bouton, ou les 10\u00a0minutes '
                                       'sont passées. Appuyez une fois, brièvement, sur le bouton de la box, '
                                       'puis réessayez.')
        self.bouton_jusqua = 0.0
        self.session = None
        personne = next(p for p in self.personnes if p['responsable'])
        prenom = personne['prenom']
        fiche = self._fiche(f'Nouveau mot de passe de {prenom}', personne, self._tirer_mot(),
                            'L’ancien mot de passe ne marche plus. Les téléphones déjà connectés le restent. '
                            'Il sert aussi à ouvrir «\u00a0Gérer ma HAKO\u00a0».')
        return {'message': f'Voici le nouveau mot de passe de {prenom}.', 'fiche': fiche}

    def rubriques(self):
        return [
            {'id': 'copie', 'titre': 'Copie de secours',
             'texte': 'Une deuxième copie de vos photos et de vos fichiers, sur un disque à vous.',
             'cartes': self.cartes_copie()},
            {'id': 'personnes', 'titre': 'Les personnes',
             'texte': 'Ajouter quelqu’un, donner un nouveau mot de passe, retirer quelqu’un.',
             'cartes': self.cartes_personnes()},
            {'id': 'photos', 'titre': 'Photos',
             'texte': 'Ranger les photos d’une carte, faire une clé souvenir, un cadre photo.',
             'cartes': self.cartes_photos()},
            {'id': 'fichiers', 'titre': 'Fichiers',
             'texte': 'La place prise par les fichiers de chacun, et la corbeille.',
             'cartes': self.cartes_fichiers()},
            {'id': 'hako', 'titre': 'Ma HAKO', 'texte': 'Santé du disque, chaleur, éteindre, aide.',
             'cartes': self.cartes_hako()},
        ]

    def vue(self):
        travail = self.avancer()
        a_faire = self.a_faire()
        return {'prenom': 'Léa', 'travail': travail, 'a_faire': a_faire,
                'changement': self.changement_vu(a_faire), 'rubriques': self.rubriques()}

    def _choix(self, carte, choix, titre, aide, conseil):
        return {'id': choix, 'titre': titre, 'aide': aide, 'valeur': self.choix[(carte, choix)],
                'conseil': conseil}

    def cartes_copie(self):
        jours = int((self.horloge() - self.derniere_copie) // 86400)
        cartes = []
        if self.disque_connu:
            if self.en_cours('copie') or self.en_cours('verification'):
                etat = {'niveau': 'attente', 'phrase': 'La HAKO travaille sur ce disque.'}
                actions = []
            else:
                if self.derniers.get('verification', {}).get('resultat') == 'rate':
                    etat = {'niveau': 'probleme', 'phrase': 'Une partie de la copie ne se relit pas.'}
                elif jours < 1:
                    etat = {'niveau': 'ok', 'phrase': 'Dernière copie : aujourd’hui, complète.'}
                else:
                    etat = {'niveau': 'attention', 'phrase': f'Dernière copie : il y a {jours} jours.'}
                actions = [{'id': 'copier', 'libelle': 'Copier maintenant', 'style': 'principal',
                            'confirmer': None, 'champs': []},
                           {'id': 'verifier', 'libelle': 'Vérifier la copie maintenant', 'style': 'normal',
                            'confirmer': None, 'champs': []},
                           {'id': 'debrancher', 'libelle': 'Débrancher le disque', 'style': 'normal',
                            'confirmer': None, 'champs': []}]
            actions.append({'id': 'oublier', 'libelle': 'Ne plus utiliser ce disque', 'style': 'normal',
                            'champs': [], 'confirmer': OUBLIER_DISQUE,
                            'annulable': 'Retrait de ce disque de secours'})
            cartes.append({
                'id': 'copie-disque', 'rubrique': 'copie', 'ordre': 10, 'titre': 'Disque de secours',
                'texte': 'Une deuxième copie de vos photos et de vos fichiers, sur un disque à vous.',
                'etat': etat,
                'lignes': [{'libelle': 'Disque', 'valeur': '« Maison », 2 To'},
                           {'libelle': 'Place libre sur le disque', 'valeur': '612 Go'},
                           {'libelle': 'Copie vérifiée', 'valeur': self._verification()}],
                'choix': [
                    self._choix('copie-disque', 'nuit', 'Copier chaque nuit sur le disque de secours',
                                'Si le disque est branché, la HAKO copie ce qui a changé, vers 3 heures.',
                                'Conseillé. Par défaut : oui.'),
                    self._choix('copie-disque', 'branche', 'Copier dès que je branche le disque de secours',
                                'Pratique si vous rangez le disque ailleurs : la copie commence toute seule.',
                                'Par défaut : oui.')],
                'actions': actions, 'elements': []})
        else:
            cartes.append({'id': 'copie-disque', 'rubrique': 'copie', 'ordre': 10,
                           'titre': 'Disque de secours',
                           'texte': 'Votre HAKO garde vos photos sur un seul disque. Une copie sur un '
                                    'deuxième disque, à vous, les protège d’une panne ou d’une fausse '
                                    'manœuvre.',
                           'etat': {'niveau': 'attente', 'phrase': 'Pas encore de disque de secours.'},
                           'lignes': [], 'choix': [], 'actions': [], 'elements': []})
        if self.disque_inconnu:
            cartes.append({
                'id': 'copie-nouveau', 'rubrique': 'copie', 'ordre': 5,
                'titre': 'Vous venez de brancher un disque',
                'texte': 'Disque de 1 To, avec 312 photos, 14 vidéos et 2 dossiers d’autres fichiers.',
                'etat': {'niveau': 'attention', 'phrase': 'Ce disque n’est pas encore prêt pour la HAKO.'},
                'lignes': [{'libelle': 'Taille', 'valeur': '1 To'},
                           {'libelle': 'Fichiers vus', 'valeur': 1204}],
                'choix': [],
                'actions': [
                    {'id': 'preparer', 'libelle': 'En faire le disque de secours', 'style': 'danger',
                     'champs': [], 'confirmer': PREPARER_DISQUE, 'annulable': 'Effacement du disque'},
                    {'id': 'rien', 'libelle': 'Rien pour l’instant', 'style': 'normal', 'champs': [],
                     'confirmer': None},
                    # Comme copie._element_branche : FIN_PAS_FERME nomme ce bouton.
                    {'id': 'debrancher', 'libelle': 'Débrancher le disque', 'style': 'normal', 'champs': [],
                     'confirmer': None}],
                'elements': []})
        cartes.append({'id': 'copie-dossiers', 'rubrique': 'copie', 'ordre': 20,
                       'titre': 'Tout copier sur un disque, en dossiers lisibles',
                       'texte': 'Toutes les photos et tous les fichiers de la maison, rangés par personne, '
                                'par année et par jour. Ce n’est pas la copie de secours : il ne se met pas '
                                'à jour tout seul.',
                       'etat': {'niveau': 'attente', 'phrase': 'Branchez un disque pour commencer.'},
                       'lignes': [], 'choix': [], 'actions': [], 'elements': []})
        return cartes

    def _verification(self):
        resultat = self.derniers.get('verification', {}).get('resultat')
        if resultat == 'rate':
            return 'aujourd’hui : une partie ne se relit pas.'
        if resultat == 'fini':
            return 'aujourd’hui : tout se relit.'
        return 'le 1er décembre : tout se relit.'

    def _element_personne(self, personne):
        prenom = personne['prenom']
        mot = {'id': 'mot', 'libelle': 'Nouveau mot de passe', 'style': 'normal', 'champs': [],
               'annulable': f'Nouveau mot de passe pour {prenom}',
               'confirmer': {'titre': f'Donner un nouveau mot de passe à {prenom}',
                             'texte': 'L’ancien mot de passe ne marchera plus. Les téléphones déjà '
                                      'connectés le restent.',
                             'bouton': 'Créer un nouveau mot de passe'}}
        if personne['retire']:
            return {'id': personne['id'], 'titre': prenom, 'texte': 'Compte fermé.',
                    'etat': {'niveau': 'attente', 'phrase': 'Effacé de la HAKO dans 7 jours.'},
                    'actions': [{'id': 'annuler', 'libelle': 'Annuler le retrait', 'style': 'principal',
                                 'confirmer': None, 'champs': []}]}
        details = [personne['place'] + ' de photos et de vidéos',
                   f'Dernières photos reçues : {personne["derniere"]}.']
        if personne['responsable']:
            details.insert(0, 'Personne responsable')
        actions = [mot]
        if not personne['responsable']:
            actions.append({'id': 'retirer', 'libelle': 'Retirer', 'style': 'danger', 'champs': [],
                            'annulable': f'Retrait de {prenom}',
                            'confirmer': {'titre': f'Retirer {prenom} ?',
                                          'bouton': f'Fermer le compte de {prenom}',
                                          'texte': f'{prenom} ne pourra plus se connecter. Ses photos et '
                                                   'ses fichiers seront effacés de la HAKO dans 7 jours. '
                                                   'D’ici là, vous pouvez annuler.',
                                          'taper': prenom}})
        etat = None
        if personne['retard']:
            etat = {'niveau': 'attention',
                    'phrase': f'Le téléphone de {prenom} n’a rien envoyé depuis '
                              f'{personne["retard"]} jours.'}
        return {'id': personne['id'], 'titre': prenom, 'texte': ' · '.join(details), 'etat': etat,
                'actions': actions}

    def cartes_personnes(self):
        actives = [p for p in self.personnes if not p['retire']]
        return [
            {'id': 'personnes-liste', 'rubrique': 'personnes', 'ordre': 10,
             'titre': 'Les personnes de la maison',
             'texte': 'Chaque personne a son compte pour ses photos et ses fichiers.', 'etat': None,
             'lignes': [], 'choix': [], 'actions': [],
             'elements': [self._element_personne(p) for p in self.personnes]},
            {'id': 'personnes-ajouter', 'rubrique': 'personnes', 'ordre': 20, 'titre': 'Ajouter une personne',
             'texte': 'Elle aura son compte pour ses photos et ses fichiers, avec un mot de passe '
                      'inventé par la HAKO.', 'etat': None,
             'lignes': [{'libelle': 'Personnes', 'valeur': f'{len(actives)} sur {PERSONNES_MAX}'}],
             'choix': [],
             'actions': [{'id': 'ajouter', 'libelle': 'Ajouter cette personne', 'style': 'principal',
                          'confirmer': None,
                          'champs': [{'id': 'prenom', 'libelle': 'Prénom', 'type': 'texte',
                                      'aide': 'Il sert aussi à faire son identifiant.'}]}],
             'elements': []},
            {'id': telephones.CARTE, 'rubrique': 'personnes', 'ordre': 25, 'titre': 'Connecter un téléphone',
             'texte': telephones.TEXTE, 'etat': None, 'lignes': [], 'choix': [], 'actions': [],
             'elements': [{'id': p['id'], 'titre': p['prenom'], 'etat': None,
                           'texte': telephones.phrase_element(self.qr_donnes.get(p['id'], []),
                                                              datetime.now().astimezone()),
                           'actions': [{'id': 'connecter', 'libelle': 'Connecter un téléphone',
                                        'style': 'principal', 'confirmer': None, 'champs': []},
                                       {'id': 'deconnecter', 'libelle': 'Déconnecter ses téléphones',
                                        'style': 'danger', 'champs': [],
                                        'annulable': f'Déconnexion des téléphones de {p["prenom"]}',
                                        'confirmer': {'titre': f'Déconnecter les téléphones de {p["prenom"]}',
                                                      'bouton': 'Déconnecter',
                                                      'texte': 'Essai : rien n’est déconnecté.'}}]}
                          for p in actives]},
            {'id': 'personnes-album', 'rubrique': 'personnes', 'ordre': 30, 'titre': 'Album « La famille »',
             'texte': '', 'etat': None, 'lignes': [], 'actions': [], 'elements': [],
             'choix': [self._choix('personnes-album', 'album',
                                   'Un album « La famille » que tout le monde voit et remplit',
                                   'Toutes les personnes de la maison le voient et peuvent y ajouter '
                                   'leurs photos.',
                                   'Par défaut : non.')]},
        ]

    def cartes_photos(self):
        cartes = []
        if self.carte_memoire:
            options = [{'valeur': p['id'], 'libelle': p['prenom']} for p in self.personnes if not p['retire']]
            rangement = self.en_cours('rangement')
            cartes.append({
                'id': 'photos-carte', 'rubrique': 'photos', 'ordre': 5,
                'titre': 'Vous venez de brancher une carte mémoire',
                'texte': '312 photos et 14 vidéos trouvées. La HAKO les copie dans le compte que vous '
                         'choisissez, et laisse de côté celles qu’elle a déjà. La carte n’est pas modifiée.',
                'etat': ({'niveau': 'attente', 'phrase': 'Rangement en cours.'} if rangement else
                         {'niveau': 'attention', 'phrase': 'Carte mémoire branchée.'}),
                'lignes': [{'libelle': 'Photos', 'valeur': 312}, {'libelle': 'Vidéos', 'valeur': 14}],
                'choix': [], 'elements': [],
                'actions': [] if rangement else [
                    {'id': 'ranger', 'libelle': 'Ranger ces photos', 'style': 'principal', 'confirmer': None,
                     'champs': [{'id': 'personne', 'libelle': 'Dans le compte de', 'type': 'choix',
                                 'options': options}]}]})
        albums = [{'valeur': 'vacances', 'libelle': 'Vacances 2026'},
                  {'valeur': 'mamie', 'libelle': 'Chez mamie'}]
        cadre = 'aucun album choisi' if not self.cadre_album else guillemets(self._album(self.cadre_album))
        cartes.append({
            'id': 'photos-cadre', 'rubrique': 'photos', 'ordre': 20, 'titre': 'Cadre photo',
            'texte': 'Une vieille tablette ou la télé montre les photos d’un album, l’une après l’autre.',
            'etat': None, 'lignes': [{'libelle': 'Album du cadre', 'valeur': cadre}], 'elements': [],
            'choix': [self._choix('photos-cadre', 'cadre', 'Montrer un album sur une tablette ou la télé',
                                  'Tout appareil de la maison qui ouvre l’adresse du cadre pourra voir '
                                  'cet album, sans mot de passe.', 'Par défaut : non.')],
            'actions': [{'id': 'album', 'libelle': 'Choisir cet album', 'style': 'normal', 'confirmer': None,
                         'champs': [{'id': 'album', 'libelle': 'Album', 'type': 'choix', 'options': albums},
                                    {'id': 'nuit', 'libelle': 'Écran noir la nuit', 'type': 'choix',
                                     'options': [{'valeur': '22-7', 'libelle': 'De 22 h à 7 h'},
                                                 {'valeur': 'jamais', 'libelle': 'Jamais'}]}]}]})
        cartes.append({
            'id': 'photos-invites', 'rubrique': 'photos', 'ordre': 30,
            'titre': 'Les invités déposent leurs photos',
            'texte': 'Pour une fête à la maison : les invités visent un QR code et ajoutent leurs photos à '
                     'un album, sans compte. Ils doivent être reliés au Wi-Fi de la maison.',
            'etat': None, 'lignes': [], 'choix': [], 'elements': [],
            'actions': [{'id': 'ouvrir', 'libelle': 'Créer le QR code', 'style': 'principal',
                         'confirmer': None,
                         'champs': [{'id': 'nom', 'libelle': 'Nom de la fête', 'type': 'texte',
                                     'aide': 'Par exemple « Anniversaire de Zoé ».'},
                                    {'id': 'jours', 'libelle': 'Pendant', 'type': 'choix',
                                     'options': [{'valeur': str(n),
                                                  'libelle': f'{n} jour{"s" if n > 1 else ""}'}
                                                 for n in range(1, 8)]}]}]})
        return cartes

    @staticmethod
    def _album(valeur):
        return {'vacances': 'Vacances 2026', 'mamie': 'Chez mamie'}.get(valeur, valeur)

    def cartes_fichiers(self):
        lignes = [{'libelle': p['prenom'], 'valeur': f'{3 + i * 4} Go'}
                  for i, p in enumerate(q for q in self.personnes if not q['retire'])]
        lignes.append({'libelle': 'Corbeille', 'valeur': '3 Go'})
        return [
            {'id': 'fichiers-place', 'rubrique': 'fichiers', 'ordre': 10, 'titre': 'La place de chacun',
             'texte': 'La place prise par les fichiers de chaque personne.',
             'etat': {'niveau': 'ok', 'phrase': 'Il reste de la place : 588 Go.'}, 'lignes': lignes,
             'choix': [], 'actions': [], 'elements': []},
            {'id': 'fichiers-corbeille', 'rubrique': 'fichiers', 'ordre': 20, 'titre': 'La corbeille',
             'texte': '', 'etat': None, 'lignes': [], 'actions': [], 'elements': [],
             'choix': [self._choix('fichiers-corbeille', 'corbeille',
                                   'Garder les fichiers effacés 30 jours dans la corbeille',
                                   'Un fichier effacé par erreur se retrouve dans la corbeille de '
                                   'Mes fichiers.',
                                   'Conseillé. Par défaut : oui.')]},
        ]

    def cartes_hako(self):
        eteindre = {'titre': 'Éteindre la HAKO ?', 'bouton': 'Éteindre',
                    'texte': 'Les photos et les fichiers ne s’ouvriront plus jusqu’à ce que vous la '
                             'rebranchiez.'}
        redemarrer = {'titre': 'Redémarrer la HAKO ?', 'bouton': 'Redémarrer',
                      'texte': 'Les photos et les fichiers ne s’ouvriront pas pendant quelques minutes.'}
        historique = [('28 décembre, 3 h 02', 'Copie de secours finie : 1 204 fichiers.'),
                      ('27 décembre, 18 h 40', 'Nouveau mot de passe donné.'),
                      ('24 décembre, 10 h 15', 'Personne ajoutée.')]
        return [
            {'id': 'hako-disque', 'rubrique': 'hako', 'ordre': 10, 'titre': 'Santé du disque de la HAKO',
             'texte': 'Chaque jour, la HAKO lit ce que son disque dit de sa santé.',
             'etat': {'niveau': 'ok', 'phrase': 'Disque : en bonne santé.'},
             'lignes': [{'libelle': 'Usure', 'valeur': '2 %'},
                        {'libelle': 'Heures de marche', 'valeur': 1240}],
             'choix': [], 'actions': [], 'elements': []},
            {'id': 'hako-chaleur', 'rubrique': 'hako', 'ordre': 20, 'titre': 'Température et ventilateur',
             'texte': '',
             'etat': {'niveau': 'attention', 'phrase': 'Chaude : vérifiez que rien ne couvre la HAKO.'},
             'lignes': [{'libelle': 'Température', 'valeur': '71 °C'},
                        {'libelle': 'Ventilateur', 'valeur': 'il tourne'}],
             'choix': [], 'actions': [], 'elements': []},
            {'id': 'hako-alimentation', 'rubrique': 'hako', 'ordre': 25, 'titre': 'Alimentation',
             'texte': 'La HAKO ralentit. Branchez-la avec le bloc d’alimentation livré avec elle.',
             'etat': {'niveau': 'probleme', 'phrase': 'L’alimentation est trop faible.'},
             'lignes': [], 'choix': [], 'actions': [], 'elements': []},
            {'id': 'hako-test', 'rubrique': 'hako', 'ordre': 30, 'titre': 'Tester le branchement',
             'texte': 'Utile si les photos s’ouvrent lentement, ou pendant un appel avec notre équipe.',
             'etat': None, 'lignes': [], 'choix': [], 'elements': [],
             'actions': [{'id': 'tester', 'libelle': 'Lancer le test', 'style': 'normal', 'confirmer': None,
                          'champs': []},
                         {'id': 'rapport', 'libelle': 'Préparer un rapport pour notre équipe',
                          'style': 'normal', 'confirmer': None, 'champs': []}]},
            {'id': 'hako-eteindre', 'rubrique': 'hako', 'ordre': 40,
             'titre': 'Éteindre ou redémarrer la HAKO',
             'texte': 'Pour la déplacer ou la débrancher, éteignez-la d’abord.', 'etat': None,
             'lignes': [], 'choix': [], 'elements': [],
             'actions': [{'id': 'eteindre', 'libelle': 'Éteindre', 'style': 'danger', 'confirmer': eteindre,
                          'champs': [], 'annulable': 'Extinction de la HAKO'},
                         {'id': 'redemarrer', 'libelle': 'Redémarrer', 'style': 'normal',
                          'confirmer': redemarrer, 'champs': [], 'annulable': 'Redémarrage de la HAKO'}]},
            {'id': 'hako-journal', 'rubrique': 'hako', 'ordre': 50, 'titre': 'Ce qui s’est passé',
             'texte': '', 'etat': None, 'lignes': [], 'choix': [], 'actions': [],
             'elements': [{'id': f'j{i}', 'titre': quand, 'texte': quoi, 'etat': None, 'actions': []}
                          for i, (quand, quoi) in enumerate(historique)]},
            {'id': 'hako-essai', 'rubrique': 'hako', 'ordre': 90, 'titre': 'Pour l’essai de la page',
             'texte': 'Cette carte n’existe que sur la page d’essai.', 'etat': None,
             'lignes': [], 'choix': [], 'elements': [],
             'actions': [{'id': 'expirer', 'libelle': 'Faire expirer la session', 'style': 'normal',
                          'confirmer': None, 'champs': []},
                         {'id': 'panne', 'libelle': f'Simuler un redémarrage ({DUREE_PANNE} s)',
                          'style': 'normal', 'confirmer': None, 'champs': []},
                         {'id': 'brancher',
                          'libelle': f'Rebrancher la carte mémoire dans {DELAI_BRANCHEMENT} s',
                          'style': 'normal', 'confirmer': None, 'champs': []},
                         {'id': 'pas_ferme', 'libelle': 'Prochaine copie : le disque ne se ferme pas',
                          'style': 'normal', 'confirmer': None, 'champs': []}]},
        ]

    # --- Actions et choix (contrôles du socle, puis le faux module) ---

    def _cartes(self):
        return [carte for rubrique in self.rubriques() for carte in rubrique['cartes']]

    def agir(self, corps):
        carte = texte_demande(corps, 'carte', 80)
        action = texte_demande(corps, 'action', 40)
        element = corps.get('element')
        if element is not None and (not isinstance(element, str) or len(element) > LONGUEUR_ELEMENT):
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        if carte == CARTE_TRAVAIL:
            if action != 'arreter':
                raise Refus(404, 'inconnu', MESSAGE_INCONNU)
            if self.travail is None:
                return {'message': 'Il n’y a plus rien en cours.'}
            if self.travail['arret'] is None:
                self.travail['arret'] = self.horloge()
            return {'message': 'La HAKO arrête ce travail. Cela peut prendre quelques secondes.'}
        trouvee = chercher(self._cartes(), carte)
        if trouvee is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        actions = trouvee['actions']
        if element is not None:
            objet = chercher(trouvee['elements'], element)
            if objet is None:
                raise Refus(409, 'perime', MESSAGE_PERIME)
            actions = objet.get('actions') or []
        declaree = chercher(actions, action)
        if declaree is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        champs = champs_valides(declaree, corps.get('champs'))
        avant = self.travail
        # Comme gestion.agir : seuls passent le message, la fiche et le fichier au format.
        reponse, _ = reponse_action(self._agir(carte, action, element, champs))
        if avant is None and self.travail is not None:
            reponse['travail'] = True
        return reponse

    def _personne(self, ident):
        personne = next((p for p in self.personnes if p['id'] == ident), None)
        if personne is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        return personne

    def _fiche(self, titre, personne, mot, note):
        lignes = [{'libelle': 'Prénom', 'valeur': personne['prenom']},
                  {'libelle': 'Identifiant', 'valeur': personne['identifiant']},
                  {'libelle': 'Mot de passe', 'valeur': mot},
                  {'libelle': 'Mes photos', 'valeur': 'http://hako-photos.local'},
                  {'libelle': 'Mes fichiers', 'valeur': 'http://hako-fichiers.local'}]
        # unique : comme personnes.fiche, la HAKO ne remontrera pas ce mot de passe.
        return {'titre': titre, 'lignes': lignes, 'note': note, 'unique': True}

    @staticmethod
    def _tirer_mot():
        return '-'.join(secrets.choice(MOTS) for _ in range(4)) + f'-{secrets.randbelow(89) + 10}'

    def _ajouter(self, champs):
        prenom = ' '.join(champs['prenom'].split())
        if not prenom:
            raise Refus(400, 'prenom', 'Tapez un prénom.')
        if len(prenom) > 30:
            raise Refus(400, 'prenom', 'Ce prénom est trop long : 30 lettres au plus.')
        actives = [p for p in self.personnes if not p['retire']]
        if len(actives) >= PERSONNES_MAX:
            raise Refus(409, 'complet', f'La HAKO a déjà {PERSONNES_MAX} personnes : c’est le plus grand '
                                        'nombre possible.')
        if any(p['prenom'].casefold() == prenom.casefold() for p in actives):
            raise Refus(409, 'double', f'Une personne s’appelle déjà {prenom}. Ajoutez une initiale, '
                                       f'par exemple {guillemets(prenom + " B.")}.')
        lettres = unicodedata.normalize('NFKD', prenom.lower())
        base = ''.join(c for c in lettres if c.isascii() and c.isalnum()) or 'personne'
        pris = {p['identifiant'] for p in self.personnes}
        identifiant, n = f'{base}@hako.local', 2
        while identifiant in pris:
            identifiant, n = f'{base}{n}@hako.local', n + 1
        personne = {'id': f'p{self.suivant}', 'prenom': prenom, 'identifiant': identifiant,
                    'responsable': False, 'place': '0 Go', 'derniere': 'pas encore de photo', 'retard': 0,
                    'retire': False}
        self.suivant += 1
        self.personnes.append(personne)
        fiche = self._fiche(f'Fiche de {prenom}', personne, self._tirer_mot(),
                            'Le mot de passe s’écrit en minuscules, avec les tirets (-), sans espace.')
        return {'message': f'C’est fait : {prenom} a son compte. Identifiant : {identifiant}.',
                'fiche': fiche}

    def _agir(self, carte, action, element, champs):
        cle = (carte, action)
        if cle == (telephones.CARTE, 'connecter'):
            personne = next(p for p in self.personnes if p['id'] == element)
            # Mot de passe d'application inventé pour l'essai : rien ne répond derrière.
            faux = secrets.token_hex(36)
            self.qr_donnes.setdefault(element, []).append(
                {'cree': datetime.now().astimezone().isoformat(timespec='seconds')})
            fiche = telephones.fiche(personne['prenom'], personne['identifiant'],
                                     qr_code(telephones.texte_qr(personne['identifiant'], faux)))
            return {'message': f'Voici le QR code pour le téléphone de {personne["prenom"]}.', 'fiche': fiche}
        if cle == (telephones.CARTE, 'deconnecter'):
            self.qr_donnes.pop(element, None)
            return {'message': 'Essai : les téléphones seraient déconnectés de Mes fichiers.'}
        if cle == ('copie-disque', 'copier'):
            self.lancer('copie')
            return {'message': 'La copie commence.'}
        if cle == ('copie-disque', 'verifier'):
            self.lancer('verification')
            return {'message': 'La vérification commence.'}
        if cle == ('copie-disque', 'oublier'):
            if self.en_cours('copie') or self.en_cours('verification'):
                raise Refus(409, 'occupe', ATTENDRE_TRAVAIL)
            self.disque_connu, self.disque_inconnu = False, True
            return {'message': 'C’est fait : ce disque n’est plus le disque de secours. La copie qu’il '
                               'contient reste dessus.'}
        if cle == ('copie-disque', 'debrancher'):
            # Comme copie.oublier_consigne : le disque débranché sans risque, « Ne débranchez pas encore »
            # ne vaut plus. Le faux disque reste branché (la page d'essai n'a qu'un disque de secours).
            for sorte in ('copie', 'verification', 'remise'):
                if sorte in self.derniers:
                    self.derniers[sorte]['debrancher'] = None
            return {'message': EJECTE}
        if cle == ('copie-nouveau', 'preparer'):
            self.disque_connu, self.disque_inconnu = True, False
            return {'message': 'Le disque est prêt : c’est maintenant le disque de secours.'}
        if cle == ('copie-nouveau', 'debrancher'):
            # Comme copie._debrancher : coupé, il disparaît ; la consigne est oubliée s'il n'y a plus
            # d'autre disque branché (copie.oublier_consigne).
            self.disque_inconnu = False
            if not self.disque_connu:
                for sorte in ('copie', 'verification', 'remise'):
                    if sorte in self.derniers:
                        self.derniers[sorte]['debrancher'] = None
            return {'message': EJECTE}
        if cle == ('copie-nouveau', 'rien'):
            self.disque_inconnu = False
            return {'message': 'D’accord. Vous pouvez débrancher le disque quand vous voulez.'}
        if cle == ('personnes-ajouter', 'ajouter'):
            return self._ajouter(champs)
        if carte == 'personnes-liste':
            personne = self._personne(element)
            prenom = personne['prenom']
            if action == 'mot':
                fiche = self._fiche(f'Nouveau mot de passe de {prenom}', personne, self._tirer_mot(),
                                    'L’ancien mot de passe ne marche plus. Les téléphones déjà connectés '
                                    'le restent.')
                return {'message': f'Voici le nouveau mot de passe de {prenom}.', 'fiche': fiche}
            if action == 'retirer':
                personne['retire'] = True
                return {'message': f'Le compte de {prenom} est fermé. Vous pouvez annuler pendant 7 jours.'}
            if action == 'annuler':
                personne['retire'] = False
                return {'message': f'Le compte de {prenom} est rouvert.'}
        if cle == ('photos-carte', 'ranger'):
            self.lancer('rangement', self.fin_rangement, self._personne(champs['personne'])['prenom'])
            return {'message': 'Le rangement commence.'}
        if cle == ('photos-cadre', 'album'):
            self.cadre_album = champs['album']
            album = guillemets(self._album(self.cadre_album))
            return {'message': f'C’est fait : le cadre montrera l’album {album}.'}
        if cle == ('photos-invites', 'ouvrir'):
            nom = ' '.join(champs['nom'].split())
            if not nom:
                exemple = guillemets('Anniversaire de Zoé')
                raise Refus(400, 'nom', f'Donnez un nom à la fête, par exemple {exemple}.')
            jours = int(champs['jours'])
            duree = f'{jours} jour{"s" if jours > 1 else ""}'
            # Adresse inventée pour l'essai : rien ne répond derrière.
            adresse = 'http://hako-photos.local/s/' + (re.sub(r'[^a-z0-9]+', '-', unicodedata.normalize(
                'NFKD', nom.lower()).encode('ascii', 'ignore').decode()).strip('-') or 'fete')
            return {'message': f'Le QR code est prêt. Le dépôt {guillemets(nom)} reste ouvert {duree}.',
                    'fiche': {'titre': f'Déposez vos photos{ESPACE}: {nom}',
                              'lignes': [{'libelle': 'Ouvert pendant', 'valeur': duree}],
                              'note': 'Visez le QR code avec l’appareil photo du téléphone. Il faut être '
                                      'relié au Wi-Fi de la maison.',
                              'qr': qr_code(adresse), 'adresse': adresse}}
        if cle == ('hako-test', 'tester'):
            return {'message': 'Câble réseau : bon. Nom hako.local : trouvé. Photos et fichiers : ils '
                               'répondent. Heure : juste.'}
        if cle == ('hako-test', 'rapport'):
            jour = datetime.fromtimestamp(self.horloge()).strftime('%Y-%m-%d')
            lignes = ('Rapport de la HAKO pour l’équipe HAKO (page d’essai)', f'Date : {jour}',
                      'HakOS : essai', 'Photos (Immich) : 4.0.1', 'Fichiers (Nextcloud) : 35.0.4',
                      'Disque : 412 Go sur 1 To, en bonne santé', 'Température : 71 °C', '',
                      'Ce rapport ne contient ni prénom, ni photo, ni nom de fichier.')
            return {'message': 'Le rapport est prêt. Il contient les versions, la place, la santé du '
                               'disque et la température ; ni prénom, ni photo, ni nom de fichier. '
                               'La HAKO ne l’envoie pas : enregistrez-le, puis joignez-le à votre message.',
                    'telecharger': {'nom': f'rapport-hako-{jour}.txt', 'texte': '\n'.join(lignes) + '\n'}}
        if carte == 'hako-eteindre':
            if self.travail is not None:
                raise Refus(409, 'occupe', 'Attendez la fin du travail en cours.')
            return {'message': 'Pour l’essai, la HAKO reste allumée.'}
        if cle == ('hako-essai', 'expirer'):
            self.session['finie'] = True
            return {'message': 'La session se termine.'}
        if cle == ('hako-essai', 'panne'):
            self.panne_jusqua = self.horloge() + DUREE_PANNE
            return {'message': f'Pendant {DUREE_PANNE} secondes, la HAKO répond comme si elle relançait '
                               'cette partie.'}
        if cle == ('hako-essai', 'pas_ferme'):
            self.pas_ferme = True
            return {'message': 'La prochaine copie de secours finira sans pouvoir fermer le disque.'}
        if cle == ('hako-essai', 'brancher'):
            if self.travail is not None:
                raise Refus(409, 'occupe', ATTENDRE_TRAVAIL)
            self.carte_memoire = False
            self.branchement_a = self.horloge() + DELAI_BRANCHEMENT
            return {'message': f'La carte mémoire est débranchée. Elle sera rebranchée dans '
                               f'{DELAI_BRANCHEMENT} secondes : sa carte doit revenir seule.'}
        raise Refus(409, 'perime', MESSAGE_PERIME)

    def choisir(self, corps):
        carte = texte_demande(corps, 'carte', 80)
        choix = texte_demande(corps, 'choix', 40)
        valeur = corps.get('valeur')
        if not isinstance(valeur, bool):
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        trouvee = chercher(self._cartes(), carte)
        if trouvee is None or chercher(trouvee['choix'], choix) is None:
            raise Refus(409, 'perime', MESSAGE_PERIME)
        if (carte, choix) == ('photos-cadre', 'cadre') and valeur and not self.cadre_album:
            raise Refus(409, 'album', 'Choisissez d’abord un album, puis allumez le cadre.')
        self.choix[(carte, choix)] = valeur
        phrases = {
            ('copie-disque', 'nuit'): ('la HAKO copiera chaque nuit.', 'la HAKO ne copiera plus la nuit.'),
            ('copie-disque', 'branche'): ('la copie commencera dès que vous branchez le disque.',
                                          'la copie ne commencera plus toute seule.'),
            ('personnes-album', 'album'): ('l’album « La famille » est prêt.', 'l’album n’est plus partagé.'),
            ('photos-cadre', 'cadre'): ('le cadre est allumé.', 'le cadre est coupé.'),
            ('fichiers-corbeille', 'corbeille'): ('la corbeille garde les fichiers 30 jours.',
                                                  'la corbeille se vide comme le décide Mes fichiers.'),
        }
        oui, non = phrases[(carte, choix)]
        return {'message': f'C’est fait : {oui if valeur else non}'}


class Gestionnaire(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'HakOS-essai'
    sys_version = ''

    def log_message(self, format, *args):  # noqa: A002 : signature de BaseHTTPRequestHandler
        pass  # journal maison : méthode, chemin, code, rien d'autre

    def _envoyer(self, statut, corps, type_contenu, entetes, autres=()):
        self.send_response(statut)
        for nom, valeur in (*entetes, *autres):
            self.send_header(nom, valeur)
        if type_contenu:
            self.send_header('Content-Type', type_contenu)
        self.send_header('Content-Length', str(len(corps)))
        if self.headers.get('Content-Length', '0') not in ('', '0') and not getattr(self, 'corps_lu', False):
            # Corps refusé sans être lu : il serait pris pour la requête suivante.
            self.send_header('Connection', 'close')
            self.close_connection = True
        # Noté avant l'envoi : quand la réponse arrive, la ligne est déjà au journal.
        self.server.journal(f'{self.command} {urlsplit(self.path).path} {statut}')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(corps)

    def _json(self, statut, corps, autres=()):
        donnees = json.dumps(corps, ensure_ascii=False, separators=(',', ':')).encode()
        self._envoyer(statut, donnees, 'application/json; charset=utf-8', self.server.entetes_api, autres)

    # --- Fichiers fixes, comme « try_files $uri $uri/ =404 » ---

    def _page(self):
        chemin = unquote(urlsplit(self.path).path)
        entetes = self.server.entetes_page
        if chemin == '/api/etat':
            self._envoyer(200, json.dumps(self.server.etat()).encode(), 'application/json', entetes)
            return
        if chemin in ('/photos', '/fichiers'):
            hote = (self.headers.get('Host') or '127.0.0.1').rsplit(':', 1)[0]
            port = 2283 if chemin == '/photos' else 8080
            self._envoyer(302, b'', None, entetes, (('Location', f'http://{hote}:{port}/'),))
            return
        morceaux = [m for m in chemin.split('/') if m]
        if chemin == '/arret.html' or any(m.startswith('.') for m in morceaux):
            self._envoyer(404, b'Introuvable.\n', 'text/plain; charset=utf-8', entetes)
            return
        cible = SITE.joinpath(*morceaux)
        if cible.is_dir():
            if not chemin.endswith('/'):
                self._envoyer(301, b'', None, entetes, (('Location', chemin + '/'),))
                return
            cible = cible / 'index.html'
        if not cible.is_file() or SITE.resolve() not in cible.resolve().parents:
            self._envoyer(404, b'Introuvable.\n', 'text/plain; charset=utf-8', entetes)
            return
        type_contenu = TYPES.get(cible.suffix.lower(), 'application/octet-stream')
        self._envoyer(200, cible.read_bytes(), type_contenu, entetes)

    # --- Fausse API ---

    def _lire_corps(self):
        if not (self.headers.get('Content-Type') or '').lower().startswith('application/json'):
            raise Refus(415, 'invalide', MESSAGE_INVALIDE)
        try:
            longueur = int(self.headers.get('Content-Length', ''))
        except ValueError:
            raise Refus(411, 'invalide', MESSAGE_INVALIDE) from None
        if not 0 <= longueur <= TAILLE_MAX:
            raise Refus(413, 'trop_long', MESSAGE_INVALIDE)
        donnees = self.rfile.read(longueur)
        self.corps_lu = True
        try:
            corps = json.loads(donnees or b'{}')
        except ValueError:
            raise Refus(400, 'invalide', MESSAGE_INVALIDE) from None
        if not isinstance(corps, dict):
            raise Refus(400, 'invalide', MESSAGE_INVALIDE)
        return corps

    def _api(self, methode, route):
        """La réponse en JSON, ou None pendant une panne (nginx répond alors 502)."""
        maison = self.server.maison
        hote = self.headers.get('Host', '')
        if not hote_accepte(hote):
            raise Refus(403, 'interdit', MESSAGE_INTERDIT)
        origine = self.headers.get('Origin')
        if origine is not None and origine != f'http://{hote}':
            raise Refus(403, 'interdit', MESSAGE_INTERDIT)
        if methode in ('POST', 'DELETE') and self.headers.get('X-Requested-With') != 'hako':
            raise Refus(403, 'interdit', MESSAGE_INTERDIT)
        if route not in {r for _, r in ROUTES}:
            raise Refus(404, 'inconnu', MESSAGE_INCONNU)
        if (methode, route) not in ROUTES:
            raise Refus(405, 'methode', MESSAGE_INCONNU)
        corps = self._lire_corps() if methode == 'POST' else {}
        jeton = self.headers.get('X-Hako-Session')
        auto = (self.headers.get(ENTETE_RELECTURE) or '').strip().lower() == 'auto'
        with maison.verrou:
            if maison.horloge() < maison.panne_jusqua:
                return None
            if route == 'resume':
                return maison.resume()
            if route == 'travail':
                travail = maison.avancer()
                avec_session = maison.session_valide(jeton, geste=False)
                return {'travail': travail, 'dernier': maison.dernier(avec_session),
                        'attente': maison.dernier(avec_session, DEBRANCHER_NON)}
            if route == 'session':
                if methode == 'DELETE':
                    return maison.fermer_session(jeton)
                return maison.ouvrir_session(corps.get('mot_de_passe'))
            if route == 'bouton':
                return maison.nouveau_mot_bouton()
            # Comme gestion.vue : la relecture sans geste ne prolonge pas la session.
            maison.verifier_session(jeton, geste=not (route == 'vue' and auto))
            if route == 'vue':
                if auto:
                    maison.relectures_auto += 1
                return maison.vue()
            maison.avancer()  # un travail fini a pu changer les cartes
            if route == 'agir':
                return maison.agir(corps)
            return maison.choisir(corps)

    def _traiter(self, methode):
        self.corps_lu = False
        chemin = urlsplit(self.path).path
        if not chemin.startswith(PREFIXE):
            if methode in ('GET', 'HEAD'):
                self._page()
            else:
                self._envoyer(405, b'', None, self.server.entetes_page)
            return
        try:
            reponse = self._api(methode, chemin[len(PREFIXE):])
            if reponse is None:
                self._envoyer(502, PAGE_502, 'text/html', self.server.entetes_api)
            else:
                self._json(200, reponse)
        except Refus as refus:
            attente = refus.plus.get('attente')
            autres = (('Retry-After', str(attente)),) if isinstance(attente, int) and attente > 0 else ()
            self._json(refus.statut, {'erreur': refus.code, 'message': refus.message, **refus.plus}, autres)
        except Exception as erreur:  # noqa: BLE001 : la page reçoit une erreur lisible
            self.server.journal(f'erreur interne ({type(erreur).__name__})')
            self._json(500, {'erreur': 'interne', 'message': MESSAGE_LECTURE})

    def do_GET(self):  # noqa: N802 : nom imposé par BaseHTTPRequestHandler
        self._traiter('GET')

    def do_HEAD(self):  # noqa: N802
        self._traiter('HEAD')

    def do_POST(self):  # noqa: N802
        self._traiter('POST')

    def do_DELETE(self):  # noqa: N802
        self._traiter('DELETE')

    def do_PUT(self):  # noqa: N802
        self._traiter('PUT')


class Serveur(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, adresse, maison, entetes_page, entetes_api, horloge=time.time, journal=journal):
        self.maison = maison
        self.entetes_page = entetes_page
        self.entetes_api = entetes_api
        self.horloge = horloge
        self.journal = journal  # journal(texte) : méthode, chemin et code, rien d'autre
        self.allumee = horloge()
        super().__init__(adresse, Gestionnaire)

    def handle_error(self, request, client_address):
        """Un navigateur qui recharge la page coupe ses demandes en cours : rien à signaler."""
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            self.journal('demande coupée par le navigateur')
            return
        super().handle_error(request, client_address)

    def etat(self):
        """Un faux /api/etat, pour que l'accueil se dessine comme sur une box."""
        maintenant = self.horloge()
        return {'version': 'essai', 'verifie': int(maintenant),
                'disque': {'utilise': 412_000_000_000, 'total': 1_000_000_000_000}, 'photos': 12431,
                'allumee_depuis': int(18 * 86400 + maintenant - self.allumee), 'temperature': 54.2,
                'ralentissement': {'chaleur': False, 'alimentation': False, 'chaleur_depuis_demarrage': False,
                                   'alimentation_depuis_demarrage': False},
                'applications': {'photos': 'ok', 'fichiers': 'ok'}, 'sauvegarde': None}


def main():
    parser = argparse.ArgumentParser(description='Page d’essai de « Gérer ma HAKO », sur 127.0.0.1. '
                                                 'Mot de passe d’essai : voir l’en-tête du script.')
    parser.add_argument('--port', type=int, default=8765, help='port d’écoute (8765 par défaut)')
    parser.add_argument('--inactivite', type=int, default=600,
                        help='secondes sans rien faire avant la fin de la session (600 par défaut)')
    parser.add_argument('--duree-max', type=int, default=3600,
                        help='durée la plus longue d’une session, en secondes (3600 par défaut)')
    arguments = parser.parse_args()
    if not (SITE / 'index.html').is_file() or not (SITE / 'gerer' / 'index.html').is_file():
        journal(f'Erreur : page de la HAKO introuvable dans {SITE}.')
        return 1
    if arguments.inactivite <= 0 or arguments.duree_max <= 0:
        journal('Erreur : les durées doivent être positives.')
        return 1
    entetes_page = lire_entetes(NGINX / 'accueil.conf')
    entetes_api = lire_entetes(NGINX / 'entetes-page.conf')
    maison = Maison(arguments.inactivite, arguments.duree_max)
    try:
        serveur = Serveur(('127.0.0.1', arguments.port), maison, entetes_page, entetes_api)
    except OSError as erreur:
        journal(f'Erreur : le port {arguments.port} n’est pas libre ({erreur.strerror}).')
        return 1
    journal(f'Page d’essai : http://127.0.0.1:{arguments.port}/ et http://127.0.0.1:{arguments.port}/gerer/')
    journal(f'Session : {arguments.inactivite} s sans rien faire, {arguments.duree_max} s au plus. '
            'Ctrl-C pour arrêter.')
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        serveur.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
