"""La page de la HAKO, « Gérer ma HAKO » et leur page d'essai : la fausse API dit ce que dira le service.

Un vrai serveur de la page d'essai sur 127.0.0.1 (port choisi par le système), son état en mémoire
avec une horloge injectée ; les formes de réponse sont comparées à celles du code du service
(travaux.py, session.py). Les fichiers de la page sont lus tels quels.
"""

import http.client
import json
import re
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from commun import NGINX, SITE, Horloge, charger_page_essai

ESSAI = charger_page_essai()

import gestion  # noqa: E402 : chemin du code de la box posé par la page d'essai
import session  # noqa: E402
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

    def test_sans_le_mot_de_passe_le_dernier_travail_n_a_pas_sa_phrase(self):
        statut, _, corps = self.appel('GET', '/api/gestion/travail')
        self.assertEqual(statut, 200)
        self.assertEqual(set(corps['dernier']), {'sorte', 'fin', 'resultat'})
        jeton = self.ouvrir()
        statut, _, corps = self.appel('GET', '/api/gestion/travail', entetes={'X-Hako-Session': jeton})
        self.assertIn('phrase', corps['dernier'])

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
