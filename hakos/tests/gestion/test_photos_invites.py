"""Essais du module photos_invites (dépôt des invités, PH3) et de ses outils communs (QR code, dates).

Outils d'essai repris de test_photos_famille. Réponses d'Immich reconstituées d'après sa spécification
v4.0.1 (api-immich.md, partie 4), non relevées. La sortie de qrencode est reconstituée, non relevée
(qrencode n'est pas sur le Mac où ces essais ont été écrits) : forme lue dans qrenc.c (writeASCII :
« ## » pour un point noir, deux espaces pour un blanc, une ligne par rangée, marge de 4 points).
"""

import subprocess
import unittest
from datetime import datetime, timedelta, timezone

from commun import ID_RESPONSABLE
from test_photos_famille import (ID_ALBUM, ID_AUTRE_RESPONSABLE, AppelCle, Base, DockerPhotos,
                                 sans_donnee_personnelle)

import photos_invites
from contexte import Refus

ID_LIEN = '6d7e8f90-1a2b-4c3d-9e4f-5a6b7c8d9e0f'
ID_LIEN_2 = '7e8f901a-2b3c-4d4e-8f5a-6b7c8d9e0f1a'
ID_LIEN_3 = '0a1b2c3d-4e5f-4a6b-9c7d-8e9f0a1b2c3d'
# 50 octets en base64url, comme ceux d'Immich (crypto.repository, randomBytesAsText) : reconstituée.
CLE = 'Zk9xQ2hvdXBldHRlLWxhLWNsZS1kdS1saWVuLWQtZXNzYWktNTAtb2N0ZXRzLWFh'
PARIS = timezone(timedelta(hours=1))

# Un carré de 21 points (taille d'un QR code de version 1) : les trois repères d'angle et une diagonale.
# Ce n'est pas un vrai QR code : il a la forme de la sortie, pas son contenu.
REPERE = ['1111111', '1000001', '1011101', '1011101', '1011101', '1000001', '1111111']
MATRICE = []
for _rang in range(21):
    _ligne = ['0'] * 21
    if _rang < 7:
        _ligne[0:7] = REPERE[_rang]
        _ligne[14:21] = REPERE[_rang]
    elif _rang >= 14:
        _ligne[0:7] = REPERE[_rang - 14]
    _ligne[_rang] = '1' if 7 < _rang < 14 else _ligne[_rang]
    MATRICE.append(''.join(_ligne))
AVEC_MARGE = ['0' * 29] * 4 + ['0000' + ligne + '0000' for ligne in MATRICE] + ['0' * 29] * 4


def sortie_ascii(points):
    """Ce qu'écrirait « qrencode -t ASCII -m 4 » pour ces points (reconstituée, non relevée)."""
    return ''.join(ligne.replace('1', '##').replace('0', '  ') + '\n' for ligne in points)


class QrEssai:
    """Comme subprocess.run pour qrencode : note la commande et l'entrée, rend la sortie préparée."""

    def __init__(self, sortie=None, code=0, panne=None):
        self.sortie = sortie_ascii(AVEC_MARGE) if sortie is None else sortie
        self.code = code
        self.panne = panne
        self.appels = []

    def __call__(self, commande, **options):
        self.appels.append((commande, options))
        if self.panne:
            raise self.panne
        return subprocess.CompletedProcess(commande, self.code, self.sortie, '')


class BasePendantLaLecture(DockerPhotos):
    """Comme DockerPhotos ; pendant la requête SQL_LIENS, pendant() est appelé une fois : une autre requête
    de la page (autre fil) qui écrit la liste au même moment."""

    def __init__(self):
        super().__init__()
        self.pendant = None

    def lancer(self, *arguments, entree=None, **options):
        if self.pendant and photos_invites.SQL_LIENS in (entree or ''):
            pendant, self.pendant = self.pendant, None
            pendant()
        return super().lancer(*arguments, entree=entree, **options)


class QrCode(Base):
    def test_lit_la_sortie_de_qrencode(self):
        self.assertEqual(photos_invites.lire_qr_ascii(sortie_ascii(AVEC_MARGE)), AVEC_MARGE)

    def test_supporte_les_espaces_de_fin_retires(self):
        sortie = '\n'.join(ligne.rstrip() for ligne in sortie_ascii(AVEC_MARGE).split('\n'))
        self.assertEqual(photos_invites.lire_qr_ascii(sortie), AVEC_MARGE)

    def test_refuse_ce_qui_n_est_pas_un_qr_code(self):
        for sortie in ('', 'Usage: qrencode [OPTION]... [STRING]\n', sortie_ascii(AVEC_MARGE[:-1]),
                       sortie_ascii(AVEC_MARGE).replace('##', '#.', 1), sortie_ascii(['0' * 21] * 21),
                       sortie_ascii(['1' * 19] * 19)):
            with self.assertRaises(ValueError):
                photos_invites.lire_qr_ascii(sortie)

    def test_l_adresse_passe_par_l_entree_et_jamais_par_la_ligne_de_commande(self):
        ctx = self.ctx()
        qr = QrEssai()
        self.assertEqual(photos_invites.code_qr(ctx, 'http://hako-photos.local/share/' + CLE, qr), AVEC_MARGE)
        (commande, options), = qr.appels
        self.assertEqual(commande, ['/usr/bin/qrencode', '-t', 'ASCII', '-m', '4', '-l', 'M', '-o', '-'])
        self.assertEqual(options['input'], 'http://hako-photos.local/share/' + CLE)

    def test_sans_qrencode_pas_de_qr_code(self):
        ctx = self.ctx()
        panne = QrEssai(panne=FileNotFoundError('qrencode'))
        self.assertIsNone(photos_invites.code_qr(ctx, 'http://x', panne))
        self.assertIsNone(photos_invites.code_qr(ctx, 'http://x', QrEssai(code=1, sortie='')))
        self.assertEqual(self.journal, ['photos : QR code impossible (FileNotFoundError)',
                                        'photos : QR code impossible (code 1)'])


class Dates(unittest.TestCase):
    maintenant = datetime(2026, 12, 28, 14, 0, tzinfo=PARIS)

    def test_fin_le_dernier_jour_a_23_h_59(self):
        fin = photos_invites.fin_depot(self.maintenant, 1)
        self.assertEqual(fin, datetime(2026, 12, 29, 23, 59, tzinfo=PARIS))
        self.assertEqual(photos_invites.date_immich(fin), '2026-12-29T22:59:00.000Z')

    def test_libelles_des_durees(self):
        self.assertEqual(photos_invites.libelle_duree(1, self.maintenant), 'Jusqu’à demain soir')
        self.assertEqual(photos_invites.libelle_duree(3, self.maintenant),
                         '3\u00a0jours, jusqu’au jeudi 31 décembre au soir')
        self.assertEqual(photos_invites.libelle_duree(4, self.maintenant),
                         '4\u00a0jours, jusqu’au vendredi 1er janvier 2027 au soir')

    def test_nom_de_la_fete(self):
        self.assertEqual(photos_invites.nom_fete('  Anniversaire \t de\nLéa '), 'Anniversaire de Léa')
        for brut in ('', '   ', 'x' * 61):
            with self.assertRaises(Refus):
                photos_invites.nom_fete(brut)


class Ouvrir(Base):
    def preparer(self):
        self.immich.reponses[('POST', '/api/albums')] = (201, {'id': ID_ALBUM, 'albumName': 'Anniversaire'})
        self.immich.reponses[('POST', '/api/shared-links')] = (201, {'id': ID_LIEN, 'key': CLE,
                                                                     'type': 'ALBUM'})
        return self.ctx()

    def test_ouvre_un_depot_et_donne_la_fiche(self):
        ctx = self.preparer()
        qr = QrEssai()
        reponse = photos_invites.agir(ctx, 'photos_invites', 'ouvrir', None,
                                      {'nom': 'Anniversaire de Léa', 'duree': '1'}, lancer=qr)
        albums, liens = self.immich.faits('POST')
        self.assertEqual(albums[1], {'albumName': 'Anniversaire de Léa'})
        self.assertEqual(liens[1], {'type': 'ALBUM', 'albumId': ID_ALBUM, 'allowUpload': True,
                                    'allowDownload': False, 'showMetadata': False,
                                    'expiresAt': '2026-12-29T22:59:00.000Z'})
        fiche = reponse['fiche']
        self.assertEqual(fiche['titre'], 'Déposez vos photos de la fête')
        self.assertEqual(fiche['adresse'], 'http://hako-photos.local/share/' + CLE)
        self.assertEqual(fiche['qr'], AVEC_MARGE)
        self.assertIn('Wi-Fi de la maison', fiche['note'])
        self.assertIn('mardi 29 décembre', reponse['message'])
        depot, = photos_invites.depots(ctx)
        self.assertEqual(depot, {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE,
                                 'fin': '2026-12-29T23:59:00+01:00'})
        self.assertNotIn(CLE, (ctx.chemins.gestion / 'reglages.json').read_text())
        self.assertNotIn('Anniversaire', (ctx.chemins.gestion / 'reglages.json').read_text())
        self.assertEqual(self.mots(), ['dépôt des invités ouvert'])
        sans_donnee_personnelle(self, self.journal, CLE, 'Anniversaire', ID_LIEN, ID_ALBUM)

    def test_sans_qrencode_la_fiche_garde_l_adresse(self):
        ctx = self.preparer()
        reponse = photos_invites.agir(ctx, 'photos_invites', 'ouvrir', None, {'nom': 'Fête', 'duree': '2'},
                                      lancer=QrEssai(panne=FileNotFoundError('qrencode')))
        self.assertNotIn('qr', reponse['fiche'])
        self.assertEqual(reponse['fiche']['adresse'], 'http://hako-photos.local/share/' + CLE)

    def test_lien_refuse_l_album_vide_est_efface(self):
        ctx = self.preparer()
        self.immich.reponses[('POST', '/api/shared-links')] = (400, {'message': 'Bad Request'})
        self.immich.reponses[('DELETE', f'/api/albums/{ID_ALBUM}')] = (204, None)
        with self.assertRaises(Refus) as refus:
            photos_invites.agir(ctx, 'photos_invites', 'ouvrir', None, {'nom': 'Fête', 'duree': '1'})
        self.assertEqual(refus.exception.message, photos_invites.MESSAGE_RATE)
        self.assertEqual(self.immich.faits('DELETE'), [(f'/api/albums/{ID_ALBUM}', None)])
        self.assertEqual(photos_invites.depots(ctx), [])

    def test_album_vide_reste_si_immich_ne_l_efface_pas(self):
        ctx = self.preparer()
        self.immich.reponses[('POST', '/api/shared-links')] = (201, {'id': ID_LIEN, 'key': 'courte'})
        with self.assertRaises(Refus) as refus:
            photos_invites.agir(ctx, 'photos_invites', 'ouvrir', None, {'nom': 'Fête', 'duree': '1'})
        self.assertEqual(refus.exception.message, photos_invites.MESSAGE_RESTE)

    def test_pas_plus_de_cinq_depots(self):
        ctx = self.preparer()
        fin = (self.horloge() + timedelta(days=1)).isoformat()
        ctx.reglages.ecrire('photos_invites.depots', [
            {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'fin': fin}] * 5)
        with self.assertRaises(Refus) as refus:
            photos_invites.agir(ctx, 'photos_invites', 'ouvrir', None, {'nom': 'Fête', 'duree': '1'})
        self.assertEqual(refus.exception.code, 'plein')
        self.assertEqual(self.immich.appels, [])


class Depots(Base):
    def preparer(self, proprietaire=ID_RESPONSABLE, **options):
        ctx = self.ctx(**options)
        ouvert = (self.horloge() + timedelta(days=2)).isoformat()
        fini = (self.horloge() - timedelta(hours=1)).isoformat()
        ctx.reglages.ecrire('photos_invites.depots', [
            {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': proprietaire, 'fin': ouvert},
            {'lien': ID_LIEN_2, 'album': ID_ALBUM, 'proprietaire': proprietaire, 'fin': fini}])
        return ctx

    def test_la_carte_montre_les_depots(self):
        ctx = self.preparer()
        self.docker.sql[photos_invites.SQL_LIENS] = [[ID_LIEN, 'Anniversaire de Léa', '12'],
                                                     [ID_LIEN_2, 'Mariage', '0']]
        carte, = photos_invites.cartes(ctx)
        ouvert, fini = carte['elements']
        self.assertEqual(ouvert['titre'], 'Anniversaire de Léa')
        self.assertEqual(ouvert['texte'], '12\u00a0photos dans l’album.')
        self.assertEqual(ouvert['etat']['niveau'], 'ok')
        self.assertEqual([a['id'] for a in ouvert['actions']], ['qr', 'fermer'])
        self.assertEqual(ouvert['actions'][1]['annulable'], 'Fermeture du dépôt «\u00a0Anniversaire de Léa\u00a0»')
        self.assertEqual(fini['etat']['niveau'], 'attente')
        self.assertEqual([a['id'] for a in fini['actions']], ['fermer'])
        self.assertEqual(carte['etat']['phrase'], '1\u00a0dépôt ouvert.')
        ouvrir, = carte['actions']
        self.assertEqual([o['valeur'] for o in ouvrir['champs'][1]['options']], [str(j) for j in range(1, 8)])

    def test_un_lien_efface_dans_mes_photos_sort_de_la_liste(self):
        ctx = self.preparer()
        self.docker.sql[photos_invites.SQL_LIENS] = [[ID_LIEN, 'Anniversaire', '3']]
        carte, = photos_invites.cartes(ctx)
        self.assertEqual([e['id'] for e in carte['elements']], [ID_LIEN])
        self.assertEqual([d['lien'] for d in photos_invites.depots(ctx)], [ID_LIEN])

    def test_un_depot_ouvert_pendant_la_lecture_de_la_carte_est_garde(self):
        self.docker = BasePendantLaLecture()
        ctx = self.preparer()
        self.docker.sql[photos_invites.SQL_LIENS] = [[ID_LIEN, 'Anniversaire', '3']]
        nouveau = {'lien': ID_LIEN_3, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE,
                   'fin': (self.horloge() + timedelta(days=1)).isoformat()}
        self.docker.pendant = lambda: ctx.reglages.ecrire('photos_invites.depots',
                                                          photos_invites.depots(ctx) + [nouveau])
        photos_invites.cartes(ctx)
        self.assertEqual([d['lien'] for d in photos_invites.depots(ctx)], [ID_LIEN, ID_LIEN_3])

    def test_base_muette_la_liste_est_gardee(self):
        ctx = self.preparer()
        self.docker.code = 2
        carte, = photos_invites.cartes(ctx)
        self.assertEqual(len(carte['elements']), 2)
        self.assertEqual(len(photos_invites.depots(ctx)), 2)

    def test_fermer_un_depot(self):
        ctx = self.preparer()
        self.immich.reponses[('DELETE', f'/api/shared-links/{ID_LIEN}')] = (204, None)
        reponse = photos_invites.agir(ctx, 'photos_invites', 'fermer', ID_LIEN, {})
        self.assertIn('restent dans l’album', reponse['message'])
        self.assertEqual([d['lien'] for d in photos_invites.depots(ctx)], [ID_LIEN_2])
        self.assertEqual(self.mots(), ['dépôt des invités fermé'])

    def test_montrer_le_qr_code_avec_la_cle_du_proprietaire(self):
        ctx = self.preparer(responsable=ID_AUTRE_RESPONSABLE)
        self.docker.sql[photos_invites.SQL_LIENS] = [[ID_LIEN, 'Anniversaire', '3']]
        appel = AppelCle(200, {'id': ID_LIEN, 'key': CLE})
        reponse = photos_invites.agir(ctx, 'photos_invites', 'qr', ID_LIEN, {}, appel=appel, lancer=QrEssai())
        self.assertEqual(appel.appels[0][1:3], ('GET', f'/api/shared-links/{ID_LIEN}'))
        self.assertEqual(self.docker.cles()[0]['permissions'], 'sharedLink.read')
        self.assertEqual(reponse['fiche']['adresse'], 'http://hako-photos.local/share/' + CLE)
        self.assertEqual(reponse['fiche']['lignes'][0]['valeur'], 'Anniversaire')

    def test_un_depot_ferme_n_a_plus_de_qr_code(self):
        ctx = self.preparer()
        with self.assertRaises(Refus) as refus:
            photos_invites.agir(ctx, 'photos_invites', 'qr', ID_LIEN_2, {})
        self.assertEqual(refus.exception.code, 'ferme')

    def test_la_veille_retire_les_liens_finis(self):
        ctx = self.preparer(session=False)
        appel = AppelCle(204)
        photos_invites.veille(ctx, self.horloge(), appel=appel)
        (_, methode, chemin, _), = appel.appels
        self.assertEqual((methode, chemin), ('DELETE', f'/api/shared-links/{ID_LIEN_2}'))
        self.assertEqual(self.docker.cles()[0]['permissions'], 'sharedLink.delete')
        self.assertEqual([d['lien'] for d in photos_invites.depots(ctx)], [ID_LIEN])
        sans_donnee_personnelle(self, self.journal, ID_LIEN_2)

    def test_la_veille_reessaie_si_immich_refuse(self):
        ctx = self.preparer(session=False)
        photos_invites.veille(ctx, self.horloge(), appel=AppelCle(500))
        self.assertEqual(len(photos_invites.depots(ctx)), 2)
        self.assertTrue(any('nouvel essai plus tard' in ligne for ligne in self.journal))


if __name__ == '__main__':
    unittest.main()
