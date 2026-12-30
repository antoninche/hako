"""Module « personnes » de « Gérer ma HAKO » : la carte, ajouter, nouveau mot de passe, retirer, annuler.

Immich, Nextcloud et la base d'Immich sont remplacés par de petites classes données au Contexte
(MaisonImmich, MaisonNextcloud, BaseEssai), qui tiennent les comptes en mémoire et notent ce qu'on
leur demande. Leurs réponses sont reconstituées, non relevées : formes lues dans le code d'Immich
v4.0.1 (docs/chantier/preparation/api-immich.md, parties 2 et 8 : UserAdminResponseDto,
usageByUser) et dans celui de Nextcloud 35.0.4 (api-nextcloud.md, partie 1 : user:list
--output=json rend {identifiant : nom affiché}). Reglages, Historique et Travaux sont les vrais, dans
un dossier provisoire ; les travaux tournent dans le fil de l'essai.
"""

import json
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from commun import ID_RESPONSABLE, HorlogeMur

import foyer
import personnes
import photos_export
from contexte import Chemins, Contexte, Echec, Refus
from reglages import Historique, Reglages
from travaux import Travaux

ID_TOM = '3f1e2d4c-5b6a-4789-9abc-def012345678'
ID_ZOE = '9a8b7c6d-5e4f-4321-8fed-cba987654321'
MOTIF_MOT = foyer.MOT_DE_PASSE


class MaisonImmich:
    """ctx.immich : routes d'administration des comptes d'Immich, sur des comptes en mémoire."""

    def __init__(self):
        self.comptes = {}
        self.appels = []
        self.pannes = set()          # (méthode, début du chemin) qui répondent 500
        self.muets = set()           # (méthode, début du chemin) faits, mais dont la réponse se perd
        self.hors_ligne = False      # plus rien ne répond (Immich injoignable)
        self.coupe_apres = set()     # (méthode, début du chemin) faits, puis Immich ne répond plus
        self.statistiques = None     # corps de GET /api/server/statistics ; None : rendu d'après comptes
        self._rang = 0

    def ajouter(self, ident, email, name, admin=False, label=None):
        self._rang += 1
        self.comptes[ident] = {'id': ident, 'email': email, 'name': name, 'isAdmin': admin,
                               'storageLabel': label, 'createdAt': f'2026-12-0{self._rang}T10:00:00.000Z',
                               'deletedAt': None, 'status': 'active'}

    def appel(self, methode, chemin, corps=None, delai=60):
        # Comme comptes.Immich.appel : un délai dépassé devient un Echec, que la demande ait abouti ou non.
        if self.hors_ligne:
            raise Echec(f'Immich injoignable ({methode} admin)')
        reponse = self._repondre(methode, chemin, corps)
        if any(methode == m and chemin.startswith(debut) for m, debut in self.coupe_apres):
            self.hors_ligne = True
        if any(methode == m and chemin.startswith(debut) for m, debut in self.muets | self.coupe_apres):
            raise Echec(f'Immich injoignable ({methode} admin)')
        return reponse

    def _repondre(self, methode, chemin, corps):
        self.appels.append((methode, chemin, corps))
        if any(methode == m and chemin.startswith(debut) for m, debut in self.pannes):
            return 500, {'message': 'Internal server error'}
        if methode == 'GET' and chemin.startswith('/api/admin/users'):
            tous = 'withDeleted=true' in chemin
            return 200, [dict(u) for u in self.comptes.values() if tous or not u['deletedAt']]
        if methode == 'GET' and chemin == '/api/server/statistics':
            if self.statistiques is not None:
                return 200, self.statistiques
            return 200, {'photos': 0, 'videos': 0, 'usage': 0, 'usageByUser': [
                {'userId': u['id'], 'userName': u['name'], 'photos': 0, 'videos': 0, 'usage': 0}
                for u in self.comptes.values()]}
        if methode == 'POST' and chemin == '/api/admin/users':
            pris = {(u['email'], u['storageLabel']) for u in self.comptes.values()}
            if any(corps['email'] == e or corps['storageLabel'] == s for e, s in pris):
                return 400, {'message': 'User exists'}
            ident = str(uuid.uuid4())
            self.ajouter(ident, corps['email'], corps['name'], label=corps['storageLabel'])
            return 201, dict(self.comptes[ident])
        ident = chemin.split('/')[4] if chemin.count('/') >= 4 else ''
        compte = self.comptes.get(ident)
        if compte is None:
            return 404, {'message': 'User not found'}
        if methode == 'PATCH':
            if compte['deletedAt']:
                return 404, {'message': 'User not found'}
            compte.update({cle: valeur for cle, valeur in corps.items() if cle in ('email', 'storageLabel',
                                                                                    'name')})
            return 200, dict(compte)
        if methode == 'DELETE':
            if corps.get('force'):
                del self.comptes[ident]
            else:
                compte.update(deletedAt='2026-12-28T13:00:05.000Z', status='deleted')
            return 200, dict(compte)
        if methode == 'POST' and chemin.endswith('/restore'):
            compte.update(deletedAt=None, status='active')
            return 200, dict(compte)
        return 404, None

    def chemins(self, methode):
        return [chemin for m, chemin, _ in self.appels if m == methode]


class MaisonNextcloud:
    """ctx.nextcloud : occ sur des comptes en mémoire ; le mot de passe arrive par mot= (NC_PASS)."""

    def __init__(self):
        self.comptes = {}            # identifiant → {'nom', 'ferme', 'mot'}
        self.commandes = []          # (arguments, mot donné ?)
        self.pannes = set()          # commandes refusées (« user:add »…)
        self.jetons = {}             # id → (identifiant, nom, mot de passe gardé dans le jeton)
        self.types = {}              # id → type du jeton (1 si absent ; 2 : effacement à distance)
        self.delete_muet = False     # user:auth-tokens:delete répond sans rien retirer
        self._suivant = 10
        self.add_puis_trop_long = False   # auth-tokens:add crée le jeton puis « dépasse son délai »

    def occ(self, *arguments, mot=None, quoi='occ'):
        self.commandes.append((arguments, mot is not None))
        commande = arguments[0]
        if commande in self.pannes:
            raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
        cible = arguments[-1]
        if commande == 'user:list':
            return json.dumps({uid: c['nom'] for uid, c in self.comptes.items()})
        if commande == 'user:auth-tokens:add':
            # Comme Nextcloud 35 : un jeton fait avec le mot de passe le recopie dans tous les autres.
            if cible not in self.comptes or ('--password-from-env' in arguments
                                             and mot != self.comptes[cible]['mot']):
                raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
            avec_mot = '--password-from-env' in arguments and mot is not None
            self._suivant += 1
            self.jetons[self._suivant] = (cible, arguments[arguments.index('--name') + 1],
                                          mot if avec_mot else None)
            if self.add_puis_trop_long:
                raise Echec(f'Nextcloud : {quoi} trop long')
            if avec_mot:
                for i, (compte, nom, _) in list(self.jetons.items()):
                    if compte == cible:
                        self.jetons[i] = (compte, nom, mot)
            return f'app password:\n{"S" * 72}\n'
        if commande == 'user:auth-tokens:list':
            return json.dumps([{'id': i, 'name': nom, 'type': self.types.get(i, 1)}
                               for i, (compte, nom, _) in self.jetons.items() if compte == cible])
        if commande == 'user:auth-tokens:delete':
            if not self.delete_muet and self.jetons.get(int(arguments[2]), ('',))[0] == arguments[1]:
                del self.jetons[int(arguments[2])]
            return ''
        if commande == 'user:add':
            if cible in self.comptes or mot is None:
                raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
            nom = arguments[arguments.index('--display-name') + 1]
            self.comptes[cible] = {'nom': nom, 'ferme': False, 'mot': mot}
        elif commande in ('user:resetpassword', 'user:disable', 'user:enable', 'user:delete'):
            if cible not in self.comptes:
                raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
            if commande == 'user:resetpassword':
                self.comptes[cible]['mot'] = mot
            elif commande == 'user:delete':
                del self.comptes[cible]
            else:
                self.comptes[cible]['ferme'] = commande == 'user:disable'
        return ''

    def noms(self):
        return [arguments[0] for arguments, _ in self.commandes]

    def appareil(self, identifiant, mot):
        """Un appareil déjà connecté : un jeton qui garde une copie du mot de passe (ou None, QR code)."""
        self._suivant += 1
        self.jetons[self._suivant] = (identifiant, 'Téléphone', mot)
        return self._suivant

    def refuse(self, ident):
        """Le jeton serait refusé à sa vérification : il garde un mot de passe qui n'est plus le bon."""
        compte, _, mot = self.jetons[ident]
        return mot is not None and mot != self.comptes[compte]['mot']


class BaseEssai:
    """La base d'Immich vue par ctx.immich_sql : derniers envois, état d'un compte."""

    def __init__(self, immich):
        self.immich = immich
        self.envois = []
        self.panne = False
        self.sessions = {}           # id du compte d'Immich → empreintes des jetons de ses sessions

    def lire(self, requete, *valeurs, **nommees):
        if self.panne:
            raise Echec('base des photos : requête refusée (code 2)')
        if requete == personnes.SQL_ENVOIS:
            return list(self.envois)
        if requete == personnes.SQL_ETAT:
            compte = self.immich.comptes.get(nommees['id'])
            return [] if compte is None else [['f' if compte['deletedAt'] else 't']]
        raise AssertionError('requête inattendue')

    def cle(self, id_compte, permissions, nom='gestion'):
        raise AssertionError('le module personnes n’utilise pas de clé temporaire')

    def fermer_sessions(self, id_compte, garder):
        if self.panne:
            raise Echec('base des photos : requête refusée (code 2)')
        avant = self.sessions.get(id_compte, [])
        self.sessions[id_compte] = [e for e in avant if e == garder]
        return len(avant) - len(self.sessions[id_compte])


EMPREINTE_PAGE = 'ab' * 32      # empreinte du jeton d'Immich de la session de « Gérer ma HAKO »


class SessionEssai:
    def __init__(self, immich):
        immich.empreinte = EMPREINTE_PAGE
        self.immich = immich
        self.id_compte = ID_RESPONSABLE
        self.prenom = 'Léa'


class Personnes(unittest.TestCase):
    def setUp(self):
        personnes._SUSPENS.clear()
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        self.chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        self.chemins.gestion.mkdir(parents=True)
        (self.chemins.immich / 'library' / 'library').mkdir(parents=True)
        self.horloge = HorlogeMur()
        self.lignes = []
        self.immich = MaisonImmich()
        self.immich.ajouter(ID_RESPONSABLE, 'lea@hako.local', 'Léa', admin=True, label='lea')
        self.immich.ajouter(ID_TOM, 'tom@hako.local', 'Tom', label='tom')
        self.nextcloud = MaisonNextcloud()
        for uid, nom in (('lea@hako.local', 'Léa'), ('tom@hako.local', 'Tom')):
            self.nextcloud.comptes[uid] = {'nom': nom, 'ferme': False, 'mot': None}
        self.base = BaseEssai(self.immich)
        self.reglages = Reglages(self.chemins.gestion / 'reglages.json')
        self.historique = Historique(self.chemins.gestion / 'journal.json', self.horloge)
        self.travaux = Travaux(self.chemins.gestion / 'travaux.json', self.horloge, self.lignes.append,
                               demarrer_fil=lambda cible: cible())

    def tearDown(self):
        self.dossier.cleanup()

    def ctx(self, session=True):
        return Contexte(base=self.base, docker=None, nextcloud=self.nextcloud, reglages=self.reglages,
                        historique=self.historique, travaux=self.travaux, disques=None,
                        chemins=self.chemins, horloge=self.horloge, journal=self.lignes.append,
                        session=SessionEssai(self.immich) if session else None)

    def agir(self, action, element=None, **champs):
        return personnes.agir(self.ctx(), personnes.CARTE, action, element, champs)

    def mots_historique(self):
        return [ligne['mot'] for ligne in reversed(self.historique.dernieres(100))]

    def assert_journal_propre(self, *secrets):
        texte = '\n'.join(self.lignes) + json.dumps(self.historique.dernieres(100), ensure_ascii=False)
        for interdit in ('Léa', 'Tom', 'Zoé', 'lea', 'tom', 'zoe', *secrets):
            self.assertNotIn(interdit, texte)

    # La carte ------------------------------------------------------------------------------------

    def test_carte_responsable_d_abord_avec_place_et_derniers_envois(self):
        self.immich.statistiques = {'usageByUser': [
            {'userId': ID_RESPONSABLE, 'photos': 1204, 'videos': 56, 'usage': 12_400_000_000},
            {'userId': ID_TOM, 'photos': 0, 'videos': 0, 'usage': 0}]}
        il_y_a_3_jours = int((self.horloge() - timedelta(days=3)).timestamp())
        self.base.envois = [[ID_RESPONSABLE, str(il_y_a_3_jours)]]
        carte, = personnes.cartes(self.ctx())
        self.assertEqual(carte['id'], 'personnes')
        self.assertEqual([e['titre'] for e in carte['elements']], ['Léa', 'Tom'])
        lea, tom = carte['elements']
        self.assertIn('Personne responsable de la HAKO.', lea['texte'])
        self.assertIn('1\u202f204 photos et 56 vidéos (12\u00a0Go).', lea['texte'])
        self.assertIn('Dernières photos reçues\u00a0: il y a 3\u00a0jours.', lea['texte'])
        self.assertIn('Aucune photo pour l’instant.', tom['texte'])
        self.assertEqual([a['id'] for a in lea['actions']], ['mot_de_passe', 'deconnecter'])
        self.assertEqual([a['id'] for a in tom['actions']], ['mot_de_passe', 'deconnecter', 'retirer'])
        self.assertEqual(tom['actions'][2]['confirmer']['taper'], 'Tom')
        # Les grosses actions partent après le compte à rebours de la page (« Annuler »).
        self.assertEqual([a.get('annulable') for a in tom['actions']],
                         ['Nouveau mot de passe pour Tom', 'Déconnexion des appareils de Tom', 'Retrait de Tom'])
        self.assertIn('Cette page reste ouverte.', lea['actions'][1]['confirmer']['texte'])
        self.assertNotIn('Cette page', tom['actions'][1]['confirmer']['texte'])
        self.assertEqual([a['id'] for a in carte['actions']], ['ajouter'])
        json.dumps(carte)

    def test_retirer_dit_comment_copier_ses_photos_avant(self):
        # Le chemin écrit est celui de la carte de photos_export : titre de la carte, puis le choix.
        self.immich.ajouter(ID_ZOE, 'tom2@hako.local', 'Tom', label='tom2')
        carte, = personnes.cartes(self.ctx())
        tom = carte['elements'][1]
        texte = tom['actions'][2]['confirmer']['texte']
        self.assertIn('Pensez à copier ses photos avant\u00a0: branchez une clé ou un disque, puis dans '
                      'Photos, «\u00a0Copier des photos sur ce disque\u00a0», «\u00a0Toutes les photos de '
                      'Tom (tom)\u00a0».', texte)
        self.assertIn('Copier des photos sur ce disque', photos_export.TITRE_CARTE)
        self.assertNotIn('Tout copier', texte)

    def test_carte_sans_statistiques_ni_base(self):
        self.immich.pannes.add(('GET', '/api/server/statistics'))
        self.base.panne = True
        carte, = personnes.cartes(self.ctx())
        self.assertEqual(len(carte['elements']), 2)
        self.assertNotIn('photo', carte['elements'][1]['texte'])
        self.assert_journal_propre()

    def test_carte_pleine_sans_ajouter(self):
        for rang in range(foyer.MAX_PERSONNES - 2):
            self.immich.ajouter(str(uuid.uuid4()), f'p{rang}@hako.local', f'P{rang}')
        carte, = personnes.cartes(self.ctx())
        self.assertEqual(carte['actions'], [])
        self.assertIn('le plus grand nombre possible', carte['texte'])

    def test_pas_de_carte_sans_session(self):
        self.assertEqual(personnes.cartes(self.ctx(session=False)), [])

    # Ajouter -------------------------------------------------------------------------------------

    def test_ajouter_cree_les_deux_comptes_et_rend_la_fiche(self):
        reponse = self.agir('ajouter', prenom='  Zoé  ')
        creation = next(c for m, ch, c in self.immich.appels if m == 'POST' and ch == '/api/admin/users')
        self.assertEqual(creation['email'], 'zoe@hako.local')
        self.assertEqual(creation['storageLabel'], 'zoe')
        self.assertFalse(creation['shouldChangePassword'])
        self.assertFalse(creation['notify'])
        mot = creation['password']
        self.assertRegex(mot, MOTIF_MOT)
        self.assertEqual(self.nextcloud.comptes['zoe@hako.local']['mot'], mot)
        ajout, = [a for a, donne in self.nextcloud.commandes if a[0] == 'user:add']
        self.assertNotIn(mot, ajout)
        self.assertIn('--password-from-env', ajout)
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in reponse['fiche']['lignes']}
        self.assertEqual(lignes, {'Prénom': 'Zoé', 'Identifiant': 'zoe@hako.local', 'Mot de passe': mot,
                                  'Mes photos': 'http://hako-photos.local',
                                  'Mes fichiers': 'http://hako-fichiers.local'})
        self.assertIn('Zoé a son compte', reponse['message'])
        self.assertIs(reponse['fiche']['unique'], True)
        self.assertEqual(self.mots_historique(), ['personne ajoutée'])
        self.assert_journal_propre(mot)

    def test_ajouter_meme_prenom_prend_un_identifiant_libre(self):
        # « lea2 » est pris dans Nextcloud seulement, « lea3 » a déjà un dossier de photos.
        self.nextcloud.comptes['lea2@hako.local'] = {'nom': 'Léa', 'ferme': False, 'mot': None}
        (self.chemins.immich / 'library' / 'library' / 'lea3').mkdir()
        reponse = self.agir('ajouter', prenom='Léa')
        self.assertIn('lea4@hako.local', reponse['message'])

    def test_ajouter_defait_les_photos_si_les_fichiers_refusent(self):
        self.nextcloud.pannes.add('user:add')
        with self.assertRaises(Refus) as refus:
            self.agir('ajouter', prenom='Zoé')
        self.assertEqual(refus.exception.statut, 500)
        self.assertIn('Rien n’a été changé', refus.exception.message)
        self.assertEqual(sorted(u['email'] for u in self.immich.comptes.values()),
                         ['lea@hako.local', 'tom@hako.local'])
        renommage = next(c for m, ch, c in self.immich.appels if m == 'PATCH')
        self.assertTrue(renommage['email'].startswith('retire-'))
        self.assertIsNone(renommage['storageLabel'])
        self.assertEqual(self.mots_historique(), [])
        self.assert_journal_propre()

    def test_ajouter_refuse_un_prenom_vide_ou_hors_regles(self):
        for brut, debut in (('   ', 'Tapez un prénom.'), ('Zoé2', 'Écrivez seulement des lettres'),
                            ('a' * 41, 'Ce prénom est trop long')):
            with self.subTest(brut=brut), self.assertRaises(Refus) as refus:
                self.agir('ajouter', prenom=brut)
            self.assertEqual(refus.exception.statut, 400)
            self.assertTrue(refus.exception.message.startswith(debut))
        self.assertEqual(self.immich.chemins('POST'), [])

    def test_ajouter_refuse_au_dela_de_huit(self):
        for rang in range(foyer.MAX_PERSONNES - 2):
            self.immich.ajouter(str(uuid.uuid4()), f'p{rang}@hako.local', f'P{rang}')
        with self.assertRaises(Refus) as refus:
            self.agir('ajouter', prenom='Zoé')
        self.assertEqual(refus.exception.code, 'plein')

    # Nouveau mot de passe ------------------------------------------------------------------------

    def test_nouveau_mot_de_passe_dans_les_deux_applications(self):
        reponse = self.agir('mot_de_passe', ID_TOM)
        mot = self.nextcloud.comptes['tom@hako.local']['mot']
        self.assertRegex(mot, MOTIF_MOT)
        patch = next(c for m, ch, c in self.immich.appels if m == 'PATCH' and ch.endswith(ID_TOM))
        self.assertEqual(patch, {'password': mot, 'shouldChangePassword': False})
        self.assertIn(['user:resetpassword', '--password-from-env', 'tom@hako.local'],
                      [list(a) for a, donne in self.nextcloud.commandes if donne])
        self.assertIn('Les téléphones déjà connectés le restent.', reponse['fiche']['note'])
        self.assertIs(reponse['fiche']['unique'], True)
        self.assertEqual(self.mots_historique(), ['nouveau mot de passe donné'])
        self.assert_journal_propre(mot)

    def test_nouveau_mot_de_passe_a_moitie_puis_fini_avec_le_meme(self):
        self.immich.pannes.add(('PATCH', '/api/admin/users/'))
        with self.assertRaises(Refus) as refus:
            self.agir('mot_de_passe', ID_TOM)
        self.assertEqual(refus.exception.code, 'a_moitie')
        premier = self.nextcloud.comptes['tom@hako.local']['mot']
        self.immich.pannes.clear()
        reponse = self.agir('mot_de_passe', ID_TOM)
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in reponse['fiche']['lignes']}
        self.assertEqual(lignes['Mot de passe'], premier)
        self.assertEqual(personnes._SUSPENS, {})

    def test_nouveau_mot_de_passe_garde_les_appareils_connectes(self):
        ancien = self.nextcloud.comptes['tom@hako.local']['mot'] = 'ancien-mot'
        tape = self.nextcloud.appareil('tom@hako.local', ancien)
        qr = self.nextcloud.appareil('tom@hako.local', None)
        reponse = self.agir('mot_de_passe', ID_TOM)
        self.assertFalse(self.nextcloud.refuse(tape))
        self.assertFalse(self.nextcloud.refuse(qr))
        self.assertEqual(sorted(self.nextcloud.jetons), [tape, qr])   # le provisoire est retiré
        self.assertIn(f'{personnes.TELEPHONES_RESTENT} {personnes.TELEPHONES_SECOURS} Notez',
                      reponse['fiche']['note'])
        noms = self.nextcloud.noms()
        self.assertLess(noms.index('user:resetpassword'), noms.index('user:auth-tokens:add'))
        self.assertLess(noms.index('user:auth-tokens:add'), noms.index('user:auth-tokens:delete'))
        mot = self.nextcloud.comptes['tom@hako.local']['mot']
        self.assert_journal_propre(mot)
        self.assert_journal_propre('S' * 72)

    def test_nouveau_mot_de_passe_appareils_pas_mis_a_jour(self):
        self.nextcloud.comptes['tom@hako.local']['mot'] = 'ancien-mot'
        tape = self.nextcloud.appareil('tom@hako.local', 'ancien-mot')
        self.nextcloud.pannes.add('user:auth-tokens:add')
        reponse = self.agir('mot_de_passe', ID_TOM)
        self.assertTrue(self.nextcloud.refuse(tape))
        self.assertIn(personnes.TELEPHONES_SECOURS, reponse['fiche']['note'])
        self.assertNotIn(personnes.TELEPHONES_RESTENT, reponse['fiche']['note'])
        self.assertTrue(any('appareils pas mis à jour' in ligne for ligne in self.lignes))
        self.assertEqual(self.mots_historique(), ['nouveau mot de passe donné'])

    def test_nouveau_mot_de_passe_add_trop_long(self):
        self.nextcloud.comptes['tom@hako.local']['mot'] = 'ancien-mot'
        self.nextcloud.add_puis_trop_long = True
        reponse = self.agir('mot_de_passe', ID_TOM)
        self.assertEqual([n for c, n, _ in self.nextcloud.jetons.values()], [])   # provisoire retiré
        self.assertNotIn(personnes.TELEPHONES_RESTENT, reponse['fiche']['note'])
        self.assertIn(personnes.TELEPHONES_SECOURS, reponse['fiche']['note'])

    def test_nouveau_mot_de_passe_retire_un_provisoire_reste(self):
        self.nextcloud.jetons[5] = ('tom@hako.local', personnes.NOM_RATTRAPAGE, 'vieux')
        self.nextcloud.jetons[6] = ('lea@hako.local', personnes.NOM_RATTRAPAGE, 'vieux')
        self.agir('mot_de_passe', ID_TOM)
        self.assertEqual([n for c, n, _ in self.nextcloud.jetons.values() if c == 'tom@hako.local'], [])
        self.assertIn(6, self.nextcloud.jetons)                       # pas celui d'une autre personne

    def test_nouveau_mot_de_passe_provisoire_pas_retire(self):
        self.nextcloud.pannes.add('user:auth-tokens:list')
        reponse = self.agir('mot_de_passe', ID_TOM)
        self.assertIn(personnes.TELEPHONES_RESTENT, reponse['fiche']['note'])
        self.assertTrue(any('mot de passe provisoire pas retiré' in ligne for ligne in self.lignes))

    # Déconnecter ses appareils -----------------------------------------------------------------------

    def test_deconnecter_coupe_photos_et_fichiers_d_une_seule_personne(self):
        import telephones
        self.base.sessions = {ID_TOM: ['01' * 32, '02' * 32], ID_RESPONSABLE: ['03' * 32]}
        self.nextcloud.comptes['tom@hako.local']['mot'] = 'mot-de-tom'
        tape = self.nextcloud.appareil('tom@hako.local', 'mot-de-tom')
        qr = self.nextcloud.appareil('tom@hako.local', None)
        efface = self.nextcloud.appareil('tom@hako.local', None)
        self.nextcloud.types[efface] = telephones.TYPE_EFFACEMENT
        de_lea = self.nextcloud.appareil('lea@hako.local', None)
        quand = self.horloge().isoformat(timespec='seconds')   # tout neuf, mais son jeton est connu
        self.reglages.ecrire(telephones.CLE_JETONS, [
            {'compte': 'tom@hako.local', 'jeton': qr, 'nom': telephones.PREFIXE + ' le 1er', 'cree': quand},
            {'compte': 'lea@hako.local', 'jeton': de_lea, 'nom': telephones.PREFIXE + ' le 2', 'cree': quand},
            # Création trop longue (occ add continue dans le conteneur) : son jeton viendra peut-être.
            {'compte': 'tom@hako.local', 'jeton': None, 'nom': telephones.PREFIXE + ' le 3', 'cree': quand}])
        reponse = self.agir('deconnecter', ID_TOM)
        self.assertEqual(reponse, {'message': 'Les appareils de Tom sont déconnectés. Pour s’en servir de '
                                              'nouveau, il faudra se reconnecter avec son mot de passe.'})
        self.assertEqual(self.base.sessions[ID_TOM], [])
        self.assertEqual(self.base.sessions[ID_RESPONSABLE], ['03' * 32])
        self.assertEqual(sorted(self.nextcloud.jetons), sorted([efface, de_lea]))
        self.assertNotIn(tape, self.nextcloud.jetons)
        self.assertEqual(self.nextcloud.comptes['tom@hako.local']['mot'], 'mot-de-tom')   # inchangé
        self.assertEqual([(r['compte'], r['jeton']) for r in telephones.releves(self.ctx())],
                         [('lea@hako.local', de_lea), ('tom@hako.local', None)])
        self.assertEqual(self.mots_historique(), ['appareils déconnectés'])
        self.assertEqual(self.historique.dernieres(1)[0]['nombres'], {'photos': 2, 'fichiers': 2})
        self.assert_journal_propre('mot-de-tom')

    def test_deconnecter_la_responsable_garde_cette_page(self):
        self.base.sessions = {ID_RESPONSABLE: [EMPREINTE_PAGE, '04' * 32]}
        self.agir('deconnecter', ID_RESPONSABLE)
        self.assertEqual(self.base.sessions[ID_RESPONSABLE], [EMPREINTE_PAGE])

    def test_deconnecter_sans_appareil(self):
        reponse = self.agir('deconnecter', ID_TOM)
        self.assertEqual(reponse, {'message': 'Aucun appareil de Tom n’était connecté.'})

    def test_deconnecter_photos_refusees_ne_touche_pas_aux_fichiers(self):
        self.base.panne = True
        jeton = self.nextcloud.appareil('tom@hako.local', None)
        with self.assertRaises(Refus) as refus:
            self.agir('deconnecter', ID_TOM)
        self.assertEqual(refus.exception.code, 'echec')
        self.assertIn(jeton, self.nextcloud.jetons)
        self.assertEqual(self.mots_historique(), [])
        self.assert_journal_propre()

    def test_deconnecter_fichiers_a_moitie_puis_fini(self):
        self.base.sessions = {ID_TOM: ['01' * 32]}
        jeton = self.nextcloud.appareil('tom@hako.local', None)
        self.nextcloud.delete_muet = True        # delete répond, mais rien n'est parti : la relecture le voit
        with self.assertRaises(Refus) as refus:
            self.agir('deconnecter', ID_TOM)
        self.assertEqual(refus.exception.code, 'a_moitie')
        self.assertEqual(self.base.sessions[ID_TOM], [])
        self.nextcloud.delete_muet = False
        self.nextcloud.pannes = {'user:auth-tokens:list'}
        with self.assertRaises(Refus) as refus:
            self.agir('deconnecter', ID_TOM)
        self.assertEqual(refus.exception.code, 'a_moitie')
        self.nextcloud.pannes = set()
        self.agir('deconnecter', ID_TOM)
        self.assertNotIn(jeton, self.nextcloud.jetons)
        self.assertEqual(self.mots_historique(), ['appareils déconnectés'])
        self.assert_journal_propre()

    def test_lignes_des_appareils_passent_dans_le_rapport(self):
        import boitier
        for panne in ('user:auth-tokens:add', 'user:auth-tokens:list', 'user:auth-tokens:delete'):
            self.lignes.clear()
            self.nextcloud.pannes = {panne}
            self.nextcloud.jetons[90] = ('tom@hako.local', personnes.NOM_RATTRAPAGE, None)
            self.agir('mot_de_passe', ID_TOM)
            lignes = [ligne for ligne in self.lignes if 'attention' in ligne]
            self.assertTrue(lignes, panne)
            for ligne in lignes:
                self.assertEqual(boitier.filtrer_message(ligne), ligne)
        self.lignes.clear()
        self.nextcloud.pannes = set()
        self.nextcloud.occ = lambda *a, **k: 'pas du json' if a[0] == 'user:auth-tokens:list' else \
            MaisonNextcloud.occ(self.nextcloud, *a, **k)
        self.agir('mot_de_passe', ID_TOM)
        self.assertEqual([boitier.filtrer_message(ligne) for ligne in self.lignes if 'attention' in ligne],
                         ['attention : personnes : mot de passe provisoire pas retiré (liste illisible)'])

    def test_nouveau_mot_de_passe_compte_des_fichiers_refait_sans_mise_a_jour(self):
        del self.nextcloud.comptes['tom@hako.local']
        reponse = self.agir('mot_de_passe', ID_TOM)
        self.assertNotIn('user:auth-tokens:add', self.nextcloud.noms())
        self.assertIn(personnes.TELEPHONES_RESTENT, reponse['fiche']['note'])

    def test_nouveau_mot_de_passe_de_la_responsable(self):
        reponse = self.agir('mot_de_passe', ID_RESPONSABLE)
        self.assertIn('Gérer ma HAKO', reponse['fiche']['note'])

    def test_nouveau_mot_de_passe_refuse_par_les_fichiers(self):
        self.nextcloud.pannes.add('user:resetpassword')
        with self.assertRaises(Refus) as refus:
            self.agir('mot_de_passe', ID_TOM)
        self.assertIn('L’ancien marche toujours.', refus.exception.message)
        self.assertEqual(self.immich.chemins('PATCH'), [])

    # Retirer et annuler --------------------------------------------------------------------------

    def test_retirer_puis_annuler(self):
        reponse = self.agir('retirer', ID_TOM)
        self.assertIn('4 janvier', reponse['message'])
        suppression = next(c for m, ch, c in self.immich.appels if m == 'DELETE')
        self.assertEqual(suppression, {'force': False})
        self.assertTrue(self.immich.comptes[ID_TOM]['deletedAt'])
        self.assertTrue(self.nextcloud.comptes['tom@hako.local']['ferme'])
        retrait, = personnes.retraits(self.ctx())
        self.assertEqual((retrait['id'], retrait['identifiant']), (ID_TOM, 'tom@hako.local'))
        # La carte montre Tom à part, avec « Annuler le retrait ».
        carte, = personnes.cartes(self.ctx())
        tom = carte['elements'][-1]
        self.assertEqual(tom['etat']['phrase'], 'Retrait prévu le 4 janvier 2027.')
        self.assertEqual([a['id'] for a in tom['actions']], ['annuler'])
        a_faire, = personnes.a_faire(self.ctx(session=False))
        self.assertEqual(a_faire['titre'], 'Une personne sera retirée dans 7\u00a0jours.')
        self.agir('annuler', ID_TOM)
        self.assertIsNone(self.immich.comptes[ID_TOM]['deletedAt'])
        self.assertFalse(self.nextcloud.comptes['tom@hako.local']['ferme'])
        self.assertEqual(personnes.retraits(self.ctx()), [])
        self.assertEqual(personnes.a_faire(self.ctx(session=False)), [])
        self.assertEqual(self.mots_historique(), ['personne retirée', 'retrait annulé'])
        self.assert_journal_propre()

    def test_retirer_ferme_les_fichiers_meme_si_l_adresse_a_change(self):
        # Chacun peut changer son adresse dans Mes photos : le compte des fichiers se retrouve par
        # l'étiquette de rangement, que seul un administrateur change.
        self.immich.comptes[ID_TOM]['email'] = 'autre@exemple.fr'
        self.agir('retirer', ID_TOM)
        self.assertTrue(self.nextcloud.comptes['tom@hako.local']['ferme'])
        retrait, = personnes.retraits(self.ctx())
        self.assertEqual(retrait['identifiant'], 'tom@hako.local')

    def test_compte_sans_etiquette_refuse_les_gestes(self):
        self.immich.comptes[ID_TOM]['storageLabel'] = None
        for action in ('retirer', 'mot_de_passe', 'deconnecter'):
            with self.assertRaises(Refus) as refus:
                self.agir(action, ID_TOM)
            self.assertEqual(refus.exception.code, 'hors_hako')
        self.assertEqual(self.immich.chemins('DELETE'), [])
        self.assertFalse(self.nextcloud.comptes['tom@hako.local']['ferme'])

    def test_retirer_la_responsable_refuse(self):
        with self.assertRaises(Refus) as refus:
            self.agir('retirer', ID_RESPONSABLE)
        self.assertEqual(refus.exception.code, 'responsable')
        self.assertEqual(self.immich.chemins('DELETE'), [])

    def test_retirer_defait_si_les_fichiers_refusent(self):
        self.nextcloud.pannes.add('user:disable')
        with self.assertRaises(Refus) as refus:
            self.agir('retirer', ID_TOM)
        self.assertEqual(refus.exception.code, 'echec')
        self.assertIsNone(self.immich.comptes[ID_TOM]['deletedAt'])
        self.assertEqual(personnes.retraits(self.ctx()), [])

    def test_retirer_sans_reponse_mais_fait_reste_annulable(self):
        # Le retrait est fait dans Immich, mais la réponse se perd : la note reste, les fichiers sont fermés,
        # et la carte offre « Annuler le retrait » (sinon les photos partiraient dans 7 jours sans rien dire).
        self.immich.muets.add(('DELETE', '/api/admin/users/'))
        reponse = self.agir('retirer', ID_TOM)
        self.assertIn('ne peut plus se connecter', reponse['message'])
        self.assertTrue(self.nextcloud.comptes['tom@hako.local']['ferme'])
        self.assertEqual([r['id'] for r in personnes.retraits(self.ctx())], [ID_TOM])
        carte, = personnes.cartes(self.ctx())
        self.assertEqual([a['id'] for a in carte['elements'][-1]['actions']], ['annuler'])
        self.assert_journal_propre()

    def test_retirer_sans_reponse_et_immich_muet_garde_la_note(self):
        self.immich.coupe_apres.add(('DELETE', '/api/admin/users/'))
        with self.assertRaises(Refus) as refus:
            self.agir('retirer', ID_TOM)
        self.assertEqual(refus.exception.code, 'a_verifier')
        self.assertEqual([r['id'] for r in personnes.retraits(self.ctx())], [ID_TOM])
        self.assertFalse(self.nextcloud.comptes['tom@hako.local']['ferme'])

    def test_retirer_refuse_par_immich_oublie_la_note(self):
        self.immich.pannes.add(('DELETE', '/api/admin/users/'))
        with self.assertRaises(Refus) as refus:
            self.agir('retirer', ID_TOM)
        self.assertEqual(refus.exception.code, 'echec')
        self.assertEqual(personnes.retraits(self.ctx()), [])
        self.assertEqual(personnes.a_faire(self.ctx(session=False)), [])

    def test_annuler_sans_reponse_mais_fait_rouvre_les_fichiers(self):
        self.agir('retirer', ID_TOM)
        self.immich.muets.add(('POST', f'/api/admin/users/{ID_TOM}/restore'))
        self.agir('annuler', ID_TOM)
        self.assertIsNone(self.immich.comptes[ID_TOM]['deletedAt'])
        self.assertFalse(self.nextcloud.comptes['tom@hako.local']['ferme'])
        self.assertEqual(personnes.retraits(self.ctx()), [])

    def test_ajouter_sans_reponse_mais_cree_est_defait(self):
        self.immich.muets.add(('POST', '/api/admin/users'))
        with self.assertRaises(Refus) as refus:
            self.agir('ajouter', prenom='Zoé')
        self.assertEqual(refus.exception.code, 'echec')
        self.assertEqual(sorted(u['email'] for u in self.immich.comptes.values()),
                         ['lea@hako.local', 'tom@hako.local'])
        self.assertNotIn('zoe@hako.local', self.nextcloud.comptes)
        self.assert_journal_propre()

    def test_element_perime(self):
        with self.assertRaises(Refus) as refus:
            self.agir('mot_de_passe', ID_ZOE)
        self.assertEqual(refus.exception.code, 'perime')

    # Veille : effacement passé 7 jours -------------------------------------------------------------

    def test_veille_efface_les_fichiers_passe_sept_jours(self):
        self.agir('retirer', ID_TOM)
        personnes.veille(self.ctx(session=False), self.horloge())
        self.assertNotIn('user:delete', self.nextcloud.noms())
        self.horloge.avancer(7 * 24 * 3600 + 60)
        self.assertEqual(personnes.a_faire(self.ctx(session=False)), [])
        personnes.veille(self.ctx(session=False), self.horloge())
        self.assertNotIn('tom@hako.local', self.nextcloud.comptes)
        self.assertEqual(personnes.retraits(self.ctx()), [])
        self.assertEqual(self.travaux.dernier('personnes')['resultat'], 'fini')
        self.assertEqual(self.mots_historique(), ['personne retirée', 'personne effacée'])
        self.assert_journal_propre()

    def test_veille_rouvre_si_les_photos_ont_ete_rendues(self):
        self.agir('retirer', ID_TOM)
        self.immich.comptes[ID_TOM]['deletedAt'] = None   # rendu dans Immich, hors de la HAKO
        self.horloge.avancer(8 * 24 * 3600)
        personnes.veille(self.ctx(session=False), self.horloge())
        self.assertFalse(self.nextcloud.comptes['tom@hako.local']['ferme'])
        self.assertEqual(personnes.retraits(self.ctx()), [])

    def test_veille_attend_apres_un_effacement_rate(self):
        self.agir('retirer', ID_TOM)
        self.horloge.avancer(8 * 24 * 3600)
        self.nextcloud.pannes.add('user:delete')
        personnes.veille(self.ctx(session=False), self.horloge())
        self.assertEqual(self.travaux.dernier('personnes')['resultat'], 'rate')
        self.nextcloud.pannes.clear()
        self.horloge.avancer(60)
        personnes.veille(self.ctx(session=False), self.horloge())
        self.assertIn('tom@hako.local', self.nextcloud.comptes)
        self.horloge.avancer(30 * 60)
        personnes.veille(self.ctx(session=False), self.horloge())
        self.assertNotIn('tom@hako.local', self.nextcloud.comptes)


class Textes(unittest.TestCase):
    MAINTENANT = datetime(2026, 12, 28, 14, 0, tzinfo=timezone(timedelta(hours=1)))

    def test_quand_lisible(self):
        for jours, attendu in ((0, 'aujourd’hui'), (1, 'hier'), (3, 'il y a 3\u00a0jours'),
                               (75, 'il y a 2\u00a0mois'), (400, 'il y a 1\u00a0an'),
                               (800, 'il y a 2\u00a0ans')):
            with self.subTest(jours=jours):
                self.assertEqual(personnes.quand_lisible(self.MAINTENANT - timedelta(days=jours),
                                                         self.MAINTENANT), attendu)

    def test_jour_lisible(self):
        nouvel_an = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.assertEqual(personnes.jour_lisible(nouvel_an, self.MAINTENANT), '1er janvier 2027')
        self.assertEqual(personnes.jour_lisible(datetime(2026, 12, 30, tzinfo=timezone.utc), self.MAINTENANT),
                         '30 décembre')

    def test_carte_a_faire_sans_prenom(self):
        retraits = [{'id': ID_TOM, 'identifiant': 'tom@hako.local', 'date': '2026-12-25T10:00:00+01:00'},
                    {'id': ID_ZOE, 'identifiant': 'zoe@hako.local', 'date': '2026-12-27T10:00:00+01:00'}]
        carte = personnes.carte_a_faire(retraits, self.MAINTENANT)
        self.assertEqual(carte['titre'], '2\u00a0personnes seront retirées, la première dans 4\u00a0jours.')
        self.assertEqual(carte['lien'], '/gerer/#personnes')
        self.assertNotIn('tom', json.dumps(carte))
        self.assertIsNone(personnes.carte_a_faire([], self.MAINTENANT))

    def test_retraits_abimes_oublies(self):
        bon = {'id': ID_TOM, 'identifiant': 'tom@hako.local', 'date': '2026-12-25T10:00:00+01:00'}
        valeur = [bon, dict(bon), {'id': 'pas-un-uuid', 'identifiant': 'a@hako.local', 'date': bon['date']},
                  {'id': ID_ZOE, 'identifiant': '-x', 'date': bon['date']}, 'texte']
        self.assertEqual(personnes.lire_retraits(valeur), [bon])
        self.assertEqual(personnes.lire_retraits({'id': ID_TOM}), [])

    def test_statistiques_et_envois_hors_format_ecartes(self):
        corps = {'usageByUser': [{'userId': ID_TOM, 'photos': 3, 'videos': 1, 'usage': 9},
                                 {'userId': ID_ZOE, 'photos': True, 'videos': 0, 'usage': 0},
                                 {'userId': 'x', 'photos': 1, 'videos': 0, 'usage': 0}]}
        self.assertEqual(personnes.lire_statistiques(corps), {ID_TOM: (3, 1, 9)})
        self.assertEqual(personnes.lire_statistiques(None), {})
        envois = personnes.lire_envois([[ID_TOM, '1766930000'], [ID_ZOE, ''], ['x', '1']])
        self.assertEqual(list(envois), [ID_TOM])

    def test_libelle_personne_distingue_les_memes_prenoms(self):
        lea = {'id': ID_RESPONSABLE, 'email': 'lea@hako.local', 'name': 'Léa'}
        lea2 = {'id': ID_TOM, 'email': 'lea2@hako.local', 'name': 'léa'}
        zoe = {'id': ID_ZOE, 'email': 'zoe@hako.local', 'name': 'Zoé'}
        tous = [lea, lea2, zoe]
        self.assertEqual([personnes.libelle_personne(u, tous) for u in tous],
                         ['Léa (lea)', 'léa (lea2)', 'Zoé'])
        self.assertEqual(personnes.libelle_personne(lea, [lea, zoe]), 'Léa')

    def test_choisir_identifiant(self):
        self.assertEqual(personnes.choisir_identifiant('Léa', set(), set()), 'lea@hako.local')
        self.assertEqual(personnes.choisir_identifiant('Léa', {'lea@hako.local'}, {'lea2'}),
                         'lea3@hako.local')
        self.assertIsNone(personnes.choisir_identifiant('Léa', set(), set(), lambda etiquette: True))


if __name__ == '__main__':
    unittest.main()
