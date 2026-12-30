"""Module « telephones » de « Gérer ma HAKO » : connecter un téléphone par un QR code, déconnecter, relevé.

Immich est celui des essais des personnes (MaisonImmich) ; Nextcloud est remplacé par NextcloudJetons,
qui tient les mots de passe d'application en mémoire. Ses réponses sont reconstituées d'après le code de
Nextcloud 35.0.4 (core/Command/User/AuthTokens/Add.php, ListCommand.php, Delete.php ;
PublicKeyToken::jsonSerialize), non relevées. qrencode est remplacé par QrEssai (essais des invités).
"""

import json
import secrets
import string
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from commun import ID_RESPONSABLE, HorlogeMur
from test_personnes import ID_TOM, BaseEssai, MaisonImmich, SessionEssai
from test_photos_invites import AVEC_MARGE, QrEssai

import telephones
from contexte import Chemins, Contexte, Echec, Refus
from reglages import Historique, Reglages
from travaux import Travaux

LEA, TOM = 'lea@hako.local', 'tom@hako.local'


class NextcloudJetons:
    """ctx.nextcloud : comptes et mots de passe d'application en mémoire, comme occ les rendrait."""

    def __init__(self, horloge):
        self.horloge = horloge
        self.comptes = {LEA: 'Léa', TOM: 'Tom'}
        self.jetons = {}             # id → {'compte', 'name', 'lastActivity', 'type', 'secret'}
        self.commandes = []
        self.pannes = set()          # commandes refusées (« user:auth-tokens:add »…)
        self.sortie_add = None       # sortie forcée de user:auth-tokens:add
        self.add_puis_panne = False  # add crée le mot de passe d'application puis « dépasse son délai »
        self.delete_muet = False     # delete rend 0 sans rien retirer (identifiant d'un autre compte)
        self.occ_quoi_trop_long = False   # une commande en panne « dépasse son délai »
        self._suivant = 40

    def occ(self, *arguments, mot=None, quoi='occ', delai=None):
        self.commandes.append(arguments)
        commande = arguments[0]
        if commande in self.pannes:
            if self.occ_quoi_trop_long:
                raise Echec(f'Nextcloud : {quoi} trop long')
            raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
        if commande == 'user:list':
            return json.dumps(self.comptes)
        if commande == 'user:auth-tokens:add':
            nom, compte = arguments[arguments.index('--name') + 1], arguments[-1]
            if compte not in self.comptes:
                raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
            secret = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(72))
            self._suivant += 1
            self.jetons[self._suivant] = {'compte': compte, 'name': nom, 'type': 1, 'secret': secret,
                                          'lastActivity': int(self.horloge().timestamp())}
            if self.add_puis_panne:
                raise Echec(f'Nextcloud : {quoi} trop long')
            if self.sortie_add is not None:
                return self.sortie_add
            return ('No password provided. The generated app password will therefore have limited '
                    'capabilities. Any operation that requires the login password will fail.\n'
                    f'app password:\n{secret}\n')
        if commande == 'user:auth-tokens:list':
            compte = arguments[-1]
            if compte not in self.comptes:
                raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
            return json.dumps([{'id': i, 'name': j['name'], 'lastActivity': j['lastActivity'],
                                'type': j['type'], 'scope': {'filesystem': True}}
                               for i, j in self.jetons.items() if j['compte'] == compte])
        if commande == 'user:auth-tokens:delete':
            compte, ident = arguments[1], int(arguments[2])
            if self.jetons.get(ident, {}).get('type') == 2:
                raise Echec(f'Nextcloud : {quoi} a échoué (code 1)')
            if self.jetons.get(ident, {}).get('compte') == compte and not self.delete_muet:
                del self.jetons[ident]
            return ''
        raise AssertionError(f'commande inattendue : {commande}')

    def ajouter_autre(self, compte, nom, type_=1):
        self._suivant += 1
        self.jetons[self._suivant] = {'compte': compte, 'name': nom, 'type': type_, 'secret': 'x' * 72,
                                      'lastActivity': int(self.horloge().timestamp())}
        return self._suivant

    def de(self, compte):
        return {i: j for i, j in self.jetons.items() if j['compte'] == compte}

    def noms(self):
        return [arguments[0] for arguments in self.commandes]


class FilEssai:
    def __init__(self):
        self.cibles = []

    def __call__(self, cible):
        self.cibles.append(cible)

    def tourner(self):
        cibles, self.cibles = self.cibles, []
        for cible in cibles:
            cible()


class Telephones(unittest.TestCase):
    def setUp(self):
        telephones._RELEVE.update(fil=False, essai=None)
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        self.chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        self.chemins.gestion.mkdir(parents=True)
        self.horloge = HorlogeMur()
        self.lignes = []
        self.immich = MaisonImmich()
        self.immich.ajouter(ID_RESPONSABLE, LEA, 'Léa', admin=True, label='lea')
        self.immich.ajouter(ID_TOM, TOM, 'Tom', label='tom')
        self.nextcloud = NextcloudJetons(self.horloge)
        self.reglages = Reglages(self.chemins.gestion / 'reglages.json')
        self.historique = Historique(self.chemins.gestion / 'journal.json', self.horloge)
        self.travaux = Travaux(self.chemins.gestion / 'travaux.json', self.horloge, self.lignes.append,
                               demarrer_fil=lambda cible: cible())
        self.qr = QrEssai()
        self.fil = FilEssai()
        self.ancien_fil = telephones.DEMARRER_FIL
        telephones.DEMARRER_FIL = self.fil

    def tearDown(self):
        telephones.DEMARRER_FIL = self.ancien_fil
        self.dossier.cleanup()

    def ctx(self, session=True):
        return Contexte(base=BaseEssai(self.immich), docker=None, nextcloud=self.nextcloud,
                        reglages=self.reglages, historique=self.historique, travaux=self.travaux,
                        disques=None, chemins=self.chemins, horloge=self.horloge, journal=self.lignes.append,
                        session=SessionEssai(self.immich) if session else None)

    def agir(self, action, element=ID_TOM):
        return telephones.agir(self.ctx(), telephones.CARTE, action, element, {}, lancer=self.qr)

    def carte(self):
        (carte,) = telephones.cartes(self.ctx())
        return carte

    def element(self, ident=ID_TOM):
        return next(e for e in self.carte()['elements'] if e['id'] == ident)

    def veille(self):
        telephones.veille(self.ctx(session=False), self.horloge())
        self.fil.tourner()

    def releves(self):
        return telephones.releves(self.ctx())

    def mots(self):
        return [ligne['mot'] for ligne in reversed(self.historique.dernieres(100))]

    def texte_prive(self):
        return ('\n'.join(self.lignes) + json.dumps(self.historique.dernieres(100), ensure_ascii=False)
                + (self.chemins.gestion / 'reglages.json').read_text(encoding='utf-8'))

    # La carte ----------------------------------------------------------------------------------------

    def test_carte_un_element_par_personne_avec_ses_deux_gestes(self):
        carte = self.carte()
        self.assertEqual((carte['rubrique'], carte['ordre']), ('personnes', 20))
        self.assertEqual([e['titre'] for e in carte['elements']], ['Léa', 'Tom'])
        self.assertEqual([a['id'] for a in self.element()['actions']], ['connecter', 'deconnecter'])
        self.assertEqual(self.element()['texte'], 'Pas encore de QR code donné par la HAKO.')
        confirmer = self.element()['actions'][1]['confirmer']
        self.assertIn('Mes photos reste ouvert', confirmer['texte'])
        self.assertEqual(self.element()['actions'][1]['annulable'], 'Déconnexion des téléphones de Tom')
        self.assertNotIn('annulable', self.element()['actions'][0])

    def test_deux_personnes_du_meme_prenom_se_distinguent(self):
        autre = '5b6c7d8e-9f0a-4b1c-8d2e-3f4a5b6c7d8e'
        self.immich.ajouter(autre, 'tom2@hako.local', 'Tom', label='tom2')
        self.nextcloud.comptes['tom2@hako.local'] = 'Tom'
        titres = [e['titre'] for e in self.carte()['elements']]
        self.assertEqual(titres, ['Léa', 'Tom (tom)', 'Tom (tom2)'])
        reponse = self.agir('connecter', element=autre)
        self.assertEqual(reponse['fiche']['titre'], 'Connecter le téléphone de Tom (tom2)')

    def test_pas_de_carte_sans_session(self):
        self.assertEqual(telephones.cartes(self.ctx(session=False)), [])

    # Connecter ---------------------------------------------------------------------------------------

    def test_connecter_rend_la_fiche_secrete_avec_le_qr_code_de_nextcloud(self):
        reponse = self.agir('connecter')
        (ident,) = self.nextcloud.de(TOM)
        jeton = self.nextcloud.jetons[ident]
        self.assertTrue(jeton['name'].startswith('Téléphone connecté par la HAKO le '))
        self.assertEqual(reponse['fiche']['qr'], AVEC_MARGE)
        (commande, options), = self.qr.appels
        self.assertEqual(options['input'], f'nc://login/user:{TOM}&password:{jeton["secret"]}'
                                           '&server:http://hako-fichiers.local')
        self.assertNotIn(jeton['secret'], ' '.join(commande))
        fiche = reponse['fiche']
        self.assertEqual(fiche['titre'], 'Connecter le téléphone de Tom')
        self.assertIs(fiche['secret'], True)
        self.assertNotIn('adresse', fiche)
        self.assertNotIn('unique', fiche)
        self.assertNotIn(jeton['secret'], json.dumps(fiche['lignes']) + fiche['note'])
        # Le mot de passe d'application n'est nulle part ailleurs que dans la réponse.
        self.assertNotIn(jeton['secret'], self.texte_prive())
        self.assertNotIn(jeton['secret'], json.dumps(self.nextcloud.commandes))
        self.assertNotIn('Tom', '\n'.join(self.lignes))
        self.assertEqual(self.mots(), ['QR code donné pour un téléphone'])
        (releve,) = self.releves()
        self.assertEqual((releve['compte'], releve['jeton']), (TOM, ident))
        self.assertIn('Un QR code donné par la HAKO, le ', self.element()['texte'])
        self.assertIn('Pas encore', self.element(ID_RESPONSABLE)['texte'])

    def test_la_fiche_passe_la_validation_du_service(self):
        import gestion
        resultat, ecarts = gestion.reponse_action(self.agir('connecter'))
        self.assertEqual(ecarts, [])
        self.assertEqual(resultat['fiche']['qr'], AVEC_MARGE)
        self.assertIs(resultat['fiche']['secret'], True)

    def test_sans_qrencode_le_mot_de_passe_d_application_est_retire(self):
        self.qr = QrEssai(panne=FileNotFoundError())
        with self.assertRaises(Refus) as refus:
            self.agir('connecter')
        self.assertEqual(refus.exception.message, telephones.MESSAGE_DESSIN)
        self.assertEqual(self.nextcloud.de(TOM), {})
        self.assertEqual(self.releves(), [])
        self.assertEqual(self.mots(), [])

    def test_sortie_d_occ_inattendue_rien_ne_reste(self):
        self.nextcloud.sortie_add = 'app password:\ncourt\n'
        with self.assertRaises(Refus) as refus:
            self.agir('connecter')
        self.assertEqual(refus.exception.message, telephones.MESSAGE_RATE)
        self.assertEqual(self.nextcloud.de(TOM), {})
        self.assertEqual(self.releves(), [])
        self.assertEqual(self.qr.appels, [])

    def test_occ_refuse_rien_n_est_garde(self):
        self.nextcloud.pannes.add('user:auth-tokens:add')
        with self.assertRaises(Refus) as refus:
            self.agir('connecter')
        self.assertEqual(refus.exception.code, 'echec')
        self.assertEqual(self.releves(), [])

    def test_occ_trop_long_qui_a_cree_quand_meme_rien_ne_reste(self):
        self.nextcloud.add_puis_panne = True
        with self.assertRaises(Refus):
            self.agir('connecter')
        self.assertEqual(self.nextcloud.de(TOM), {})
        self.assertEqual(self.releves(), [])

    def test_occ_trop_long_et_nextcloud_muet_le_releve_reste(self):
        self.nextcloud.add_puis_panne = True
        self.nextcloud.pannes.update({'user:auth-tokens:list', 'user:list'})
        with self.assertRaises(Refus):
            self.agir('connecter')
        (releve,) = self.releves()
        self.assertIsNone(releve['jeton'])
        self.nextcloud.add_puis_panne = False
        self.nextcloud.pannes.clear()
        self.agir('deconnecter')
        self.assertEqual(self.nextcloud.de(TOM), {})
        self.assertEqual(self.releves(), [])

    def test_occ_trop_long_le_mot_de_passe_qui_arrive_apres_est_retrouve(self):
        self.nextcloud.pannes.add('user:auth-tokens:add')
        self.nextcloud.occ_quoi_trop_long = True
        with self.assertRaises(Refus):
            self.agir('connecter')
        (releve,) = self.releves()
        self.assertIsNone(releve['jeton'])
        # Le php finit dans le conteneur après le délai : le mot de passe d'application apparaît.
        ident = self.nextcloud.ajouter_autre(TOM, releve['nom'])
        self.horloge.avancer(3600)
        self.veille()
        (releve,) = self.releves()
        self.assertEqual(releve['jeton'], ident)
        self.agir('deconnecter')
        self.assertEqual(self.nextcloud.de(TOM), {})

    def test_occ_trop_long_sans_rien_derriere_le_releve_part_au_releve_suivant(self):
        self.nextcloud.pannes.add('user:auth-tokens:add')
        self.nextcloud.occ_quoi_trop_long = True
        with self.assertRaises(Refus):
            self.agir('connecter')
        self.horloge.avancer(3600)
        self.veille()
        self.assertEqual(self.releves(), [])

    def test_qr_code_rate_et_retrait_rate_ne_dit_pas_rien_change(self):
        self.qr = QrEssai(panne=FileNotFoundError())
        self.nextcloud.pannes.add('user:auth-tokens:delete')
        with self.assertRaises(Refus) as refus:
            self.agir('connecter')
        self.assertEqual(refus.exception.message, telephones.MESSAGE_DESSIN_RESTE)
        self.assertEqual(len(self.releves()), 1)

    def test_identifiant_redonne_n_herite_pas_des_releves(self):
        self.reglages.ecrire(telephones.CLE_JETONS, [{
            'compte': TOM, 'jeton': 7, 'nom': telephones.nom_jeton(self.horloge()),
            'cree': '2026-11-01T10:00:00+00:00'}])
        self.assertEqual(self.element()['texte'], 'Pas encore de QR code donné par la HAKO.')

    def test_compte_des_fichiers_qui_manque_le_dit(self):
        del self.nextcloud.comptes[TOM]
        with self.assertRaises(Refus) as refus:
            self.agir('connecter')
        self.assertEqual(refus.exception.code, 'sans_compte')
        self.assertIn('Nouveau mot de passe', refus.exception.message)
        self.assertEqual(self.releves(), [])

    def test_liste_illisible_apres_creation_le_releve_garde_le_nom(self):
        self.nextcloud.pannes.add('user:auth-tokens:list')
        reponse = self.agir('connecter')
        self.assertIn('qr', reponse['fiche'])
        (releve,) = self.releves()
        self.assertIsNone(releve['jeton'])
        self.nextcloud.pannes.clear()
        # Déconnecter retrouve le mot de passe d'application par son nom.
        self.agir('deconnecter')
        self.assertEqual(self.nextcloud.de(TOM), {})

    def test_dix_qr_codes_au_plus_par_personne(self):
        for _ in range(telephones.MAX_PAR_PERSONNE):
            self.agir('connecter')
            self.horloge.avancer(1)
        with self.assertRaises(Refus) as refus:
            self.agir('connecter')
        self.assertEqual(refus.exception.code, 'plein')
        self.assertNotIn('Scannez', refus.exception.message)
        self.assertEqual(len(self.nextcloud.de(TOM)), telephones.MAX_PAR_PERSONNE)
        self.assertIn('10\u00a0QR codes donnés par la HAKO, le dernier le', self.element()['texte'])
        self.assertIn('fiche', self.agir('connecter', element=ID_RESPONSABLE))

    def test_personne_disparue_refusee(self):
        with self.assertRaises(Refus) as refus:
            self.agir('connecter', element='00000000-0000-4000-8000-000000000000')
        self.assertEqual(refus.exception.code, 'perime')

    def test_un_geste_a_la_fois(self):
        with telephones._Verrou(1), self.assertRaises(Refus) as refus:
            telephones.ATTENTE_VERROU, ancien = 0.01, telephones.ATTENTE_VERROU
            try:
                self.agir('connecter')
            finally:
                telephones.ATTENTE_VERROU = ancien
        self.assertEqual(refus.exception.code, 'occupe')

    # Déconnecter -------------------------------------------------------------------------------------

    def test_deconnecter_retire_les_siens_seulement(self):
        self.agir('connecter')
        self.horloge.avancer(2)
        self.agir('connecter')
        ordinateur = self.nextcloud.ajouter_autre(TOM, 'Ordinateur de Tom')
        efface = self.nextcloud.ajouter_autre(TOM, telephones.PREFIXE + ' le 01/01/2026 à 10:00:00', type_=2)
        self.agir('connecter', element=ID_RESPONSABLE)
        reponse = self.agir('deconnecter')
        self.assertIn('sont déconnectés', reponse['message'])
        self.assertEqual(set(self.nextcloud.de(TOM)), {ordinateur, efface})
        self.assertEqual(len(self.nextcloud.de(LEA)), 1)
        self.assertEqual([r['compte'] for r in self.releves()], [LEA])
        self.assertEqual(self.historique.dernieres(1)[0], {
            'date': self.horloge().isoformat(timespec='seconds'), 'mot': 'déconnexion de téléphones',
            'nombres': {'appareils': 2}})

    def test_deconnecter_retrouve_un_jeton_de_la_hako_sans_releve(self):
        perdu = self.nextcloud.ajouter_autre(TOM, telephones.PREFIXE + ' le 01/01/2026 à 10:00:00')
        reponse = self.agir('deconnecter')
        self.assertNotIn(perdu, self.nextcloud.jetons)
        self.assertIn('sont déconnectés', reponse['message'])

    def test_deconnecter_sans_rien_le_dit_sans_historique(self):
        reponse = self.agir('deconnecter')
        self.assertIn('Aucun téléphone de Tom', reponse['message'])
        self.assertEqual(self.mots(), [])

    def test_deconnecter_rate_garde_le_releve_et_rien_a_l_historique(self):
        self.agir('connecter')
        self.nextcloud.pannes.add('user:auth-tokens:delete')
        with self.assertRaises(Refus) as refus:
            self.agir('deconnecter')
        self.assertEqual(refus.exception.code, 'a_moitie')
        self.assertEqual(len(self.releves()), 1)
        self.assertNotIn('déconnexion de téléphones', self.mots())
        self.nextcloud.pannes.clear()
        self.agir('deconnecter')
        self.assertEqual(self.nextcloud.de(TOM), {})
        self.assertEqual(self.releves(), [])

    def test_deconnecter_verifie_que_le_jeton_est_parti(self):
        self.agir('connecter')
        self.nextcloud.delete_muet = True
        with self.assertRaises(Refus) as refus:
            self.agir('deconnecter')
        self.assertEqual(refus.exception.code, 'a_moitie')
        self.assertEqual(len(self.releves()), 1)
        self.assertNotIn('déconnexion de téléphones', self.mots())

    def test_deconnecter_sans_liste_ne_change_rien(self):
        self.agir('connecter')
        self.nextcloud.pannes.add('user:auth-tokens:list')
        with self.assertRaises(Refus):
            self.agir('deconnecter')
        self.assertEqual(len(self.nextcloud.de(TOM)), 1)
        self.assertEqual(len(self.releves()), 1)

    # La veille ---------------------------------------------------------------------------------------

    def test_veille_sans_releve_ne_fait_rien(self):
        self.veille()
        self.assertEqual(self.nextcloud.commandes, [])

    def test_la_hako_ne_retire_jamais_d_elle_meme(self):
        self.agir('connecter')
        for _ in range(40):
            self.horloge.avancer(86400)
            self.veille()
        self.assertEqual(len(self.nextcloud.de(TOM)), 1)
        self.assertEqual(len(self.releves()), 1)
        self.assertNotIn('user:auth-tokens:delete', self.nextcloud.noms())

    def test_veille_une_fois_par_jour(self):
        self.agir('connecter')
        self.veille()
        nombre = len(self.nextcloud.commandes)
        self.horloge.avancer(3600)
        self.veille()
        self.assertEqual(len(self.nextcloud.commandes), nombre)
        self.horloge.avancer(86400)
        self.veille()
        self.assertGreater(len(self.nextcloud.commandes), nombre)
        self.assertEqual(self.reglages.lire(telephones.CLE_RELEVE), self.horloge().isoformat(timespec='seconds'))

    def test_veille_nextcloud_en_panne_pas_relance_chaque_minute(self):
        self.agir('connecter')
        self.nextcloud.pannes.update({'user:auth-tokens:list', 'user:list'})
        self.veille()
        nombre = len(self.nextcloud.commandes)
        for _ in range(5):
            self.horloge.avancer(60)
            self.veille()
        self.assertEqual(len(self.nextcloud.commandes), nombre)
        self.assertEqual(len(self.releves()), 1)
        self.assertIsNone(self.reglages.lire(telephones.CLE_RELEVE))

    def test_veille_oublie_un_jeton_retire_dans_mes_fichiers(self):
        self.agir('connecter')
        self.nextcloud.jetons.clear()
        self.horloge.avancer(3600)
        self.veille()
        self.assertEqual(self.releves(), [])

    def test_veille_oublie_un_appareil_a_effacer_sans_le_retirer(self):
        self.agir('connecter')
        (ident,) = self.nextcloud.de(TOM)
        self.nextcloud.jetons[ident]['type'] = 2
        self.horloge.avancer(3600)
        self.veille()
        self.assertEqual(self.releves(), [])
        self.assertIn(ident, self.nextcloud.jetons)
        self.assertNotIn('user:auth-tokens:delete', self.nextcloud.noms())

    def test_veille_oublie_les_releves_d_un_compte_efface(self):
        self.agir('connecter')
        del self.nextcloud.comptes[TOM]
        self.horloge.avancer(3600)
        self.veille()
        self.assertEqual(self.releves(), [])

    def test_veille_garde_un_releve_tout_neuf_pas_encore_dans_la_liste(self):
        self.reglages.ecrire(telephones.CLE_JETONS, [{
            'compte': TOM, 'jeton': None, 'nom': telephones.nom_jeton(self.horloge()),
            'cree': self.horloge().isoformat(timespec='seconds')}])
        self.veille()
        self.assertEqual(len(self.releves()), 1)

    def test_veille_oublie_un_releve_date_dans_le_futur(self):
        self.reglages.ecrire(telephones.CLE_JETONS, [{
            'compte': TOM, 'jeton': 9, 'nom': telephones.nom_jeton(self.horloge()),
            'cree': (self.horloge() + timedelta(days=30)).isoformat(timespec='seconds')}])
        self.veille()
        self.assertEqual(self.releves(), [])

    def test_un_geste_en_cours_fait_attendre_le_releve(self):
        self.agir('connecter')
        self.nextcloud.jetons.clear()
        self.horloge.avancer(3600)
        telephones.ATTENTE_VERROU_RELEVE, ancien = 0.01, telephones.ATTENTE_VERROU_RELEVE
        try:
            with telephones._Verrou(1):
                self.veille()
        finally:
            telephones.ATTENTE_VERROU_RELEVE = ancien
        self.assertFalse(telephones._RELEVE['fil'])
        self.assertEqual(len(self.releves()), 1)
        self.assertIsNone(self.reglages.lire(telephones.CLE_RELEVE))

    # Rapport pour l'assistance, petites règles --------------------------------------------------------

    def test_les_lignes_du_module_passent_dans_le_rapport(self):
        import boitier
        for mot in ('QR code donné pour un téléphone', 'déconnexion de téléphones',
                    "téléphones : mot de passe d'application refusé (Nextcloud : mot de passe d'application "
                    'a échoué (code 1))',
                    'téléphones : liste des appareils illisible après la création (Nextcloud : liste des '
                    'appareils trop long)',
                    "téléphones : sortie d'occ inattendue à la création",
                    "téléphones : mot de passe d'application pas retiré (Nextcloud : appareil toujours là)",
                    "téléphones : appareil pas retiré (Nextcloud : retrait d'un appareil a échoué (code 1))",
                    'téléphones : relevé impossible (KeyError)', 'téléphones : 3 relevés laissés de côté',
                    'action faite : telephones/connecter'):
            self.assertEqual(boitier.filtrer_message(mot), mot)

    def test_lire_jeton(self):
        secret = 'A' * 72
        self.assertEqual(telephones.lire_jeton(f'app password:\n{secret}\n'), secret)
        self.assertEqual(telephones.lire_jeton(f'Info.\napp password:\n{secret}'), secret)
        for sortie in ('', None, 'app password:\n' + 'A' * 71, f'app password: {secret}x\n',
                       '<error>Account does not exist</error>\n'):
            self.assertIsNone(telephones.lire_jeton(sortie))

    def test_lire_liste_ecarte_le_reste(self):
        sortie = json.dumps([{'id': 3, 'name': 'a', 'lastActivity': 5, 'type': 1}, {'id': True, 'name': 'b'},
                             {'id': '4', 'name': 'c'}, 'x', {'id': 5, 'name': None}])
        self.assertEqual(telephones.lire_liste(sortie), {3: {'nom': 'a', 'type': 1}})
        with self.assertRaises(ValueError):
            telephones.lire_liste('pas du json')

    def test_lire_releves_ecarte_les_abimes(self):
        bon = {'compte': TOM, 'jeton': 4, 'nom': telephones.PREFIXE + ' le x', 'cree': '2026-12-29T10:00:00+01:00'}
        abimes = [None, {**bon, 'compte': '-x'}, {**bon, 'nom': 'Autre'}, {**bon, 'jeton': '4'},
                  {**bon, 'jeton': True}, {**bon, 'cree': 'hier'}, {**bon, 'cree': '2026-12-29T10:00:00'}]
        self.assertEqual(telephones.lire_releves([bon, *abimes]), [bon])

    def test_a_relever(self):
        maintenant = self.horloge()
        liste = [{'compte': TOM}]
        self.assertFalse(telephones.a_relever([], maintenant, None, None))
        self.assertTrue(telephones.a_relever(liste, maintenant, None, None))
        self.assertFalse(telephones.a_relever(liste, maintenant, maintenant, None))
        self.assertFalse(telephones.a_relever(liste, maintenant, None, maintenant))
        # Heure de la box corrigée en arrière : la date du relevé est dans le futur, on relève.
        self.assertTrue(telephones.a_relever(liste, maintenant, maintenant + timedelta(days=2), None))


if __name__ == '__main__':
    unittest.main()
