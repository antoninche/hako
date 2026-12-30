"""Module « copie » de « Gérer ma HAKO » : copie de secours, copie de nuit, remise depuis le disque.

Aucun faux objet de bibliothèque. Le disque est un dossier provisoire (DisquesCopie : mêmes noms que
disques.Disques ; « monter » note le dossier comme ouvert, copie.est_monte le lit) ; le moteur de copie,
Reglages, Travaux et Historique sont les vrais. docker : DockerCopie, qui répond à psql comme
contexte.BaseImmich l'attend (lignes au format « -A -t -0 -F <US> », reconstituées, non relevées : colonnes
de la table « user » d'après api-immich.md partie 11) et dont la commande est un petit programme écrit
dans le dossier provisoire, qui imprime une fausse base (pg_dump n'est pas lancé). occ : NextcloudCopie
(sortie de user:list reconstituée d'après comptes.Nextcloud.creer, non relevée ; celle de « status
--output=json » reconstituée, non relevée). L'envoi des photos (envoi_photos, écrit par une autre pièce)
est remplacé par EnvoiEssai, donné par copie.ENVOI.
"""

import errno
import gzip
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from commun import ID_RESPONSABLE, HorlogeMur

import copie
import disques
import moteur_copie
from contexte import SEPARATEUR, BaseImmich, Chemins, Contexte, Echec, Refus
from installation import EchecCreation
from moteur_copie import ErreurCopie
from reglages import Historique, Reglages
from travaux import PHRASE_RATE, Interruption, Travaux

ID_TOM = '1f2e3d4c-5b6a-4978-8695-a4b3c2d1e0f9'
ID_ZOE = '2a3b4c5d-6e7f-4081-9293-a4b5c6d7e8f9'
PRENOMS = ('Léa', 'Tom', 'Zoé', 'lea', 'tom', 'zoe', 'Chez mamie')


def ligne(*colonnes):
    return SEPARATEUR.join(colonnes) + '\0'


# Comptes d'Immich tels que les rend SQL_COMPTES (reconstitués, non relevés) : Zoé est retirée.
COMPTES = (ligne(ID_RESPONSABLE, 'lea@hako.local', 'Léa', 'lea', '0', '1766900000')
           + ligne(ID_TOM, 'tom@hako.local', 'Tom', 'tom', '0', '1766900100')
           + ligne(ID_ZOE, 'zoe@hako.local', 'Zoé', 'zoe', '1', '1766900200'))
COMPTES_FICHIERS = {'lea@hako.local': 'Léa', 'tom@hako.local': 'Tom', 'zoe@hako.local': 'Zoé'}

PROGRAMME_DOCKER = """#!/bin/sh
# Remplace docker pour les essais : « exec -i <conteneur> sh -c <script> » imprime une fausse base.
if [ -f "$0.panne-$3" ]; then exit 3; fi
printf -- '-- base %s\\n' "$3"
"""


class DockerCopie:
    """ctx.docker : conteneurs des deux bases, psql qui rend les comptes, commande pour pg_dump."""

    def __init__(self, dossier):
        self.commande = str(dossier / 'docker-essai')
        Path(self.commande).write_text(PROGRAMME_DOCKER)
        os.chmod(self.commande, 0o755)
        self.sortie = COMPTES
        self.code = 0
        self.requetes = []

    def conteneur(self, projet, service):
        return {('hakos-immich', 'database'): 'base-immich', ('hakos-nextcloud', 'db'): 'base-nextcloud'}[
            (projet, service)]

    def lancer(self, *arguments, env=None, entree=None, delai=180):
        self.requetes.append(entree or '')
        sortie = self.sortie if '"storageLabel"' in (entree or '') else ''
        return subprocess.CompletedProcess(arguments, self.code, sortie, '')

    def panne(self, conteneur):
        Path(f'{self.commande}.panne-{conteneur}').write_text('')


class NextcloudCopie:
    """ctx.nextcloud : occ, qui note ses arguments ; pannes : commande (premier argument) → refus."""

    def __init__(self):
        self.appels = []
        self.pannes = set()
        self.maintenance = False

    def occ(self, *arguments, mot=None, quoi='occ'):
        self.appels.append(arguments)
        if arguments[0] in self.pannes:
            raise EchecCreation(f'Nextcloud : {quoi} a échoué (code 1)')
        if arguments[0] == 'user:list':
            return json.dumps(COMPTES_FICHIERS)
        if arguments[0] == 'status':
            return json.dumps({'installed': True, 'maintenance': self.maintenance})
        return ''


class DisquesCopie:
    """ctx.disques : un dossier par disque ; ouverts = points « montés » (copie.est_monte les lit)."""

    def __init__(self, racine):
        self.racine = racine
        self.branches = []
        self.ouverts = set()
        self.montages = []          # (clé, écriture)
        self.fermes = []
        self.ejectes = []
        self.prepares = []
        self.controles = []
        self.refuser_montage = False
        self.panne_fermeture = False    # demonter() échoue : le disque reste ouvert
        self.illisible = False          # montages illisibles : liste() rend [], liste_sure() None

    def liste(self):
        return [] if self.illisible else list(self.branches)

    def liste_sure(self):
        return None if self.illisible else list(self.branches)

    def point(self, disque):
        return self.racine / disques.nettoyer_cle(disque.cle)

    def monte(self, chemin):
        return str(chemin) in self.ouverts

    def monter(self, disque, ecriture=False):
        point = self.point(disque)
        point.mkdir(parents=True, exist_ok=True)
        self.montages.append((disque.cle, ecriture))
        if not self.refuser_montage:
            self.ouverts.add(str(point))
        return point

    def demonter(self, disque):
        if self.panne_fermeture:
            raise disques.ErreurDisque(disques.FERMETURE, 'essai')
        self.ouverts.discard(str(self.point(disque)))
        self.fermes.append(disque.cle)

    def ejecter(self, disque):
        self.demonter(disque)
        self.ejectes.append(disque.cle)
        return disques.EJECTE

    def reparer(self, disque):
        self.controles.append(disque.cle)
        return 'propre'

    def preparer(self, disque, etiquette='HAKO'):
        self.prepares.append(disque.cle)
        point = self.point(disque)
        shutil.rmtree(point, ignore_errors=True)
        point.mkdir(parents=True)
        nouveau = un_disque(disque.nom, disque.cle, 'exfat')
        self.branches = [nouveau if d.cle == disque.cle else d for d in self.branches]
        return nouveau


def un_disque(nom='sda', cle='usb-0781-5583-4C5310', systeme='exfat', taille=1_000_204_886_016):
    partition = disques.Partition(f'{nom}1', systeme, 'Mon disque', '1234-ABCD', taille - 1_048_576, '',
                                  '8:1')
    return disques.Disque(nom, cle, 'SanDisk Extreme', taille, [partition], partition)


class EnvoiEssai:
    """À la place d'envoi_photos : liste les fichiers sans suivre de lien, note chaque envoi."""

    def __init__(self):
        self.envois = []

    def lister_medias(self, racine, arret=None):
        trouves = []
        for dossier, _, fichiers in os.walk(racine, followlinks=False):
            trouves += [Path(dossier) / f for f in fichiers if not (Path(dossier) / f).is_symlink()]
        return sorted(trouves)

    def envoyer(self, ctx, id_compte, fichiers, avancement, arret, nom='import', album=None, tient=None):
        self.envois.append((id_compte, [f.name for f in fichiers], nom))
        return {'envoyees': len(fichiers) - 1, 'deja_la': 1, 'refusees': 0, 'illisibles': 0}


class Copie(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        self.chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'points')
        self.chemins.gestion.mkdir(parents=True)
        self.horloge = HorlogeMur()
        self.lignes = []
        self.docker = DockerCopie(racine)
        self.nextcloud = NextcloudCopie()
        self.disques = DisquesCopie(racine / 'points')
        self.reglages = Reglages(self.chemins.gestion / 'reglages.json')
        self.historique = Historique(self.chemins.gestion / 'journal.json', self.horloge)
        self.travaux = Travaux(self.chemins.gestion / 'travaux.json', self.horloge, self.lignes.append,
                               demarrer_fil=lambda cible: cible())
        self.envoi = EnvoiEssai()
        copie.est_monte = self.disques.monte
        copie.ENVOI = self.envoi
        copie._REGARDS.clear()
        copie._SAUTES.clear()
        copie._MONTRES.clear()
        self.ecrire(self.chemins.immich / 'library/library/lea/2026/2026-12-28/IMG_0001.jpg', b'photo de lea')
        self.ecrire(self.chemins.immich / 'library/library/tom/2026/2026-12-25/IMG_0002.jpg', b'photo de tom')
        self.ecrire(self.chemins.immich / 'library/library/zoe/2026/2026-12-01/IMG_0003.jpg', b'photo de zoe')
        self.ecrire(self.chemins.immich / f'library/upload/{ID_TOM}/ab/cd/x.jpg', b'pas encore rangee')
        self.ecrire(self.chemins.immich / 'library/thumbs/miniature.webp', b'refaite par Immich')
        self.ecrire(self.chemins.nextcloud / 'html/data/lea@hako.local/files/Papiers/facture.pdf', b'facture')

    def tearDown(self):
        copie.est_monte = os.path.ismount
        copie.ENVOI = None
        self.dossier.cleanup()

    @staticmethod
    def ecrire(chemin, contenu):
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_bytes(contenu)

    def ctx(self, premier_tour=False):
        return Contexte(base=BaseImmich(self.docker, self.lignes.append), docker=self.docker,
                        nextcloud=self.nextcloud, reglages=self.reglages, historique=self.historique,
                        travaux=self.travaux, disques=self.disques, chemins=self.chemins,
                        horloge=self.horloge, journal=self.lignes.append, premier_tour=premier_tour)

    def brancher(self, disque=None):
        disque = disque or un_disque()
        self.disques.branches.append(disque)
        return disque

    def element(self, carte_id, ident=None):
        carte = next(c for c in copie.cartes(self.ctx()) if c['id'] == carte_id)
        if ident is None:
            return carte['elements'][0]
        return next(e for e in carte['elements'] if e['id'] == ident)

    def premier_disque(self, nom='Chez mamie'):
        """Branche un disque et en fait le disque de secours (première copie faite)."""
        disque = self.brancher()
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': nom})
        return disque, copie.connus(self.ctx())[0]

    def assertSansPrenom(self, textes):
        for texte in textes:
            for prenom in PRENOMS:
                self.assertNotIn(prenom, texte)

    # --- Fonctions pures ---

    def test_sources_dans_l_ordre_des_comptes_sans_les_personnes_retirees(self):
        gens = copie.lire_comptes(self.ctx().immich_sql(copie.SQL_COMPTES))
        fichiers = dict(COMPTES_FICHIERS, **{'mia@hako.local': 'Léa'})
        sources = copie.sources_copie(gens, fichiers, ['lea', 'tom', 'zoe', 'ancien', '.cache'], self.chemins,
                                      'exfat')
        bibliotheque = self.chemins.immich / 'library'
        self.assertEqual([(s.chemin, s.sorte) for s in sources], [
            ('Photos/Léa', 'photos'), ('Fichiers/Léa', 'fichiers'), ('Photos/Tom', 'photos'),
            ('Fichiers/Tom', 'fichiers'), ('Photos/ancien', 'photos'), ('Fichiers/Léa (2)', 'fichiers'),
            ('.hako/immich/upload', 'technique'), ('.hako/immich/encoded-video', 'technique'),
            ('.hako/immich/profile', 'technique')])
        self.assertEqual(sources[0].dossier, bibliotheque / 'library' / 'lea')
        self.assertEqual(sources[1].dossier, self.chemins.nextcloud / 'html/data/lea@hako.local/files')
        # Le moteur accepte ces sources telles quelles.
        moteur_copie.verifier_sources(sources, 'exfat')

    def test_personne_en_cours_de_retrait_sort_des_sources(self):
        gens = copie.lire_comptes(self.ctx().immich_sql(copie.SQL_COMPTES))
        sources = copie.sources_copie(gens, COMPTES_FICHIERS, ['lea', 'tom'], self.chemins, 'vfat',
                                      frozenset({'tom@hako.local'}))
        self.assertNotIn('Photos/Tom', [s.chemin for s in sources])
        self.assertNotIn('Fichiers/Tom', [s.chemin for s in sources])

    def test_lignes_de_comptes_hors_format_sautees(self):
        gens = copie.lire_comptes([['pas-un-uuid', 'x@hako.local', 'X', '', '0', '1'],
                                   [ID_TOM, 'tom@hako.local', '', 'tom', '0', 'demain'],
                                   [ID_TOM, 'tom@hako.local', '', '', '0', '1766900100']])
        self.assertEqual(gens, [copie.Personne(ID_TOM, 'tom@hako.local', 'tom', '', 1766900100, False)])
        with self.assertRaises(Echec):
            copie.lire_comptes_fichiers('[]')

    def test_phrases_de_fin(self):
        bilan = {'etat': 'complete', 'trop_gros': 1}
        phrase = copie.phrase_copie(bilan, 0, None, True)
        self.assertIn('1\u00a0vidéo trop grande pour ce disque', phrase)
        self.assertTrue(phrase.endswith('Vous pouvez débrancher le disque.'))
        self.assertIn('Ne débranchez pas encore', copie.phrase_copie(bilan, 1, None, False))
        self.assertIn('2\u00a0photos remises, 1\u00a0était déjà là.',
                      copie.phrase_remise({'photos': 2, 'deja_la': 1}, True))

    # --- Cartes ---

    def test_carte_sans_disque(self):
        carte, = copie.cartes(self.ctx())
        self.assertEqual(carte['id'], 'copie-disques')
        self.assertIn('Branchez un disque dur externe, qui se branche en USB', carte['texte'])
        self.assertEqual(carte['etat']['niveau'], 'attente')
        self.assertEqual([(c['id'], c['valeur']) for c in carte['choix']],
                         [('nuit', True), ('branchement', True)])
        self.assertEqual(copie.a_faire(self.ctx()), [])

    def test_disque_inconnu_propose_utiliser_et_preparer_en_tapant_effacer(self):
        disque = self.brancher()
        point = self.disques.point(disque)
        for numero in range(3):
            self.ecrire(point / f'Vacances/photo{numero}.jpg', b'x')
        element = self.element(copie.CARTE_BRANCHES)
        self.assertEqual(element['texte'], 'Ce disque contient 3\u00a0fichiers.')
        actions = {a['id']: a for a in element['actions']}
        self.assertEqual(list(actions), ['utiliser', 'preparer', 'debrancher'])
        self.assertEqual(actions['preparer']['confirmer']['taper'], 'EFFACER')
        self.assertIn('3\u00a0fichiers, 1\u00a0To', actions['preparer']['confirmer']['texte'])
        self.assertIsNone(actions['utiliser']['confirmer'].get('taper'))
        # Effacer part après le compte à rebours de la page ; utiliser (rien n'est effacé), tout de suite.
        self.assertEqual(actions['preparer']['annulable'], 'Effacement du disque')
        self.assertNotIn('annulable', actions['utiliser'])
        # Regardé en lecture seule, puis refermé.
        self.assertEqual(self.disques.montages, [(disque.cle, False)])
        self.assertFalse(self.disques.ouverts)

    def test_disque_illisible_ne_propose_que_de_le_preparer(self):
        self.brancher(un_disque(systeme='ext4'))
        element = self.element(copie.CARTE_BRANCHES)
        self.assertEqual([a['id'] for a in element['actions']], ['preparer', 'debrancher'])
        self.assertEqual(self.disques.montages, [])

    # --- La copie ---

    def test_utiliser_le_disque_fait_la_premiere_copie(self):
        disque, entree = self.premier_disque()
        hako = self.disques.point(disque) / 'HAKO'
        self.assertEqual((hako / 'Photos/Léa/2026/2026-12-28/IMG_0001.jpg').read_bytes(), b'photo de lea')
        self.assertTrue((hako / 'Photos/Tom/2026/2026-12-25/IMG_0002.jpg').exists())
        self.assertFalse((hako / 'Photos/Zoé').exists())
        self.assertFalse((hako / 'Photos/zoe').exists())
        self.assertEqual((hako / 'Fichiers/Léa/Papiers/facture.pdf').read_bytes(), b'facture')
        self.assertTrue((hako / f'.hako/immich/upload/{ID_TOM}/ab/cd/x.jpg').exists())
        self.assertFalse(list(hako.rglob('miniature.webp')))
        self.assertEqual(gzip.decompress((hako / '.hako/immich/immich.sql.gz').read_bytes()),
                         b'-- base base-immich\n')
        self.assertEqual(gzip.decompress((hako / '.hako/nextcloud/nextcloud.sql.gz').read_bytes()),
                         b'-- base base-nextcloud\n')
        identite = json.loads((hako / '.hako/disque.json').read_text())
        self.assertEqual(identite['id'], entree['id'])
        self.assertEqual(moteur_copie.lire_etat(self.disques.point(disque))['etat'], 'complete')
        # Nextcloud en maintenance pendant sa base seulement.
        commandes = [a[:2] for a in self.nextcloud.appels if a[0] in ('maintenance:mode', 'status')]
        self.assertEqual(commandes, [('status', '--output=json'), ('maintenance:mode', '--on'),
                                     ('maintenance:mode', '--off')])
        self.assertEqual((entree['nom'], entree['etat'], entree['controler'], entree['bases']),
                         ('Chez mamie', 'complete', False, True))
        self.assertIsNotNone(entree['complete'])
        self.assertIsNotNone(entree['verifie'])
        # Ouvert en écriture, puis fermé sans être coupé (il reste prêt pour la copie de nuit).
        self.assertIn((disque.cle, True), self.disques.montages)
        self.assertFalse(self.disques.ouverts)
        self.assertEqual(self.disques.ejectes, [])
        dernier = self.travaux.dernier('copie')
        self.assertEqual(dernier['resultat'], 'fini')
        self.assertIn('Vous pouvez débrancher le disque.', dernier['phrase'])
        self.assertEqual(dernier['debrancher'], 'oui')
        self.assertIsNotNone(self.travaux.derniere_reussite('copie'))
        mots = [ligne_['mot'] for ligne_ in self.historique.dernieres()]
        self.assertEqual(mots, ['copie de secours faite', 'disque de secours ajouté'])
        self.assertSansPrenom(self.lignes)
        self.assertSansPrenom(json.dumps(self.historique.dernieres(), ensure_ascii=False).split('"'))

    def test_maintenance_remise_meme_si_l_export_rate(self):
        self.docker.panne('base-nextcloud')
        disque, entree = self.premier_disque()
        self.assertEqual(self.nextcloud.appels[-1][:2], ('maintenance:mode', '--off'))
        hako = self.disques.point(disque) / 'HAKO'
        self.assertFalse((hako / '.hako/nextcloud/nextcloud.sql.gz').exists())
        self.assertFalse((hako / '.hako/nextcloud/nextcloud.sql.gz.partiel').exists())
        self.assertTrue((hako / 'Photos/Léa/2026/2026-12-28/IMG_0001.jpg').exists())
        self.assertFalse(entree['bases'])
        # Pas une copie complète : ni son état, ni sa date, ni la date de l'accueil.
        entree = next(e for e in copie.connus(self.ctx()) if e['id'] == entree['id'])
        self.assertEqual((entree['etat'], entree.get('complete')), ('a refaire', None))
        self.assertIsNone(copie.derniere_complete(self.ctx()))
        dernier = self.travaux.dernier('copie')
        self.assertEqual(dernier['nombres']['bases_ratees'], 1)
        self.assertIn('pas pu être copié en entier', dernier['phrase'])

    def test_maintenance_qui_ne_se_coupe_pas_est_reessayee_par_la_veille(self):
        self.nextcloud.pannes.add('maintenance:mode')
        self.premier_disque()
        self.assertTrue(self.reglages.lire(copie.CLE_MAINTENANCE))
        self.nextcloud.pannes.clear()
        copie.veille(self.ctx(), self.horloge())
        self.assertIsNone(self.reglages.lire(copie.CLE_MAINTENANCE))
        self.assertEqual(self.nextcloud.appels[-1], ('maintenance:mode', '--off'))

    def test_nextcloud_deja_en_maintenance_n_est_pas_touche(self):
        self.nextcloud.maintenance = True
        self.premier_disque()
        self.assertNotIn(('maintenance:mode', '--on'), self.nextcloud.appels)

    def test_copie_refusee_si_les_personnes_ne_se_lisent_pas(self):
        disque, entree = self.premier_disque()
        hako = self.disques.point(disque) / 'HAKO'
        shutil.rmtree(hako / 'Photos')
        self.docker.code = 2
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['phrase']), ('rate', copie.PERSONNES_ILLISIBLES))
        self.assertFalse((hako / 'Photos').exists())
        self.assertFalse((hako / 'Anciennes versions').exists())

    def test_rien_n_est_efface_si_les_personnes_ne_se_lisent_pas(self):
        self.brancher()
        element = self.element(copie.CARTE_BRANCHES)
        self.docker.code = 2
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'preparer', element['id'], {'nom': ''})
        self.assertEqual(self.travaux.dernier('copie')['phrase'], copie.PERSONNES_ILLISIBLES)
        self.assertEqual(self.disques.prepares, [])
        self.assertEqual(copie.connus(self.ctx()), [])

    def test_rien_n_est_ecrit_si_le_disque_n_est_pas_vraiment_ouvert(self):
        disque = self.brancher()
        element = self.element(copie.CARTE_BRANCHES)
        self.disques.refuser_montage = True
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': ''})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['phrase']), ('rate', copie.PAS_OUVERT))
        self.assertFalse((self.disques.point(disque) / 'HAKO').exists())
        self.assertEqual(copie.connus(self.ctx()), [])

    def test_preparer_passe_le_disque_montre_et_n_utilise_que_celui_rendu(self):
        disque = self.brancher(un_disque(systeme='ntfs'))
        self.ecrire(self.disques.point(disque) / 'vieux.txt', b'x')
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'preparer', element['id'], {'nom': ''})
        self.assertEqual(self.disques.prepares, [disque.cle])
        self.assertFalse((self.disques.point(disque) / 'vieux.txt').exists())
        entree, = copie.connus(self.ctx())
        self.assertEqual((entree['nom'], entree['etat']), ('Disque de secours', 'complete'))
        self.assertEqual(moteur_copie.lire_etat(self.disques.point(disque))['systeme'], 'exfat')

    def test_pas_de_troisieme_disque(self):
        self.premier_disque()
        self.disques.branches.clear()
        self.brancher(un_disque('sdb', 'usb-1-2-B'))
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': 'Bureau'})
        self.disques.branches.clear()
        self.brancher(un_disque('sdc', 'usb-1-2-C'))
        element = self.element(copie.CARTE_BRANCHES)
        self.assertEqual(element['actions'], [copie.ACTION_DEBRANCHER])
        self.assertIn('déjà deux disques', element['texte'])

    def test_disque_connu_se_copie_en_le_branchant_sauf_au_premier_tour(self):
        disque, entree = self.premier_disque()
        lances = self.travaux.lances()
        copie.disque_branche(self.ctx(premier_tour=True), disque)
        self.assertEqual(self.travaux.lances(), lances)
        copie.disque_branche(self.ctx(), disque)
        self.assertEqual(self.travaux.lances(), lances + 1)
        self.assertEqual(self.travaux.dernier('copie')['resultat'], 'fini')
        copie.choisir(self.ctx(), copie.CARTE_DISQUES, 'branchement', False)
        copie.disque_branche(self.ctx(), disque)
        self.assertEqual(self.travaux.lances(), lances + 1)

    def test_disque_debranche_en_pleine_copie_est_controle_avant_la_suivante(self):
        disque, entree = self.premier_disque()
        copie._modifier(self.ctx(), entree['id'], controler=True)
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        self.assertEqual(self.disques.controles, [disque.cle])
        self.assertFalse(copie.connus(self.ctx())[0]['controler'])

    def test_copie_de_nuit_une_fois_vers_3_heures(self):
        disque, entree = self.premier_disque()
        lances = self.travaux.lances()
        nuit = datetime(2026, 12, 29, 2, 59, tzinfo=timezone(timedelta(hours=1)))
        copie.veille(self.ctx(), nuit)
        self.assertEqual(self.travaux.lances(), lances)
        copie.veille(self.ctx(), nuit + timedelta(minutes=7))
        self.assertEqual(self.travaux.lances(), lances + 1)
        copie.veille(self.ctx(), nuit + timedelta(minutes=8))
        self.assertEqual(self.travaux.lances(), lances + 1)
        # La nuit suivante, un autre travail tourne : sautée, pas refaite à 3 h 01.
        occupe = Travaux(self.chemins.gestion / 'autres.json', self.horloge, self.lignes.append,
                         demarrer_fil=lambda cible: None)
        occupe.lancer('import', 'Rangement d’une carte', lambda avancement, arret: None)
        self.travaux = occupe
        copie.veille(self.ctx(), nuit + timedelta(days=1, minutes=2))
        copie.veille(self.ctx(), nuit + timedelta(days=1, minutes=3))
        self.assertEqual(occupe.lances(), 1)
        self.assertEqual(self.reglages.lire(copie.CLE_NUIT_FAITE), '2026-12-30')

    def test_verifier_la_copie(self):
        disque, entree = self.premier_disque()
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'verifier', entree['id'], {})
        dernier = self.travaux.dernier('verification')
        self.assertEqual(dernier['resultat'], 'fini')
        self.assertIn('tout se relit', dernier['phrase'])
        (self.disques.point(disque) / 'HAKO/Photos/Léa/2026/2026-12-28/IMG_0001.jpg').write_bytes(b'abime!')
        copie.ALEA = lambda: RelitTout()
        try:
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'verifier', entree['id'], {})
        finally:
            copie.ALEA = copie.random.SystemRandom
        self.assertIn('ne se relit pas', self.travaux.dernier('verification')['phrase'])
        self.assertEqual(copie.connus(self.ctx())[0]['etat'], 'a refaire')
        self.assertEqual(copie.a_faire(self.ctx())[0]['id'], 'copie-a-refaire')

    def test_disque_pas_ferme_la_consigne_dit_de_ne_pas_debrancher(self):
        # La phrase de fin n'est montrée qu'avec le mot de passe ; la consigne fixe « non » l'est sans
        # lui (GET /travail) : la famille ne débranche pas trop tôt un disque resté ouvert.
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual(dernier['resultat'], 'fini')
        self.assertTrue(dernier['phrase'].endswith(copie.FIN_PAS_FERME))
        self.assertEqual(dernier['debrancher'], 'non')
        self.assertIn(str(self.disques.point(disque)), self.disques.ouverts)
        # Le travail suivant contrôle d'abord le disque resté ouvert : il ne se ferme toujours pas.
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'verifier', entree['id'], {})
        dernier = self.travaux.dernier('verification')
        self.assertEqual((dernier['resultat'], dernier['phrase']), ('rate', disques.FERMETURE))
        self.assertEqual(dernier['debrancher'], 'non')
        self.disques.panne_fermeture = False
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'verifier', entree['id'], {})
        self.assertEqual(self.travaux.dernier('verification')['debrancher'], 'oui')

    def test_copie_arretee_ou_refusee_disque_pas_ferme_la_consigne_le_dit(self):
        # Arrêtée ou refusée après l'ouverture, le disque encore branché mais pas fermé : la phrase et la
        # consigne (montrée sans mot de passe) disent de ne pas encore le débrancher.
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True
        for panne, attendu in ((Interruption(moteur_copie.ARRET), ('interrompu', moteur_copie.ARRET)),
                               (OSError(errno.ENOSPC, 'plein'), ('rate', moteur_copie.PLEIN))):
            copie._modifier(self.ctx(), entree['id'], controler=False)   # pas de contrôle avant
            with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=panne):
                copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
            dernier = self.travaux.dernier('copie')
            self.assertEqual((dernier['resultat'], dernier['phrase'], dernier['debrancher']),
                             (attendu[0], f'{attendu[1]} {copie.FIN_PAS_FERME}', 'non'))
            self.assertIn(str(self.disques.point(disque)), self.disques.ouverts)
        copie._modifier(self.ctx(), entree['id'], controler=False)
        with mock.patch.object(moteur_copie, 'verifier_echantillon',
                               side_effect=Interruption(moteur_copie.ARRET_VERIFICATION)):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'verifier', entree['id'], {})
        dernier = self.travaux.dernier('verification')
        self.assertEqual((dernier['resultat'], dernier['phrase'], dernier['debrancher']),
                         ('interrompu', f'{moteur_copie.ARRET_VERIFICATION} {copie.FIN_PAS_FERME}', 'non'))
        # Fermé : l'erreur telle quelle, sans consigne.
        self.disques.panne_fermeture = False
        copie._modifier(self.ctx(), entree['id'], controler=False)
        arret = Interruption(moteur_copie.ARRET)
        with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=arret):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['phrase'], dernier['debrancher']), (moteur_copie.ARRET, None))

    def test_disque_arrache_pendant_la_copie_pas_de_ne_debranchez_pas(self):
        # Le disque est déjà parti : rien à attendre, DEBRANCHE_COPIE dit de le rebrancher.
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True

        def arrache(*_, **__):
            self.disques.branches.clear()
            raise OSError(errno.EIO, 'arraché')

        with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=arrache):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['phrase'], dernier['debrancher']),
                         ('interrompu', copie.DEBRANCHE_COPIE, None))

    def test_consigne_oubliee_quand_le_disque_est_debranche(self):
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        self.assertEqual(self.travaux.dernier('copie')['debrancher'], 'non')
        self.disques.panne_fermeture = False
        # Un autre disque encore branché la garde : elle ne dit pas de quel disque elle parle.
        autre = self.brancher(un_disque('sdb', 'usb-0781-5583-AUTRE'))
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'debrancher', entree['id'], {})
        self.assertEqual(self.travaux.dernier('copie')['debrancher'], 'non')
        self.disques.branches.remove(autre)
        reponse = copie.agir(self.ctx(), copie.CARTE_DISQUES, 'debrancher', entree['id'], {})
        self.assertEqual(reponse['message'], disques.EJECTE)
        self.assertIsNone(self.travaux.dernier('copie')['debrancher'])
        relu = Travaux(self.chemins.gestion / 'travaux.json', self.horloge, [].append)
        self.assertIsNone(relu.dernier('copie')['debrancher'])
        # Le disque pas fermé débranché quand même : la veille oublie la consigne.
        self.disques.panne_fermeture = True
        copie._modifier(self.ctx(), entree['id'], controler=False)
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        midi = datetime(2026, 12, 29, 12, 0, tzinfo=timezone(timedelta(hours=1)))
        copie.veille(self.ctx(), midi)
        self.assertEqual(self.travaux.dernier('copie')['debrancher'], 'non')
        self.disques.branches.clear()
        copie.veille(self.ctx(), midi)
        self.assertIsNone(self.travaux.dernier('copie')['debrancher'])

    def test_montages_illisibles_le_disque_ne_passe_pas_pour_parti(self):
        # La même cause (montages illisibles) fait rater la fermeture et rend liste() vide : le disque
        # n'est pas « parti », la consigne dit de ne pas le débrancher, et la veille ne l'oublie pas.
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True

        def illisible(*_, **__):
            self.disques.illisible = True
            raise Interruption(moteur_copie.ARRET)

        with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=illisible):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['phrase'], dernier['debrancher']),
                         ('interrompu', f'{moteur_copie.ARRET} {copie.FIN_PAS_FERME}', 'non'))
        midi = datetime(2026, 12, 29, 12, 0, tzinfo=timezone(timedelta(hours=1)))
        copie.veille(self.ctx(), midi)
        self.assertEqual(self.travaux.dernier('copie')['debrancher'], 'non')
        # Les montages se lisent de nouveau, le disque n'est plus là : oubliée.
        self.disques.illisible = False
        self.disques.branches.clear()
        copie.veille(self.ctx(), midi)
        self.assertIsNone(self.travaux.dernier('copie')['debrancher'])

    def test_erreur_inattendue_disque_pas_ferme_la_consigne_le_dit(self):
        # Ni Refus ni Interruption (défaut, erreur d'E/S qui remonte) : le disque resté ouvert est dit.
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True
        with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=ValueError('/x/Léa.jpg')):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['phrase'], dernier['debrancher']),
                         ('rate', f'{PHRASE_RATE} {copie.FIN_PAS_FERME}', 'non'))
        self.assertIn('copie : travail pas allé au bout (ValueError)', self.lignes)
        self.assertSansPrenom(self.lignes)
        # Fermé : l'erreur telle quelle (« raté », sans consigne).
        self.disques.panne_fermeture = False
        copie._modifier(self.ctx(), entree['id'], controler=False)
        with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=ValueError('x')):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['phrase'], dernier['debrancher']), (PHRASE_RATE, None))

    def test_refus_disque_pas_ferme_sans_conseil_de_le_debrancher(self):
        # PROBLEME dit « Débranchez-le, rebranchez-le… » : avec FIN_PAS_FERME, ce conseil est retiré.
        disque, entree = self.premier_disque()
        self.disques.panne_fermeture = True
        panne = ErreurCopie('disque', moteur_copie.PROBLEME, 'essai')
        with mock.patch.object(moteur_copie, 'copie_de_secours', side_effect=panne):
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        phrase = self.travaux.dernier('copie')['phrase']
        self.assertNotIn('Débranchez-le', phrase)
        self.assertTrue(phrase.startswith('Le disque de secours a eu un problème pendant la copie.'), phrase)
        self.assertTrue(phrase.endswith(copie.FIN_PAS_FERME))

    def test_disque_branche_pas_ferme_apres_un_refus_se_debranche_par_sa_carte(self):
        # « Utiliser » refusé (identité pas écrite), fermeture ratée : le disque reste dans « Disques
        # branchés ». FIN_PAS_FERME nomme « Débrancher le disque » : ce bouton est là.
        disque = self.brancher()
        element = self.element(copie.CARTE_BRANCHES)
        self.disques.panne_fermeture = True
        with mock.patch.object(copie, 'ecrire_json_sur', side_effect=OSError(errno.EROFS, 'lecture seule')):
            copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': 'Bureau'})
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['debrancher']), ('rate', 'non'))
        self.assertTrue(dernier['phrase'].endswith(copie.FIN_PAS_FERME))
        self.assertIn('«\u00a0Débrancher le disque\u00a0»', copie.FIN_PAS_FERME)
        element = self.element(copie.CARTE_BRANCHES)
        boutons = {a['id']: a['libelle'] for a in element['actions']}
        self.assertEqual(boutons.get('debrancher'), 'Débrancher le disque')
        self.disques.panne_fermeture = False
        reponse = copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'debrancher', element['id'], {})
        self.assertEqual(reponse['message'], disques.EJECTE)
        self.assertEqual(self.disques.ejectes, [disque.cle])
        self.assertIsNone(self.travaux.dernier('copie')['debrancher'])
        # Pendant un travail du module : pas de bouton (le disque est peut-être pris).
        with mock.patch.object(copie, '_travail_disque', return_value=True):
            self.assertNotIn('debrancher', [a['id'] for a in self.element(copie.CARTE_BRANCHES)['actions']])

    def test_debrancher_et_ne_plus_utiliser(self):
        disque, entree = self.premier_disque()
        reponse = copie.agir(self.ctx(), copie.CARTE_DISQUES, 'debrancher', entree['id'], {})
        self.assertEqual(reponse['message'], 'Vous pouvez débrancher le disque.')
        self.assertEqual(self.disques.ejectes, [disque.cle])
        occupe = Travaux(self.chemins.gestion / 'autres.json', self.horloge, self.lignes.append,
                         demarrer_fil=lambda cible: None)
        occupe.lancer('copie', 'Copie de secours', lambda avancement, arret: None)
        self.travaux = occupe
        with self.assertRaises(Refus) as refus:
            copie.agir(self.ctx(), copie.CARTE_DISQUES, 'oublier', entree['id'], {})
        self.assertEqual(refus.exception.code, 'occupe')
        self.disques.branches.clear()
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'oublier', entree['id'], {})
        self.assertEqual(copie.connus(self.ctx()), [])
        self.assertTrue((self.disques.point(disque) / 'HAKO/Photos/Léa').exists())

    # --- « À faire » ---

    def test_a_faire_sans_prenom_ni_nom_de_disque(self):
        _, entree = self.premier_disque()
        copie._modifier(self.ctx(), entree['id'], libre=6 * 10 ** 11, total=10 ** 12)
        self.assertEqual(copie.a_faire(self.ctx()), [])
        self.disques.branches.clear()
        self.brancher(un_disque('sdb', 'usb-1-2-B'))
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': 'Bureau de Tom'})
        premier, second = copie.connus(self.ctx())
        copie._modifier(self.ctx(), second['id'], libre=10 ** 9, total=10 ** 12)
        self.horloge.avancer(40 * 86400)
        cartes = copie.a_faire(self.ctx())
        self.assertEqual([c['id'] for c in cartes], ['copie-ancienne', 'copie-plein', 'copie-echanger'])
        self.assertEqual(cartes[0]['titre'], 'La dernière copie de secours date de 40\u00a0jours.')
        self.assertTrue(all(c['lien'] == '/gerer/#copie' for c in cartes))
        self.assertSansPrenom([c['titre'] + c['texte'] for c in cartes])
        self.assertSansPrenom(['Bureau'])

    # --- Remettre depuis la copie ---

    def preparer_remise(self):
        """Un disque d'une autre HAKO : Photos/Léa et Fichiers/Léa, avec un lien symbolique piégé."""
        disque = self.brancher(un_disque('sdb', 'usb-autre-hako'))
        hako = self.disques.point(disque) / 'HAKO'
        self.ecrire(hako / 'Photos/Léa/2025/IMG_0100.jpg', b'ancienne photo')
        self.ecrire(hako / 'Photos/Léa/2025/IMG_0101.jpg', b'autre photo')
        self.ecrire(hako / 'Fichiers/Léa/Papiers/impots.pdf', b'impots')
        os.symlink('/etc', hako / 'Fichiers/Léa/Papiers/systeme')
        self.ecrire(hako / '.hako/disque.json', json.dumps({'id': 'a' * 32, 'hako': 'b' * 32}).encode())
        self.ecrire(hako / '.hako/copie.json',
                    json.dumps({'etat': 'complete',
                                'derniere_complete': '2026-12-20T03:10:00+01:00'}).encode())
        return disque

    def test_remettre_les_photos_et_les_fichiers_d_un_disque(self):
        disque = self.preparer_remise()
        destination = (self.chemins.nextcloud / 'html/data/lea@hako.local/files'
                       / 'Remis depuis la copie du 20 décembre 2026')
        self.ecrire(destination / 'Papiers/impots.pdf', b'deja dans la HAKO')
        element = self.element(copie.CARTE_BRANCHES)
        self.assertIn(copie.AUTRE_HAKO, element['texte'])
        remettre = next(a for a in element['actions'] if a['id'] == 'remettre')
        champ, = remettre['champs']
        self.assertEqual([o['valeur'] for o in champ['options']], [ID_RESPONSABLE, 'aucun', ID_TOM])
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'remettre', element['id'], {'p1': ID_RESPONSABLE})
        self.assertEqual(self.envoi.envois, [(ID_RESPONSABLE, ['IMG_0100.jpg', 'IMG_0101.jpg'], 'remise')])
        self.assertEqual((destination / 'Papiers/impots.pdf').read_bytes(), b'deja dans la HAKO')
        self.assertEqual((destination / 'Papiers/impots (2).pdf').read_bytes(), b'impots')
        self.assertFalse((destination / 'Papiers/systeme').exists())
        scan, = [a for a in self.nextcloud.appels if a[0] == 'files:scan']
        self.assertEqual(scan, ('files:scan',
                                '--path=/lea@hako.local/files/Remis depuis la copie du 20 décembre 2026'))
        # Lu en lecture seule, puis fermé.
        self.assertNotIn((disque.cle, True), self.disques.montages)
        self.assertFalse(self.disques.ouverts)
        dernier = self.travaux.dernier('remise')
        self.assertEqual(dernier['resultat'], 'fini')
        self.assertIn('1\u00a0photo remise, 1\u00a0était déjà là.', dernier['phrase'])
        self.assertIn('Rien n’a été effacé dans la HAKO.', dernier['phrase'])
        self.assertEqual(dernier['debrancher'], 'oui')
        self.assertSansPrenom(self.lignes)

    def test_disque_d_une_autre_hako_n_est_jamais_utilise(self):
        disque = self.preparer_remise()
        hako = self.disques.point(disque) / 'HAKO'
        self.ecrire(hako / '.hako/immich/immich.sql.gz', b'base de l autre HAKO')
        avant = (hako / '.hako/disque.json').read_bytes()
        element = self.element(copie.CARTE_BRANCHES)
        actions = {a['id']: a for a in element['actions']}
        self.assertEqual(list(actions), ['preparer', 'remettre', 'debrancher'])
        self.assertEqual(actions['preparer']['confirmer']['taper'], 'EFFACER')
        with self.assertRaises(Refus) as refus:
            copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': ''})
        self.assertEqual((refus.exception.statut, refus.exception.code), (409, 'autre_hako'))
        # Le travail refuse aussi, même lancé sans passer par la page.
        copie.lancer_nouveau(self.ctx(), disque, 'Disque', effacer=False)
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['phrase']), ('rate', copie.AUTRE_HAKO))
        self.assertEqual((hako / '.hako/disque.json').read_bytes(), avant)
        self.assertEqual((hako / '.hako/immich/immich.sql.gz').read_bytes(), b'base de l autre HAKO')
        self.assertEqual(copie.connus(self.ctx()), [])
        self.assertTrue((hako / 'Photos/Léa/2025/IMG_0100.jpg').exists())
        self.assertFalse((hako / 'Anciennes versions').exists())

    def test_disque_oublie_reutilise_ses_anciennes_bases_sont_gardees(self):
        disque, entree = self.premier_disque()
        hako = self.disques.point(disque) / 'HAKO'
        self.ecrire(hako / '.hako/immich/immich.sql.gz', b'ancienne base des photos')
        self.ecrire(hako / '.hako/nextcloud/nextcloud.sql.gz', b'ancienne base des fichiers')
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'oublier', entree['id'], {})
        element = self.element(copie.CARTE_BRANCHES)
        self.assertIn('utiliser', [a['id'] for a in element['actions']])
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': ''})
        self.assertEqual(self.travaux.dernier('copie')['resultat'], 'fini')
        rangees = hako / '.hako/bases-precedentes' / f'{self.horloge().date().isoformat()}-{entree["id"]}'
        self.assertEqual((rangees / 'immich.sql.gz').read_bytes(), b'ancienne base des photos')
        self.assertEqual((rangees / 'nextcloud.sql.gz').read_bytes(), b'ancienne base des fichiers')
        self.assertEqual(gzip.decompress((hako / '.hako/immich/immich.sql.gz').read_bytes()),
                         b'-- base base-immich\n')

    def test_fichier_illisible_sur_la_hako_la_copie_est_a_refaire(self):
        illisible = self.chemins.nextcloud / 'html/data/lea@hako.local/files/Papiers/facture.pdf'
        os.chmod(illisible, 0)         # le dossier provisoire s'efface quand même
        if os.access(illisible, os.R_OK):
            self.skipTest('fichier encore lisible ici (root)')
        disque, entree = self.premier_disque()
        self.assertEqual((entree['etat'], entree['complete']), ('a refaire', None))
        self.assertIsNone(copie.derniere_complete(self.ctx()))
        phrase = self.travaux.dernier('copie')['phrase']
        self.assertIn('1\u00a0fichier de la HAKO ne se lit pas\u00a0: il n’est pas sur le disque de secours. '
                      'Écrivez-nous.', phrase)
        self.assertNotIn('deux disques', phrase)
        etat = moteur_copie.lire_etat(self.disques.point(disque))
        self.assertEqual((etat['etat'], etat['derniere_complete']), ('a refaire', None))
        carte = next(c for c in copie.cartes(self.ctx()) if c['id'] == copie.CARTE_DISQUES)
        self.assertEqual(carte['etat']['niveau'], 'attention')
        self.assertIn('copie-a-refaire', [c['id'] for c in copie.a_faire(self.ctx())])
        os.chmod(illisible, 0o600)
        copie.agir(self.ctx(), copie.CARTE_DISQUES, 'copier', entree['id'], {})
        self.assertEqual(copie.connus(self.ctx())[0]['etat'], 'complete')
        self.assertEqual(copie.derniere_complete(self.ctx()), copie.connus(self.ctx())[0]['complete'])

    def test_derniere_copie_complete_de_tous_les_disques(self):
        self.assertIsNone(copie.derniere_complete(self.ctx()))
        _, entree = self.premier_disque()
        copie._modifier(self.ctx(), entree['id'], complete='2026-12-20T03:10:00+01:00', etat='a refaire')
        self.assertEqual(copie.derniere_complete(self.ctx()), '2026-12-20T03:10:00+01:00')

    def test_un_seul_disque_sa_date_n_est_dite_qu_une_fois(self):
        _, entree = self.premier_disque()
        copie._modifier(self.ctx(), entree['id'], complete='2026-12-20T03:10:00+01:00', etat='complete')
        carte = next(c for c in copie.cartes(self.ctx()) if c['id'] == copie.CARTE_DISQUES)
        self.assertTrue(carte['etat']['phrase'].startswith('Dernière copie complète'))
        self.assertEqual(carte['texte'], '')    # la rubrique dit déjà à quoi sert la copie
        self.assertNotIn('Dernière copie complète', carte['elements'][0]['texte'])
        self.assertIn('Branché.', carte['elements'][0]['texte'])

    def test_retrait_pas_alle_au_bout_la_personne_reste_dans_la_copie(self):
        # Tom : retrait noté mais compte encore actif dans Immich (DELETE raté) ; Zoé : retirée dans Immich.
        self.reglages.ecrire('personnes.retraits', [
            {'id': ID_TOM, 'identifiant': 'tom@hako.local', 'date': '2026-12-27T10:00:00+01:00'},
            {'id': ID_ZOE, 'identifiant': 'zoe@hako.local', 'date': '2026-12-27T10:00:00+01:00'}])
        chemins = [s.chemin for s in copie._sources(self.ctx(), 'exfat')]
        self.assertIn('Photos/Tom', chemins)
        self.assertNotIn('Photos/Zoé', chemins)
        self.assertNotIn('Fichiers/Zoé', chemins)

    def test_deux_personnes_du_meme_prenom_se_distinguent(self):
        gens = [copie.Personne(ID_RESPONSABLE, 'lea@hako.local', 'Léa', 'lea', 1, False),
                copie.Personne(ID_TOM, 'lea2@hako.local', 'Léa', 'lea2', 2, False),
                copie.Personne(ID_ZOE, 'zoe@hako.local', 'Zoé', 'zoe', 3, False)]
        options = copie.options_personnes(gens, 'Léa')
        self.assertEqual([o['libelle'] for o in options],
                         ['Léa (lea)', 'Léa (lea2)', 'Ne pas les remettre', 'Zoé'])

    def test_copie_au_branchement_sautee_reprend_apres_le_travail_en_cours(self):
        disque, entree = self.premier_disque()
        lances = self.travaux.lances()
        reel = self.travaux
        occupe = Travaux(self.chemins.gestion / 'autres.json', self.horloge, self.lignes.append,
                         demarrer_fil=lambda cible: None)
        occupe.lancer('import', 'Lecture des photos du disque', lambda avancement, arret: None)
        self.travaux = occupe
        copie.disque_branche(self.ctx(), disque)
        jour = datetime(2026, 12, 29, 14, 0, tzinfo=timezone(timedelta(hours=1)))
        copie.veille(self.ctx(), jour)         # le travail tourne encore
        self.assertEqual(occupe.lances(), 1)
        self.travaux = reel                    # le travail a fini
        copie.veille(self.ctx(), jour + timedelta(minutes=1))
        self.assertEqual(self.travaux.lances(), lances + 1)
        copie.veille(self.ctx(), jour + timedelta(minutes=2))
        self.assertEqual(self.travaux.lances(), lances + 1)      # une seule fois
        # Débranché pendant le travail : la clé est oubliée, rien n'est lancé au retour de la veille.
        self.travaux = occupe
        copie.disque_branche(self.ctx(), disque)
        self.disques.branches.clear()
        copie.veille(self.ctx(), jour + timedelta(minutes=3))
        self.travaux = reel
        self.brancher(disque)
        copie.veille(self.ctx(), jour + timedelta(minutes=4))
        self.assertEqual(self.travaux.lances(), lances + 1)
        # Le travail qui tournait était déjà une copie sur ce disque (« Préparer ce disque ») : pas une
        # deuxième copie juste après (vu dans la VM le 28/12).
        self.travaux = occupe
        copie.disque_branche(self.ctx(), disque)
        fin = self.ctx().maintenant() + timedelta(minutes=1)     # fin de cette copie, après le branchement
        copie._modifier(self.ctx(), entree['id'], copie=fin.isoformat(timespec='seconds'))
        self.travaux = reel
        copie.veille(self.ctx(), jour + timedelta(minutes=5))
        self.assertEqual(self.travaux.lances(), lances + 1)
        self.assertEqual(copie._SAUTES, {})

    def test_un_tube_nomme_du_disque_ne_bloque_pas(self):
        # Possible sur NTFS : ouvert en attendant, il figeait le fil de veille.
        disque = self.preparer_remise()
        fiche = self.disques.point(disque) / 'HAKO' / '.hako' / 'disque.json'
        fiche.unlink()
        os.mkfifo(fiche)
        self.assertIsNone(copie.lire_json_sur(self.disques.point(disque), ['HAKO', '.hako'], 'disque.json'))
        with self.assertRaises(OSError):
            moteur_copie._ouvrir_texte(fiche, moteur_copie.ETAT_MAX)

    def test_un_lien_symbolique_du_disque_n_est_jamais_suivi(self):
        disque = self.preparer_remise()
        hako = self.disques.point(disque) / 'HAKO'
        ailleurs = Path(self.dossier.name) / 'ailleurs'
        self.ecrire(ailleurs / 'Léa/secret.txt', b'hors du disque')
        shutil.rmtree(hako / 'Fichiers')
        os.symlink(ailleurs, hako / 'Fichiers')
        (hako / '.hako/disque.json').unlink()
        os.symlink(ailleurs / 'Léa/secret.txt', hako / '.hako/disque.json')
        self.assertIsNone(copie.lire_json_sur(self.disques.point(disque), ['HAKO', '.hako'], 'disque.json'))
        element = self.element(copie.CARTE_BRANCHES)
        self.assertNotIn('Il porte une copie', element['texte'])
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'remettre', element['id'], {'p1': ID_RESPONSABLE})
        fichiers = self.chemins.nextcloud / 'html/data/lea@hako.local/files'
        self.assertEqual(sorted(p.name for p in fichiers.iterdir()), ['Papiers'])
        self.assertEqual(len(self.envoi.envois), 1)

    def test_une_cle_qui_porte_le_numero_d_un_disque_connu_attend_un_clic(self):
        # Copier disque.json sur une clé ne doit pas suffire pour qu'elle reçoive toute la copie.
        disque, entree = self.premier_disque()
        self.disques.branches.clear()
        clone = un_disque('sdb', 'usb-autre-boitier')
        fiche = self.disques.point(disque) / 'HAKO/.hako/disque.json'
        self.ecrire(self.disques.point(clone) / 'HAKO/.hako/disque.json', fiche.read_bytes())
        self.brancher(clone)
        montages = len(self.disques.montages)
        copie.disque_branche(self.ctx(), clone)
        self.assertEqual(copie.connus(self.ctx())[0]['cle'], entree['cle'])
        self.assertIsNone(self.travaux.en_cours())
        self.assertFalse(any(ecriture for _, ecriture in self.disques.montages[montages:]))
        element = self.element(copie.CARTE_BRANCHES)
        reprendre = next(a for a in element['actions'] if a['id'] == 'reprendre')
        self.assertIn('Chez mamie', reprendre['confirmer']['texte'])
        self.assertNotIn('utiliser', [a['id'] for a in element['actions']])
        reponse = copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'reprendre', element['id'], {})
        self.assertIn('de nouveau le disque de secours', reponse['message'])
        self.assertEqual(copie.connus(self.ctx())[0]['cle'], 'usb-autre-boitier')

    def test_le_vrai_disque_branche_la_cle_copiee_n_est_pas_proposee(self):
        disque, _ = self.premier_disque()
        clone = un_disque('sdb', 'usb-autre-boitier')
        fiche = self.disques.point(disque) / 'HAKO/.hako/disque.json'
        self.ecrire(self.disques.point(clone) / 'HAKO/.hako/disque.json', fiche.read_bytes())
        self.brancher(clone)
        element = self.element(copie.CARTE_BRANCHES, copie.element_branche(clone))
        self.assertNotIn('reprendre', [a['id'] for a in element['actions']])

    def test_la_remise_donne_des_noms_que_nextcloud_montre(self):
        disque = self.preparer_remise()
        self.ecrire(self.disques.point(disque) / 'HAKO/Fichiers/Léa/.htaccess', b'Deny from all')
        destination = (self.chemins.nextcloud / 'html/data/lea@hako.local/files'
                       / 'Remis depuis la copie du 20 décembre 2026')
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'remettre', element['id'], {'p1': ID_RESPONSABLE})
        self.assertEqual((destination / 'htaccess.txt').read_bytes(), b'Deny from all')
        self.assertFalse((destination / '.htaccess').exists())

    def test_remise_sans_personne_choisie_refusee(self):
        self.preparer_remise()
        element = self.element(copie.CARTE_BRANCHES)
        with self.assertRaises(Refus):
            copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'remettre', element['id'], {'p1': 'aucun'})


    # --- Relecture critique : cas qui cassaient ---

    def occupe_par(self, sorte):
        """Un travail de cette sorte qui tourne (il ne finit jamais)."""
        occupe = Travaux(self.chemins.gestion / 'autres.json', self.horloge, self.lignes.append,
                         demarrer_fil=lambda cible: None)
        occupe.lancer(sorte, 'Travail en cours', lambda avancement, arret: None)
        self.travaux = occupe

    def test_maintenance_laissee_par_une_coupure_est_coupee_par_la_veille_apres_la_copie(self):
        reglages, vus = self.reglages, []

        class NextcloudNote(NextcloudCopie):
            def occ(self, *arguments, mot=None, quoi='occ'):
                if arguments[:2] == ('maintenance:mode', '--on'):
                    vus.append(reglages.lire(copie.CLE_MAINTENANCE))
                return super().occ(*arguments, mot=mot, quoi=quoi)

        self.nextcloud = NextcloudNote()
        self.premier_disque()
        self.assertEqual(vus, [True])       # noté avant d'entrer en maintenance
        self.assertIsNone(self.reglages.lire(copie.CLE_MAINTENANCE))
        # Coupure de courant pendant l'export : la note reste ; la veille ne coupe rien pendant une copie,
        # puis sort Nextcloud de la maintenance une fois le service relancé.
        self.reglages.ecrire(copie.CLE_MAINTENANCE, True)
        travaux = self.travaux
        self.occupe_par('copie')
        appels = len(self.nextcloud.appels)
        copie.veille(self.ctx(), self.horloge())
        self.assertEqual(len(self.nextcloud.appels), appels)
        self.travaux = travaux
        copie.veille(self.ctx(), self.horloge())
        self.assertEqual(self.nextcloud.appels[-1], ('maintenance:mode', '--off'))
        self.assertIsNone(self.reglages.lire(copie.CLE_MAINTENANCE))

    def test_disque_rebranche_est_compte_de_nouveau_avant_de_proposer_de_l_effacer(self):
        disque = self.brancher(un_disque(systeme='ntfs'))
        self.ecrire(self.disques.point(disque) / 'a.txt', b'a')
        self.assertIn('contient 1\u00a0fichier.', self.element(copie.CARTE_BRANCHES)['texte'])
        # Débranché, rempli sur un ordinateur, rebranché : la fenêtre « Préparer » doit le dire.
        self.disques.branches.clear()
        copie.cartes(self.ctx())
        for nom in ('b.txt', 'c.txt'):
            self.ecrire(self.disques.point(disque) / nom, b'b')
        self.brancher(disque)
        copie.disque_branche(self.ctx(), disque)
        element = self.element(copie.CARTE_BRANCHES)
        preparer = next(a for a in element['actions'] if a['id'] == 'preparer')
        self.assertIn('3\u00a0fichiers', preparer['confirmer']['texte'])

    def test_copie_coupee_par_le_courant_est_a_refaire(self):
        _, entree = self.premier_disque()
        copie._modifier(self.ctx(), entree['id'], etat='en cours')    # service relancé, aucune copie
        carte = next(c for c in copie.cartes(self.ctx()) if c['id'] == copie.CARTE_DISQUES)
        self.assertEqual(carte['etat']['niveau'], 'attention')
        self.assertIn('à refaire', carte['etat']['phrase'])
        self.assertIn('La dernière copie est à refaire.', carte['elements'][0]['texte'])
        self.assertEqual(carte['elements'][0]['actions'][0]['libelle'], 'Recommencer la copie')
        self.assertIn('copie-a-refaire', [c['id'] for c in copie.a_faire(self.ctx())])

    def test_disque_laisse_branche_et_copie_chaque_nuit_n_est_pas_rappele(self):
        self.premier_disque()
        self.disques.branches.clear()
        self.brancher(un_disque('sdb', 'usb-1-2-B'))
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'utiliser', element['id'], {'nom': ''})
        self.horloge.avancer(40 * 86400)
        for entree in copie.connus(self.ctx()):     # deux copies de nuit, sans nouveau branchement
            copie._modifier(self.ctx(), entree['id'], copie=copie._date(self.ctx()),
                            complete=copie._date(self.ctx()))
        self.assertNotIn('copie-echanger', [c['id'] for c in copie.a_faire(self.ctx())])

    def test_regarder_ne_touche_pas_un_disque_qu_un_travail_ouvre(self):
        disque = self.brancher()
        attente = copie.ATTENTE_OUVERTURE
        copie.ATTENTE_OUVERTURE = 0.01
        copie._OUVERTURE.acquire()
        try:
            self.assertIsNone(copie.regarder(self.ctx(), disque))
        finally:
            copie._OUVERTURE.release()
            copie.ATTENTE_OUVERTURE = attente
        self.assertEqual((self.disques.montages, self.disques.fermes), ([], []))

    def test_commande_docker_absente_ne_passe_pas_pour_un_disque_abime(self):
        class DockerSansCommande(DockerCopie):
            def conteneur(self, projet, service):
                if service == 'db':        # psql de la base des photos passe encore
                    raise FileNotFoundError(2, 'docker')
                return super().conteneur(projet, service)

        self.docker = DockerSansCommande(Path(self.dossier.name))
        disque, entree = self.premier_disque()
        dernier = self.travaux.dernier('copie')
        self.assertEqual((dernier['resultat'], dernier['nombres']['bases_ratees']), ('fini', 1))
        # Les bases pas copiées se voient sur la carte et dans « À faire ».
        carte = next(c for c in copie.cartes(self.ctx()) if c['id'] == copie.CARTE_DISQUES)
        self.assertIn(copie.BASES_RATEES, carte['elements'][0]['texte'])
        self.assertEqual(carte['etat']['niveau'], 'attention')
        self.assertIn('copie-a-refaire', [c['id'] for c in copie.a_faire(self.ctx())])
        photo = self.disques.point(disque) / 'HAKO/Photos/Léa/2026/2026-12-28/IMG_0001.jpg'
        self.assertTrue(photo.exists())
        self.assertEqual(self.nextcloud.appels[-1][:2], ('maintenance:mode', '--off'))
        self.assertIn('copie : base pas copiée (base des fichiers : commande docker impossible '
                      '(FileNotFoundError))', self.lignes)

    def test_remise_quand_immich_ne_repond_plus(self):
        def envoyer(*_, **__):
            raise Echec('photos : Immich ne répond pas')

        self.envoi.envoyer = envoyer
        self.preparer_remise()
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'remettre', element['id'], {'p1': ID_RESPONSABLE})
        dernier = self.travaux.dernier('remise')
        self.assertEqual((dernier['resultat'], dernier['phrase']), ('rate', copie.PHOTOS_PAS_REMISES))
        self.assertFalse(self.disques.ouverts)
        self.assertSansPrenom(self.lignes)
        # Le disque ne se ferme pas : la phrase et la consigne le disent.
        self.disques.panne_fermeture = True
        element = self.element(copie.CARTE_BRANCHES)
        copie.agir(self.ctx(), copie.CARTE_BRANCHES, 'remettre', element['id'], {'p1': ID_RESPONSABLE})
        dernier = self.travaux.dernier('remise')
        self.assertEqual((dernier['resultat'], dernier['phrase'], dernier['debrancher']),
                         ('rate', f'{copie.PHOTOS_PAS_REMISES} {copie.FIN_PAS_FERME}', 'non'))

class RelitTout:
    """Comme random.Random pour verifier_echantillon : prend tous les fichiers, dans l'ordre."""

    def sample(self, population, nombre_):
        return list(population)


if __name__ == '__main__':
    unittest.main()
