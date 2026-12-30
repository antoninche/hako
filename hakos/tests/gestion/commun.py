"""Outils communs aux tests de « Gérer ma HAKO » : chemins du code de la box, horloges, objets injectés.

Aucun faux objet de bibliothèque : chaque objet ci-dessous est donné au constructeur du code de la
box à la place de docker, d'Immich ou des disques, et note ce qu'on lui demande. Les réponses de
psql et d'Immich sont écrites d'après leur documentation et le code d'Immich v4.0.1 : à remplacer
par des sorties relevées dans la VM.
"""

import http.client
import os
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

BOITE = Path(__file__).resolve().parents[2] / 'rootfs' / 'opt' / 'box'
GESTION = BOITE / 'gestion'
for _dossier in (BOITE / 'assistant', GESTION / 'modules', GESTION):
    sys.path.insert(0, str(_dossier))
os.environ['HAKOS_ASSISTANT'] = str(BOITE / 'assistant')

from installation import EchecCreation  # noqa: E402 : après le chemin du code de la box

PRENOM = 'Léa'
ADRESSE = 'lea@hako.local'
MOT_RESPONSABLE = 'abri-cargo-mesure-tulipe-42'
ID_RESPONSABLE = '7d4c1f0e-2b3a-4c5d-8e9f-0a1b2c3d4e5f'
ID_CLE = '0b8e7c2a-0000-4000-8000-000000000001'


class Horloge:
    """Secondes (time.monotonic ou time.time), avancées à la main."""

    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class HorlogeMur:
    """Heure avec fuseau (datetime), avancée à la main."""

    def __init__(self):
        self.heure = datetime(2026, 12, 28, 14, 0, 5, tzinfo=timezone(timedelta(hours=1)))

    def __call__(self):
        return self.heure

    def avancer(self, secondes):
        self.heure += timedelta(seconds=secondes)


class ImmichEssai:
    """Même appel que comptes.Immich.appel : connexion et déconnexion d'après une liste de comptes."""

    def __init__(self, comptes=None):
        # adresse → (mot de passe, administrateur, identifiant, prénom)
        self.comptes = comptes if comptes is not None else {
            ADRESSE: (MOT_RESPONSABLE, True, ID_RESPONSABLE, PRENOM)}
        self.appels = []
        self.deconnectes = []
        self.injoignable = False
        self.code_panne = None
        self._numero = 0

    def appel(self, methode, chemin, corps=None, jeton=None, delai=60):
        self.appels.append((methode, chemin, jeton))
        if self.injoignable:
            raise EchecCreation('Immich injoignable (POST auth)')
        if chemin == '/api/auth/login':
            if self.code_panne:
                return self.code_panne, None
            compte = self.comptes.get(corps['email'])
            if compte is None or compte[0] != corps['password']:
                return 401, {'message': 'Incorrect email or password', 'statusCode': 401}
            self._numero += 1
            return 201, {'accessToken': f'jeton-immich-{self._numero}', 'userId': compte[2],
                         'userEmail': corps['email'], 'name': compte[3], 'isAdmin': compte[1]}
        if chemin == '/api/auth/logout':
            self.deconnectes.append(jeton)
            return 200, {'successful': True}
        return 200, {'chemin': chemin}

    @property
    def connexions(self):
        return [a for a in self.appels if a[1] == '/api/auth/login']


class DockerEssai:
    """Même interface que comptes.Docker : conteneur() et lancer(), réponses de psql préparées."""

    def __init__(self, adresses=(ADRESSE,)):
        self.lancements = []
        self.adresses = list(adresses)
        self.code = 0
        self.refuser_retrait = False
        self.delai_depasse = False
        self.ps_bloque = False
        self._cles = 0

    def conteneur(self, projet, service):
        if self.ps_bloque:
            # Ce que fait comptes.Docker.conteneur quand « docker ps » dépasse ses 30 s.
            raise subprocess.TimeoutExpired(['docker', 'ps'], 30)
        if service != 'database':
            raise EchecCreation(f'conteneur {projet}/{service} introuvable')
        return 'base-immich'

    def lancer(self, *arguments, env=None, entree=None, delai=180):
        self.lancements.append((arguments, entree))
        if self.delai_depasse:
            raise subprocess.TimeoutExpired(arguments, delai)
        sortie = ''
        texte = entree or ''
        if 'FROM "user"' in texte:
            sortie = ''.join(f'{a}\0' for a in self.adresses)
        elif 'INSERT INTO api_key' in texte:
            self._cles += 1
            sortie = f'0b8e7c2a-0000-4000-8000-00000000000{self._cles}\0'
        elif 'DELETE FROM api_key' in texte:
            if self.refuser_retrait:
                return subprocess.CompletedProcess(arguments, 2, '', 'ERROR: connexion perdue')
            sortie = f'{ID_CLE}\0' if "id = :'id'" in texte else ''
        elif 'DELETE FROM session' in texte:
            sortie = '5d1c0a3e-0000-4000-8000-000000000001\0'
        erreur = 'ERROR: valeur citée ici' if self.code else ''
        return subprocess.CompletedProcess(arguments, self.code, sortie, erreur)

    def valeurs(self, rang=-1):
        """Les « -v nom=valeur » d'un lancement de psql, en dictionnaire."""
        arguments = self.lancements[rang][0]
        return dict(arguments[i + 1].split('=', 1) for i, a in enumerate(arguments) if a == '-v')


@dataclass
class DisqueEssai:
    nom: str
    cle: str
    modele: str = 'Disque USB'
    taille: int = 1_000_204_886_016
    partitions: list = field(default_factory=list)
    principale: object = None

    @property
    def lisible(self):
        """Comme disques.Disque.lisible, en plus simple : une partition principale suffit ici."""
        return self.principale is not None


class DisquesEssai:
    """ctx.disques : liste() rend les disques « branchés » de l'essai ; point() et demonter() notent.

    points : clé → dossier rendu par point() (par défaut un dossier qui n'existe pas, donc jamais
    monté) ; fermes : clés des disques fermés par demonter() ; panne_fermeture : exception levée par
    demonter() à la place de fermer ; illisible : montages illisibles (liste() rend [], liste_sure()
    None, comme disques.Disques).
    """

    def __init__(self):
        self.branches = []
        self.panne = None
        self.points = {}
        self.fermes = []
        self.panne_fermeture = None
        self.illisible = False

    def liste(self):
        trouves = self.liste_sure()
        return [] if trouves is None else trouves

    def liste_sure(self):
        if self.panne:
            raise self.panne
        return None if self.illisible else list(self.branches)

    def point(self, disque):
        return self.points.get(disque.cle, Path('/chemin/sans/disque') / disque.cle)

    def demonter(self, disque):
        if self.panne_fermeture:
            raise self.panne_fermeture
        self.fermes.append(disque.cle)


class ConnexionUnix(http.client.HTTPConnection):
    def __init__(self, chemin):
        super().__init__('localhost', timeout=5)
        self.chemin = chemin

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self.chemin)
