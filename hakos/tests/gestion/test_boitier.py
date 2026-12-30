"""Module « boitier » de « Gérer ma HAKO » : ce qui s'est passé, test du branchement, rapport, éteindre.

Toutes les sorties de commandes ci-dessous sont RECONSTITUÉES, non relevées sur la box :
  - avahi-resolve « hako.local\\t192.168.1.20 » : d'après avahi-utils/avahi-resolve.c (printf
    "%s\\t%s\\n", dépôt avahi, commit 908e491) ;
  - busctl « s "hako" » : d'après noms.py (lire_nom_avahi) et la page de manuel de busctl ;
  - timedatectl « NTPSynchronized=yes » : d'après la page de manuel de timedatectl (show) ;
  - systemctl list-units --plain --no-legend : d'après la page de manuel de systemctl ;
  - journalctl -o json : clés MESSAGE, _SYSTEMD_UNIT, __REALTIME_TIMESTAMP (systemd.journal-fields) ;
    les messages sont ceux que le code de HakOS écrit, plus des lignes qui ne doivent pas passer ;
  - réponses d'Immich (/api/server/ping) et de Nextcloud (status.php) : d'après leur documentation ;
  - /sys/class/net/eth0/carrier et speed : d'après Documentation/ABI/testing/sysfs-class-net.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from commun import DockerEssai, HorlogeMur

import boitier
import gestion
import sante
from contexte import ESPACE, Chemins, Contexte, Refus
from reglages import Historique, Reglages
from travaux import Travaux

ADRESSE = '192.168.1.20'
NOM_AVAHI = 's "hako"\n'
STATUT_NEXTCLOUD = (
    b'{"installed":true,"maintenance":false,"needsDbUpgrade":false,"version":"35.0.4.1",'
    b'"versionstring":"35.0.4","edition":"","productname":"Nextcloud","extendedSupport":false}'
)
SERVICES = (
    '\n'.join(
        [
            'hakos-etat.service          loaded active   exited  HakOS : état de la box',
            'hakos-etat.timer            loaded active   waiting HakOS : état de la box, chaque minute',
            'hakos-gestion.service       loaded active   running HakOS : Gérer ma HAKO',
            '● hakos-noms.service        loaded failed   failed  HakOS : noms des applications',
            'docker.service              loaded active   running Docker Application Container Engine',
            'des mots qui ne sont pas une unité',
        ]
    )
    + '\n'
)
VERSIONS = (
    'HAKOS_VERSION=2026.12.1\nIMMICH_VERSION=v4.0.1\nNEXTCLOUD_IMAGE=nextcloud:35.0.4-apache\n'
    'NGINX_IMAGE=nginx:1.31.11-alpine\n'
)
ETAT = {
    'version': '2026.12.1',
    'applications': {'photos': 'ok', 'fichiers': 'panne'},
    'allumee_depuis': 90061,
}

# Messages du journal : (unité, message, gardé ?).
MESSAGES = [
    ('hakos-gestion.service', 'travail fini : copie (fichiers 1204, octets 52000000)', True),
    ('hakos-gestion.service', 'action faite : personnes/ajouter', True),
    ('hakos-gestion.service', 'choix : copie.nuit = oui', True),
    ('hakos-gestion.service', 'santé du disque : lecture impossible (code 127)', True),
    ('hakos-gestion.service', 'module personnes : cartes en panne (KeyError)', True),
    ('hakos-gestion.service', 'attention : reglages.json illisible, mis de côté et remplacé', True),
    ('hakos-gestion.service', 'Traceback (most recent call last):', True),
    ('hakos-gestion.service', '  File "/opt/box/gestion/gestion.py", line 306, in _appeler', True),
    (
        'hakos-noms.service',
        'hako-photos.local : avahi-publish arrêté (code 1) ; nouvel essai dans 30 s',
        True,
    ),
    ('hakos-gestion.service', 'RuntimeError: Léa : /opt/box/immich/library/lea/IMG_0001.jpg', False),
    ('hakos-noms.service', 'Rien à annoncer : nom avahi hako, adresse IPv4 192.168.1.20', False),
    ('hakos-assistant.service', 'compte créé pour lea@hako.local', False),
    ('hakos-gestion.service', 'personne ajoutée : Mathis', False),
    ('hakos-gestion.service', 'dossier vacances copié', False),
    ('hakos-noms.service', 'adresse fe80::1 vue', False),
]


def journal_json(messages=MESSAGES):
    lignes = []
    for rang, (unite, message, _) in enumerate(messages):
        lignes.append(
            json.dumps(
                {
                    '__CURSOR': f's=1;i={rang}',
                    '__REALTIME_TIMESTAMP': str(1_798_462_800_000_000 + rang * 1_000_000),
                    '_SYSTEMD_UNIT': unite,
                    'PRIORITY': '6',
                    'MESSAGE': message,
                }
            )
        )
    # Un message en octets (journalctl le donne en liste de nombres quand il n'est pas en UTF-8).
    lignes.append(
        json.dumps(
            {
                '__REALTIME_TIMESTAMP': '1798462900000000',
                '_SYSTEMD_UNIT': 'hakos-etat.service',
                'MESSAGE': list('photos : ok'.encode()),
            }
        )
    )
    lignes.append('ceci n’est pas du JSON')
    return '\n'.join(lignes) + '\n'


class Executeur:
    """executer(arguments, delai) : réponses préparées par commande, appels notés."""

    def __init__(self, sorties=None):
        self.sorties = dict(sorties or {})
        self.appels = []

    def __call__(self, arguments, delai):
        self.appels.append((tuple(arguments), delai))
        code, sortie = self.sorties.get(tuple(arguments), (127, ''))
        return subprocess.CompletedProcess(list(arguments), code, sortie, '')

    def commandes(self):
        return [appel[0] for appel in self.appels]


class Reseau:
    """demander(adresse, hote, chemin, delai) : réponses préparées par (adresse, hôte, chemin)."""

    def __init__(self):
        self.reponses = {
            (ADRESSE, ADRESSE, '/api/etat'): (200, b'{}'),
            (ADRESSE, 'hako.local', '/api/etat'): (200, b'{}'),
            (ADRESSE, 'hako-photos.local', '/api/server/ping'): (200, b'{"res":"pong"}'),
            (ADRESSE, 'hako-fichiers.local', '/status.php'): (200, STATUT_NEXTCLOUD),
        }
        self.demandes = []

    def __call__(self, adresse, hote, chemin, delai):
        self.demandes.append((adresse, hote, chemin, delai))
        return self.reponses.get((adresse, hote, chemin), (None, b''))


class HorlogeListe:
    """time.monotonic des essais : rend les valeurs données, puis la dernière."""

    def __init__(self, valeurs):
        self.valeurs = list(valeurs)

    def __call__(self):
        return self.valeurs.pop(0) if len(self.valeurs) > 1 else self.valeurs[0]


class SanteEssai:
    def __init__(self):
        self.delais = []

    def pour_rapport(self, ctx, delai=None):
        self.delais.append(delai)
        return ['Santé du disque : en bonne santé (lu le 2026-12-28T13:00:00+01:00)']


def sorties_reseau():
    sorties = {boitier.COMMANDE_NOM: (0, NOM_AVAHI), boitier.COMMANDE_HEURE: (0, 'NTPSynchronized=yes\n')}
    for nom in ('hako.local', 'hako-photos.local', 'hako-fichiers.local'):
        sorties[('avahi-resolve', '-4', '-n', nom)] = (0, f'{nom}\t{ADRESSE}\n')
    return sorties


class Fonctions(unittest.TestCase):
    def test_phrase_de_l_historique(self):
        maintenant = HorlogeMur()()
        self.assertEqual(
            boitier.phrase_historique(
                {
                    'date': '2026-12-27T03:04:00+01:00',
                    'mot': 'copie de secours finie',
                    'nombres': {'fichiers': 1204},
                },
                maintenant,
            ),
            (f'Hier à 3{ESPACE}h{ESPACE}04', f'Copie de secours finie, 1{ESPACE}204 fichiers.'),
        )
        self.assertEqual(
            boitier.phrase_historique(
                {'date': '2026-12-28T09:00:00+01:00', 'mot': 'personne ajoutée', 'nombres': {}}, maintenant
            )[1],
            'Personne ajoutée.',
        )
        self.assertEqual(
            boitier.phrase_historique(
                {
                    'date': '2026-12-28T09:00:00+01:00',
                    'mot': 'disque de la HAKO : il s’use',
                    'nombres': {'usure': 82, 'photos': 1, 'faux': True},
                },
                maintenant,
            )[1],
            f'Disque de la HAKO : il s’use, 82{ESPACE}% d’usure, 1 photo.',
        )
        # Singulier, pluriel et accents des nombres que donnent les autres modules.
        self.assertEqual(
            boitier.phrase_historique(
                {
                    'date': '2026-12-28T09:00:00+01:00',
                    'mot': 'photos rangées depuis un disque',
                    'nombres': {'photos': 12, 'deja_la': 3, 'erreurs': 1, 'ecarts': 2},
                },
                maintenant,
            )[1],
            'Photos rangées depuis un disque, 12 photos, 3 déjà là, 1 erreur, 2 écarts.',
        )
        # Relu du journal, les nombres sont rangés par ordre alphabétique : le principal revient en tête,
        # et « 0 déjà là » ne dit rien.
        self.assertEqual(
            boitier.phrase_historique(
                {
                    'date': '2026-12-28T09:00:00+01:00',
                    'mot': 'fichiers recopiés depuis un disque',
                    'nombres': {'deja_la': 0, 'fichiers': 3, 'octets': 22},
                },
                maintenant,
            )[1],
            'Fichiers recopiés depuis un disque, 3 fichiers, 22 octets.',
        )
        self.assertEqual(
            boitier.phrase_historique(
                {'date': '2026-12-28T09:00:00+01:00', 'mot': 'test du branchement',
                 'nombres': {'a_regarder': 0, 'points': 10}},
                maintenant,
            )[1],
            'Test du branchement, 10 points, 0 à regarder.',
        )
        self.assertIsNone(boitier.phrase_historique({'date': 'hier', 'mot': 'x'}, maintenant))
        self.assertIsNone(
            boitier.phrase_historique({'date': '2026-12-28T09:00:00+01:00', 'mot': ' '}, maintenant)
        )
        self.assertIsNone(boitier.phrase_historique('ligne', maintenant))

    def test_resolution_d_un_nom(self):
        self.assertEqual(boitier.lire_resolution(f'hako.local\t{ADRESSE}\n', 'hako.local'), ADRESSE)
        self.assertIsNone(boitier.lire_resolution(f'hako-2.local\t{ADRESSE}\n', 'hako.local'))
        self.assertIsNone(boitier.lire_resolution('hako.local\tfe80::1\n', 'hako.local'))
        self.assertIsNone(boitier.lire_resolution('', 'hako.local'))
        self.assertIsNone(boitier.lire_resolution(None, 'hako.local'))

    def test_heure(self):
        self.assertTrue(boitier.lire_heure('NTPSynchronized=yes\n'))
        self.assertFalse(boitier.lire_heure('NTPSynchronized=no\n'))
        self.assertIsNone(boitier.lire_heure(''))
        self.assertIsNone(boitier.lire_heure(None))

    def test_filtre_des_journaux(self):
        for _, message, garde in MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(boitier.filtrer_message(message) is not None, garde)
        # « module/action » n'est sûr que dans les messages du socle : ailleurs, un nom de dossier.
        self.assertIsNotNone(boitier.filtrer_message('choix : copie.nuit = oui'))
        for message in ('erreur : photos/lea-anniversaire', 'copie.lea', 'fichiers/mathis illisible'):
            with self.subTest(message=message):
                self.assertIsNone(boitier.filtrer_message(message))
        # Les lignes d'historique écrites par les modules (mots fixes) passent toutes le filtre.
        for mot in (
            'album de la famille partagé',
            'cadre photo fait',
            'copie de secours vérifiée',
            'disque de secours ajouté',
            'disque de secours retiré',
            'dépôt des invités ouvert',
            'personne mise dans l’album de la famille',
            'photos et fichiers remis',
            'redémarrage : systemctl a échoué (code 1)',
        ):
            with self.subTest(mot=mot):
                self.assertIsNotNone(boitier.filtrer_message(mot))
        self.assertIsNone(boitier.filtrer_message('x' * 400))
        self.assertIsNone(boitier.filtrer_message('travail fini\x1b[31m'))
        self.assertIsNone(boitier.filtrer_message(None))

    def test_lecture_du_journal(self):
        gardees, retirees = boitier.lire_journal(journal_json(), HorlogeMur()().tzinfo)
        attendues = sum(1 for message in MESSAGES if message[2]) + 1
        self.assertEqual((len(gardees), retirees), (attendues, len(MESSAGES) - attendues + 2))
        self.assertTrue(gardees[0].startswith('2026-12-28T'))
        self.assertIn(
            'hakos-gestion.service : travail fini : copie (fichiers 1204, octets 52000000)', gardees[0]
        )
        self.assertTrue(gardees[-1].endswith('hakos-etat.service : photos : ok'))

    def test_services(self):
        self.assertEqual(
            boitier.lire_services(SERVICES),
            [
                'hakos-etat.service : active (exited)',
                'hakos-etat.timer : active (waiting)',
                'hakos-gestion.service : active (running)',
                'hakos-noms.service : failed (failed)',
                'docker.service : active (running)',
            ],
        )
        self.assertEqual(boitier.lire_services(None), [])

    def test_cable(self):
        self.assertIsNone(boitier.point_cable(None))
        self.assertEqual(boitier.point_cable((True, 1000))['niveau'], 'ok')
        self.assertEqual(boitier.point_cable((True, 100))['niveau'], 'attention')
        self.assertEqual(boitier.point_cable((False, None))['niveau'], 'probleme')


class LeModule(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        self.horloge = HorlogeMur()
        self.lignes = []
        chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        chemins.gestion.mkdir(parents=True)
        chemins.boite.mkdir(parents=True)
        (chemins.boite / 'versions.env').write_text(VERSIONS)
        self.travaux_en_attente = []
        self.travaux = Travaux(
            chemins.gestion / 'travaux.json',
            self.horloge,
            self.lignes.append,
            demarrer_fil=self._demarrer_travail,
        )
        self.lancer_travaux = True
        self.historique = Historique(chemins.gestion / 'journal.json', self.horloge)
        self.ctx = Contexte(
            base=None,
            docker=DockerEssai(),
            nextcloud=None,
            reglages=Reglages(chemins.gestion / 'reglages.json'),
            historique=self.historique,
            travaux=self.travaux,
            disques=None,
            chemins=chemins,
            horloge=self.horloge,
            journal=self.lignes.append,
        )
        self.sysfs = racine / 'sys'
        eth0 = self.sysfs / 'class' / 'net' / 'eth0'
        eth0.mkdir(parents=True)
        (eth0 / 'carrier').write_text('1\n')
        (eth0 / 'speed').write_text('1000\n')
        (self.sysfs / 'class' / 'net' / 'lo').mkdir()
        (self.sysfs / 'class' / 'net' / 'docker0').mkdir()
        self.fichier_etat = racine / 'etat.json'
        self.fichier_etat.write_text(json.dumps(ETAT))
        self.executer = Executeur(sorties_reseau())
        self.reseau = Reseau()
        self.fils = []
        self.attentes = []
        self.adresse = ADRESSE
        self.module = boitier.Boitier(
            executer=self.executer,
            demander=self.reseau,
            adresse=lambda: self.adresse,
            sysfs=self.sysfs,
            fichier_etat=self.fichier_etat,
            module_sante=SanteEssai(),
            demarrer_fil=self.fils.append,
            attendre=self.attentes.append,
            horloge=HorlogeListe([0.0]),
        )

    def _demarrer_travail(self, cible):
        if self.lancer_travaux:
            cible()
        else:
            self.travaux_en_attente.append(cible)

    def tearDown(self):
        self.dossier.cleanup()

    def carte(self, ident):
        return next(c for c in self.module.cartes(self.ctx) if c['id'] == ident)

    def test_cartes_de_la_rubrique(self):
        cartes = self.module.cartes(self.ctx)
        self.assertEqual(
            [(c['id'], c['rubrique'], c['ordre']) for c in cartes],
            [
                ('boitier-historique', 'hako', 30),
                ('boitier-test', 'hako', 40),
                ('boitier-rapport', 'hako', 50),
                ('boitier-arret', 'hako', 60),
            ],
        )
        json.dumps(cartes)
        gestion.verifier_modules([boitier, sante])
        self.assertIn('ni prénom', self.carte('boitier-rapport')['texte'])
        # Éteindre et redémarrer partent après le compte à rebours de la page ; le rapport, tout de suite.
        self.assertEqual([a.get('annulable') for a in self.carte('boitier-arret')['actions']],
                         ['Extinction de la HAKO', 'Redémarrage de la HAKO'])
        self.assertNotIn('annulable', self.carte('boitier-rapport')['actions'][0])

    def test_ce_qui_s_est_passe(self):
        self.assertEqual(self.carte('boitier-historique')['lignes'], [])
        self.horloge.avancer(-11 * 3600 + 3 * 60 + 55 - 24 * 3600)  # hier à 3 h 04
        self.ctx.historique('copie de secours finie', fichiers=1204)
        self.horloge.avancer(24 * 3600)
        for rang in range(25):
            self.ctx.historique('réglage changé', fois=rang)
        lignes = self.carte('boitier-historique')['lignes']
        self.assertEqual(len(lignes), 20)
        self.assertEqual(lignes[0]['valeur'], 'Réglage changé, 24 fois.')
        self.historique = None
        # La plus ancienne n'est plus dans les 20 dernières ; une seule ligne la montre.
        autre = Historique(self.ctx.chemins.gestion / 'journal.json', self.horloge)
        self.assertEqual(
            boitier.phrase_historique(autre.dernieres(100)[-1], self.horloge()),
            (f'Hier à 3{ESPACE}h{ESPACE}04', f'Copie de secours finie, 1{ESPACE}204 fichiers.'),
        )

    def test_les_repetitions_tiennent_sur_une_ligne(self):
        self.ctx.historique('copie de secours finie', fichiers=1204)
        for _ in range(30):
            self.ctx.historique('rapport pour l’assistance préparé')
        self.ctx.historique('personne ajoutée', personnes=2)
        self.ctx.historique('personne ajoutée', personnes=3)
        valeurs = [ligne['valeur'] for ligne in self.carte('boitier-historique')['lignes']]
        # Mêmes mots mais pas les mêmes nombres : deux lignes. La copie, avant les 30 rapports, reste vue.
        self.assertEqual(valeurs, ['Personne ajoutée, 3 personnes.', 'Personne ajoutée, 2 personnes.',
                                   f'Rapport pour l’assistance préparé, 30{ESPACE}fois de suite.',
                                   f'Copie de secours finie, 1{ESPACE}204 fichiers.'])

    def test_branchement_tout_bon(self):
        reponse = self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        self.assertEqual(reponse, {'message': 'Le test commence. Il dure moins d’une minute.'})
        dernier = self.travaux.dernier('test')
        self.assertEqual(
            (dernier['resultat'], dernier['phrase'], dernier['nombres']),
            ('fini', f'Test fini{ESPACE}: tout est bon.', {'points': 10, 'a_regarder': 0}),
        )
        carte = self.carte('boitier-test')
        self.assertEqual(
            carte['etat'],
            {
                'niveau': 'ok',
                'phrase': f'Tout est bon. Dernier test{ESPACE}: aujourd’hui à 14{ESPACE}h{ESPACE}00.',
            },
        )
        self.assertEqual(
            [ligne['libelle'] for ligne in carte['lignes']],
            [
                'Câble réseau',
                'Adresse de la HAKO sur le réseau de la maison',
                'Nom hako.local',
                'Nom hako-photos.local',
                'Nom hako-fichiers.local',
                'La HAKO se joint par son adresse',
                'La HAKO se joint par son nom',
                'Mes photos',
                'Mes fichiers',
                'Heure de la HAKO',
            ],
        )
        self.assertEqual(carte['lignes'][0]['valeur'], f'bon (1{ESPACE}000 Mbit/s)')
        self.assertNotIn(ADRESSE, json.dumps(carte))
        self.assertTrue(all(delai == boitier.DELAI_HTTP for *_, delai in self.reseau.demandes))
        self.assertEqual(self.historique.dernieres(1)[0]['nombres'], {'points': 10, 'a_regarder': 0})

    def test_nom_trouve_sur_un_reseau_de_docker(self):
        # avahi peut rendre l'adresse d'un réseau interne de Docker : c'est toujours la box elle-même.
        self.executer.sorties[('avahi-resolve', '-4', '-n', 'hako.local')] = (0, 'hako.local\t172.22.0.1\n')
        self.executer.sorties[boitier.COMMANDE_ADRESSES] = (0, json.dumps([
            {'ifname': 'eth0', 'addr_info': [{'family': 'inet', 'local': ADRESSE}]},
            {'ifname': 'br-c2ff45f4d05f', 'addr_info': [{'family': 'inet', 'local': '172.22.0.1'}]}]))
        self.reseau.reponses[('172.22.0.1', 'hako.local', '/api/etat')] = (200, b'{}')
        self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in self.carte('boitier-test')['lignes']}
        self.assertEqual(lignes['Nom hako.local'], 'trouvé')
        # Un autre appareil qui porte le nom : toujours signalé.
        self.executer.sorties[('avahi-resolve', '-4', '-n', 'hako.local')] = (0, 'hako.local\t192.168.1.77\n')
        self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in self.carte('boitier-test')['lignes']}
        self.assertIn('pas à l’adresse de cette HAKO', lignes['Nom hako.local'])

    def test_lecture_des_adresses(self):
        self.assertEqual(boitier.lire_adresses('pas du json'), set())
        sans_ipv4 = '[{"addr_info": [{"family": "inet6", "local": "::1"}]}]'
        self.assertEqual(boitier.lire_adresses(sans_ipv4), set())
        self.assertEqual(boitier.lire_adresses('[{"addr_info": [{"family": "inet", "local": "10.0.0.2"}]}]'),
                         {'10.0.0.2'})

    def test_branchement_avec_des_points_a_regarder(self):
        (self.sysfs / 'class' / 'net' / 'eth0' / 'speed').write_text('100\n')
        self.executer.sorties[('avahi-resolve', '-4', '-n', 'hako-photos.local')] = (1, '')
        self.executer.sorties[('avahi-resolve', '-4', '-n', 'hako-fichiers.local')] = (
            0,
            'hako-fichiers.local\t192.168.1.31\n',
        )
        self.executer.sorties[boitier.COMMANDE_HEURE] = (0, 'NTPSynchronized=no\n')
        self.reseau.reponses[(ADRESSE, 'hako-fichiers.local', '/status.php')] = (
            200,
            STATUT_NEXTCLOUD.replace(b'"maintenance":false', b'"maintenance":true'),
        )
        self.reseau.reponses[('192.168.1.31', 'hako-fichiers.local', '/status.php')] = (503, b'')
        self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        carte = self.carte('boitier-test')
        points = self.module._test['points']
        niveaux = {ligne['libelle']: p['niveau'] for ligne, p in zip(carte['lignes'], points, strict=True)}
        self.assertEqual(
            {nom: niveau for nom, niveau in niveaux.items() if niveau != 'ok'},
            {
                'Câble réseau': 'attention',
                'Nom hako-photos.local': 'probleme',
                'Nom hako-fichiers.local': 'attention',
                'Mes fichiers': 'probleme',
                'Heure de la HAKO': 'attention',
            },
        )
        self.assertEqual(carte['etat']['niveau'], 'probleme')
        self.assertTrue(carte['etat']['phrase'].startswith('5 points à regarder.'))
        # Mes photos : le nom manque, la HAKO essaie par son adresse.
        self.assertIn(
            (ADRESSE, 'hako-photos.local', '/api/server/ping', boitier.DELAI_HTTP), self.reseau.demandes
        )

    def test_branchement_sans_adresse_ni_avahi(self):
        self.adresse = None
        self.executer.sorties.clear()
        self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        points = self.module._test['points']
        self.assertEqual(
            [p['niveau'] for p in points],
            [
                'ok',
                'probleme',
                'probleme',
                'probleme',
                'probleme',
                'probleme',
                'probleme',
                'probleme',
                'attention',
            ],
        )
        self.assertEqual(self.reseau.demandes, [])

    def test_branchement_refuse_pendant_un_autre_travail(self):
        self.lancer_travaux = False
        self.travaux.lancer('copie', 'Copie de secours', lambda avancement, arret: {})
        with self.assertRaises(Refus) as refus:
            self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        self.assertEqual((refus.exception.statut, refus.exception.code), (409, 'occupe'))

    def test_eteindre(self):
        reponse = self.module.agir(self.ctx, 'boitier-arret', 'eteindre', None, {})
        self.assertEqual(reponse['message'], boitier.MESSAGES_ARRET['eteindre'])
        self.assertEqual(self.executer.appels, [])  # rien avant la réponse
        self.assertEqual(
            self.module.agir(self.ctx, 'boitier-arret', 'redemarrer', None, {})['message'],
            boitier.MESSAGES_ARRET['eteindre'],
        )  # déjà demandé : rien de plus
        self.assertEqual(len(self.fils), 1)
        self.executer.sorties[('systemctl', 'poweroff')] = (0, '')
        self.fils.pop()()
        self.assertEqual(self.attentes, [2])
        self.assertEqual(self.executer.commandes(), [('systemctl', 'poweroff')])
        self.assertEqual(
            [ligne['mot'] for ligne in self.historique.dernieres(5)], ['HAKO éteinte depuis la page']
        )
        self.assertIn('arrêt demandé depuis la page', self.lignes)

    def test_redemarrer_qui_echoue_peut_etre_redemande(self):
        self.module.agir(self.ctx, 'boitier-arret', 'redemarrer', None, {})
        self.fils.pop()()
        self.assertEqual(self.executer.commandes(), [('systemctl', 'reboot')])
        self.assertIn('redémarrage : systemctl a échoué (code 127)', self.lignes)
        self.module.agir(self.ctx, 'boitier-arret', 'redemarrer', None, {})
        self.assertEqual(len(self.fils), 1)

    def test_eteindre_refuse_pendant_un_travail(self):
        self.lancer_travaux = False
        self.travaux.lancer('copie', 'Copie de secours', lambda avancement, arret: {})
        self.assertIn('arrêtez-le', self.carte('boitier-arret')['texte'])
        with self.assertRaises(Refus) as refus:
            self.module.agir(self.ctx, 'boitier-arret', 'eteindre', None, {})
        self.assertEqual((refus.exception.statut, refus.exception.code), (409, 'occupe'))
        self.assertIn('copie de secours', refus.exception.message)
        self.assertEqual(self.fils, [])

    def test_rapport(self):
        self.executer.sorties[boitier.COMMANDE_SERVICES] = (0, SERVICES)
        self.executer.sorties[boitier.COMMANDE_JOURNAL] = (0, journal_json())
        self.module.agir(self.ctx, 'boitier-test', 'tester', None, {})
        self.ctx.historique('personne ajoutée')
        reponse = self.module.agir(self.ctx, 'boitier-rapport', 'preparer', None, {})
        resultat, ecarts = gestion.reponse_action(reponse)
        self.assertEqual(ecarts, [])
        self.assertEqual(resultat['telecharger']['nom'], 'rapport-hako-2026-12-28.txt')
        texte = resultat['telecharger']['texte']
        for attendu in (
            'HakOS : 2026.12.1',
            'Photos (Immich) : v4.0.1',
            'Fichiers (Nextcloud) : 35.0.4\n',
            'Application des photos : ok',
            'Application des fichiers : panne',
            'Allumée depuis : 25 heures',
            'Place libre : ',
            'Santé du disque : en bonne santé',
            'hakos-noms.service : failed (failed)',
            'Dernier : test, fini',
            'Nom hako-photos.local : ok',
            'personne ajoutée',
            'travail fini : copie (fichiers 1204, octets 52000000)',
            f'{sum(1 for m in MESSAGES if not m[2]) + 1} ligne(s) retirée(s)',
        ):
            self.assertIn(attendu, texte)
        for interdit in (
            'Léa',
            'lea',
            'Mathis',
            'vacances',
            'IMG_',
            ADRESSE,
            '192.168',
            'fe80',
            'Docker Application',
        ):
            self.assertNotIn(interdit, texte)
        self.assertEqual(self.historique.dernieres(1)[0]['mot'], 'rapport pour l’assistance préparé')

    def test_rapport_quand_le_temps_manque(self):
        self.executer.sorties[boitier.COMMANDE_SERVICES] = (0, SERVICES)
        self.executer.sorties[boitier.COMMANDE_JOURNAL] = (0, journal_json())
        self.module._horloge = HorlogeListe([0.0, 0.0, 0.1, 1.95])
        texte = self.module.rapport(self.ctx)
        self.assertEqual(
            [appel for appel in self.executer.appels if appel[0] == boitier.COMMANDE_SERVICES],
            [(boitier.COMMANDE_SERVICES, 1.9)],
        )
        self.assertNotIn(boitier.COMMANDE_JOURNAL, self.executer.commandes())
        self.assertIn('pas lus (temps dépassé).', texte)
        self.assertEqual(self.module._sante.delais, [0.5])

    def test_rapport_sans_rien_a_lire(self):
        self.fichier_etat.unlink()
        (self.ctx.chemins.boite / 'versions.env').unlink()
        texte = self.module.rapport(self.ctx)
        self.assertIn('HakOS : ?', texte)
        self.assertIn('État de la page d’accueil : pas lu.', texte)
        self.assertIn('aucun depuis le démarrage.', texte)
        self.assertLessEqual(len(texte.encode()), 200 * 1024)

    def test_action_inconnue(self):
        with self.assertRaises(Refus):
            self.module.agir(self.ctx, 'boitier-rapport', 'eteindre', None, {})


if __name__ == '__main__':
    unittest.main()
