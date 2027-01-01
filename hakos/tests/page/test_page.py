"""La page de la HAKO, « Gérer ma HAKO » et leur page d'essai : la fausse API dit ce que dira le service.

Un vrai serveur de la page d'essai sur 127.0.0.1 (port choisi par le système), son état en mémoire
avec une horloge injectée ; les formes de réponse sont comparées à celles du code du service
(travaux.py, session.py). Les fichiers de la page sont lus tels quels.
"""

import hashlib
import http.client
import json
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from commun import BOITE, DEPOT, NGINX, SITE, Horloge, charger_page_essai

ESSAI = charger_page_essai()

import gestion  # noqa: E402 : chemin du code de la box posé par la page d'essai
import session  # noqa: E402
import travaux  # noqa: E402
from travaux import Travaux  # noqa: E402

HOTE = 'hako.local'


class FausseApi(unittest.TestCase):
    def setUp(self):
        self.horloge = Horloge()
        self.journal = []
        self.maison = ESSAI.Maison(600, 3600, horloge=self.horloge)
        entetes = [ESSAI.lire_entetes(NGINX / nom) for nom in ('accueil.conf', 'entetes-page.conf')]
        self.serveur = ESSAI.Serveur(('127.0.0.1', 0), self.maison, *entetes, horloge=self.horloge,
                                     journal=self.journal.append)
        self.fil = threading.Thread(target=self.serveur.serve_forever, daemon=True)
        self.fil.start()
        self.addCleanup(self.serveur.server_close)
        self.addCleanup(self.serveur.shutdown)

    def appel(self, methode, chemin, corps=None, entetes=None):
        """(statut, en-têtes, JSON ou octets) d'une requête sur une connexion neuve."""
        connexion = http.client.HTTPConnection('127.0.0.1', self.serveur.server_address[1], timeout=5)
        self.addCleanup(connexion.close)
        tous = {'Host': HOTE}
        if methode in ('POST', 'DELETE'):
            tous['X-Requested-With'] = 'hako'
        donnees = None
        if corps is not None:
            donnees = json.dumps(corps).encode()
            tous['Content-Type'] = 'application/json'
        tous.update(entetes or {})
        tous = {nom: valeur for nom, valeur in tous.items() if valeur is not None}
        connexion.request(methode, chemin, body=donnees, headers=tous)
        reponse = connexion.getresponse()
        brut = reponse.read()
        if 'json' in (reponse.getheader('Content-Type') or ''):
            return reponse.status, reponse, json.loads(brut)
        return reponse.status, reponse, brut

    def ouvrir(self):
        statut, _, corps = self.appel('POST', '/api/gestion/session', {'mot_de_passe': ESSAI.MOT_ESSAI})
        self.assertEqual(statut, 200)
        return corps['jeton']

    def test_la_date_de_la_derniere_copie_a_la_forme_du_service(self):
        # Le service rend travaux.derniere_reussite('copie') : une date ISO, ou None.
        with tempfile.TemporaryDirectory() as dossier:
            heure = datetime(2026, 12, 28, 3, 2, 5, tzinfo=timezone(timedelta(hours=1)))
            travaux = Travaux(Path(dossier) / 'travaux.json', lambda: heure, lambda texte: None,
                              demarrer_fil=lambda cible: cible())
            self.assertIsNone(travaux.derniere_reussite('copie'))
            travaux.lancer('copie', 'Copie de secours', lambda avancement, arret: {'phrase': 'Fini.'})
            du_service = travaux.derniere_reussite('copie')
        statut, _, resume = self.appel('GET', '/api/gestion/resume')
        self.assertEqual(statut, 200)
        self.assertIs(type(resume['derniere_copie']), type(du_service))
        datetime.fromisoformat(resume['derniere_copie'])
        # Une copie lancée par la page, allée au bout : la date est celle de sa fin.
        jeton = self.ouvrir()
        demande = {'carte': 'copie-disque', 'action': 'copier', 'element': None, 'champs': {}}
        statut, _, corps = self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})
        self.assertEqual((statut, corps.get('travail')), (200, True))
        debut = self.horloge()
        self.horloge.avancer(60)
        statut, _, resume = self.appel('GET', '/api/gestion/resume')
        duree = sum(etape[1] for etape in ESSAI.SORTES['copie']['etapes'])
        self.assertEqual(resume['derniere_copie'], ESSAI.date_iso(debut + duree))
        self.assertIsNone(resume['travail'])

    def test_mot_de_passe_oublie_par_le_bouton_une_fois(self):
        # Comme oubli.nouveau_mot : sans session, une fiche, la session fermée, puis la fenêtre fermée.
        jeton = self.ouvrir()
        statut, _, resume = self.appel('GET', '/api/gestion/resume')
        self.assertEqual(resume['bouton'], {'ouvert': True, 'minutes': 10})
        statut, _, corps = self.appel('POST', '/api/gestion/bouton', {})
        self.assertEqual(statut, 200)
        self.assertTrue(corps['fiche']['unique'])
        self.assertEqual(self.appel('GET', '/api/gestion/vue', entetes={'X-Hako-Session': jeton})[0], 401)
        statut, _, resume = self.appel('GET', '/api/gestion/resume')
        self.assertEqual(resume['bouton'], {'ouvert': False, 'minutes': 0})
        statut, _, corps = self.appel('POST', '/api/gestion/bouton', {})
        self.assertEqual((statut, corps['erreur']), (403, 'bouton'))

    def test_sans_le_mot_de_passe_le_dernier_travail_n_a_pas_sa_phrase(self):
        statut, _, corps = self.appel('GET', '/api/gestion/travail')
        self.assertEqual(statut, 200)
        self.assertEqual(set(corps['dernier']), set(gestion.CLES_DERNIER_PUBLIQUES))
        self.assertNotIn('phrase', corps['dernier'])
        jeton = self.ouvrir()
        statut, _, corps = self.appel('GET', '/api/gestion/travail', entetes={'X-Hako-Session': jeton})
        self.assertIn('phrase', corps['dernier'])

    def test_la_consigne_de_debrancher_survit_a_la_fin_de_la_session(self):
        # Comme le service : sans session, ni phrase ni prénom, mais la consigne fixe de fin.
        jeton = self.ouvrir()
        session_ = {'X-Hako-Session': jeton}
        demande = {'carte': 'hako-essai', 'action': 'pas_ferme', 'element': None, 'champs': {}}
        self.assertEqual(self.appel('POST', '/api/gestion/agir', demande, session_)[0], 200)
        demande = {'carte': 'copie-disque', 'action': 'copier', 'element': None, 'champs': {}}
        self.assertEqual(self.appel('POST', '/api/gestion/agir', demande, session_)[0], 200)
        self.horloge.avancer(2 * 3600)      # la session a fini avant la copie
        statut, _, corps = self.appel('GET', '/api/gestion/travail', entetes=session_)
        self.assertEqual(statut, 200)
        dernier = corps['dernier']
        self.assertEqual(dernier, {'sorte': 'copie', 'fin': dernier['fin'], 'resultat': 'fini',
                                   'titre': 'Copie de secours', 'debrancher': travaux.DEBRANCHER_NON})
        self.assertIn(dernier['debrancher'], travaux.CONSIGNES)
        session_ = {'X-Hako-Session': self.ouvrir()}
        statut, _, corps = self.appel('GET', '/api/gestion/travail', entetes=session_)
        self.assertTrue(corps['dernier']['phrase'].endswith(ESSAI.FIN_PAS_FERME))
        # « Débrancher le disque » fait : la consigne est oubliée, comme copie.oublier_consigne.
        demande = {'carte': 'copie-disque', 'action': 'debrancher', 'element': None, 'champs': {}}
        statut, _, corps = self.appel('POST', '/api/gestion/agir', demande, session_)
        self.assertEqual((statut, corps['message']), (200, ESSAI.EJECTE))
        dernier = self.appel('GET', '/api/gestion/travail')[2]['dernier']
        self.assertEqual((dernier['sorte'], dernier['debrancher']), ('copie', None))
        # Un rangement : sa phrase cite un prénom, jamais rendu sans session.
        demande = {'carte': 'photos-carte', 'action': 'ranger', 'element': None,
                   'champs': {'personne': 'p1'}}
        jeton = self.ouvrir()
        self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})
        self.horloge.avancer(2 * 3600)
        corps = self.appel('GET', '/api/gestion/travail')[2]
        self.assertEqual((corps['dernier']['sorte'], corps['dernier']['debrancher']), ('rangement', 'oui'))
        for prenom in ('Léa', 'Marc', 'Tom', 'Zoé'):
            self.assertNotIn(prenom, json.dumps(corps, ensure_ascii=False))

    def test_attente_garde_le_dernier_non_comme_le_service(self):
        # Comme gestion.travail : « attente » est la dernière fin en « non », même si un rangement finit
        # après ; sans session, les mêmes clés que « dernier ».
        session_ = {'X-Hako-Session': self.ouvrir()}
        for carte, action in (('hako-essai', 'pas_ferme'), ('copie-disque', 'copier')):
            demande = {'carte': carte, 'action': action, 'element': None, 'champs': {}}
            self.assertEqual(self.appel('POST', '/api/gestion/agir', demande, session_)[0], 200)
        self.horloge.avancer(60)
        self.appel('GET', '/api/gestion/travail', entetes=session_)
        demande = {'carte': 'photos-carte', 'action': 'ranger', 'element': None, 'champs': {'personne': 'p1'}}
        self.assertEqual(self.appel('POST', '/api/gestion/agir', demande, session_)[0], 200)
        self.horloge.avancer(60)
        corps = self.appel('GET', '/api/gestion/travail')[2]
        self.assertEqual(corps['dernier']['sorte'], 'rangement')
        self.assertEqual((corps['attente']['sorte'], corps['attente']['debrancher']), ('copie', 'non'))
        self.assertEqual(set(corps['attente']), set(gestion.CLES_DERNIER_PUBLIQUES))
        self.assertIn('phrase', self.appel('GET', '/api/gestion/travail', entetes=session_)[2]['attente'])
        demande = {'carte': 'copie-disque', 'action': 'debrancher', 'element': None, 'champs': {}}
        self.assertEqual(self.appel('POST', '/api/gestion/agir', demande, session_)[0], 200)
        self.assertIsNone(self.appel('GET', '/api/gestion/travail')[2]['attente'])

    def test_fermer_la_session_demande_x_requested_with(self):
        jeton = self.ouvrir()
        statut, _, corps = self.appel('DELETE', '/api/gestion/session',
                                      entetes={'X-Hako-Session': jeton, 'X-Requested-With': None})
        self.assertEqual((statut, corps['erreur']), (403, 'interdit'))
        statut, _, _ = self.appel('DELETE', '/api/gestion/session', entetes={'X-Hako-Session': jeton})
        self.assertEqual(statut, 200)
        statut, _, corps = self.appel('GET', '/api/gestion/vue', entetes={'X-Hako-Session': jeton})
        self.assertEqual((statut, corps['message']), (401, session.MESSAGE_FIN))

    def test_les_phrases_du_mot_de_passe_sont_celles_du_service(self):
        vide = self.appel('POST', '/api/gestion/session', {'mot_de_passe': '   '})
        self.assertEqual((vide[0], vide[2]['message']), (400, session.MESSAGE_VIDE))
        phrases = [self.appel('POST', '/api/gestion/session', {'mot_de_passe': 'faux'})[2]['message']
                   for _ in range(3)]
        self.assertEqual(phrases, [session.MESSAGE_FAUX, session.MESSAGE_FAUX, session.MESSAGE_FAUX_ENCORE])

    def test_le_frein_donne_l_attente_en_secondes_et_retry_after(self):
        for _ in range(session.ESSAIS_LIBRES - 1):
            self.assertEqual(self.appel('POST', '/api/gestion/session', {'mot_de_passe': 'faux'})[0], 401)
        statut, reponse, corps = self.appel('POST', '/api/gestion/session', {'mot_de_passe': 'faux'})
        self.assertEqual((statut, corps['erreur'], corps['attente']), (429, 'trop_d_essais', 60))
        self.assertEqual(reponse.getheader('Retry-After'), '60')
        self.assertEqual(corps['message'], session.message_attente(60))
        # Même le bon mot de passe attend ; une minute plus tard, il passe.
        bon = {'mot_de_passe': ESSAI.MOT_ESSAI}
        self.assertEqual(self.appel('POST', '/api/gestion/session', bon)[0], 429)
        self.horloge.avancer(60)
        self.ouvrir()

    def test_un_hote_ou_une_origine_d_ailleurs_est_refuse(self):
        self.assertEqual(self.appel('GET', '/api/gestion/resume', entetes={'Host': 'exemple.fr'})[0], 403)
        statut, _, _ = self.appel('GET', '/api/gestion/resume', entetes={'Origin': 'http://exemple.fr'})
        self.assertEqual(statut, 403)
        statut, _, _ = self.appel('GET', '/api/gestion/resume', entetes={'Origin': f'http://{HOTE}'})
        self.assertEqual(statut, 200)

    def test_un_corps_refuse_sans_etre_lu_ferme_la_connexion(self):
        statut, reponse, _ = self.appel('POST', '/api/gestion/session', {'mot_de_passe': 'faux'},
                                        {'X-Requested-With': None})
        self.assertEqual((statut, reponse.getheader('Connection')), (403, 'close'))

    def test_les_pages_ont_la_politique_de_contenu_d_accueil_conf(self):
        attendue = dict(ESSAI.lire_entetes(NGINX / 'accueil.conf'))['Content-Security-Policy']
        self.assertIn("script-src 'self'", attendue)
        for chemin in ('/', '/gerer/', '/gerer/gerer.js', '/style.css'):
            statut, reponse, _ = self.appel('GET', chemin)
            self.assertEqual((statut, reponse.getheader('Content-Security-Policy')), (200, attendue), chemin)

    def test_rien_hors_du_dossier_de_la_page(self):
        for chemin in ('/../scripts/essai-page-gestion.py', '/%2e%2e/README.md', '/.git/config',
                       '/arret.html'):
            self.assertEqual(self.appel('GET', chemin)[0], 404, chemin)

    def test_changement_et_relecture_sans_geste(self):
        statut, _, resume = self.appel('GET', '/api/gestion/resume')
        self.assertEqual(statut, 200)
        depart = resume['changement']
        self.assertIs(type(depart), int)
        jeton = self.ouvrir()
        session_ = {'X-Hako-Session': jeton}
        vue = self.appel('GET', '/api/gestion/vue', entetes=session_)[2]
        self.assertEqual(vue['changement'], depart)
        # La carte mémoire débranchée, puis rebranchée 5 s plus tard : le nombre bouge deux fois.
        demande = {'carte': 'hako-essai', 'action': 'brancher', 'element': None, 'champs': {}}
        self.assertEqual(self.appel('POST', '/api/gestion/agir', demande, session_)[0], 200)
        debranchee = self.appel('GET', '/api/gestion/resume')[2]['changement']
        self.assertNotEqual(debranchee, depart)
        self.horloge.avancer(ESSAI.DELAI_BRANCHEMENT)
        resume = self.appel('GET', '/api/gestion/resume')[2]
        self.assertNotEqual(resume['changement'], debranchee)
        self.assertIn('photos-carte', [c['id'] for c in resume['a_faire']])
        # La page relit la vue sans geste : la session ne dure pas plus longtemps pour autant.
        auto = {**session_, gestion.ENTETE_RELECTURE: 'auto'}
        self.horloge.avancer(9 * 60)
        statut, _, vue = self.appel('GET', '/api/gestion/vue', entetes=auto)
        self.assertEqual((statut, vue['changement']), (200, resume['changement']))
        self.assertEqual(self.maison.relectures_auto, 1)
        self.horloge.avancer(2 * 60)
        self.assertEqual(self.appel('GET', '/api/gestion/vue', entetes=auto)[0], 401)

    def test_relecture_demandee_prolonge_la_session(self):
        session_ = {'X-Hako-Session': self.ouvrir()}
        self.horloge.avancer(9 * 60)
        self.assertEqual(self.appel('GET', '/api/gestion/vue', entetes=session_)[0], 200)
        self.horloge.avancer(2 * 60)
        self.assertEqual(self.appel('GET', '/api/gestion/vue', entetes=session_)[0], 200)

    def test_un_travail_fait_bouger_le_changement(self):
        jeton = self.ouvrir()
        depart = self.appel('GET', '/api/gestion/resume')[2]['changement']
        demande = {'carte': 'copie-disque', 'action': 'copier', 'element': None, 'champs': {}}
        self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})
        pendant = self.appel('GET', '/api/gestion/resume')[2]['changement']
        self.assertNotEqual(pendant, depart)
        self.horloge.avancer(60)
        self.assertNotEqual(self.appel('GET', '/api/gestion/resume')[2]['changement'], pendant)

    def test_le_rapport_est_un_fichier_a_enregistrer(self):
        jeton = self.ouvrir()
        demande = {'carte': 'hako-test', 'action': 'rapport', 'element': None, 'champs': {}}
        statut, _, corps = self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})
        self.assertEqual(statut, 200)
        self.assertNotIn('fiche', corps)
        self.assertEqual(gestion.fichier_propre(corps['telecharger']), corps['telecharger'])
        self.assertRegex(corps['telecharger']['nom'], r'\Arapport-hako-\d{4}-\d{2}-\d{2}\.txt\Z')
        self.assertNotIn('Léa', corps['telecharger']['texte'])

    def test_le_depot_des_invites_donne_un_qr_code(self):
        jeton = self.ouvrir()
        demande = {'carte': 'photos-invites', 'action': 'ouvrir', 'element': None,
                   'champs': {'nom': 'Anniversaire de Zoé', 'jours': '3'}}
        statut, _, corps = self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})
        self.assertEqual(statut, 200)
        fiche = corps['fiche']
        self.assertTrue(gestion.qr_valide(fiche['qr']))
        self.assertEqual(fiche['adresse'], 'http://hako-photos.local/s/anniversaire-de-zoe')
        self.assertEqual(fiche['qr'], ESSAI.qr_code(fiche['adresse']))

    def test_seule_la_fiche_d_un_mot_de_passe_est_unique(self):
        # La page ne demande de garder la fiche (case, sortie bloquée) que pour « unique » : un mot de
        # passe que la HAKO ne remontrera pas. Le dépôt des invités se remontre quand on veut.
        jeton = self.ouvrir()
        demande = {'carte': 'personnes-ajouter', 'action': 'ajouter', 'element': None,
                   'champs': {'prenom': 'Inès'}}
        statut, _, corps = self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})
        self.assertEqual(statut, 200)
        self.assertIs(corps['fiche']['unique'], True)
        demande = {'carte': 'photos-invites', 'action': 'ouvrir', 'element': None,
                   'champs': {'nom': 'Anniversaire de Zoé', 'jours': '3'}}
        corps = self.appel('POST', '/api/gestion/agir', demande, {'X-Hako-Session': jeton})[2]
        self.assertNotIn('unique', corps['fiche'])
        # gestion.reponse_action laisse passer le champ, comme dans le service.
        reponse, _ = gestion.reponse_action({'message': 'x', 'fiche': {'unique': True}})
        self.assertIs(reponse['fiche']['unique'], True)

    def test_le_journal_ne_garde_ni_mot_de_passe_ni_jeton(self):
        jeton = self.ouvrir()
        self.appel('POST', '/api/gestion/session', {'mot_de_passe': 'faux-mot-42'})
        self.appel('GET', '/api/gestion/vue', entetes={'X-Hako-Session': jeton})
        self.assertIn('GET /api/gestion/vue 200', self.journal)
        texte = '\n'.join(self.journal)
        for secret in (ESSAI.MOT_ESSAI, 'faux-mot-42', jeton, 'Léa'):
            self.assertNotIn(secret, texte)


class QrCode(unittest.TestCase):
    """La forme du QR code de la page d'essai (ISO/IEC 18004) ; un téléphone qui le lit : pas essayé ici."""

    def test_taille_marge_et_reperes(self):
        adresse = 'http://hako-photos.local/s/anniversaire-de-zoe'
        for texte, version in (('a', 1), (adresse, 4), ('x' * 200, 10)):
            with self.subTest(version=version):
                lignes = ESSAI.qr_code(texte)
                cote = 17 + 4 * version
                self.assertEqual(len(lignes), cote + 8)
                self.assertTrue(gestion.qr_valide(lignes))
                # Marge blanche de 4 points tout autour.
                for ligne in lignes[:4] + lignes[-4:]:
                    self.assertEqual(set(ligne), {'0'})
                self.assertTrue(all(set(ligne[:4] + ligne[-4:]) == {'0'} for ligne in lignes))
                points = [ligne[4:-4] for ligne in lignes[4:-4]]
                repere = ['1111111', '1000001', '1011101', '1011101', '1011101', '1000001', '1111111']
                for x, y in ((0, 0), (cote - 7, 0), (0, cote - 7)):
                    self.assertEqual([ligne[x:x + 7] for ligne in points[y:y + 7]], repere)
                # Lignes de synchronisation entre les repères.
                self.assertEqual(points[6][8:cote - 8], ('10' * cote)[:cote - 16])
                self.assertEqual(''.join(ligne[6] for ligne in points[8:cote - 8]), ('10' * cote)[:cote - 16])
                self.assertEqual(points[cote - 8][8], '1')

    def test_trop_long(self):
        with self.assertRaises(ValueError):
            ESSAI.qr_code('x' * 300)


class FinDuTravailEnDirect(unittest.TestCase):
    """lireTravail() de gerer.js, joué par node (tests/page/page_travail.js) : ce que montre la bande."""

    SOIR = '2026-12-27T19:00:00+00:00'      # une copie à la main, le soir
    MATIN = '2026-12-28T03:10:00+00:00'     # la copie de nuit
    LECTURE = '2026-12-28T08:00:00+00:00'   # la lecture d'une clé
    IMPORT = {'sorte': 'import', 'fin': '2026-12-28T07:50:00+00:00', 'resultat': 'rate',
              'titre': 'Rangement des photos d’un disque', 'debrancher': travaux.DEBRANCHER_NON}

    def setUp(self):
        if shutil.which('node') is None:
            self.skipTest('node absent')

    def jouer(self, reponses, suivi=None, heure='2026-12-28T08:00:10+00:00'):
        scenario = {'suivi': suivi or {}, 'reponses': reponses,
                    'heure': int(datetime.fromisoformat(heure).timestamp() * 1000)}
        fini = subprocess.run(['node', str(DEPOT / 'tests' / 'page' / 'page_travail.js'),
                               str(SITE / 'gerer' / 'gerer.js'), json.dumps(scenario)],
                              capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(fini.returncode, 0, fini.stderr)
        return json.loads(fini.stdout)

    def fin(self, sorte, date, debrancher, titre='Lecture d’un disque branché'):
        return {'sorte': sorte, 'fin': date, 'resultat': 'fini', 'titre': titre, 'debrancher': debrancher}

    def test_ne_debranchez_pas_reste_quand_un_autre_travail_finit_apres(self):
        # Une carte pas fermée ('non'), puis la lecture d'une autre clé, lancée seule, qui finit après.
        lecture = self.fin('lecture_disque', self.LECTURE, None)
        suivi = {'enCours': True, 'sorte': 'lecture_disque', 'titre': 'Lecture d’un disque branché'}
        for avant in (suivi, None):          # page qui suit la lecture en direct, puis page rechargée
            with self.subTest(en_direct=avant is not None):
                vu, = self.jouer([{'travail': None, 'dernier': lecture, 'attente': self.IMPORT}], avant)
                self.assertTrue(vu['bande'])
                self.assertEqual((vu['titre'], vu['fin']),
                                 (self.IMPORT['titre'], 'import|' + self.IMPORT['fin']))
                self.assertTrue(vu['debrancher'].startswith('Ne débranchez pas encore le disque'), vu)

    def test_la_copie_de_nuit_ne_dit_pas_vous_pouvez_debrancher_par_dessus(self):
        nuit = self.fin('copie', self.LECTURE, travaux.DEBRANCHER_OUI, 'Copie de secours')
        suivi = {'enCours': True, 'sorte': 'copie', 'titre': 'Copie de secours'}
        vu, = self.jouer([{'travail': None, 'dernier': nuit, 'attente': self.IMPORT}], suivi)
        self.assertTrue(vu['debrancher'].startswith('Ne débranchez pas encore le disque'), vu)
        self.assertEqual(vu['titre'], self.IMPORT['titre'])

    def test_la_consigne_oubliee_la_fin_disparait(self):
        lecture = self.fin('lecture_disque', self.LECTURE, None)
        vus = self.jouer([{'travail': None, 'dernier': lecture, 'attente': self.IMPORT},
                          {'travail': None, 'dernier': lecture, 'attente': None}])
        self.assertEqual([vu['bande'] for vu in vus], [True, False])

    def test_une_autre_fin_de_la_meme_sorte_n_est_pas_prise_pour_la_fin_suivie(self):
        # Le soir, une copie à la main ; sa fin reste à l'écran (tablette). Au matin, la copie de nuit
        # a fini en « oui » sans que la page la suive : elle n'est pas dessinée à la place.
        suivi = {'finAffichee': True, 'sorte': 'copie', 'titre': 'Copie de secours', 'consigne': 'oui',
                 'fin': f'copie|{self.SOIR}'}
        nuit = self.fin('copie', self.MATIN, travaux.DEBRANCHER_OUI, 'Copie de secours')
        vu, = self.jouer([{'travail': None, 'dernier': nuit, 'attente': None}], suivi)
        self.assertEqual(vu['fin'], f'copie|{self.SOIR}')
        self.assertNotIn('Vous pouvez débrancher', vu['debrancher'])
        # La même fin, relue (après le mot de passe) : redessinée.
        soir = self.fin('copie', self.SOIR, travaux.DEBRANCHER_OUI, 'Copie de secours')
        vu, = self.jouer([{'travail': None, 'dernier': soir, 'attente': None}], suivi)
        self.assertEqual((vu['fin'], vu['debrancher']),
                         (f'copie|{self.SOIR}', 'Vous pouvez débrancher le disque.'))


class ErreursDeLaPage(unittest.TestCase):
    """phraseRefus() et remedes() de gerer.js, joués par node (tests/page/page_refus.js) : chaque refus
    dit ce qui s'est passé, jamais un code seul, et propose la suite qui convient."""

    def setUp(self):
        if shutil.which('node') is None:
            self.skipTest('node absent')

    def jouer(self, cas):
        fini = subprocess.run(['node', str(DEPOT / 'tests' / 'page' / 'page_refus.js'),
                               str(SITE / 'gerer' / 'gerer.js'), json.dumps(cas)],
                              capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(fini.returncode, 0, fini.stderr)
        return json.loads(fini.stdout)

    def test_chaque_refus_a_sa_phrase_et_sa_suite(self):
        cas = [
            # Wi-Fi perdu, délai dépassé : une action est peut-être faite, on la regarde avant de refaire.
            [0, 'reseau', '', 'action'], [0, 'delai', '', 'action'], [504, '', '', 'action'],
            [0, 'reseau', '', 'lecture'], [0, 'reseau', '', 'choix'],
            # Service relancé : rien n'a été fait, on peut renvoyer.
            [502, '', '', 'action'], [503, '', '', 'lecture'],
            [500, 'interne', gestion.MESSAGE_ACTION, 'action'],
            [507, 'place', 'La HAKO n’a plus de place pour les photos.', 'action'],
            [409, 'perime', gestion.MESSAGE_PERIME, 'action'],
            [409, 'occupe', 'La HAKO termine d’abord un travail.', 'action'],
            [400, 'invalide', gestion.MESSAGE_INVALIDE, 'action'],
            [404, 'inconnu', gestion.MESSAGE_INCONNU, 'action'],
            [400, 'champ', 'Tapez le prénom de la personne.', 'action'],
            [429, 'frein', 'Trop d’essais à la suite.', 'action'],
            [500, '', '', 'lecture'],
            [500, 'interne', gestion.MESSAGE_ACTION, 'choix'],
            # Une erreur de la page après une action : on regarde, jamais « Réessayer » (fait en double).
            [None, '', '', 'action'], [None, '', '', 'lecture'],
        ]
        vus = self.jouer(cas)
        boutons = [b for _, b in vus]
        self.assertEqual(boutons, [
            ['mettreAJour'], ['mettreAJour'], ['mettreAJour'], ['reessayer'], ['reessayer'],
            ['reessayer'], ['reessayer'], ['mettreAJour', 'aide'], ['aide'], [], [],
            ['mettreAJour'], ['mettreAJour'], [], [], ['reessayer', 'aide'], ['mettreAJour', 'aide'],
            ['mettreAJour'], ['reessayer'],
        ])
        for (statut, code, _, _), (phrase, _) in zip(cas, vus):
            self.assertGreater(len(phrase), 20, (statut, code))
            self.assertNotRegex(phrase, r'\b[45]\d\d\b|interne|erreur', (statut, code))
        self.assertIn('Wi-Fi de la maison', vus[0][0])
        self.assertIn('mettez la page à jour', vus[0][0])
        self.assertIn('peut-être fini', vus[1][0])
        self.assertEqual(vus[1][0], vus[2][0])
        self.assertIn('puis réessayez', vus[3][0])

    def test_gerer_ne_dit_jamais_de_recharger_la_page(self):
        # Recharger « Gérer ma HAKO » ferme la session (le jeton ne vit que dans la page) : le bouton
        # « Mettre la page à jour » relit tout sans redemander le mot de passe. (L'accueil, sans session,
        # peut le dire.)
        fichiers = [SITE / 'gerer' / 'gerer.js', SITE / 'gerer' / 'index.html',
                    *sorted((BOITE / 'gestion').rglob('*.py'))]
        for fichier in fichiers:
            self.assertNotRegex(fichier.read_text(encoding='utf-8'), r'[Rr]echargez', fichier)

    def test_l_accueil_ne_conseille_pas_de_debrancher_une_hako_allumee(self):
        code = (SITE / 'accueil.js').read_text(encoding='utf-8')
        self.assertNotIn('Débranchez la HAKO', code)
        self.assertNotIn('ne répond${', code)
        self.assertIn('ne répondent pas.', code)

    def test_les_delais_de_la_page_attendent_nginx(self):
        # Une action attend la réponse de nginx (504 à proxy_read_timeout) avant que la page abandonne.
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        accueil = (NGINX / 'accueil.conf').read_text(encoding='utf-8')
        nginx = {int(s) for s in re.findall(r'proxy_read_timeout (\d+)s;', accueil)}
        delai = re.search(r'const DELAI_ACTION = (\d+)_(\d+);', code)
        self.assertIsNotNone(delai)
        self.assertGreater(int(delai.group(1) + delai.group(2)), max(nginx) * 1000)

    def test_une_grosse_action_attend_son_compte_a_rebours(self):
        # Joué par node (tests/page/page_decompte.js) : demarrer() pour de vrai, minuteries à la main.
        self.assertIn('const DECOMPTE = 3;', (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8'))
        fini = subprocess.run(['node', str(DEPOT / 'tests' / 'page' / 'page_decompte.js'),
                               str(SITE / 'gerer' / 'gerer.js')],
                              capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(fini.returncode, 0, fini.stderr)
        vus = json.loads(fini.stdout)
        annuler = vus['annuler']
        self.assertEqual(annuler['pendant'], {'visible': True, 'texte': 'Retrait de Tom dans 3\u00a0secondes',
                                              'bouton': True})
        self.assertEqual(annuler['apres2s']['texte'], 'Retrait de Tom dans 1\u00a0seconde')
        self.assertEqual(annuler['focus'], 'annuler-bouton')
        # Annulée : rien n'est envoyé, la phrase le dit, puis la bande s'en va.
        self.assertEqual(annuler['envoyes'], [])
        self.assertEqual(annuler['apres'], {'visible': True, 'texte': 'Annulé\u00a0: rien n’a été fait.',
                                            'bouton': False})
        self.assertFalse(annuler['bandeFinale']['visible'])
        # Au bout des 3 s, l'action part une fois, pas avant.
        self.assertEqual((vus['bout']['avant'], vus['bout']['envoyes']), ([], ['POST agir']))
        self.assertFalse(vus['bout']['bande']['visible'])
        # Seul « Annuler » annule. Page cachée ou quittée : l'action part tout de suite, en keepalive
        # pour aller au bout même si la page se ferme ; la session n'est pas fermée sous elle.
        self.assertEqual(vus['cachee']['envoyes'], ['POST agir keepalive'])
        self.assertFalse(vus['cachee']['bande']['visible'])
        self.assertEqual(vus['quittee']['envoyes'], ['POST agir keepalive'])
        self.assertEqual(vus['quitteeVide']['envoyes'], ['DELETE session keepalive'])
        # Une demande partie et sans réponse : la session n'est pas fermée sous elle.
        self.assertEqual(vus['quitteeEnRoute']['envoyes'], [])
        # Une seule à la fois : la première part quand la seconde commence.
        self.assertEqual((vus['deux']['premiere'], vus['deux']['seconde']), (True, False))
        self.assertIn('Retrait de Zoé', vus['deux']['bande']['texte'])
        # Session finie : plus rien ne peut partir, et le mot « session » n'est pas montré.
        self.assertFalse(vus['session']['part'])
        self.assertNotIn('session', vus['session']['bande']['texte'])
        # « Terminer » : l'action part d'abord ; la session n'est pas fermée sous elle.
        self.assertEqual(vus['terminer'], {'envoyes': ['POST agir'], 'session': None})
        self.assertFalse(vus['echap']['part'])
        # « Occupée » ne reste pas affiché une fois le travail fini.
        self.assertEqual(vus['occupee'], {'avant': True, 'apres': False, 'autre': True})
        for id_ in ('annuler', 'annuler-texte', 'annuler-bouton', 'annuler-barre'):
            self.assertIn(f'id="{id_}"', (SITE / 'gerer' / 'index.html').read_text(encoding='utf-8'))

    def test_une_police_changee_change_de_nom(self):
        # nginx les garde un an dans le navigateur (immutable, defaut.conf) : leur nom finit par le
        # début de leur empreinte, une police remplacée sous le même nom resterait l'ancienne.
        polices = sorted((BOITE / 'home').glob('*/fonts/*/*.woff2'))
        self.assertGreaterEqual(len(polices), 3)
        for police in polices:
            suffixe = re.search(r'-([0-9a-f]{8})\.woff2$', police.name)
            self.assertIsNotNone(suffixe, police.name)
            self.assertEqual(hashlib.sha256(police.read_bytes()).hexdigest()[:8], suffixe.group(1), police)
        self.assertIn('~^/fonts/.+\\.woff2$ "public, max-age=31536000, immutable";',
                      (NGINX / 'defaut.conf').read_text(encoding='utf-8'))

    def test_les_icones_ont_leur_licence(self):
        licence = (SITE / 'licences' / 'heroicons-LICENSE.txt').read_text(encoding='utf-8')
        self.assertTrue(licence.startswith('MIT License'))
        self.assertIn('Tailwind Labs', licence)
        self.assertIn('Heroicons 2.2.0', (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8'))


class FichiersDeLaPage(unittest.TestCase):
    """Ce que la politique de contenu interdit, et les identifiants que les scripts cherchent."""

    PAGES = (('index.html', 'accueil.js'), ('gerer/index.html', 'gerer/gerer.js'))

    def test_aucun_style_ni_script_en_ligne(self):
        for page, _ in self.PAGES:
            html = (SITE / page).read_text(encoding='utf-8')
            self.assertNotRegex(html, r'\sstyle\s*=', page)
            self.assertNotRegex(html, r'<style', page)
            self.assertNotRegex(html, r'\son[a-z]+\s*=', page)
            for script in re.findall(r'<script\b([^>]*)>(.*?)</script>', html, re.DOTALL):
                self.assertIn('src=', script[0], page)
                self.assertEqual(script[1].strip(), '', page)

    def test_chaque_identifiant_lu_par_le_script_existe_dans_sa_page(self):
        for page, script in self.PAGES:
            ids = set(re.findall(r'\sid="([^"]+)"', (SITE / page).read_text(encoding='utf-8')))
            lus = set(re.findall(r"\$\('([^']+)'\)", (SITE / script).read_text(encoding='utf-8')))
            self.assertTrue(lus, script)
            self.assertEqual(lus - ids, set(), script)

    def test_phrase_quand_la_hako_relance_cette_partie(self):
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        self.assertIn("relance: 'La HAKO relance cette partie. Réessayez dans une minute.'", code)
        for fichier in (SITE / 'gerer' / 'gerer.js', SITE / 'accueil.js', SITE / 'index.html',
                        SITE / 'gerer' / 'index.html', ESSAI.__file__):
            self.assertNotIn('redémarre ce service', Path(fichier).read_text(encoding='utf-8'), fichier)

    def test_la_fiche_ne_retient_que_si_elle_est_unique(self):
        html = (SITE / 'gerer' / 'index.html').read_text(encoding='utf-8')
        self.assertRegex(html, r'<p class="note" id="fiche-unique" hidden>[^<]*ne pourra plus l’afficher')
        self.assertRegex(html, r'<label class="case" id="fiche-case" hidden><input type="checkbox" '
                               r'id="fiche-gardee"')
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        garder = re.search(r'function ficheAGarder\(\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(garder)
        self.assertIn("page.ficheOuverte && page.ficheUnique && !$('fiche-gardee').checked", garder.group(1))
        self.assertIn('page.ficheUnique = fiche.unique === true;', code)
        self.assertIn("$('fiche-unique').hidden = !page.ficheUnique;", code)
        self.assertIn("$('fiche-case').hidden = !page.ficheUnique;", code)
        # La case n'est lue nulle part ailleurs : sortie, fermeture, fin de session : par ficheAGarder.
        self.assertEqual(code.count("$('fiche-gardee').checked"), 2)
        self.assertEqual(code.count('ficheAGarder()'), 4)
        for fonction in ('async function terminer', 'function fermerFiche'):
            corps = re.search(re.escape(fonction) + r'\(\) \{(.*?)\n\}', code, re.S)
            self.assertIsNotNone(corps, fonction)
            self.assertIn('if (ficheAGarder()) {', corps.group(1), fonction)
        self.assertIn('if (ficheAGarder()) evenement.preventDefault();', code)

    def test_la_page_suit_les_regles_du_service(self):
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        self.assertIn(f"'{gestion.ENTETE_RELECTURE}': 'auto'", code)
        self.assertIn(f'const QR_MIN = {gestion.QR_MIN};', code)
        self.assertIn(f'const QR_MAX = {gestion.QR_MAX};', code)
        self.assertIn(f'/^{gestion.NOM_FICHIER.pattern}$/', code)
        self.assertIn('const RELECTURE_CHANGEMENT = 5000;', code)

    def test_la_page_garde_la_consigne_de_debrancher(self):
        # Les textes des consignes sont ceux de travaux.CONSIGNES ; la consigne reste quand la session
        # finit, la fin récente est remontrée après un rechargement, relue après le mot de passe.
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        consignes = re.search(r'\tconsignes: \{\n(.*?)\n\t\},', code, re.S)
        self.assertIsNotNone(consignes)
        self.assertEqual(tuple(re.findall(r'^\t\t(\w+):', consignes.group(1), re.M)), travaux.CONSIGNES)
        self.assertIn("oui: 'Vous pouvez débrancher le disque.'", consignes.group(1))
        self.assertIn('non: `Ne débranchez pas encore le disque${ESPACE}:', consignes.group(1))
        finir = re.search(r'function finirSession\(raison\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(finir)
        self.assertIn("$('travail-debrancher').textContent = phraseConsigne(suivi.consigne);", finir.group(1))
        fin = re.search(r'function dessinerFin\(dernier\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(fin)
        self.assertIn('suivi.consigne = consigneConnue(dernier.debrancher);', fin.group(1))
        self.assertIn("const consigne = phrase ? '' : phraseConsigne(suivi.consigne);", fin.group(1))
        lire = re.search(r'async function lireTravail\(\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(lire)
        self.assertIn('cleFin(dernier) === affichee', lire.group(1))
        self.assertIn('finAMontrer(dernier)', lire.group(1))
        self.assertIn('finAMontrer(attente)', lire.group(1))
        connecter = re.search(r'async function seConnecter\(evenement\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(connecter)
        self.assertIn('if (!suivi.enCours) await lireTravail();', connecter.group(1))
        self.assertIn('suivi.fermee = suivi.fin;', code)

    def test_apres_un_rechargement_seul_ne_debranchez_pas_est_remontre(self):
        # La copie de nuit finit en « oui » : remontré chaque matin, « Vous pouvez débrancher le disque »
        # ferait débrancher le disque de secours, qui doit rester branché pour la nuit suivante.
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        montrer = re.search(r'function finAMontrer\(dernier\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(montrer)
        self.assertIn("if (consigneConnue(dernier.debrancher) !== 'non') return false;", montrer.group(1))
        # Le disque débranché sans risque depuis (consigne oubliée par le service) : la fin disparaît.
        lire = re.search(r'async function lireTravail\(\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(lire)
        self.assertIn("suivi.consigne === 'non'", lire.group(1))
        agir = re.search(r'async function agir\(.*?\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(agir)
        self.assertIn("action.id === 'debrancher' && suivi.finAffichee", agir.group(1))

    def test_la_consigne_non_ne_nomme_pas_un_bouton_inexact(self):
        # Les boutons s'appellent « Débrancher le disque », « Débrancher la clé », « Débrancher la carte » :
        # la consigne, qui ne sait pas le support, n'en nomme aucun.
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        consignes = re.search(r'\tconsignes: \{\n(.*?)\n\t\},', code, re.S)
        self.assertIsNotNone(consignes)
        non = re.search(r'^\t\tnon: (.*?),$', consignes.group(1), re.M | re.S)
        self.assertIsNotNone(non)
        self.assertNotIn('Débrancher', non.group(1))
        self.assertIn('mot de passe', non.group(1))

    def test_pas_de_relecture_seule_pendant_une_saisie(self):
        # dessinerRubrique remplace tout #rubrique-cartes : un champ en train d'être tapé serait
        # remplacé (clavier du téléphone fermé). La relecture seule attend la fin de la saisie.
        code = (SITE / 'gerer' / 'gerer.js').read_text(encoding='utf-8')
        self.assertIn("conteneur = $('rubrique-cartes')", code)
        saisie = re.search(r'function saisieEnCours\(\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(saisie)
        self.assertIn("closest('#rubrique-cartes')", saisie.group(1))
        self.assertIn('input[type="text"], select', saisie.group(1))
        regarder = re.search(r'async function regarderChangement\(\) \{(.*?)\n\}', code, re.S)
        self.assertIsNotNone(regarder)
        libre = re.search(r'const libre = ([^;]+);', regarder.group(1))
        self.assertIsNotNone(libre)
        self.assertIn('!saisieEnCours()', libre.group(1))

    def test_la_politique_de_contenu_n_a_pas_bouge(self):
        # Le fichier se télécharge par une adresse blob: et le QR code est dessiné dans un <canvas> :
        # ni l'un ni l'autre ne demande d'ouvrir la politique de contenu (img-src reste 'self').
        politique = dict(ESSAI.lire_entetes(NGINX / 'accueil.conf'))['Content-Security-Policy']
        self.assertEqual(politique, "default-src 'none'; script-src 'self'; connect-src 'self'; "
                                    "style-src 'self'; font-src 'self'; img-src 'self'; base-uri 'none'; "
                                    "form-action 'none'; frame-ancestors 'none'")

    def test_les_scripts_ne_posent_aucun_style(self):
        # style-src 'self' : ni attribut style ni cssText ; element.style.width seul passe (MDN).
        for _, script in self.PAGES:
            code = (SITE / script).read_text(encoding='utf-8')
            self.assertNotRegex(code, r"setAttribute\('style'|cssText|innerHTML|insertAdjacentHTML", script)


if __name__ == '__main__':
    unittest.main()
