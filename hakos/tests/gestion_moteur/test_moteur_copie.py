"""Moteur de la copie de secours : noms pour le disque, plan, copie, reprise, place, relecture, remise.

Vrais fichiers dans des dossiers provisoires (commun.Banc) ; exFAT n'est simulé que par ses règles de
noms. Lancer : cd tests/gestion_moteur && python3 -B -m unittest -q
"""

import errno
import hashlib
import json
import os
import random
import shutil
import stat
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from commun import (DATE, LENDEMAIN, PARIS, PLUS_TARD, QUAND, ArretDemande, Avancement, Banc, Horloge, abimer,
                    ecrire, sensible_a_la_casse, tous_les_fichiers)

import moteur_copie
from moteur_copie import (ETAPES, Interruption, PlaceInsuffisante, Source, attribuer_noms, avec_numero,
                          copier_dossier, copier_vers_hako, liberer_place, nom_pour_disque, noms_distincts,
                          phrase_avancement, taille_lisible, verifier_echantillon)

GIO = 1024 ** 3
JOUR = '2026-12-28'
JOUR_SUIVANT = '2026-12-29'
PHOTO_1 = '2026/2026-08-14/IMG_0001.jpg'
PHOTO_2 = '2026/2026-08-14/IMG_0002.HEIC'


def unites(nom):
    return len(nom.encode('utf-16-le', 'surrogatepass')) // 2


def sha(contenu):
    return hashlib.sha256(contenu if isinstance(contenu, bytes) else contenu.encode()).hexdigest()


def remplir(banc):
    """Deux photos, trois fichiers (deux noms refusés par le disque), un original en attente, deux liens."""
    ecrire(banc.photos / PHOTO_1, b'photo 1 ' * 128)
    ecrire(banc.photos / PHOTO_2, b'photo 2 ' * 64)
    ecrire(banc.fichiers / 'Papiers' / 'Réunion: bilan?.txt', 'bilan')
    ecrire(banc.fichiers / 'CON.txt', 'con')
    ecrire(banc.fichiers / 'notes.txt', 'notes')
    ecrire(banc.upload / 'a1' / 'b2' / 'x.jpg', 'en attente')
    os.symlink(banc.photos / PHOTO_1, banc.photos / 'lien.jpg')
    os.symlink(banc.fichiers / 'Papiers', banc.fichiers / 'Lien vers papiers')


def manifeste_json(banc):
    return json.loads(banc.disque('.hako/empreintes.json').read_text(encoding='utf-8'))['fichiers']


def etat_json(banc):
    return json.loads(banc.disque('.hako/copie.json').read_text(encoding='utf-8'))


class NomsPourLeDisque(unittest.TestCase):
    def test_caracteres_interdits_et_de_controle_remplaces(self):
        self.assertEqual(nom_pour_disque('Réunion: bilan?.txt', 'exfat'), 'Réunion_ bilan_.txt')
        self.assertEqual(nom_pour_disque('a"b*c<d>e|f\\g.jpg', 'exfat'), 'a_b_c_d_e_f_g.jpg')
        self.assertEqual(nom_pour_disque('tab\tici\x01.txt', 'exfat'), 'tab_ici_.txt')
        self.assertEqual(nom_pour_disque('fin\x7f.txt', 'exfat'), 'fin_.txt')
        # Octet qui n'est pas de l'UTF-8 dans un nom de la HAKO (os.fsdecode le rend en surrogat).
        self.assertEqual(nom_pour_disque(os.fsdecode(b'octet\xff.jpg'), 'exfat'), 'octet_.jpg')

    def test_espaces_et_points_de_fin_retires(self):
        self.assertEqual(nom_pour_disque('photo. ', 'exfat'), 'photo')
        self.assertEqual(nom_pour_disque('notes...', 'exfat'), 'notes')
        self.assertEqual(nom_pour_disque('...', 'exfat'), '_')
        self.assertEqual(nom_pour_disque('   ', 'exfat'), '_')
        self.assertEqual(nom_pour_disque(' début.txt', 'exfat'), ' début.txt')

    def test_noms_reserves_de_windows_avec_ou_sans_extension(self):
        attendus = {'CON': 'CON_', 'con.txt': 'con_.txt', 'Lpt9.tar.gz': 'Lpt9_.tar.gz', 'aux': 'aux_',
                    'NUL .txt': 'NUL _.txt', 'prn.': 'prn_', 'COM¹.txt': 'COM¹_.txt',
                    'COM10.txt': 'COM10.txt', 'CONSOLE.txt': 'CONSOLE.txt', 'nul_.txt': 'nul_.txt'}
        for nom, attendu in attendus.items():
            self.assertEqual(nom_pour_disque(nom, 'exfat'), attendu, nom)

    def test_255_au_plus_en_gardant_l_extension(self):
        court = nom_pour_disque('a' * 300 + '.txt', 'exfat')
        self.assertEqual(court, 'a' * 251 + '.txt')
        accents = nom_pour_disque('é' * 300 + '.jpeg', 'exfat')
        self.assertTrue(accents.endswith('é.jpeg'))
        self.assertLessEqual(len(accents.encode('utf-8')), 255)       # ext4 de la HAKO, au retour
        self.assertLessEqual(unites(accents), 255)                    # exFAT, FAT32, NTFS
        images = nom_pour_disque('😀' * 200 + '.png', 'exfat')        # 2 unités UTF-16, 4 octets chacun
        self.assertTrue(images.endswith('😀.png'))
        self.assertLessEqual(unites(images), 255)
        self.assertLessEqual(len(images.encode('utf-8')), 255)
        sans_extension = nom_pour_disque('b' * 254 + '. fin', 'exfat')
        self.assertLessEqual(unites(sans_extension), 255)

    def test_ntfs_et_fat32_suivent_les_memes_regles(self):
        for nom in ('Réunion: bilan?.txt', 'CON.txt', 'photo. ', 'x' * 300 + '.mov', 'normal.jpg'):
            self.assertEqual(nom_pour_disque(nom, 'ntfs'), nom_pour_disque(nom, 'exfat'))
            self.assertEqual(nom_pour_disque(nom, 'vfat'), nom_pour_disque(nom, 'exfat'))

    def test_nom_deja_bon_garde_tel_quel(self):
        for nom in ('IMG_0001.jpg', 'Été 2026', '.hako', 'Facture (2).pdf', 'é' * 127):
            self.assertEqual(nom_pour_disque(nom, 'exfat'), nom)

    def test_systeme_inconnu_refuse(self):
        with self.assertRaises(ValueError):
            nom_pour_disque('a.txt', 'ext4')

    def test_numero_avant_l_extension_ou_a_la_fin_d_un_dossier(self):
        self.assertEqual(avec_numero('IMG.jpg', 2), 'IMG (2).jpg')
        self.assertEqual(avec_numero('archive.tar.gz', 3), 'archive.tar (3).gz')
        self.assertEqual(avec_numero('Vacances.2020', 2, dossier=True), 'Vacances.2020 (2)')
        long = avec_numero('a' * 251 + '.jpg', 12)
        self.assertEqual(unites(long), 255)
        self.assertTrue(long.endswith('a (12).jpg'))


class AttributionDesNoms(unittest.TestCase):
    def test_collision_de_casse_suffixee(self):
        noms = attribuer_noms([('Photo.jpg', False), ('photo.jpg', False)], {}, 'exfat')
        self.assertEqual(noms, {'Photo.jpg': 'Photo.jpg', 'photo.jpg': 'photo (2).jpg'})

    def test_le_nom_intact_passe_avant_le_nom_corrige(self):
        noms = attribuer_noms([('a:b.txt', False), ('a_b.txt', False)], {}, 'exfat')
        self.assertEqual(noms, {'a_b.txt': 'a_b.txt', 'a:b.txt': 'a_b (2).txt'})

    def test_numero_stable_d_une_copie_a_l_autre(self):
        # Copie d'avant : « Photo.jpg » et « photo.jpg » → « photo.jpg » avait reçu « photo (2).jpg ».
        # Depuis, « Photo.jpg » a disparu et « PHOTO.JPG » est arrivée.
        noms = attribuer_noms([('PHOTO.JPG', False), ('photo.jpg', False)], {'photo.jpg': 'photo (2).jpg'},
                              'exfat')
        self.assertEqual(noms, {'photo.jpg': 'photo (2).jpg', 'PHOTO.JPG': 'PHOTO.JPG'})

    def test_nom_d_avant_qui_ne_vaut_plus_est_refait(self):
        noms = attribuer_noms([('CON', False)], {'CON': 'CON'}, 'exfat')
        self.assertEqual(noms, {'CON': 'CON_'})
        noms = attribuer_noms([('a.txt', False)], {'a.txt': 'autre.txt'}, 'exfat')
        self.assertEqual(noms, {'a.txt': 'a.txt'})

    def test_dossier_et_fichier_de_meme_nom(self):
        noms = attribuer_noms([('Docs', True), ('docs', False)], {}, 'exfat')
        self.assertEqual(noms, {'Docs': 'Docs', 'docs': 'docs (2)'})
        noms = attribuer_noms([('Vacances.2020', True), ('vacances.2020', True)], {}, 'exfat')
        self.assertEqual(noms, {'Vacances.2020': 'Vacances.2020', 'vacances.2020': 'vacances.2020 (2)'})

    def test_beaucoup_de_noms_qui_deviennent_le_meme(self):
        entrees = [(f'{c}.txt', False) for c in '"*:<>?|']
        noms = attribuer_noms(entrees, {}, 'exfat')
        self.assertEqual(sorted(noms.values()), sorted(['_.txt'] + [f'_ ({n}).txt' for n in range(2, 8)]))

    def test_nom_qui_ressemble_a_un_reste_de_copie(self):
        noms = attribuer_noms([('x.hako-partiel', False), ('y.HAKO-PARTIEL', False)], {}, 'exfat')
        self.assertEqual(noms, {'x.hako-partiel': 'x.hako-partiel_', 'y.HAKO-PARTIEL': 'y.HAKO-PARTIEL_'})

    def test_noms_distincts_des_personnes_dans_l_ordre(self):
        self.assertEqual(noms_distincts(['Léa', 'LÉA', 'Zoé?', 'Lea'], 'exfat'),
                         ['Léa', 'LÉA (2)', 'Zoé_', 'Lea'])


class Textes(unittest.TestCase):
    def test_nombres_et_tailles_a_la_francaise(self):
        self.assertEqual(moteur_copie.nombre(12431), '12\u202f431')
        self.assertEqual(moteur_copie.nombre(999), '999')
        self.assertEqual(taille_lisible(120 * 10 ** 9), '120\u00a0Go')
        self.assertEqual(taille_lisible(1.5 * 10 ** 12), '1,5\u00a0To')
        self.assertEqual(taille_lisible(1.25 * 10 ** 12), '1,3\u00a0To')
        self.assertEqual(taille_lisible(2 * 10 ** 12), '2\u00a0To')
        self.assertEqual(taille_lisible(400 * 10 ** 6), '400\u00a0Mo')
        self.assertEqual(taille_lisible(999.6 * 10 ** 9), '1\u00a0To')
        self.assertEqual(taille_lisible(1), '1\u00a0Mo')
        self.assertEqual(taille_lisible(0), '0\u00a0Mo')
        self.assertEqual(taille_lisible(119.2 * 10 ** 9, vers_le_haut=True), '120\u00a0Go')

    def test_phrases_d_avancement(self):
        self.assertEqual(phrase_avancement('photos', 2140, 12431),
                         '2\u202f140 photos copiées sur 12\u202f431.')
        self.assertEqual(phrase_avancement('photos', 1, 3), '1 photo copiée sur 3.')
        self.assertEqual(phrase_avancement('fichiers', 0, 2), '0 fichier copié sur 2.')
        self.assertEqual(phrase_avancement('photos', 2140, 12431, (35 * 10 ** 9, 120 * 10 ** 9)),
                         '2\u202f140 photos copiées sur 12\u202f431 (35\u00a0Go sur 120\u00a0Go).')
        self.assertEqual(phrase_avancement('fichiers', 1, 2, (10, 20)), '1 fichier copié sur 2.')

    def test_disque_trop_petit_dit_ce_qu_il_manque(self):
        erreur = PlaceInsuffisante(120 * 10 ** 9, 10 ** 12)
        self.assertEqual(erreur.message, 'Le disque est trop petit\u00a0: il manque 120\u00a0Go. '
                                         'Prenez un disque d’au moins 2\u00a0To.')
        self.assertEqual(erreur.cause, 'trop_petit')
        self.assertNotIn('Go', erreur.detail.replace('octets', ''))

    def test_date_en_francais(self):
        self.assertEqual(moteur_copie.date_lisible(DATE), '28 décembre 2026')
        self.assertEqual(moteur_copie.date_lisible(datetime(2027, 1, 1, tzinfo=PARIS)), '1er janvier 2027')

    def test_lisez_moi_pour_la_famille(self):
        texte = moteur_copie.texte_lisez_moi(DATE, noms_changes=True)
        for attendu in ('Photos', 'Fichiers', 'Anciennes versions', '.hako', 'Windows ou Mac',
                        'noms-modifies.txt', '28 décembre 2026', 'pas de mot de passe'):
            self.assertIn(attendu, texte)
        self.assertNotIn('!', texte)
        self.assertTrue(all(ligne.endswith('\r') or not ligne for ligne in texte.split('\n')))
        for mot in ('serveur', 'sauvegarde', 'formater', 'partition', 'synchronis', 'jeton', 'exfat', 'ntfs',
                    'immich', 'nextcloud', 'chiffr'):
            self.assertNotIn(mot, texte.lower())
        self.assertNotIn('noms-modifies', moteur_copie.texte_lisez_moi())


class Planification(unittest.TestCase):
    def setUp(self):
        self.banc = Banc()
        self.addCleanup(self.banc.fermer)

    def test_premiere_copie_tout_est_a_copier_sauf_les_liens(self):
        remplir(self.banc)
        plan = self.banc.plan()
        resume = plan.resume()
        self.assertEqual((resume['fichiers'], resume['a_copier'], resume['a_controler']), (6, 6, 0))
        self.assertEqual(resume['octets'], 1024 + 512 + 5 + 3 + 5 + 10)
        self.assertGreaterEqual(resume['place_necessaire'], resume['octets'])
        self.assertEqual([t.sorte for t in plan.taches], ['photos'] * 2 + ['fichiers'] * 3 + ['technique'])
        self.assertEqual([t.chemin for t in plan.taches if t.sorte == 'fichiers'],
                         ['Fichiers/Léa/CON_.txt', 'Fichiers/Léa/notes.txt',
                          'Fichiers/Léa/Papiers/Réunion_ bilan_.txt'])
        self.assertFalse(any('ien' in t.chemin for t in plan.taches))
        self.assertEqual(sorted(plan.noms_changes), [
            ('Fichiers/Léa/CON.txt', 'Fichiers/Léa/CON_.txt'),
            ('Fichiers/Léa/Papiers/Réunion: bilan?.txt', 'Fichiers/Léa/Papiers/Réunion_ bilan_.txt')])
        self.assertFalse(self.banc.disque().exists())   # planifier ne change rien

    def test_le_plan_ne_change_rien_sur_le_disque(self):
        remplir(self.banc)
        self.banc.copier()
        ecrire(self.banc.photos / PHOTO_1, 'nouvelle version', PLUS_TARD)
        (self.banc.fichiers / 'notes.txt').unlink()
        avant = tous_les_fichiers(self.banc.racine)
        plan = self.banc.plan()
        self.assertEqual(tous_les_fichiers(self.banc.racine), avant)
        self.assertEqual(list(plan.de_cote), ['Fichiers/Léa/notes.txt'])
        self.assertEqual([(t.chemin, t.ecarter) for t in plan.taches],
                         [(f'Photos/Léa/{PHOTO_1}', f'Photos/Léa/{PHOTO_1}')])
        self.assertEqual(plan.resume()['remplaces'], 1)

    def test_fichier_trop_gros_pour_fat32(self):
        for nom, taille in (('film.mov', 4 * GIO), ('juste.mov', 4 * GIO - 1)):
            with open(self.banc.photos / nom, 'wb') as fichier:
                fichier.truncate(taille)           # fichier creux : rien n'est écrit sur le disque du Mac
        fat32 = self.banc.plan('vfat')
        self.assertEqual(fat32.trop_gros, {'photos': 1})
        self.assertEqual([t.chemin for t in fat32.taches], ['Photos/Léa/juste.mov'])
        self.assertEqual(fat32.resume()['trop_gros'], 1)
        exfat = self.banc.plan('exfat')
        self.assertEqual(exfat.trop_gros, {})
        self.assertEqual(len(exfat.taches), 2)

    def test_meme_version_a_deux_secondes_pres(self):
        self.assertTrue(moteur_copie.meme_version(10, 100.0, 10, 101.9))      # dates de FAT32 : 2 s
        self.assertTrue(moteur_copie.meme_version(10, 100.0, 10, 98.0))
        self.assertFalse(moteur_copie.meme_version(10, 100.0, 10, 102.5))
        self.assertFalse(moteur_copie.meme_version(10, 100.0, 11, 100.0))

    def test_disque_absent(self):
        remplir(self.banc)
        with self.assertRaises(moteur_copie.ErreurCopie) as erreur:
            moteur_copie.planifier(self.banc.sources(), self.banc.base / 'absent', 'exfat', {})
        self.assertEqual((erreur.exception.cause, erreur.exception.message),
                         ('disque', moteur_copie.PROBLEME))

    def test_sources_refusees(self):
        photos, fichiers = self.banc.photos, self.banc.fichiers
        mauvaises = (
            [Source(photos, 'Photos/Léa', 'photos'), Source(fichiers, 'photos/LÉA', 'fichiers')],
            [Source(photos, 'Photos', 'photos'), Source(fichiers, 'Photos/Léa', 'fichiers')],
            [Source(photos, 'Photos/Zoé?', 'photos')],
            [Source(photos, 'Photos//Léa', 'photos')],
            [Source(photos, 'Photos/../Léa', 'photos')],
            [Source(photos, 'Fichiers/x', 'technique')],
            [Source(photos, '.hako/immich', 'photos')],
            [Source(photos, 'Anciennes versions/x', 'fichiers')],
            [Source(photos, '.hako/copie.json', 'technique')],
            [Source(photos, '.hako', 'technique')],
            [Source(photos, 'Photos/Léa', 'videos')],
            [],                                         # sans source, tout partirait de côté
        )
        for sources in mauvaises:
            with self.assertRaises(ValueError, msg=repr(sources)):
                moteur_copie.planifier(sources, self.banc.racine, 'exfat', {})
        with self.assertRaises(ValueError):
            moteur_copie.planifier(self.banc.sources(), self.banc.racine, 'ext4', {})


class Copie(unittest.TestCase):
    def setUp(self):
        self.banc = Banc()
        self.addCleanup(self.banc.fermer)

    def test_premiere_copie_complete(self):
        remplir(self.banc)
        avancement = Avancement()
        bilan = self.banc.copier(avancement=avancement)
        self.assertEqual(bilan['etat'], 'complete')
        self.assertEqual((bilan['copies'], bilan['relus'], bilan['ecarts'], bilan['sautes']), (6, 6, 0, 0))
        self.assertEqual(bilan['noms_changes'], 2)
        self.assertEqual(tous_les_fichiers(self.banc.disque()), [
            '.hako/copie.json', '.hako/empreintes.json', '.hako/immich/upload/a1/b2/x.jpg',
            '.hako/noms-modifies.txt',
            'Fichiers/Léa/CON_.txt', 'Fichiers/Léa/Papiers/Réunion_ bilan_.txt', 'Fichiers/Léa/notes.txt',
            'LISEZ-MOI.txt', f'Photos/Léa/{PHOTO_1}', f'Photos/Léa/{PHOTO_2}'])
        copie = self.banc.disque(f'Photos/Léa/{PHOTO_1}')
        self.assertEqual(copie.read_bytes(), b'photo 1 ' * 128)
        self.assertLessEqual(abs(copie.stat().st_mtime - QUAND), 2)
        manifeste = manifeste_json(self.banc)
        self.assertEqual(len(manifeste), 6)
        self.assertEqual(manifeste[f'Photos/Léa/{PHOTO_1}'], {
            'taille': 1024, 'date': QUAND, 'sha256': sha(b'photo 1 ' * 128),
            'source': str(self.banc.photos / PHOTO_1)})
        self.assertEqual(manifeste['Fichiers/Léa/CON_.txt']['source'], str(self.banc.fichiers / 'CON.txt'))
        etat = etat_json(self.banc)
        self.assertEqual((etat['etat'], etat['jour'], etat['systeme']), ('complete', JOUR, 'exfat'))
        self.assertEqual((etat['debut'], etat['fin']),
                         ('2026-12-28T03:00:05+01:00', '2026-12-28T03:05:05+01:00'))
        self.assertEqual(etat['derniere_complete'], etat['fin'])
        self.assertEqual(bilan['duree'], 300)
        self.assertEqual(etat['nombres']['copies'], 6)
        noms = self.banc.disque('.hako/noms-modifies.txt').read_bytes().decode('utf-8-sig')
        self.assertIn('Dans la HAKO\u00a0: Fichiers/Léa/Papiers/Réunion: bilan?.txt\r\n'
                      'Sur ce disque\u00a0: Fichiers/Léa/Papiers/Réunion_ bilan_.txt', noms)
        lisez_moi = self.banc.disque('LISEZ-MOI.txt').read_bytes()
        self.assertTrue(lisez_moi.startswith(b'\xef\xbb\xbf'))          # UTF-8 lisible par le Bloc-notes
        self.assertIn('Dernière copie complète\u00a0: le 28 décembre 2026.', lisez_moi.decode('utf-8-sig'))
        self.assertEqual(avancement.etapes(), ['Préparation', ETAPES['photos'], ETAPES['fichiers'],
                                               ETAPES['technique'], 'Vérification'])
        self.assertIn('2 photos copiées sur 2.', avancement.phrases())
        self.assertIn('6 fichiers relus sur 6.', avancement.phrases())

    def test_seconde_copie_ne_recopie_rien(self):
        remplir(self.banc)
        self.banc.copier()
        plan = self.banc.plan()
        self.assertEqual((plan.taches, len(plan.garder), dict(plan.de_cote)), ([], 6, {}))
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['etat'], bilan['copies'], bilan['inchanges'], bilan['relus']),
                         ('complete', 0, 6, 0))
        self.assertFalse(self.banc.disque('Anciennes versions').exists())
        self.assertEqual(len(manifeste_json(self.banc)), 6)

    def test_ancienne_version_mise_de_cote_avant_d_ecrire(self):
        remplir(self.banc)
        self.banc.copier()
        ecrire(self.banc.photos / PHOTO_1, 'retouchée', PLUS_TARD)
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['copies'], bilan['de_cote'], bilan['inchanges']), (1, 1, 5))
        self.assertEqual(self.banc.disque(f'Photos/Léa/{PHOTO_1}').read_text(), 'retouchée')
        ancienne = self.banc.disque(f'Anciennes versions/{JOUR_SUIVANT}/Photos/Léa/{PHOTO_1}')
        self.assertEqual(ancienne.read_bytes(), b'photo 1 ' * 128)
        self.assertEqual(manifeste_json(self.banc)[f'Photos/Léa/{PHOTO_1}']['sha256'], sha('retouchée'))
        # Une seconde retouche le même jour : la première ancienne version reste, la nouvelle est numérotée.
        ecrire(self.banc.photos / PHOTO_1, 'retouchée encore', PLUS_TARD + 60)
        self.banc.copier(LENDEMAIN)
        self.assertEqual(ancienne.read_bytes(), b'photo 1 ' * 128)
        self.assertEqual(ancienne.with_name('IMG_0001 (2).jpg').read_text(), 'retouchée')

    def test_fichier_disparu_mis_de_cote_jamais_efface(self):
        remplir(self.banc)
        self.banc.copier()
        (self.banc.fichiers / 'notes.txt').unlink()
        (self.banc.fichiers / 'Papiers' / 'Réunion: bilan?.txt').unlink()
        (self.banc.fichiers / 'Papiers').rmdir()
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['de_cote'], bilan['copies']), (2, 0))
        cote = f'Anciennes versions/{JOUR_SUIVANT}/Fichiers/Léa'
        self.assertEqual(self.banc.disque(f'{cote}/notes.txt').read_text(), 'notes')
        self.assertEqual(self.banc.disque(f'{cote}/Papiers/Réunion_ bilan_.txt').read_text(), 'bilan')
        self.assertFalse(self.banc.disque('Fichiers/Léa/Papiers').exists())   # dossier vidé, retiré
        self.assertEqual(sorted(manifeste_json(self.banc)), [
            '.hako/immich/upload/a1/b2/x.jpg', 'Fichiers/Léa/CON_.txt', f'Photos/Léa/{PHOTO_1}',
            f'Photos/Léa/{PHOTO_2}'])

    def test_personne_retiree_sa_copie_part_dans_les_anciennes_versions(self):
        remplir(self.banc)
        self.banc.copier()
        sources = [s for s in self.banc.sources() if s.sorte != 'fichiers']
        bilan = self.banc.copier(LENDEMAIN, sources=sources)
        self.assertEqual(bilan['de_cote'], 3)
        self.assertFalse(self.banc.disque('Fichiers').exists())
        cote = self.banc.disque(f'Anciennes versions/{JOUR_SUIVANT}/Fichiers/Léa/notes.txt')
        self.assertEqual(cote.read_text(), 'notes')

    def test_fichier_qui_disparait_pendant_la_copie_est_saute(self):
        remplir(self.banc)

        def quand(appel):
            if appel['etape'] == ETAPES['photos'] and appel['fait'] == 1:
                (self.banc.photos / PHOTO_2).unlink(missing_ok=True)
        bilan = self.banc.copier(avancement=Avancement(quand))
        self.assertEqual((bilan['etat'], bilan['sautes'], bilan['copies']), ('complete', 1, 5))
        self.assertFalse(self.banc.disque(f'Photos/Léa/{PHOTO_2}').exists())
        self.assertNotIn(f'Photos/Léa/{PHOTO_2}', manifeste_json(self.banc))

    def _arreter_apres_deux_photos(self):
        for numero in range(1, 6):
            ecrire(self.banc.photos / '2026' / f'IMG_000{numero}.jpg', f'photo {numero}')
        avancement = Avancement()
        with self.assertRaises(ArretDemande) as arret:
            self.banc.copier(avancement=avancement, arret=lambda: avancement.fait(ETAPES['photos']) >= 2,
                             interruption=ArretDemande)
        self.assertEqual(str(arret.exception), moteur_copie.ARRET)
        self.assertEqual(etat_json(self.banc)['etat'], 'en cours')
        self.assertFalse(self.banc.disque('.hako/empreintes.json').exists())
        journal = self.banc.disque('.hako/empreintes-en-cours.jsonl').read_text(encoding='utf-8').splitlines()
        self.assertEqual([json.loads(ligne)['chemin'] for ligne in journal],
                         ['Photos/Léa/2026/IMG_0001.jpg', 'Photos/Léa/2026/IMG_0002.jpg'])
        # Ce que laisse une coupure en pleine écriture : un fichier partiel, un provisoire de .hako.
        ecrire(self.banc.disque('Photos/Léa/2026/IMG_0003.jpg.hako-partiel'), 'pho')
        ecrire(self.banc.disque('.hako/.0123456789abcdef.hako-partiel'), '{"vers')

    def test_arret_au_milieu_puis_reprise(self):
        self._arreter_apres_deux_photos()
        plan = self.banc.plan()
        self.assertEqual(plan.partiels, ['Photos/Léa/2026/IMG_0003.jpg.hako-partiel'])
        self.assertEqual([t.chemin for t in plan.taches],
                         [f'Photos/Léa/2026/IMG_000{n}.jpg' for n in (3, 4, 5)])
        bilan = self.banc.copier()
        self.assertEqual((bilan['etat'], bilan['copies'], bilan['inchanges']), ('complete', 3, 2))
        self.assertEqual(len(manifeste_json(self.banc)), 5)
        restes = [f for f in tous_les_fichiers(self.banc.racine)
                  if f.endswith('.hako-partiel') or 'en-cours' in f]
        self.assertEqual(restes, [])
        self.assertEqual(self.banc.disque('Photos/Léa/2026/IMG_0003.jpg').read_text(), 'photo 3')

    def test_reprise_sans_journal_controle_au_lieu_de_recopier(self):
        self._arreter_apres_deux_photos()
        self.banc.disque('.hako/empreintes-en-cours.jsonl').unlink()
        premiere = self.banc.disque('Photos/Léa/2026/IMG_0001.jpg')
        inode = premiere.stat().st_ino
        plan = self.banc.plan()
        self.assertEqual([t.controler for t in plan.taches], [True, True, False, False, False])
        self.assertEqual(plan.resume()['a_copier'], 3)
        bilan = self.banc.copier()
        self.assertEqual((bilan['etat'], bilan['controles'], bilan['copies']), ('complete', 2, 3))
        self.assertEqual(premiere.stat().st_ino, inode)               # pas réécrite
        self.assertEqual(manifeste_json(self.banc)['Photos/Léa/2026/IMG_0001.jpg']['sha256'], sha('photo 1'))

    def test_copie_illisible_ou_en_cours_ne_gene_pas(self):
        remplir(self.banc)
        ecrire(self.banc.disque('.hako/copie.json'), '{"etat": "en cours", "debut": ')
        ecrire(self.banc.disque('.hako/empreintes.json'), 'pas du json')
        bilan = self.banc.copier()
        self.assertEqual((bilan['etat'], bilan['copies']), ('complete', 6))

    def test_relecture_apres_copie_trouve_un_ecart_et_recopie(self):
        remplir(self.banc)

        def quand(appel):
            if appel['etape'] == 'Vérification' and appel['fait'] == 0:
                abimer(self.banc.disque(f'Photos/Léa/{PHOTO_1}'))
        bilan = self.banc.copier(avancement=Avancement(quand))
        self.assertEqual((bilan['etat'], bilan['ecarts'], bilan['ecarts_restants'], bilan['copies']),
                         ('complete', 1, 0, 6))
        self.assertEqual(self.banc.disque(f'Photos/Léa/{PHOTO_1}').read_bytes(), b'photo 1 ' * 128)
        self.assertNotIn('a_refaire', manifeste_json(self.banc)[f'Photos/Léa/{PHOTO_1}'])

    def test_numeros_stables_entre_deux_copies(self):
        ecrire(self.banc.fichiers / 'a?b.txt', 'question')
        self.banc.copier()
        ecrire(self.banc.fichiers / 'a_b.txt', 'vrai nom')
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['copies'], bilan['de_cote'], bilan['inchanges']), (1, 0, 1))
        self.assertEqual(self.banc.disque('Fichiers/Léa/a_b.txt').read_text(), 'question')
        self.assertEqual(self.banc.disque('Fichiers/Léa/a_b (2).txt').read_text(), 'vrai nom')

    def test_un_lien_du_disque_n_est_jamais_suivi(self):
        remplir(self.banc)
        ailleurs = self.banc.base / 'ailleurs'
        ecrire(ailleurs / PHOTO_1, 'ne pas toucher')
        self.banc.disque('Photos').mkdir(parents=True)
        os.symlink(ailleurs, self.banc.disque('Photos/Léa'))
        bilan = self.banc.copier()
        self.assertEqual(bilan['etat'], 'complete')
        self.assertEqual(tous_les_fichiers(ailleurs), [PHOTO_1])
        self.assertEqual((ailleurs / PHOTO_1).read_text(), 'ne pas toucher')
        self.assertFalse(self.banc.disque('Photos/Léa').is_symlink())
        self.assertEqual(self.banc.disque(f'Photos/Léa/{PHOTO_1}').read_bytes(), b'photo 1 ' * 128)
        self.assertTrue(self.banc.disque(f'Anciennes versions/{JOUR}/Photos/Léa').is_symlink())

    def test_manifeste_qui_sort_du_disque_ignore(self):
        remplir(self.banc)
        dehors = ecrire(self.banc.base / 'dehors.txt', 'à garder')
        ligne = {'chemin': '../../dehors.txt', 'taille': 8, 'date': QUAND, 'sha256': '0' * 64, 'source': '/x'}
        ecrire(self.banc.disque('.hako/empreintes-en-cours.jsonl'), json.dumps(ligne) + '\n')
        self.assertEqual(moteur_copie.lire_manifeste(self.banc.racine), {})
        self.banc.copier()
        self.assertEqual(dehors.read_text(), 'à garder')

    @unittest.skipUnless(sensible_a_la_casse(tempfile.gettempdir()), 'casse ignorée ici')
    def test_collision_de_casse_de_bout_en_bout(self):
        ecrire(self.banc.photos / 'Photo.jpg', 'majuscule')
        ecrire(self.banc.photos / 'photo.jpg', 'minuscule')
        self.banc.copier()
        self.assertEqual(self.banc.disque('Photos/Léa/Photo.jpg').read_text(), 'majuscule')
        self.assertEqual(self.banc.disque('Photos/Léa/photo (2).jpg').read_text(), 'minuscule')
        # « Photo.jpg » quitte la HAKO : « photo.jpg » garde son numéro, rien n'est recopié.
        (self.banc.photos / 'Photo.jpg').unlink()
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['copies'], bilan['de_cote'], bilan['inchanges']), (0, 1, 1))
        self.assertEqual(self.banc.disque('Photos/Léa/photo (2).jpg').read_text(), 'minuscule')

    @unittest.skipUnless(sensible_a_la_casse(tempfile.gettempdir()), 'casse ignorée ici')
    def test_disque_sensible_a_la_casse_le_nom_exact_d_abord(self):
        ecrire(self.banc.photos / 'IMG.jpg', 'la photo')
        self.banc.copier()
        ecrire(self.banc.disque('Photos/Léa/img.jpg'), 'posé à la main')     # ntfs-3g le permet
        plan = self.banc.plan('ntfs')
        self.assertEqual((plan.taches, dict(plan.de_cote), plan.garder), ([], {}, {'Photos/Léa/IMG.jpg'}))

    def test_dossier_d_une_source_absent_rien_n_est_mis_de_cote(self):
        # Le dossier des photos de Léa manque sur la HAKO : un problème de la HAKO, pas un effacement.
        remplir(self.banc)
        self.banc.copier()
        avant = etat_json(self.banc)['derniere_complete']
        shutil.rmtree(self.banc.photos)
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['etat'], bilan['de_cote'], bilan['sources_absentes'],
                          bilan['dossiers_manquants']), ('a refaire', 0, 1, 1))
        # Pas complète : copie.json garde la date de la copie d'avant, LISEZ-MOI ne dit pas « complète ».
        self.assertEqual((etat_json(self.banc)['etat'], etat_json(self.banc)['derniere_complete']),
                         ('a refaire', avant))
        self.assertIsNotNone(avant)
        self.assertNotIn('complète', self.banc.disque('LISEZ-MOI.txt').read_text(encoding='utf-8-sig'))
        self.assertFalse(self.banc.disque('Anciennes versions').exists())
        self.assertEqual(self.banc.disque(f'Photos/Léa/{PHOTO_1}').read_bytes(), b'photo 1 ' * 128)
        self.assertIn(f'Photos/Léa/{PHOTO_1}', manifeste_json(self.banc))      # toujours connue
        # Le dossier revient avec une photo en moins : celle-là, et elle seule, part de côté.
        ecrire(self.banc.photos / PHOTO_1, b'photo 1 ' * 128)
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['copies'], bilan['controles'], bilan['de_cote']), (0, 0, 1))
        self.assertTrue(self.banc.disque(f'Anciennes versions/{JOUR_SUIVANT}/Photos/Léa/{PHOTO_2}').exists())

    def test_dossier_d_une_source_jamais_copiee_absent_la_copie_reste_complete(self):
        # Une personne qui n'a encore rien mis : Immich n'a pas encore créé son dossier.
        remplir(self.banc)
        sources = [*self.banc.sources(), Source(self.banc.box / 'immich/library/library/tom', 'Photos/Tom',
                                                'photos')]
        bilan = self.banc.copier(sources=sources)
        self.assertEqual((bilan['etat'], bilan['sources_absentes'], bilan['dossiers_manquants']),
                         ('complete', 1, 0))

    def test_fichier_illisible_la_copie_est_a_refaire(self):
        remplir(self.banc)
        illisible = self.banc.fichiers / 'notes.txt'
        os.chmod(illisible, 0)
        self.addCleanup(os.chmod, illisible, stat.S_IRUSR | stat.S_IWUSR)
        if os.access(illisible, os.R_OK):
            self.skipTest('fichier encore lisible ici (root)')
        bilan = self.banc.copier()
        self.assertEqual((bilan['etat'], bilan['fichiers_illisibles'], bilan['dossiers_manquants']),
                         ('a refaire', 1, 0))
        etat = etat_json(self.banc)
        self.assertEqual((etat['etat'], etat['derniere_complete']), ('a refaire', None))
        self.assertNotIn('complète', self.banc.disque('LISEZ-MOI.txt').read_text(encoding='utf-8-sig'))
        os.chmod(illisible, stat.S_IRUSR | stat.S_IWUSR)
        self.assertEqual(self.banc.copier(LENDEMAIN)['etat'], 'complete')

    def test_dossier_d_une_source_remplace_par_un_lien_jamais_suivi(self):
        remplir(self.banc)
        self.banc.copier()
        ailleurs = self.banc.base / 'ailleurs'
        ecrire(ailleurs / 'secret.txt', 'hors de la HAKO')
        shutil.rmtree(self.banc.fichiers)
        os.symlink(ailleurs, self.banc.fichiers)
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['illisibles'], bilan['copies'], bilan['de_cote']), (1, 0, 0))
        self.assertFalse(self.banc.disque('Fichiers/Léa/secret.txt').exists())
        self.assertEqual(self.banc.disque('Fichiers/Léa/notes.txt').read_text(), 'notes')

    def test_dossier_illisible_sa_copie_reste_connue(self):
        remplir(self.banc)
        self.banc.copier()
        papiers = self.banc.fichiers / 'Papiers'
        os.chmod(papiers, 0)
        self.addCleanup(os.chmod, papiers, stat.S_IRWXU)
        if os.access(papiers, os.R_OK):
            self.skipTest('dossier encore lisible ici (root)')
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['etat'], bilan['illisibles'], bilan['de_cote']), ('a refaire', 1, 0))
        self.assertIn('Fichiers/Léa/Papiers/Réunion_ bilan_.txt', manifeste_json(self.banc))
        os.chmod(papiers, stat.S_IRWXU)
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['copies'], bilan['controles'], bilan['inchanges']), (0, 0, 6))

    def test_reste_partiel_d_un_dossier_parti_de_la_hako_efface(self):
        ecrire(self.banc.fichiers / 'Papiers' / 'doc.txt', 'doc')
        self.banc.copier()
        # Copie coupée en plein fichier, puis le dossier quitte la HAKO ; un autre n'avait qu'un reste.
        ecrire(self.banc.disque('Fichiers/Léa/Papiers/autre.pdf.hako-partiel'), 'coupé')
        ecrire(self.banc.disque('Fichiers/Léa/Nouveau/Sous/a.jpg.hako-partiel'), 'coupé')
        shutil.rmtree(self.banc.fichiers / 'Papiers')
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['etat'], bilan['de_cote']), ('complete', 1))
        self.assertEqual([f for f in tous_les_fichiers(self.banc.racine) if f.endswith('.hako-partiel')], [])
        self.assertFalse(self.banc.disque('Fichiers/Léa/Papiers').exists())
        self.assertFalse(self.banc.disque('Fichiers/Léa/Nouveau').exists())
        self.assertTrue(self.banc.disque('Fichiers/Léa').is_dir())

    def test_video_devenue_trop_grosse_pour_fat32_reste_connue(self):
        ecrire(self.banc.photos / 'film.mov', 'petit film')
        self.banc.copier(systeme='vfat')
        with open(self.banc.photos / 'film.mov', 'r+b') as fichier:
            fichier.truncate(4 * GIO + 10)                # fichier creux
        os.utime(self.banc.photos / 'film.mov', (PLUS_TARD, PLUS_TARD))
        bilan = self.banc.copier(LENDEMAIN, systeme='vfat')
        self.assertEqual((bilan['trop_gros'], bilan['copies']), (1, 0))
        self.assertIn('Photos/Léa/film.mov', manifeste_json(self.banc))
        # Quand la vidéo quitte la HAKO, sa copie d'avant part de côté, comme les autres.
        (self.banc.photos / 'film.mov').unlink()
        bilan = self.banc.copier(LENDEMAIN, systeme='vfat')
        self.assertEqual(bilan['de_cote'], 1)
        self.assertFalse(self.banc.disque('Photos/Léa/film.mov').exists())
        cote = self.banc.disque(f'Anciennes versions/{JOUR_SUIVANT}/Photos/Léa/film.mov')
        self.assertEqual(cote.read_text(), 'petit film')

    def test_manifeste_abime_ne_touche_jamais_aux_fichiers_de_la_copie(self):
        remplir(self.banc)
        self.banc.copier()
        ecrire(self.banc.disque('.hako/disque.json'), '{"id": "essai"}')
        donnees = json.loads(self.banc.disque('.hako/empreintes.json').read_text(encoding='utf-8'))
        for chemin in ('.hako/disque.json', 'LISEZ-MOI.txt', '.hako/copie.json'):
            donnees['fichiers'][chemin] = {'taille': 1, 'date': QUAND, 'sha256': '0' * 64, 'source': '/x'}
        self.banc.disque('.hako/empreintes.json').write_text(json.dumps(donnees), encoding='utf-8')
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['etat'], bilan['de_cote']), ('complete', 0))
        self.assertEqual(self.banc.disque('.hako/disque.json').read_text(), '{"id": "essai"}')
        self.assertFalse(self.banc.disque('Anciennes versions').exists())

    def test_fichier_trop_gros_pour_fat32_compte_et_pas_copie(self):
        remplir(self.banc)
        with open(self.banc.photos / 'film.mov', 'wb') as fichier:
            fichier.truncate(4 * GIO)
        bilan = self.banc.copier(systeme='vfat')
        self.assertEqual((bilan['etat'], bilan['copies'], bilan['trop_gros'], bilan['trop_gros_photos']),
                         ('complete', 6, 1, 1))
        self.assertFalse(self.banc.disque('Photos/Léa/film.mov').exists())
        self.assertEqual(etat_json(self.banc)['nombres']['trop_gros'], 1)

    def test_un_fichier_a_la_place_d_un_dossier_est_mis_de_cote(self):
        remplir(self.banc)
        ecrire(self.banc.disque('Photos/Léa/2026'), 'un fichier là où un dossier va')
        bilan = self.banc.copier()
        self.assertEqual((bilan['etat'], bilan['de_cote']), ('complete', 1))
        self.assertEqual(self.banc.disque(f'Photos/Léa/{PHOTO_1}').read_bytes(), b'photo 1 ' * 128)
        self.assertEqual(self.banc.disque(f'Anciennes versions/{JOUR}/Photos/Léa/2026').read_text(),
                         'un fichier là où un dossier va')

    def test_place_insuffisante_rien_n_est_commence(self):
        remplir(self.banc)
        with self.assertRaises(PlaceInsuffisante) as erreur:
            moteur_copie.copie_de_secours(self.banc.sources(), self.banc.racine, 'exfat', DATE,
                                          mesurer=self.banc.mesurer(1000))
        self.assertTrue(erreur.exception.message.startswith('Le disque est trop petit\u00a0: il manque '))
        self.assertFalse(self.banc.disque().exists())

    def test_copie_de_secours_fait_de_la_place_d_abord(self):
        remplir(self.banc)
        self.banc.copier()
        ecrire(self.banc.disque('Anciennes versions/2026-01-01/Photos/vieille.bin'), b'v' * 300_000)
        ecrire(self.banc.photos / PHOTO_2, b'retouche ' * 64, PLUS_TARD)
        besoin = self.banc.plan().place_necessaire
        utilise = 10 ** 12 - self.banc.mesurer(10 ** 12)(self.banc.racine)[1]
        mesurer = self.banc.mesurer(utilise + besoin - 1)
        bilan = moteur_copie.copie_de_secours(self.banc.sources(), self.banc.racine, 'exfat', LENDEMAIN,
                                              mesurer=mesurer)
        self.assertEqual((bilan['etat'], bilan['copies'], bilan['anciennes_effacees']), ('complete', 1, 1))
        self.assertEqual(os.listdir(self.banc.disque('Anciennes versions')), [JOUR_SUIVANT])

    def test_copie_de_secours_enchaine_tout(self):
        remplir(self.banc)
        bilan = moteur_copie.copie_de_secours(self.banc.sources(), self.banc.racine, 'exfat', DATE,
                                              mesurer=self.banc.mesurer(10 ** 9),
                                              horloge=Horloge(DATE, LENDEMAIN - DATE))
        self.assertEqual((bilan['etat'], bilan['copies'], bilan['anciennes_effacees']), ('complete', 6, 0))
        self.assertEqual(bilan['duree'], 86_400)


class Place(unittest.TestCase):
    def setUp(self):
        self.banc = Banc()
        self.addCleanup(self.banc.fermer)
        self.anciennes = self.banc.disque('Anciennes versions')
        ecrire(self.anciennes / '2026-01-01' / 'Photos' / 'a.bin', b'a' * 300_000)
        ecrire(self.anciennes / '2026-06-01' / 'Photos' / 'b.bin', b'b' * 300_000)
        ecrire(self.anciennes / 'Mes notes' / 'c.txt', 'à moi')
        ecrire(self.anciennes / '2025-12-31.txt', 'un fichier, pas un dossier')
        self.utilise = self.banc.mesurer(10 ** 12)(self.banc.racine)
        self.utilise = 10 ** 12 - self.utilise[1]

    def test_place_suffisante_rien_n_est_efface(self):
        self.assertEqual(liberer_place(self.banc.racine, 10, self.banc.mesurer(10 ** 9)), 0)
        self.assertTrue((self.anciennes / '2026-01-01').exists())

    def test_le_plus_vieux_dossier_est_efface_d_abord_et_rien_d_autre(self):
        mesurer = self.banc.mesurer(self.utilise + 50_000)
        self.assertEqual(liberer_place(self.banc.racine, 200_000, mesurer), 1)
        self.assertEqual(sorted(p.name for p in self.anciennes.iterdir()),
                         ['2025-12-31.txt', '2026-06-01', 'Mes notes'])
        self.assertEqual(liberer_place(self.banc.racine, 500_000, mesurer), 1)
        self.assertEqual(sorted(p.name for p in self.anciennes.iterdir()), ['2025-12-31.txt', 'Mes notes'])

    def test_disque_trop_petit_rien_n_est_efface(self):
        mesurer = self.banc.mesurer(self.utilise + 50_000)
        effacable = moteur_copie._taille_arbre(self.anciennes / '2026-01-01') * 2
        with self.assertRaises(PlaceInsuffisante) as erreur:
            liberer_place(self.banc.racine, 50_000 + effacable + 120 * 10 ** 9, mesurer)
        self.assertTrue(erreur.exception.message.startswith(
            'Le disque est trop petit\u00a0: il manque 120\u00a0Go.'))
        self.assertEqual(erreur.exception.manque, 120 * 10 ** 9)
        self.assertTrue((self.anciennes / '2026-01-01' / 'Photos' / 'a.bin').exists())
        self.assertTrue((self.anciennes / '2026-06-01' / 'Photos' / 'b.bin').exists())


class RelectureDuMois(unittest.TestCase):
    def setUp(self):
        self.banc = Banc()
        self.addCleanup(self.banc.fermer)

    def test_fichier_abime_apres_la_copie_trouve_puis_recopie(self):
        remplir(self.banc)
        self.banc.copier()
        abimer(self.banc.disque('Fichiers/Léa/notes.txt'))
        resultat = verifier_echantillon(self.banc.racine, None, 1.0, random.Random(7), date=LENDEMAIN)
        self.assertEqual(resultat, {'relus': 6, 'ecarts': 1, 'manquants': 0})
        etat = etat_json(self.banc)
        self.assertEqual(etat['etat'], 'a refaire')
        self.assertEqual(etat['verification'], {'date': LENDEMAIN.isoformat(), 'relus': 6, 'ecarts': 1,
                                                'manquants': 0})
        self.assertTrue(manifeste_json(self.banc)['Fichiers/Léa/notes.txt']['a_refaire'])
        plan = self.banc.plan()
        self.assertEqual([(t.chemin, t.ecarter, t.controler) for t in plan.taches],
                         [('Fichiers/Léa/notes.txt', None, False)])
        bilan = self.banc.copier(LENDEMAIN)
        self.assertEqual((bilan['etat'], bilan['copies'], bilan['de_cote']), ('complete', 1, 0))
        self.assertEqual(self.banc.disque('Fichiers/Léa/notes.txt').read_text(), 'notes')
        self.assertNotIn('a_refaire', manifeste_json(self.banc)['Fichiers/Léa/notes.txt'])
        self.assertEqual(etat_json(self.banc)['verification']['ecarts'], 1)   # gardée pour la page

    def test_deux_pour_cent_au_hasard(self):
        for numero in range(100):
            ecrire(self.banc.photos / f'IMG_{numero:04}.jpg', f'photo {numero}')
        self.banc.copier()
        avancement = Avancement()
        resultat = verifier_echantillon(self.banc.racine, None, 0.02, random.Random(1), avancement)
        self.assertEqual(resultat, {'relus': 2, 'ecarts': 0, 'manquants': 0})
        self.assertEqual(avancement.phrases()[-1], '2 fichiers relus sur 2.')
        self.assertEqual(etat_json(self.banc)['etat'], 'complete')

    def test_fichier_manquant_compte_et_arret(self):
        remplir(self.banc)
        self.banc.copier()
        self.banc.disque('Fichiers/Léa/CON_.txt').unlink()
        resultat = verifier_echantillon(self.banc.racine, None, 1.0, random.Random(3))
        self.assertEqual(resultat, {'relus': 6, 'ecarts': 0, 'manquants': 1})
        with self.assertRaises(Interruption):
            verifier_echantillon(self.banc.racine, None, 1.0, random.Random(3), arret=lambda: True)


    def test_disque_qui_ne_se_relit_pas_message_de_la_verification(self):
        remplir(self.banc)
        self.banc.copier()
        notes = self.banc.disque('Fichiers/Léa/notes.txt')
        os.chmod(notes, 0)
        self.addCleanup(os.chmod, notes, stat.S_IRUSR | stat.S_IWUSR)
        if os.access(notes, os.R_OK):
            self.skipTest('fichier encore lisible ici (root)')
        with self.assertRaises(moteur_copie.ErreurCopie) as erreur:
            verifier_echantillon(self.banc.racine, None, 1.0, random.Random(3))
        self.assertEqual(erreur.exception.message, moteur_copie.PROBLEME_VERIFICATION)
        self.assertIn('Vérifier la copie maintenant', erreur.exception.message)
        self.assertNotIn('notes', erreur.exception.detail)

    def test_arret_apres_un_ecart_le_note_quand_meme(self):
        for numero in range(5):
            ecrire(self.banc.photos / f'IMG_{numero}.jpg', f'photo {numero}')
        self.banc.copier()
        avant = self.banc.disque('.hako/copie.json').read_bytes()
        avancement = Avancement()
        with self.assertRaises(Interruption):                # arrêt sans écart : rien ne change
            verifier_echantillon(self.banc.racine, None, 1.0, random.Random(1), avancement,
                                 arret=lambda: avancement.fait('Vérification') >= 2)
        self.assertEqual(self.banc.disque('.hako/copie.json').read_bytes(), avant)
        for numero in range(5):
            abimer(self.banc.disque(f'Photos/Léa/IMG_{numero}.jpg'))
        avancement = Avancement()
        with self.assertRaises(Interruption):
            verifier_echantillon(self.banc.racine, None, 1.0, random.Random(1), avancement,
                                 arret=lambda: avancement.fait('Vérification') >= 2, date=LENDEMAIN)
        manifeste = manifeste_json(self.banc)
        self.assertEqual(sorted(c for c, v in manifeste.items() if v.get('a_refaire')),
                         ['Photos/Léa/IMG_0.jpg', 'Photos/Léa/IMG_1.jpg'])
        etat = etat_json(self.banc)
        self.assertEqual(etat['etat'], 'a refaire')
        self.assertEqual(etat['verification'], {'date': LENDEMAIN.isoformat(), 'relus': 2, 'ecarts': 2,
                                                'manquants': 0, 'interrompue': True})


class RemiseDansLaHako(unittest.TestCase):
    def setUp(self):
        self.banc = Banc()
        self.addCleanup(self.banc.fermer)
        self.disque = self.banc.disque('Fichiers/Léa')
        self.cible = self.banc.box / 'nextcloud' / 'html' / 'data' / 'lea@hako.local' / 'files' / 'Remis'
        ecrire(self.disque / 'IMG.jpg', 'du disque')
        ecrire(self.disque / 'Sous' / 'doc.txt', 'doc du disque')
        ecrire(self.disque / 'Sous' / 'Plus bas' / 'note.txt', 'note')
        ecrire(self.disque / 'reste.jpg.hako-partiel', 'coupé')
        os.symlink('/etc', self.disque / 'lien')

    def test_jamais_d_ecrasement(self):
        ecrire(self.cible / 'IMG.jpg', 'déjà dans la HAKO')
        ecrire(self.cible / 'Sous' / 'doc.txt', 'doc de la HAKO')
        ecrire(self.cible / '.0123456789abcdef.hako-partiel', 'reste d’une remise coupée')
        avancement = Avancement()
        bilan = copier_vers_hako(self.disque, self.cible, avancement, proprietaire=(os.getuid(), os.getgid()))
        self.assertEqual(bilan, {'total': 3, 'copies': 3, 'octets': 9 + 13 + 4, 'renommes': 2, 'sautes': 0,
                                 'illisibles': 0, 'trop_gros': 0})
        self.assertEqual((self.cible / 'IMG.jpg').read_text(), 'déjà dans la HAKO')
        self.assertEqual((self.cible / 'IMG (2).jpg').read_text(), 'du disque')
        self.assertEqual((self.cible / 'Sous' / 'doc.txt').read_text(), 'doc de la HAKO')
        self.assertEqual((self.cible / 'Sous' / 'doc (2).txt').read_text(), 'doc du disque')
        self.assertEqual((self.cible / 'Sous' / 'Plus bas' / 'note.txt').read_text(), 'note')
        self.assertLessEqual(abs((self.cible / 'IMG (2).jpg').stat().st_mtime - QUAND), 2)
        self.assertEqual(tous_les_fichiers(self.cible), ['IMG (2).jpg', 'IMG.jpg', 'Sous/Plus bas/note.txt',
                                                         'Sous/doc (2).txt', 'Sous/doc.txt'])
        self.assertEqual(avancement.etapes(), ['Remise des fichiers'])
        self.assertEqual(avancement.phrases()[-1], '3 fichiers remis sur 3.')

    def test_arret_entre_deux_fichiers(self):
        avancement = Avancement()
        with self.assertRaises(ArretDemande):
            copier_vers_hako(self.disque, self.cible, avancement,
                             lambda: avancement.fait('Remise des fichiers') >= 1, interruption=ArretDemande)
        self.assertEqual(tous_les_fichiers(self.cible), ['IMG.jpg'])
        bilan = copier_vers_hako(self.disque, self.cible)
        self.assertEqual((bilan['copies'], bilan['renommes']), (3, 1))     # rien n'est écrasé à la reprise

    def test_un_dossier_remplace_par_un_lien_pendant_la_remise(self):
        # Une application de la HAKO remplace un dossier déjà créé par un lien vers ailleurs.
        ailleurs = self.banc.base / 'ailleurs'
        (ailleurs / 'Plus bas').mkdir(parents=True)

        def quand(appel):
            if appel['fait'] == 2 and not (self.cible / 'Sous').is_symlink():
                os.rename(self.cible / 'Sous', self.cible / 'Sous-vrai')
                os.symlink(ailleurs, self.cible / 'Sous')
        bilan = copier_vers_hako(self.disque, self.cible, Avancement(quand))
        self.assertEqual(bilan['copies'], 3)
        self.assertEqual(tous_les_fichiers(ailleurs), [])
        self.assertEqual((self.cible / 'Sous-vrai' / 'Plus bas' / 'note.txt').read_text(), 'note')

    def test_destination_qui_est_un_lien_refusee(self):
        ailleurs = self.banc.base / 'ailleurs'
        ailleurs.mkdir()
        self.cible.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(ailleurs, self.cible)
        with self.assertRaises(moteur_copie.ErreurCopie) as erreur:
            copier_vers_hako(self.disque, self.cible)
        self.assertEqual(erreur.exception.message, moteur_copie.PROBLEME_HAKO)
        self.assertEqual(tous_les_fichiers(ailleurs), [])

    def test_dossiers_manquants_crees_et_nom_trop_long_raccourci(self):
        long = 'é' * 200 + '.txt'                          # 404 octets : trop long pour la HAKO (ext4)
        try:
            ecrire(self.disque / long, 'long')               # possible sur exFAT et APFS (255 caractères)
        except OSError as erreur:
            if erreur.errno != errno.ENAMETOOLONG:
                raise
            self.skipTest('le dossier temporaire refuse ce nom (ext4 sous Linux : 255 octets)')
        cible = self.cible / 'Remis depuis la copie' / 'Fichiers'
        bilan = copier_vers_hako(self.disque, cible, proprietaire=(os.getuid(), os.getgid()))
        self.assertEqual((bilan['copies'], bilan['renommes']), (4, 1))
        noms = [p.name for p in cible.iterdir() if p.name.endswith('.txt')]
        self.assertEqual(len(noms), 1)
        self.assertLessEqual(len(noms[0].encode('utf-8')), 255)
        self.assertTrue(noms[0].endswith('é.txt'))
        self.assertEqual((cible / noms[0]).read_text(), 'long')

    def test_vers_une_cle_fat32_un_fichier_trop_gros_est_saute(self):
        with open(self.banc.photos / 'film.mov', 'wb') as fichier:
            fichier.truncate(4 * GIO)                     # fichier creux : jamais lu, jamais écrit
        ecrire(self.banc.photos / 'IMG.jpg', 'photo')
        cle_usb = self.banc.base / 'cle' / 'Photos HAKO'
        bilan = copier_dossier(self.banc.photos, cle_usb, systeme='vfat')
        self.assertEqual((bilan['copies'], bilan['trop_gros']), (1, 1))
        self.assertEqual(tous_les_fichiers(cle_usb), ['IMG.jpg'])

    def test_vers_un_disque_les_noms_sont_adaptes(self):
        ecrire(self.banc.photos / 'Fête: 2026' / 'a*.jpg', 'étoile')
        ecrire(self.banc.photos / 'Fête: 2026' / 'a?.jpg', 'question')
        ecrire(self.banc.photos / 'Fête: 2026' / 'CON.jpg', 'réservé')
        cle_usb = self.banc.base / 'cle' / 'Photos HAKO'
        bilan = copier_dossier(self.banc.photos, cle_usb, systeme='exfat')
        self.assertEqual((bilan['copies'], bilan['renommes']), (3, 3))
        fete = cle_usb / 'Fête_ 2026'
        self.assertEqual({p.name: p.read_text() for p in fete.iterdir()},
                         {'a_.jpg': 'étoile', 'a_ (2).jpg': 'question', 'CON_.jpg': 'réservé'})


class RemiseProtegee(unittest.TestCase):
    """Remise et copie de dossiers face à un disque abîmé ou piégé (audit du 30/12, F5 à F9)."""

    def setUp(self):
        self.banc = Banc()
        self.addCleanup(self.banc.fermer)
        self.disque = self.banc.disque('Fichiers/Léa')
        self.cible = self.banc.box / 'nextcloud' / 'html' / 'data' / 'lea@hako.local' / 'files' / 'Remis'

    def test_noms_que_nextcloud_refuse_changes(self):
        # copie.py passe exports_fichiers.nom_pour_nextcloud (essayé dans tests/gestion/test_copie.py).
        ecrire(self.disque / '.htaccess', 'Deny from all')
        ecrire(self.disque / 'Sous' / 'IMG.jpg', 'photo')
        bilan = copier_vers_hako(self.disque, self.cible,
                                 noms=lambda nom: 'htaccess.txt' if nom == '.htaccess' else nom.upper())
        self.assertEqual(bilan['copies'], 2)
        self.assertEqual(tous_les_fichiers(self.cible), ['SOUS/IMG.JPG', 'htaccess.txt'])

    def test_plus_de_place_rien_n_est_ecrit(self):
        ecrire(self.disque / 'IMG.jpg', 'photo')
        with self.assertRaises(moteur_copie.ErreurCopie) as erreur:
            copier_vers_hako(self.disque, self.cible, tient=lambda taille: False)
        self.assertEqual((erreur.exception.cause, erreur.exception.message), ('plein', moteur_copie.PLEIN_HAKO))
        self.assertEqual(tous_les_fichiers(self.cible), [])

    def test_la_place_est_mesuree_de_nouveau_quand_elle_manque(self):
        mesures = iter([moteur_copie.MARGE_HAKO + 100, moteur_copie.MARGE_HAKO + 100, moteur_copie.MARGE_HAKO])
        tient = moteur_copie.garde_place(lambda: next(mesures))
        self.assertTrue(tient(60))
        self.assertTrue(tient(30))       # estimation : 10 octets restent
        self.assertTrue(tient(40))       # ne suffit plus : mesuré de nouveau (100 octets)
        self.assertFalse(tient(70))      # ne suffit plus : mesuré de nouveau, plus rien au-delà de la marge
        self.assertTrue(moteur_copie.garde_place(lambda: None)(10 ** 15))

    def test_pas_plus_de_64_niveaux(self):
        dossier = self.disque
        for _ in range(moteur_copie.PROFONDEUR_MAX + 6):
            dossier = dossier / 'd'
        ecrire(dossier / 'tout-en-bas.txt', 'loin')
        ecrire(self.disque / 'IMG.jpg', 'photo')
        self.assertEqual(moteur_copie._compter(self.disque), (1, 5))
        bilan = copier_vers_hako(self.disque, self.cible)
        self.assertEqual(bilan['copies'], 1)
        self.assertEqual(bilan['illisibles'], 1)
        self.assertEqual(tous_les_fichiers(self.cible), ['IMG.jpg'])

    def test_compter_ecoute_l_arret(self):
        ecrire(self.disque / 'IMG.jpg', 'photo')
        with self.assertRaises(ArretDemande):
            moteur_copie._compter(self.disque, lambda: True, ArretDemande)

    def test_un_dossier_deja_lu_ne_l_est_pas_deux_fois(self):
        self.disque.mkdir(parents=True, exist_ok=True)
        vus = set()
        self.assertFalse(moteur_copie._deja_vu(str(self.disque), vus))
        self.assertTrue(moteur_copie._deja_vu(str(self.disque) + '/.', vus))

    def test_un_dossier_de_la_hako_remplace_par_un_lien_n_est_pas_suivi(self):
        racine = self.banc.photos
        ecrire(racine / 'Album' / 'IMG.jpg', 'photo')
        ailleurs = self.banc.base / 'ailleurs'
        ecrire(ailleurs / 'IMG.jpg', 'hors de la HAKO')
        descripteur, mesure = moteur_copie._ouvrir_source(str(racine / 'Album' / 'IMG.jpg'), str(racine))
        os.close(descripteur)
        self.assertEqual(mesure.st_size, 5)
        os.rename(racine / 'Album', racine / 'Album-vrai')
        os.symlink(ailleurs, racine / 'Album')
        self.assertEqual(moteur_copie._ouvrir_source(str(racine / 'Album' / 'IMG.jpg'), str(racine)),
                         (None, 'sautes'))
        self.assertEqual(moteur_copie._ouvrir_source(str(racine / '..' / 'ailleurs' / 'IMG.jpg'), str(racine)),
                         (None, 'illisibles'))


class FichiersDeLaCopieTropGros(unittest.TestCase):
    def test_manifeste_trop_gros_ou_trop_profond_compte_pour_vide(self):
        with tempfile.TemporaryDirectory() as racine:
            dossier = Path(racine) / 'HAKO' / '.hako'
            dossier.mkdir(parents=True)
            (dossier / 'empreintes.json').write_text('[' * 100000 + ']' * 100000)
            (dossier / 'copie.json').write_text('{"a":' * 100000 + '1' + '}' * 100000)
            self.assertEqual(moteur_copie.lire_manifeste(racine), {})
            self.assertEqual(moteur_copie.lire_etat(racine), {})
            # Assez peu profond pour que json le lise partout : c'est la box qui le refuse.
            (dossier / 'copie.json').write_text('{"a":' * 50 + '1' + '}' * 50)
            self.assertEqual(moteur_copie.lire_etat(racine), {})
            (dossier / 'copie.json').write_text('{"etat": "complete", "nombres": {"copies": 3}}')
            self.assertEqual(moteur_copie.lire_etat(racine), {'etat': 'complete', 'nombres': {'copies': 3}})
            with open(dossier / 'copie.json', 'wb') as fichier:
                fichier.truncate(moteur_copie.ETAT_MAX + 1)
            with self.assertRaises(OSError) as erreur:
                moteur_copie._ouvrir_texte(dossier / 'copie.json', moteur_copie.ETAT_MAX)
            self.assertEqual(erreur.exception.errno, errno.EFBIG)
            self.assertEqual(moteur_copie.lire_etat(racine), {})


class EcritureAtomique(unittest.TestCase):
    def test_fichier_entier_sans_provisoire_laisse(self):
        with tempfile.TemporaryDirectory() as dossier:
            chemin = Path(dossier) / 'empreintes.json'
            moteur_copie.ecrire_atomique(chemin, ['{"a": ', '1}'])
            moteur_copie.ecrire_atomique(chemin, '{"a": 2}')
            self.assertEqual(json.loads(chemin.read_text()), {'a': 2})
            self.assertEqual(os.listdir(dossier), ['empreintes.json'])


if __name__ == '__main__':
    unittest.main()
