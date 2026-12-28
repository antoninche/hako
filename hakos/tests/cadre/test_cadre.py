"""Essais de la page du cadre photo (home/site/cadre/) et de sa place dans le nginx des photos.

Lus dans les fichiers tels qu'ils partent dans l'image : aucun script ni style dans la page, pas
d'attribut on…, aucune ressource d'un autre site ; JavaScript sans syntaxe postérieure à ES5 (vieilles
tablettes, télés) ; location /cadre/ de photos.conf avec sa politique de contenu stricte. Ce qui n'est
pas vérifié ici : l'affichage réel (regardé dans un navigateur avec un faux Immich, pas sur une
tablette), les réponses d'Immich.
"""

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

BOITE = Path(__file__).resolve().parents[2] / 'rootfs' / 'opt' / 'box'
CADRE = BOITE / 'home' / 'site' / 'cadre'
CADRE_CONF = BOITE / 'home' / 'nginx' / 'cadre.conf'


class Balises(HTMLParser):
    def __init__(self):
        super().__init__()
        self.balises = []
        self.textes_script = []
        self._dans_script = False

    def handle_starttag(self, balise, attributs):
        self.balises.append((balise, dict(attributs)))
        self._dans_script = balise == 'script'

    def handle_endtag(self, balise):
        self._dans_script = False

    def handle_data(self, donnees):
        if self._dans_script and donnees.strip():
            self.textes_script.append(donnees)


def sans_commentaires(js):
    """Le texte sans ses commentaires <!-- … -->, /* … */ et // … (les chaînes du cadre n'en ont pas)."""
    js = re.sub(r'<!--.*?-->|/\*.*?\*/', '', js, flags=re.S)
    return re.sub(r'(^|[^:\'"])//[^\n]*', r'\1', js)


class Page(unittest.TestCase):
    def setUp(self):
        self.lecteur = Balises()
        self.lecteur.feed((CADRE / 'index.html').read_text(encoding='utf-8'))

    def test_les_trois_fichiers_sont_la(self):
        for nom in ('index.html', 'cadre.js', 'cadre.css'):
            self.assertTrue((CADRE / nom).is_file(), nom)

    def test_aucun_script_ni_style_dans_la_page(self):
        self.assertEqual(self.lecteur.textes_script, [])
        for balise, attributs in self.lecteur.balises:
            self.assertNotEqual(balise, 'style')
            self.assertNotIn('style', attributs, balise)
            self.assertFalse([a for a in attributs if a.startswith('on')], balise)

    def test_seulement_ses_propres_fichiers(self):
        scripts = [a.get('src') for b, a in self.lecteur.balises if b == 'script']
        feuilles = [a.get('href') for b, a in self.lecteur.balises
                    if b == 'link' and a.get('rel') == 'stylesheet']
        self.assertEqual(scripts, ['cadre.js'])
        self.assertEqual(feuilles, ['cadre.css'])
        for nom in ('index.html', 'cadre.js', 'cadre.css'):
            texte = sans_commentaires((CADRE / nom).read_text(encoding='utf-8'))
            self.assertIsNone(re.search(r'https?://', texte), nom)

    def test_javascript_ancien(self):
        js = sans_commentaires((CADRE / 'cadre.js').read_text(encoding='utf-8'))
        for interdit in (r'=>', r'`', r'\blet\b', r'\bconst\b', r'\basync\b', r'\bawait\b', r'\?\.',
                         r'\?\?', r'\bfetch\b', r'\bclass\b', r'\bimport\b', r'\bexport\b', r'\bPromise\b',
                         r'\.includes\(', r'Object\.assign', r'URLSearchParams', r'padStart', r'\.\.\.'):
            self.assertIsNone(re.search(interdit, js), interdit)

    def test_la_cle_passe_par_l_en_tete_et_jamais_par_une_adresse(self):
        js = (CADRE / 'cadre.js').read_text(encoding='utf-8')
        self.assertIn("setRequestHeader('x-immich-share-key', cle)", js)
        self.assertNotIn('key=', sans_commentaires(js))
        self.assertNotIn('innerHTML', js)

    def test_ni_exif_ni_ville(self):
        # Le lien est fait avec showMetadata faux (photos_cadre.py) : la page ne demande ni ne lit les
        # données des photos (lieu, appareil) ; la légende est la date (localDateTime) seule.
        js = sans_commentaires((CADRE / 'cadre.js').read_text(encoding='utf-8'))
        for interdit in ('withExif', 'exifInfo', 'city', 'originalFileName', 'originalPath'):
            self.assertNotIn(interdit, js)
        self.assertIn('dateLisible(photo.localDateTime)', js)


class Nginx(unittest.TestCase):
    def setUp(self):
        texte = CADRE_CONF.read_text(encoding='utf-8')
        bloc = re.search(r'location \^~ /cadre/ \{(.*?)\n\}', texte, flags=re.S)
        self.assertIsNotNone(bloc)
        self.bloc = bloc.group(1)
        self.csp = re.search(r'Content-Security-Policy "([^"]+)" always;', self.bloc).group(1)

    def test_servi_par_le_nom_et_par_le_port_des_photos(self):
        for nom in ('noms.conf', 'photos.conf'):
            texte = (CADRE_CONF.parent / nom).read_text(encoding='utf-8')
            avant_immich = texte.split('include /etc/nginx/hakos/mandataire-immich.conf;')[0]
            self.assertIn('include /etc/nginx/hakos/cadre.conf;', avant_immich, nom)

    def test_pas_de_journal_d_acces_pour_les_photos(self):
        # Il garderait l'adresse des téléphones et les clés des liens (/share/<clé>, ?key=). Hors de toute
        # location : vaut pour tout le bloc server de photos.conf et de noms.conf, cadre compris.
        texte = (CADRE_CONF.parent / 'mandataire-immich.conf').read_text(encoding='utf-8')
        self.assertIn('access_log off;', texte.split('location')[0])
        for nom in ('noms.conf', 'photos.conf', 'cadre.conf'):
            self.assertNotIn('access_log', (CADRE_CONF.parent / nom).read_text(encoding='utf-8'), nom)

    def test_fichiers_fixes_de_la_page(self):
        self.assertIn('alias /usr/share/nginx/html/cadre/;', self.bloc)
        self.assertNotIn('proxy_pass', self.bloc)

    def test_politique_de_contenu_stricte(self):
        regles = dict((r.split()[0], r.split()[1:]) for r in self.csp.split(';') if r.strip())
        self.assertEqual(regles['default-src'], ["'none'"])
        self.assertEqual(regles['script-src'], ["'self'"])
        self.assertEqual(regles['connect-src'], ["'self'"])
        self.assertEqual(regles['img-src'], ["'self'", 'blob:'])
        self.assertEqual(regles['frame-ancestors'], ["'none'"])
        self.assertNotIn('unsafe', self.csp)

    def test_autres_en_tetes(self):
        for entete in ('X-Content-Type-Options "nosniff"', 'Referrer-Policy "no-referrer"',
                       'X-Frame-Options "DENY"'):
            self.assertIn(entete, self.bloc)


if __name__ == '__main__':
    unittest.main()
