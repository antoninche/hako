"""Ce que le socle de « Gérer ma HAKO » donne aux modules : le contexte (ctx), le refus, la base d'Immich.

Un module reçoit un Contexte (conception, § 3.1) et lève Refus(statut, code, message) pour refuser,
avec un message pour la famille. Echec (EchecCreation de l'assistant) porte un message sûr pour le
journal : jamais de prénom, d'identifiant, de nom de fichier ni de secret.

La base d'Immich est lue par psql, dans son conteneur (docker exec), comme dans comptes.py : la
requête passe par l'entrée standard, chaque valeur par « psql -v nom=valeur » et s'écrit :'nom' dans
la requête (psql la met entre apostrophes et l'échappe) ; aucune valeur n'est collée dans le texte.
Le mot de passe de la base n'est jamais lu : psql se connecte par le socket local du conteneur.
ctx.immich_sql est en lecture seulement : la requête est précédée de
« SET default_transaction_read_only = on; », et la base refuse toute écriture (garde contre une
erreur, pas contre un module malveillant). Seules les clés temporaires et la déconnexion des appareils
(immich_fermer_sessions) écrivent, par BaseImmich.sql.

Clé d'API temporaire (immich_cle) : un secret tiré au hasard, du même format que ceux d'Immich
(32 octets en base64, sans « + », « / » ni « = »), gardé en mémoire seulement ; la base reçoit son
empreinte SHA-256 (ce que compare Immich), jamais le secret. Nom « hakos-<nom>-<passage> », où
<passage> change à chaque démarrage du service : au premier tour de veille, les clés « hakos-… »
d'un passage précédent (service coupé avant de les retirer) sont effacées, puis de nouveau chaque
minute tant que la base ne répond pas. Écrire dans la table api_key dépend du schéma d'Immich
(v4.0.1 lu à la source, docs/chantier/preparation/api-immich.md parties 5 et 11) : non essayé ;
valeurs par défaut des colonnes id, createdAt, updatedAt et updateId non vérifiées ; à revérifier à
chaque version d'Immich (décision 12).

Aucune variable d'essai : docker, le journal et le numéro de passage sont donnés au constructeur.
Bibliothèque standard de Python seulement. Le dossier de l'assistant doit être dans sys.path.
"""

import base64
import contextlib
import hashlib
import re
import secrets
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

import comptes
from installation import EchecCreation

Echec = EchecCreation
ESPACE = '\u00a0'  # espace insécable, avant « : », « ; », « ? » et entre un nombre et son unité
SEPARATEUR = '\x1f'  # entre deux colonnes d'une ligne rendue par psql (aucun texte ne le contient)
NOM_VALEUR = re.compile(r'[a-z][a-z0-9_]{0,30}')
NOM_CLE = re.compile(r'[a-z][a-z0-9]{0,20}')
PERMISSION = re.compile(r'[a-z][A-Za-z]*(\.[a-z][A-Za-z]*)?')
# Lancé par « sh -c » dans le conteneur de la base : l'utilisateur et la base viennent de son
# environnement ; les options et les valeurs arrivent en arguments ("$@").
SCRIPT_PSQL = 'exec psql -X -q -A -t -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"'
# Avec -q, psql n'écrit pas « SET » : la sortie ne contient que les lignes de la requête.
SQL_LECTURE = 'SET default_transaction_read_only = on;\n'
SQL_CLE_CREER = ("INSERT INTO api_key (name, key, \"userId\", permissions) "
                 "VALUES (:'nom', decode(:'empreinte', 'hex'), :'compte', "
                 "string_to_array(:'permissions', ',')::character varying[]) RETURNING id;")
SQL_CLE_RETIRER = "DELETE FROM api_key WHERE id = :'id' RETURNING id;"
# Déconnecter les appareils d'un compte : la table session garde l'empreinte SHA-256 du jeton (bytea,
# lu dans la base de la VM, Immich v4.0.1) ; session_sync_checkpoint et les sessions filles partent avec
# (ON DELETE CASCADE). La session de « Gérer ma HAKO » (garder) reste.
SQL_SESSIONS_FERMER = ("DELETE FROM session WHERE \"userId\" = :'compte' "
                       "AND token <> decode(:'garder', 'hex') RETURNING id;")
SQL_CLES_RESTEES = ("DELETE FROM api_key WHERE name LIKE 'hakos-%' AND name NOT LIKE :'garder' "
                    "RETURNING id;")


class Refus(Exception):
    """Demande refusée : statut HTTP, code court, phrase pour la famille ; plus = champs en plus."""

    def __init__(self, statut, code, message, **plus):
        super().__init__(code)
        self.statut = statut
        self.code = code
        self.message = message
        self.plus = plus


@dataclass(frozen=True)
class Chemins:
    """Dossiers de la box ; les essais les placent dans un dossier provisoire."""

    boite: Path        # /opt/box
    immich: Path       # /opt/box/immich (library/, …)
    nextcloud: Path    # /opt/box/nextcloud (html/data/, …)
    etat: Path         # /var/lib/hakos (marqueur « installee »)
    gestion: Path      # /var/lib/hakos/gestion (reglages.json, travaux.json, frein.json, journal.json)
    disques: Path      # /run/hakos-disques (points de montage des disques USB)

    @classmethod
    def depuis(cls, boite, etat, disques):
        boite, etat = Path(boite), Path(etat)
        return cls(boite=boite, immich=boite / 'immich', nextcloud=boite / 'nextcloud', etat=etat,
                   gestion=etat / 'gestion', disques=Path(disques))


def lire_lignes(sortie):
    """Sortie de psql en « -A -t -0 -F <US> » → lignes (listes de textes).

    Chaque ligne se termine par un octet nul, y compris la dernière ; les colonnes sont séparées par
    le caractère US (0x1f) ; une valeur nulle s'écrit vide. D'après la documentation et le code de
    psql (print_unaligned_text) : non relevé sur la box.
    """
    if not sortie:
        return []
    morceaux = sortie.split('\0')
    if morceaux[-1] == '':
        morceaux.pop()
    return [morceau.split(SEPARATEUR) for morceau in morceaux]


def arguments_psql(valeurs, nommees):
    """Options de psql : valeurs v1, v2… (dans l'ordre), puis les valeurs nommées."""
    toutes = {f'v{rang}': valeur for rang, valeur in enumerate(valeurs, start=1)}
    for nom, valeur in nommees.items():
        if not NOM_VALEUR.fullmatch(nom) or nom in toutes:
            raise ValueError(f'nom de valeur psql refusé : {nom}')
        toutes[nom] = valeur
    arguments = ['-v', 'ON_ERROR_STOP=1', '-0', '-F', SEPARATEUR]
    for nom, valeur in toutes.items():
        texte = str(valeur)
        if '\0' in texte:
            raise ValueError('valeur psql avec un octet nul')
        arguments += ['-v', f'{nom}={texte}']
    return arguments


def secret_cle():
    """Secret d'une clé d'API, comme ceux d'Immich : 32 octets au hasard, en base64 sans + / =."""
    return re.sub(r'\W', '', base64.b64encode(secrets.token_bytes(32)).decode('ascii'))


class BaseImmich:
    """Base d'Immich (conteneur « database » du projet hakos-immich), par psql."""

    def __init__(self, docker, journal, passage=None, delai=60):
        self.docker = docker            # comptes.Docker, ou toute classe avec conteneur() et lancer()
        self.journal = journal
        self.passage = passage or secrets.token_hex(3)
        self.delai = delai
        self._restees = []              # clés que la base a refusé de retirer : réessayées par veille

    def sql(self, requete, *valeurs, **nommees):
        """Lance une requête (entrée standard de psql) ; rend ses lignes (listes de textes).

        Dans la requête, :'v1', :'v2'… pour les valeurs données dans l'ordre, :'nom' pour nom=valeur.
        """
        arguments = arguments_psql(valeurs, nommees)
        # La recherche du conteneur (docker ps, 30 s au plus) peut elle aussi dépasser son délai, et
        # la commande docker manquer : toujours un Echec, que la session et la veille savent traiter.
        try:
            conteneur = self.docker.conteneur(comptes.PROJET_IMMICH, 'database')
            resultat = self.docker.lancer('exec', '-i', conteneur, 'sh', '-c', SCRIPT_PSQL, 'sh', *arguments,
                                          entree=requete.rstrip() + '\n', delai=self.delai)
        except subprocess.TimeoutExpired:
            raise Echec('base des photos : délai dépassé') from None
        except OSError as erreur:
            raise Echec(f'base des photos : commande docker impossible ({type(erreur).__name__})') from None
        if resultat.returncode != 0:
            # Ni la sortie d'erreur ni la requête au journal : elles peuvent citer une valeur.
            raise Echec(f'base des photos : requête refusée (code {resultat.returncode})')
        return lire_lignes(resultat.stdout)

    def lire(self, requete, *valeurs, **nommees):
        """Comme sql, en lecture seulement : la base refuse toute écriture faite par erreur."""
        return self.sql(SQL_LECTURE + requete, *valeurs, **nommees)

    @contextlib.contextmanager
    def cle(self, id_compte, permissions, nom='gestion'):
        """Clé d'API temporaire au nom d'un compte ; rend le secret (en-tête x-api-key)."""
        compte = str(uuid.UUID(str(id_compte)))
        permissions = list(permissions)
        if not permissions or not all(isinstance(p, str) and PERMISSION.fullmatch(p) for p in permissions):
            raise ValueError("permissions de clé d'API hors format")
        if not NOM_CLE.fullmatch(nom):
            raise ValueError("nom de clé d'API hors format")
        secret = secret_cle()
        empreinte = hashlib.sha256(secret.encode()).hexdigest()
        lignes = self.sql(SQL_CLE_CREER, nom=f'hakos-{nom}-{self.passage}', empreinte=empreinte,
                          compte=compte, permissions=','.join(permissions))
        if len(lignes) != 1 or not lignes[0][0]:
            raise Echec(f"base des photos : clé d'API pas créée ({len(lignes)})")
        ident = lignes[0][0]
        try:
            yield secret
        finally:
            self._retirer(ident)

    def fermer_sessions(self, id_compte, garder):
        """Retire les sessions d'un compte, sauf celle dont le jeton a l'empreinte garder ; rend leur nombre."""
        compte = str(uuid.UUID(str(id_compte)))
        if not re.fullmatch(r'[0-9a-f]{64}', garder or ''):
            raise ValueError('empreinte de session hors format')
        return len(self.sql(SQL_SESSIONS_FERMER, compte=compte, garder=garder))

    @property
    def cles_en_attente(self):
        """Vrai s'il reste des clés que la base a refusé de retirer."""
        return bool(self._restees)

    def _retirer(self, ident):
        try:
            self.sql(SQL_CLE_RETIRER, id=ident)
        except Echec as erreur:
            self._restees.append(ident)
            self.journal(f"attention : clé d'API temporaire pas retirée ({erreur}), nouvel essai plus tard")

    def retirer_cles_restees(self):
        """Clés « hakos-… » d'un passage précédent, et celles qu'un retrait a manquées ; rend leur nombre."""
        retirees = len(self.sql(SQL_CLES_RESTEES, garder=f'hakos-%-{self.passage}'))
        while self._restees:
            ident = self._restees[0]
            retirees += len(self.sql(SQL_CLE_RETIRER, id=ident))
            self._restees.pop(0)
        return retirees


class Contexte:
    """Ce que reçoit un module (ctx). Sans session : immich et responsable valent None.

    premier_tour est vrai pour veille et disque_branche appelés pendant le premier tour de veille
    après le démarrage du service (celui qui voit les disques déjà branchés, par exemple après une
    coupure de courant) ; faux partout ailleurs, y compris dans les requêtes de la page.
    """

    def __init__(self, *, base, docker, nextcloud, reglages, historique, travaux, disques, chemins,
                 horloge, journal, session=None, premier_tour=False):
        self.immich = session.immich if session else None
        self.responsable = {'id': session.id_compte, 'prenom': session.prenom} if session else None
        self.premier_tour = bool(premier_tour)
        self.docker = docker
        self.nextcloud = nextcloud
        self.reglages = reglages
        self.travaux = travaux
        self.disques = disques
        self.chemins = chemins
        self.journal = journal          # journal(texte) : mots fixes et nombres seulement
        self._base = base
        self._historique = historique
        self._horloge = horloge

    def immich_sql(self, requete, *valeurs, **nommees):
        """Requête en lecture dans la base d'Immich ; valeurs par psql -v ; rend des listes de textes.

        :'v1', :'v2'… pour les valeurs dans l'ordre, :'nom' pour nom=valeur. Écriture refusée.
        """
        return self._base.lire(requete, *valeurs, **nommees)

    def immich_cle(self, id_compte, permissions, nom='gestion'):
        """« with ctx.immich_cle(id, ['asset.upload'], 'import') as cle: » ; retirée à la sortie."""
        return self._base.cle(id_compte, permissions, nom)

    def immich_fermer_sessions(self, id_compte):
        """Déconnecte tous les appareils d'un compte d'Immich, sauf la session de « Gérer ma HAKO »."""
        garder = self.immich.empreinte if self.immich is not None else '0' * 64
        return self._base.fermer_sessions(id_compte, garder)

    def historique(self, mot, **nombres):
        """Ligne de « Ce qui s'est passé » : mot fixe et nombres, sans prénom ni nom de fichier."""
        self._historique.ajouter(mot, **nombres)

    def maintenant(self):
        return self._horloge()
