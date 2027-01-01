"""API de « Gérer ma HAKO » sur un vrai socket Unix : session, vue, actions, choix, travail, contrôles."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from commun import (ADRESSE, MOT_RESPONSABLE, PRENOM, ConnexionUnix, DisqueEssai, DisquesEssai, DockerEssai,
                    Horloge, HorlogeMur, ImmichEssai)
from modules_essai import (QR_CADRE, RAPPORT, ModuleAutre, ModuleCopie, ModuleDate, ModuleEssai, ModuleNuit,
                           ModulePerdu)

import gestion
import session
import travaux
from contexte import Chemins
from disques import ErreurDisque

FIN = '2026-12-28T14:00:05+01:00'


class Api(unittest.TestCase):
    def modules(self):
        self.essai, self.autre = ModuleEssai(), ModuleAutre()
        return (self.essai, self.autre)

    def fabriquer_disques(self):
        return DisquesEssai()

    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        chemins = Chemins.depuis(racine / 'box', racine / 'etat', racine / 'disques')
        chemins.gestion.mkdir(parents=True)
        self.immich = ImmichEssai()
        self.horloge = HorlogeMur()
        self.horloge_session = Horloge()
        self.disques = self.fabriquer_disques()
        self.lignes = []
        self.gestion = gestion.fabriquer(chemins, docker=DockerEssai(), immich=self.immich,
                                         disques=self.disques, horloge=self.horloge,
                                         horloge_session=self.horloge_session,
                                         horloge_frein=Horloge(1_766_930_000.0),
                                         modules=self.modules(), journal=self.lignes.append)
        self.chemin = str(racine / 'api.sock')
        self.serveur = gestion.Serveur(self.chemin, self.gestion)
        threading.Thread(target=self.serveur.serve_forever, args=(0.05,), daemon=True).start()
        self.entetes = {}

    def tearDown(self):
        for module in self.gestion.modules:
            if hasattr(module, 'suite'):
                module.suite.set()
        self.gestion.travaux.attendre(5)
        self.serveur.shutdown()
        self.serveur.server_close()
        self.dossier.cleanup()

    def appel(self, methode, route, corps=None, jeton=None, entetes=None, brut=None):
        tous = {'Host': 'hako.local', 'X-Requested-With': 'hako'}
        if jeton:
            tous['X-Hako-Session'] = jeton
        tous.update(entetes or {})
        tous = {nom: valeur for nom, valeur in tous.items() if valeur is not None}
        donnees = brut
        if corps is not None:
            donnees = json.dumps(corps).encode()
            tous.setdefault('Content-Type', 'application/json')
        connexion = ConnexionUnix(self.chemin)
        connexion.request(methode, '/api/gestion/' + route, body=donnees, headers=tous)
        reponse = connexion.getresponse()
        texte = reponse.read()
        connexion.close()
        self.entetes = dict(reponse.getheaders())
        self.assertEqual(reponse.getheader('Cache-Control'), 'no-store')
        self.assertEqual(reponse.getheader('Content-Type'), 'application/json; charset=utf-8')
        return reponse.status, json.loads(texte)

    def ouvrir(self):
        statut, corps = self.appel('POST', 'session', {'mot_de_passe': MOT_RESPONSABLE})
        self.assertEqual(statut, 200)
        return corps['jeton']


class Routes(Api):
    def test_accueil_sans_mot_de_passe(self):
        statut, corps = self.appel('GET', 'resume')
        self.assertEqual(statut, 200)
        self.assertIs(type(corps.pop('changement')), int)
        # Sans bouton donné au socle : la fenêtre du mot de passe oublié reste fermée.
        self.assertEqual(corps.pop('bouton'), {'ouvert': False, 'minutes': 0})
        # Pas de module « copie » : rien sur la copie de secours, l'accueil garde sa phrase.
        self.assertEqual(corps, {'travail': None, 'a_faire': [
            {'id': 'essai-sante', 'niveau': 'probleme', 'titre': 'Le disque de la HAKO a des erreurs.',
             'texte': 'Faites une copie de secours tout de suite.', 'lien': '/gerer/#hako'},
            {'id': 'essai-rappel', 'niveau': 'attention', 'titre': 'Branchez le disque de secours.',
             'texte': 'La dernière copie date de 32 jours.', 'lien': '/gerer/#copie'}]})
        self.assertEqual(self.appel('GET', 'vue'),
                         (401, {'erreur': 'session', 'message': gestion.MESSAGE_FIN}))
        self.assertEqual(self.appel('POST', 'agir', {'carte': 'essai', 'action': 'copier'})[0], 401)

    def test_session_et_vue(self):
        self.assertEqual(self.appel('POST', 'session', {'mot_de_passe': 'non'}),
                         (401, {'erreur': 'mot_de_passe', 'message': session.MESSAGE_FAUX}))
        statut, corps = self.appel('POST', 'session', {'mot_de_passe': MOT_RESPONSABLE})
        self.assertEqual((statut, corps['prenom'], corps['inactivite'], corps['duree_max']),
                         (200, PRENOM, 600, 3600))
        statut, vue = self.appel('GET', 'vue', jeton=corps['jeton'])
        self.assertEqual(statut, 200)
        self.assertEqual((vue['prenom'], vue['travail']), (PRENOM, None))
        self.assertEqual([a['id'] for a in vue['a_faire']], ['essai-sante', 'essai-rappel'])
        self.assertEqual([(r['id'], [c['id'] for c in r['cartes']]) for r in vue['rubriques']],
                         [('copie', ['essai-disques']), ('personnes', ['autre']),
                          ('hako', ['essai-ma-hako', 'essai'])])
        self.assertEqual(vue['rubriques'][0]['titre'], 'Copie de secours')
        self.assertEqual(vue['rubriques'][2]['cartes'][1], {
            'id': 'essai', 'rubrique': 'hako', 'ordre': 5, 'titre': 'Ma carte', 'texte': '', 'etat': None,
            'lignes': [], 'choix': [], 'actions': [], 'elements': []})
        # Carte d'un autre module, rubrique inconnue, identifiant avec majuscule et accent : écartées.
        self.assertEqual(self.lignes.count('module essai : carte hors format, pas montrée'), 3)
        statut, _ = self.appel('DELETE', 'session', jeton=corps['jeton'])
        self.assertEqual(statut, 200)
        self.assertEqual(self.appel('GET', 'vue', jeton=corps['jeton'])[0], 401)
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1'])
        self.assertEqual(self.appel('DELETE', 'session', jeton=corps['jeton'])[0], 401)

    def test_choix(self):
        jeton = self.ouvrir()
        corps = {'carte': 'essai-disques', 'choix': 'nuit', 'valeur': False}
        self.assertEqual(self.appel('POST', 'choix', corps, jeton), (200, {'message': 'C’est fait.'}))
        self.assertFalse(self.gestion.reglages.lire('essai.nuit'))
        vue = self.appel('GET', 'vue', jeton=jeton)[1]
        self.assertFalse(vue['rubriques'][0]['cartes'][0]['choix'][0]['valeur'])
        album = {'carte': 'autre', 'choix': 'album', 'valeur': True}
        statut, corps = self.appel('POST', 'choix', album, jeton)
        self.assertEqual((statut, corps['message']),
                         (200, 'C’est fait : tout le monde voit l’album de la famille.'))
        self.assertEqual(self.autre.choisis, [('autre', 'album', True)])
        self.assertIsNone(self.gestion.reglages.lire('autre.album'))
        for corps, attendu in (({'carte': 'essai-disques', 'choix': 'jour', 'valeur': True}, 409),
                               ({'carte': 'essai-disques', 'choix': 'nuit', 'valeur': 'oui'}, 400),
                               ({'carte': 'essai-disques', 'choix': 'nuit/../x', 'valeur': True}, 400),
                               ({'carte': 'inconnue', 'choix': 'nuit', 'valeur': True}, 404)):
            with self.subTest(corps=corps):
                self.assertEqual(self.appel('POST', 'choix', corps, jeton)[0], attendu)

    def test_actions(self):
        jeton = self.ouvrir()
        statut, corps = self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'nommer',
                                                    'champs': {'nom': 'Noël', 'qui': 'lea'}}, jeton)
        self.assertEqual((statut, corps), (200, {'message': 'C’est fait.',
                                                 'fiche': {'titre': 'Noël', 'lignes': [], 'note': ''}}))
        self.assertEqual(self.essai.agis[-1][:4],
                         ('essai-disques', 'nommer', None, {'nom': 'Noël', 'qui': 'lea'}))
        self.assertEqual(self.essai.agis[-1][4]['prenom'], PRENOM)
        statut, corps = self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'ejecter',
                                                    'element': 'disque-1'}, jeton)
        self.assertEqual((statut, corps), (200, {'message': 'Vous pouvez débrancher le disque.'}))
        self.assertEqual(self.essai.agis[-1][:4], ('essai-disques', 'ejecter', 'disque-1', {}))
        agis = len(self.essai.agis)
        nommer = {'carte': 'essai-disques', 'action': 'nommer'}
        for corps, attendu in (
                ({**nommer, 'champs': {'nom': 'x', 'qui': 'marc'}}, (400, 'choix')),
                ({**nommer, 'champs': {'nom': 'x', 'qui': 'lea', 'en_plus': 1}}, (400, 'invalide')),
                ({**nommer, 'champs': {'nom': 7, 'qui': 'lea'}}, (400, 'invalide')),
                ({**nommer, 'champs': {'nom': 'x' * 201, 'qui': 'lea'}}, (400, 'invalide')),
                ({'carte': 'essai-disques', 'action': 'effacer'}, (409, 'perime')),
                ({'carte': 'essai-disques', 'action': 'ejecter'}, (409, 'perime')),
                ({'carte': 'essai-disques', 'action': 'ejecter', 'element': 'disque-2'}, (409, 'perime')),
                ({'carte': 'essai-disparue', 'action': 'copier'}, (409, 'perime')),
                ({'carte': 'inconnue', 'action': 'copier'}, (404, 'inconnu')),
                ({'carte': '', 'action': 'copier'}, (400, 'invalide')),
                ({'carte': 'essai-disques', 'action': 'ejecter', 'element': 3}, (400, 'invalide'))):
            with self.subTest(corps=corps):
                statut, reponse = self.appel('POST', 'agir', corps, jeton)
                self.assertEqual((statut, reponse['erreur']), attendu)
                self.assertTrue(reponse['message'])
        self.assertEqual(len(self.essai.agis), agis)
        self.assertEqual(self.appel('POST', 'agir', {'carte': 'autre', 'action': 'retirer'}, jeton), (409, {
            'erreur': 'responsable', 'message': 'La personne responsable ne peut pas être retirée.'}))
        self.assertIn('action refusée : autre/retirer (responsable)', self.lignes)

    def test_action_en_panne(self):
        jeton = self.ouvrir()
        self.assertEqual(self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'casser'}, jeton),
                         (500, {'erreur': 'interne', 'message': gestion.MESSAGE_ACTION}))
        self.assertIn('module essai : agir en panne (RuntimeError)', self.lignes)
        self.essai.panne = RuntimeError('Léa : IMG_0001.jpg')
        statut, vue = self.appel('GET', 'vue', jeton=jeton)
        self.assertEqual(statut, 200)
        hako = [r for r in vue['rubriques'] if r['id'] == 'hako'][0]
        self.assertEqual([c['id'] for c in hako['cartes']], ['essai-indisponible'])
        self.assertEqual(hako['cartes'][0]['texte'], gestion.MESSAGE_CARTE)
        self.assertEqual(hako['cartes'][0]['etat']['niveau'], 'probleme')
        self.assertEqual([r['id'] for r in vue['rubriques']], ['personnes', 'hako'])
        for ligne in self.lignes:
            self.assertNotIn('Léa', ligne)
            self.assertNotIn('IMG', ligne)

    def test_travail_long(self):
        jeton = self.ouvrir()
        self.assertEqual(self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'copier'}, jeton),
                         (200, {'message': 'La copie commence.', 'travail': True}))
        statut, corps = self.appel('GET', 'travail')
        self.assertEqual((statut, corps['dernier']), (200, None))
        cles = ('sorte', 'titre', 'etape', 'fait', 'total', 'debrancher')
        self.assertEqual({c: corps['travail'][c] for c in cles},
                         {'sorte': 'copie', 'titre': 'Copie de secours', 'etape': 'Copie des photos',
                          'fait': 0, 'total': 10, 'debrancher': 'Ne débranchez pas le disque.'})
        self.assertEqual(self.appel('GET', 'resume')[1]['travail']['titre'], 'Copie de secours')
        statut, corps = self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'copier'}, jeton)
        self.assertEqual((statut, corps['erreur']), (409, 'occupe'))
        arreter = {'carte': 'travail', 'action': 'arreter'}
        self.assertEqual(self.appel('POST', 'agir', arreter, jeton)[1]['message'],
                         'La HAKO arrête ce travail. Cela peut prendre quelques secondes.')
        self.assertTrue(self.gestion.travaux.attendre(5))
        self.assertEqual(self.appel('GET', 'travail')[1], {'travail': None, 'dernier': {
            'sorte': 'copie', 'fin': FIN, 'resultat': 'interrompu', 'titre': 'Copie de secours',
            'debrancher': None}, 'attente': None})
        self.assertEqual(self.appel('GET', 'travail', jeton=jeton)[1]['dernier']['phrase'],
                         'Arrêté à votre demande.')
        self.essai.suite.set()
        self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'copier'}, jeton)
        self.assertTrue(self.gestion.travaux.attendre(5))
        # La phrase de fin peut citer un prénom : seulement avec le mot de passe.
        self.assertNotIn('phrase', self.appel('GET', 'travail')[1]['dernier'])
        self.assertEqual(self.appel('GET', 'travail', jeton=jeton)[1]['dernier']['phrase'],
                         'Copie terminée chez Léa.')
        self.assertEqual(self.appel('POST', 'agir', arreter, jeton)[1]['message'],
                         'Il n’y a plus rien en cours.')
        self.assertEqual(self.appel('POST', 'agir', {'carte': 'travail', 'action': 'effacer'}, jeton)[0], 404)

    def test_frein(self):
        for _ in range(4):
            self.assertEqual(self.appel('POST', 'session', {'mot_de_passe': 'non'})[0], 401)
            self.assertNotIn('Retry-After', self.entetes)
        statut, corps = self.appel('POST', 'session', {'mot_de_passe': 'non'})
        self.assertEqual((statut, corps['erreur'], corps['attente']), (429, 'trop_d_essais', 60))
        self.assertEqual(self.entetes['Retry-After'], '60')
        self.assertEqual(self.appel('POST', 'session', {'mot_de_passe': MOT_RESPONSABLE})[0], 429)
        self.assertTrue(Path(self.gestion.chemins.gestion / 'frein.json').exists())

    def test_journal_sans_rien_sur_les_personnes(self):
        self.appel('POST', 'session', {'mot_de_passe': 'non'})
        jeton = self.ouvrir()
        self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'nommer',
                                    'champs': {'nom': PRENOM, 'qui': 'lea'}}, jeton)
        self.appel('POST', 'choix', {'carte': 'essai-disques', 'choix': 'nuit', 'valeur': False}, jeton)
        self.appel('DELETE', 'session', jeton=jeton)
        self.assertIn('action faite : essai/nommer', self.lignes)
        self.assertIn('choix : essai.nuit = non', self.lignes)
        for ligne in self.lignes:
            for interdit in (PRENOM, ADRESSE, MOT_RESPONSABLE, jeton, 'jeton-immich'):
                self.assertNotIn(interdit, ligne)

    def test_arret_du_service(self):
        jeton = self.ouvrir()
        self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'copier'}, jeton)
        self.assertIsNotNone(self.gestion.travaux.en_cours())
        gestion.arreter_service(self.gestion, self.serveur, self.chemin, attente=5)
        self.assertFalse(os.path.exists(self.chemin))
        self.assertIsNone(self.gestion.travaux.en_cours())
        dernier = self.gestion.travaux.dernier('copie')
        # Personne n'a appuyé sur « Arrêter » : la phrase ne dit pas « à votre demande ».
        self.assertEqual((dernier['resultat'], dernier['phrase']), ('interrompu', travaux.PHRASE_COUPE))
        self.assertEqual(self.immich.deconnectes, ['jeton-immich-1'])
        self.assertIsNone(self.gestion.sessions.valider(jeton))


class Changements(Api):
    def changement(self):
        return self.appel('GET', 'resume')[1]['changement']

    def test_changement_suit_disques_travaux_et_a_faire(self):
        depart = self.changement()
        self.assertEqual(self.changement(), depart)
        jeton = self.ouvrir()
        self.assertEqual(self.appel('GET', 'vue', jeton=jeton)[1]['changement'], depart)
        # Un disque branché, vu par la veille.
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.gestion.veiller()
        un = self.changement()
        self.assertNotEqual(un, depart)
        self.assertEqual(self.appel('GET', 'vue', jeton=jeton)[1]['changement'], un)
        # Un travail qui commence, puis qui finit.
        self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'copier'}, jeton)
        deux = self.changement()
        self.assertNotEqual(deux, un)
        self.essai.suite.set()
        self.assertTrue(self.gestion.travaux.attendre(5))
        trois = self.changement()
        self.assertNotEqual(trois, deux)
        # Une carte « À faire » qui change.
        self.essai.jours = 33
        quatre = self.changement()
        self.assertNotEqual(quatre, trois)
        self.assertEqual(self.changement(), quatre)

    def test_branche_puis_debranche_entre_deux_lectures(self):
        depart = self.changement()
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.gestion.veiller()
        self.disques.branches = []
        self.gestion.veiller()
        self.assertNotEqual(self.changement(), depart)

    def test_disque_devenu_lisible_compte(self):
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1')]
        self.gestion.veiller()
        depart = self.changement()
        self.disques.branches = [DisqueEssai('sda', 'usb-Disque_A1', principale='sda1')]
        self.gestion.veiller()
        self.assertNotEqual(self.changement(), depart)

    def test_redemarrage_change_le_nombre(self):
        # Un autre départ du service : un autre nombre, tiré au hasard (une chance sur 2**30 d'être égal).
        autre = gestion.fabriquer(self.gestion.chemins, docker=DockerEssai(), immich=ImmichEssai(),
                                  disques=DisquesEssai(), horloge=self.horloge, horloge_session=Horloge(),
                                  horloge_frein=Horloge(1_766_930_000.0), modules=self.modules(),
                                  journal=self.lignes.append)
        self.assertNotEqual(autre.resume()['changement'], self.changement())

    def test_relecture_auto_ne_prolonge_pas_la_session(self):
        auto = {'X-Hako-Relecture': 'auto'}
        jeton = self.ouvrir()
        self.horloge_session.t += 9 * 60
        self.assertEqual(self.appel('GET', 'vue', jeton=jeton, entetes=auto)[0], 200)
        self.horloge_session.t += 2 * 60
        # 11 minutes sans geste : la relecture automatique n'a pas compté.
        self.assertEqual(self.appel('GET', 'vue', jeton=jeton, entetes=auto),
                         (401, {'erreur': 'session', 'message': gestion.MESSAGE_FIN}))

    def test_relecture_demandee_prolonge_la_session(self):
        jeton = self.ouvrir()
        self.horloge_session.t += 9 * 60
        self.assertEqual(self.appel('GET', 'vue', jeton=jeton, entetes={'X-Hako-Relecture': 'non'})[0], 200)
        self.horloge_session.t += 2 * 60
        self.assertEqual(self.appel('GET', 'vue', jeton=jeton)[0], 200)


class ReponsesDesActions(Api):
    def agir(self, action):
        return self.appel('POST', 'agir', {'carte': 'essai-ma-hako', 'action': action}, self.jeton)

    def setUp(self):
        super().setUp()
        self.jeton = self.ouvrir()

    def test_fichier_a_enregistrer(self):
        self.assertEqual(self.agir('rapport'), (200, {
            'message': 'Le rapport est prêt.',
            'telecharger': {'nom': 'rapport-hako-2026-12-28.txt', 'texte': RAPPORT}}))

    def test_qr_code_et_adresse(self):
        statut, corps = self.agir('qr')
        self.assertEqual(statut, 200)
        self.assertEqual(corps['fiche']['qr'], QR_CADRE)
        self.assertEqual(corps['fiche']['adresse'], 'http://hako-photos.local/share/essai')

    def test_hors_format_pas_donne(self):
        statut, corps = self.agir('abime')
        self.assertEqual(statut, 200)
        # Le message et le reste de la fiche passent ; le QR code, l'adresse et le fichier, non.
        self.assertEqual(corps, {'message': 'Presque.', 'fiche': {'titre': 'Dépôt', 'lignes': []}})
        for quoi in ('qr', 'adresse', 'fichier'):
            self.assertIn(f'module essai : {quoi} hors format, pas donné', self.lignes)
        self.assertNotIn('Léa', ' '.join(self.lignes))

    def test_fiche_qui_ne_s_ecrit_pas(self):
        self.assertEqual(self.agir('objet'), (500, {'erreur': 'interne', 'message': gestion.MESSAGE_ACTION}))
        self.assertIn('module essai : réponse hors format (essai/objet)', self.lignes)


class FormatDesReponses(unittest.TestCase):
    def test_noms_de_fichier(self):
        for nom in ('rapport-hako-2026-12-28.txt', 'a', 'x.json', 'a' * 80):
            with self.subTest(nom=nom):
                self.assertEqual(gestion.fichier_propre({'nom': nom, 'texte': ''}), {'nom': nom, 'texte': ''})
        for nom in ('', 'Rapport.txt', '../x', '.cache', '-x', 'a/b', 'a b', 'é.txt', 'a' * 81, 'x\n', 7,
                    None):
            with self.subTest(nom=nom):
                self.assertIsNone(gestion.fichier_propre({'nom': nom, 'texte': ''}))

    def test_taille_du_texte_en_octets(self):
        limite = gestion.TEXTE_FICHIER_MAX
        self.assertEqual(limite, 200 * 1024)
        for texte, attendu in (('a' * limite, True), ('a' * (limite + 1), False),
                               ('é' * (limite // 2), True), ('é' * (limite // 2) + 'a', False),
                               ('\ud800', False), (b'octets', False), (None, False)):
            with self.subTest(taille=len(texte) if texte else texte):
                propre = gestion.fichier_propre({'nom': 'rapport.txt', 'texte': texte})
                self.assertEqual(propre is not None, attendu)
        self.assertIsNone(gestion.fichier_propre(['rapport.txt', 'texte']))

    def test_forme_du_qr_code(self):
        carre = ['0' * 177] * 177
        self.assertTrue(gestion.qr_valide(QR_CADRE))
        self.assertTrue(gestion.qr_valide(carre))
        for lignes in (QR_CADRE[:-1], ['0' * 20] * 20, ['0' * 178] * 178, QR_CADRE[:-1] + ['2' * 21],
                       QR_CADRE[:-1] + ['1' * 22], QR_CADRE[:-1] + [None], [], '1' * 21, None,
                       tuple(QR_CADRE), QR_CADRE[:-1] + [' ' + '1' * 20]):
            with self.subTest(lignes=str(lignes)[:40]):
                self.assertFalse(gestion.qr_valide(lignes))

    def test_reponse_sans_rien(self):
        self.assertEqual(gestion.reponse_action(None), ({'message': gestion.MESSAGE_FAIT}, []))
        self.assertEqual(gestion.reponse_action({'message': 3, 'fiche': 'non', 'telecharger': None}),
                         ({'message': gestion.MESSAGE_FAIT}, ['fichier']))


class DisquesFermesALArret(Api):
    def fabriquer_disques(self):
        socle = self

        class DisquesNotes(DisquesEssai):
            """Note, à chaque fermeture, si un travail tournait encore."""

            def __init__(self):
                super().__init__()
                self.pendant_un_travail = []
                self.bloque = None

            def demonter(self, disque):
                self.pendant_un_travail.append(socle.gestion.travaux.en_cours() is not None)
                if self.bloque is not None:
                    self.bloque.wait(5)
                super().demonter(disque)

        return DisquesNotes()

    def setUp(self):
        super().setUp()
        racine = Path(self.dossier.name)
        self.ouverts = set()
        for cle in ('usb-Disque_A1', 'usb-Cle_B2', 'usb-Carte_C3'):
            self.disques.branches.append(DisqueEssai('sd' + cle[-2].lower(), cle))
            self.disques.points[cle] = racine / 'disques' / cle
        self.ouverts = {str(self.disques.points['usb-Disque_A1']), str(self.disques.points['usb-Carte_C3'])}

    def monte(self, chemin):
        return chemin in self.ouverts

    def test_disques_ouverts_fermes_apres_le_travail(self):
        jeton = self.ouvrir()
        self.appel('POST', 'agir', {'carte': 'essai-disques', 'action': 'copier'}, jeton)
        gestion.arreter_service(self.gestion, self.serveur, self.chemin, attente=5, monte=self.monte)
        self.assertEqual(self.disques.fermes, ['usb-Disque_A1', 'usb-Carte_C3'])
        self.assertEqual(self.disques.pendant_un_travail, [False, False])
        self.assertIn("disques fermés à l'arrêt : 2", self.lignes)
        self.assertIsNone(self.gestion.sessions.valider(jeton))

    def test_disque_qui_refuse_de_se_fermer(self):
        self.disques.panne_fermeture = ErreurDisque('Le disque est encore utilisé.', 'umount : code 32')
        gestion.arreter_service(self.gestion, self.serveur, self.chemin, attente=5, monte=self.monte)
        self.assertEqual(self.lignes.count("attention : disque pas fermé à l'arrêt (umount : code 32)"), 2)
        self.disques.panne_fermeture = OSError('/run/hakos-disques/usb-Disque_A1')
        gestion.fermer_disques(self.gestion, self.monte)
        self.assertIn("attention : disque pas fermé à l'arrêt (OSError)", self.lignes)
        self.assertNotIn('/run/hakos-disques', ' '.join(self.lignes))

    def test_disque_trop_lent_ne_bloque_pas_l_arret(self):
        self.disques.bloque = threading.Event()
        jeton = self.ouvrir()
        gestion.arreter_service(self.gestion, self.serveur, self.chemin, attente=5, attente_disques=0.05,
                                monte=self.monte)
        self.assertIn("attention : un disque n'a pas fini de se fermer à temps", self.lignes)
        self.assertIsNone(self.gestion.sessions.valider(jeton))
        self.disques.bloque.set()

    def test_liste_impossible_a_l_arret(self):
        self.disques.panne = OSError('/sys/block')
        self.assertEqual(gestion.fermer_disques(self.gestion, self.monte), 0)
        self.assertIn("disques : liste impossible à l'arrêt (OSError)", self.lignes)

    def test_vrai_controle_du_point_de_montage(self):
        # Avec os.path.ismount : un dossier ordinaire n'est pas un point de montage, rien n'est fermé.
        for point in self.disques.points.values():
            point.mkdir(parents=True)
        self.assertEqual(gestion.fermer_disques(self.gestion), 0)
        self.assertEqual(self.disques.fermes, [])


class Controles(Api):
    def test_hote_origine_et_en_tete(self):
        for hote in ('exemple.fr', 'hako.local.exemple.fr', '8.8.8.8', '[::1]', ''):
            with self.subTest(hote=hote):
                self.assertEqual(self.appel('GET', 'resume', entetes={'Host': hote}),
                                 (403, {'erreur': 'interdit', 'message': gestion.MESSAGE_INTERDIT}))
        for hote in ('hako.local', 'hako-2.local', '192.168.1.20:80'):
            with self.subTest(hote=hote):
                self.assertEqual(self.appel('GET', 'resume', entetes={'Host': hote})[0], 200)
        self.assertEqual(self.appel('GET', 'resume', entetes={'Origin': 'http://exemple.fr'})[0], 403)
        self.assertEqual(self.appel('GET', 'resume', entetes={'Origin': 'http://hako.local'})[0], 200)
        self.assertEqual(self.appel('POST', 'session', {'mot_de_passe': MOT_RESPONSABLE},
                                    entetes={'X-Requested-With': None})[0], 403)
        self.assertEqual(self.immich.connexions, [])

    def test_fermer_la_session_demande_l_en_tete_aussi(self):
        jeton = self.ouvrir()
        sans_en_tete = {'X-Requested-With': None}
        self.assertEqual(self.appel('DELETE', 'session', jeton=jeton, entetes=sans_en_tete)[0], 403)
        self.assertIsNotNone(self.gestion.sessions.valider(jeton))
        self.assertEqual(self.appel('DELETE', 'session', jeton=jeton)[0], 200)

    def test_requetes_refusees(self):
        for methode, route, attendu in (('GET', 'inconnue', 404), ('GET', '', 404), ('PUT', 'resume', 405),
                                        ('GET', 'session', 405), ('DELETE', 'vue', 405),
                                        ('POST', 'resume', 405), ('PATCH', 'agir', 405),
                                        ('OPTIONS', 'resume', 405)):
            with self.subTest(methode=methode, route=route):
                statut, corps = self.appel(methode, route)
                self.assertEqual(statut, attendu)
                self.assertEqual(set(corps), {'erreur', 'message'})
        trop_long = json.dumps({'mot_de_passe': 'a' * 20000}).encode()
        for brut, type_, attendu in ((b'{"mot_de_passe": "x"}', 'text/plain', 415),
                                     (b'[1]', 'application/json', 400),
                                     (b'{"mot', 'application/json', 400),
                                     (trop_long, 'application/json', 413)):
            with self.subTest(attendu=attendu):
                self.assertEqual(self.appel('POST', 'session', brut=brut, entetes={'Content-Type': type_})[0],
                                 attendu)
        self.assertEqual(self.immich.connexions, [])

    def test_head_sans_corps(self):
        connexion = ConnexionUnix(self.chemin)
        connexion.request('HEAD', '/api/gestion/resume', headers={'Host': 'hako.local'})
        reponse = connexion.getresponse()
        self.assertEqual((reponse.status, reponse.read()), (405, b''))
        # La connexion sert encore : rien de trop n'a été écrit après les en-têtes.
        connexion.request('GET', '/api/gestion/resume', headers={'Host': 'hako.local'})
        self.assertEqual(connexion.getresponse().status, 200)
        connexion.close()


class CartesAbimees(Api):
    def modules(self):
        self.essai = ModuleEssai()
        return (self.essai, ModuleDate(), ModulePerdu())

    def test_une_carte_qui_ne_s_ecrit_pas_ne_cache_pas_l_ecran(self):
        statut, vue = self.appel('GET', 'vue', jeton=self.ouvrir())
        self.assertEqual(statut, 200)
        rubriques = {r['id']: [c['id'] for c in r['cartes']] for r in vue['rubriques']}
        self.assertEqual(rubriques['copie'], ['essai-disques', 'date-place'])
        self.assertIn('module date : carte hors format, pas montrée', self.lignes)

    def test_carte_ne_repond_pas_dans_une_rubrique_de_l_ecran(self):
        vue = self.appel('GET', 'vue', jeton=self.ouvrir())[1]
        hako = [r for r in vue['rubriques'] if r['id'] == 'hako'][0]
        self.assertIn('perdu-indisponible', [c['id'] for c in hako['cartes']])
        self.assertIn('module perdu : cartes en panne (OSError)', self.lignes)
        self.assertNotIn('/run/hakos-disques', ' '.join(self.lignes))


class ModuleLent:
    """Attend, dans cartes(), qu'un autre module soit lu en même temps (barrière à deux) : lus l'un
    après l'autre, les deux attendraient en vain et seraient « en panne »."""

    def __init__(self, nom, barriere, ordre):
        self.NOM = nom
        self.barriere = barriere
        self.ordre = ordre

    def cartes(self, ctx):
        self.barriere.wait()
        return [{'id': self.NOM, 'rubrique': 'personnes', 'ordre': self.ordre, 'titre': self.NOM}]

    def agir(self, ctx, carte, action, element, champs):
        return {}


class LectureEnMemeTemps(Api):
    def modules(self):
        barriere = threading.Barrier(2, timeout=3)
        return (ModuleLent('second', barriere, 20), ModuleLent('premier', barriere, 10))

    def test_les_modules_sont_lus_en_meme_temps_et_les_cartes_restent_en_ordre(self):
        statut, vue = self.appel('GET', 'vue', jeton=self.ouvrir())
        self.assertEqual(statut, 200)
        personnes, = vue['rubriques']
        self.assertEqual([c['id'] for c in personnes['cartes']], ['premier', 'second'])
        self.assertFalse([ligne for ligne in self.lignes if 'en panne' in ligne])


class ArretPendantLaVeille(Api):
    def modules(self):
        self.nuit = ModuleNuit()
        return (self.nuit,)

    def test_copie_de_nuit_lancee_pendant_l_arret(self):
        veille = threading.Thread(target=self.gestion.boucle_veille, daemon=True)
        veille.start()
        self.assertTrue(self.nuit.dans_la_veille.wait(5))
        gestion.arreter_service(self.gestion, self.serveur, self.chemin, attente=5, veille=veille)
        # Le tour de veille a fini (copie lancée), puis la copie a été arrêtée : rien ne tourne plus.
        self.assertFalse(veille.is_alive())
        self.assertIsNone(self.gestion.travaux.en_cours())
        self.assertEqual(self.gestion.travaux.dernier('copie')['phrase'], travaux.PHRASE_COUPE)


class ModuleCopieComplete(ModuleCopie):
    """Comme le module « copie » : la date de l'accueil est celle de sa dernière copie complète."""

    def __init__(self):
        super().__init__()
        self.complete = None

    def derniere_complete(self, ctx):
        return self.complete


class Accueil(Api):
    def modules(self):
        self.copie = ModuleCopieComplete()
        return (self.copie,)

    def copier(self, jeton):
        self.assertEqual(self.appel('POST', 'agir', {'carte': 'copie-disques', 'action': 'copier'}, jeton),
                         (200, {'message': 'La copie commence.', 'travail': True}))

    def test_date_de_la_derniere_copie_complete(self):
        self.assertIsNone(self.appel('GET', 'resume')[1]['derniere_copie'])
        jeton = self.ouvrir()
        self.copie.suite.set()
        # Une copie allée au bout mais « à refaire » (des fichiers ne se lisaient pas) : pas de date.
        self.copier(jeton)
        self.assertTrue(self.gestion.travaux.attendre(5))
        self.assertIsNotNone(self.gestion.travaux.derniere_reussite('copie'))
        self.assertIsNone(self.appel('GET', 'resume')[1]['derniere_copie'])
        # Complète : la date est celle que donne le module.
        self.copie.complete = FIN
        self.assertEqual(self.appel('GET', 'resume')[1]['derniere_copie'], FIN)
        # Une heure plus tard, une copie arrêtée en route : la date reste celle de la copie complète.
        self.horloge.avancer(3600)
        self.copie.suite.clear()
        self.copier(jeton)
        self.assertTrue(self.gestion.travaux.arreter())
        self.assertTrue(self.gestion.travaux.attendre(5))
        self.assertEqual(self.gestion.travaux.dernier('copie')['phrase'],
                         'Le disque a été débranché pendant la copie.')
        resume = self.appel('GET', 'resume')[1]
        del resume['changement']
        self.assertEqual(resume, {'travail': None, 'a_faire': [], 'derniere_copie': FIN,
                                  'bouton': {'ouvert': False, 'minutes': 0}})

    def test_la_consigne_de_debrancher_survit_a_la_fin_de_la_session(self):
        # Une première copie dure des heures : la session finit (60 min au plus) avant elle. La phrase
        # de fin, qui peut citer un prénom, n'est rendue qu'avec le mot de passe ; la consigne « ne
        # débranchez pas encore », un mot fixe, est rendue sans lui.
        phrase = f'Copie terminée pour {PRENOM}. Ne débranchez pas encore le disque.'
        self.copie.fin = {'phrase': phrase, 'nombres': {'fichiers': 3}, 'debrancher': travaux.DEBRANCHER_NON}
        jeton = self.ouvrir()
        self.copier(jeton)
        self.horloge_session.t += session.DUREE_MAX + 1
        self.copie.suite.set()
        self.assertTrue(self.gestion.travaux.attendre(5))
        public = {'sorte': 'copie', 'fin': FIN, 'resultat': 'fini', 'titre': 'Copie de secours',
                  'debrancher': 'non'}
        for avec in (jeton, None):
            statut, corps = self.appel('GET', 'travail', jeton=avec)
            self.assertEqual((statut, corps), (200, {'travail': None, 'dernier': public, 'attente': public}))
            self.assertNotIn(PRENOM, json.dumps(corps, ensure_ascii=False))
        # Le mot de passe retapé : la phrase entière, avec la même consigne.
        jeton = self.ouvrir()
        corps = self.appel('GET', 'travail', jeton=jeton)[1]
        self.assertEqual((corps['dernier']['phrase'], corps['dernier']['debrancher']), (phrase, 'non'))
        self.assertEqual(corps['attente'], corps['dernier'])
        # Un autre travail (une lecture de clé) finit après : « dernier » est le sien, « attente » garde le
        # « Ne débranchez pas encore » de la copie, avec ou sans le mot de passe, en mots fixes sans lui.
        self.horloge.avancer(60)
        self.gestion.travaux.lancer('lecture_disque', 'Lecture d’un disque branché',
                                    lambda avancement, arret: {'phrase': f'Lu pour {PRENOM}.'})
        self.assertTrue(self.gestion.travaux.attendre(5))
        for avec in (jeton, None):
            corps = self.appel('GET', 'travail', jeton=avec)[1]
            self.assertEqual(corps['dernier']['sorte'], 'lecture_disque')
            self.assertEqual((corps['attente']['sorte'], corps['attente']['debrancher']), ('copie', 'non'))
        self.assertEqual(corps['attente'], public)
        self.assertNotIn(PRENOM, json.dumps(corps, ensure_ascii=False))
        # Disque débranché sans risque : plus rien en attente.
        self.gestion.travaux.oublier_consigne(('copie',))
        self.assertIsNone(self.appel('GET', 'travail')[1]['attente'])

    def test_module_de_copie_en_panne_pas_de_date(self):
        def en_panne(ctx):
            raise OSError('disque')

        self.copie.derniere_complete = en_panne
        statut, resume = self.appel('GET', 'resume')
        self.assertEqual((statut, resume['derniere_copie']), (200, None))
        self.assertIn('module copie : derniere_complete en panne (OSError)', self.lignes)


if __name__ == '__main__':
    unittest.main()
