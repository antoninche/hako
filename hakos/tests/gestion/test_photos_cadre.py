"""Essais du module photos_cadre (cadre photo, PH1).

Outils d'essai repris de test_photos_famille et test_photos_invites. Réponses d'Immich reconstituées
d'après sa spécification v4.0.1 (GET /api/albums : AlbumResponseDto ; POST /api/shared-links :
SharedLinkResponseDto ; api-immich.md parties 3 et 4, briques-photos.md partie 1.3), non relevées.
"""

import unittest

from commun import ID_RESPONSABLE
from test_photos_famille import ID_ALBUM, ID_LUC, Base, sans_donnee_personnelle
from test_photos_invites import AVEC_MARGE, CLE, ID_LIEN, ID_LIEN_2, BasePendantLaLecture, QrEssai

import photos_cadre
import photos_invites
from contexte import Refus

ID_VIDE = '8f901a2b-3c4d-4e5f-9a6b-7c8d9e0f1a2b'
ID_DE_LUC = '901a2b3c-4d5e-4f6a-8b7c-8d9e0f1a2b3c'
def membres(proprietaire, *autres):
    # Forme relevée dans la VM (Immich v4.0.1) : albumUsers, le propriétaire au rôle « owner ».
    return [{'user': {'id': proprietaire, 'name': 'x'}, 'role': 'owner'},
            *({'user': {'id': autre, 'name': 'y'}, 'role': 'editor'} for autre in autres)]


ALBUMS = [  # GET /api/albums, forme de la v4.0.1 relevée dans la VM (valeurs inventées)
    {'id': ID_VIDE, 'albumName': 'Vide', 'albumUsers': membres(ID_RESPONSABLE), 'assetCount': 0,
     'shared': False},
    {'id': ID_ALBUM, 'albumName': 'Vacances 2026', 'albumUsers': membres(ID_RESPONSABLE, ID_LUC),
     'assetCount': 240, 'shared': True},
    {'id': ID_DE_LUC, 'albumName': 'Le vélo de Luc', 'albumUsers': membres(ID_LUC, ID_RESPONSABLE),
     'assetCount': 8, 'shared': True},
    {'id': 'abime', 'albumName': 'Abîmé', 'albumUsers': membres(ID_RESPONSABLE), 'assetCount': 1},
]


class FonctionsPures(unittest.TestCase):
    def test_adresse_du_cadre(self):
        self.assertEqual(photos_cadre.adresse_cadre(CLE, '22-7'), 'http://hako-photos.local/cadre/#' + CLE)
        self.assertEqual(photos_cadre.adresse_cadre(CLE, '23-7'),
                         'http://hako-photos.local/cadre/#' + CLE + '&nuit=23-7')
        self.assertEqual(photos_cadre.adresse_cadre(CLE, 'non'),
                         'http://hako-photos.local/cadre/#' + CLE + '&nuit=non')

    def test_phrases_de_la_nuit(self):
        self.assertEqual(photos_cadre.libelle_nuit('22-7'), 'Écran noir de 22\u00a0h à 7\u00a0h.')
        self.assertEqual(photos_cadre.libelle_nuit('non'), 'Écran toujours allumé.')

    def test_seulement_les_albums_de_la_personne_responsable(self):
        self.assertEqual(photos_cadre.albums_proposes(ALBUMS, ID_RESPONSABLE),
                         [(ID_ALBUM, 'Vacances 2026', 240), (ID_VIDE, 'Vide', 0)])
        self.assertEqual(photos_cadre.albums_proposes({'message': 'Unauthorized'}, ID_RESPONSABLE), [])

    def test_relit_les_cadres(self):
        lus = photos_cadre.lire_cadres([{'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE,
                                         'nuit': 'toujours'}, {'lien': 'abime'}, 'rien'])
        self.assertEqual(lus, [{'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE,
                                'nuit': '22-7'}])


class Cadre(Base):
    def preparer(self, cadres=()):
        self.immich.reponses[('GET', '/api/albums')] = (200, ALBUMS)
        ctx = self.ctx()
        if cadres:
            ctx.reglages.ecrire('photos_cadre.cadres', list(cadres))
        return ctx

    def test_la_carte_propose_les_albums(self):
        ctx = self.preparer()
        carte, = photos_cadre.cartes(ctx)
        self.assertEqual(carte['rubrique'], 'photos')
        faire, = carte['actions']
        album, nuit = faire['champs']
        self.assertEqual([o['valeur'] for o in album['options']], [ID_ALBUM, ID_VIDE])
        self.assertEqual(album['options'][0]['libelle'], 'Vacances 2026 (240\u00a0photos)')
        self.assertEqual(nuit['options'][0]['valeur'], '22-7')

    def test_sans_album_rien_a_faire(self):
        self.immich.reponses[('GET', '/api/albums')] = (200, [])
        carte, = photos_cadre.cartes(self.ctx())
        self.assertEqual(carte['actions'], [])
        self.assertIn('Créez d’abord un album', carte['texte'])

    def test_faire_un_cadre(self):
        ctx = self.preparer()
        self.immich.reponses[('POST', '/api/shared-links')] = (201, {'id': ID_LIEN, 'key': CLE,
                                                                     'type': 'ALBUM'})
        reponse = photos_cadre.agir(ctx, 'photos_cadre', 'faire', None, {'album': ID_ALBUM, 'nuit': '23-7'},
                                    lancer=QrEssai())
        (_, corps), = self.immich.faits('POST')
        # showMetadata faux : sinon Immich rendrait noms de fichiers, chemins (prénom) et exifInfo (GPS,
        # appareil) à tout appareil qui a l'adresse du cadre.
        self.assertEqual(corps, {'type': 'ALBUM', 'albumId': ID_ALBUM, 'allowUpload': False,
                                 'allowDownload': False, 'showMetadata': False, 'description': 'Cadre photo',
                                 'expiresAt': '2027-12-28T22:59:00.000Z'})
        fiche = reponse['fiche']
        self.assertIn('avec sa date', fiche['note'])
        self.assertNotIn('ville', fiche['note'])
        self.assertEqual(fiche['adresse'], 'http://hako-photos.local/cadre/#' + CLE + '&nuit=23-7')
        self.assertEqual(fiche['qr'], AVEC_MARGE)
        self.assertEqual(fiche['lignes'][0], {'libelle': 'Album', 'valeur': 'Vacances 2026'})
        # Jamais un lien sans fin : un appareil passé dans la maison le garderait à vie.
        self.assertEqual(photos_cadre.cadres(ctx), [{'lien': ID_LIEN, 'album': ID_ALBUM,
                                                      'proprietaire': ID_RESPONSABLE, 'nuit': '23-7',
                                                      'fin': '2027-12-28T23:59:00+01:00'}])
        self.assertEqual(photos_cadre.a_faire(ctx), [])
        self.assertNotIn(CLE, (ctx.chemins.gestion / 'reglages.json').read_text())
        self.assertEqual(self.mots(), ['cadre photo fait'])
        sans_donnee_personnelle(self, self.journal, CLE, ID_LIEN, 'Vacances')

    def test_un_album_vide_est_refuse(self):
        ctx = self.preparer()
        with self.assertRaises(Refus) as refus:
            photos_cadre.agir(ctx, 'photos_cadre', 'faire', None, {'album': ID_VIDE, 'nuit': '22-7'})
        self.assertEqual(refus.exception.message, photos_cadre.MESSAGE_VIDE)
        self.assertEqual(self.immich.faits('POST'), [])

    def test_un_album_d_une_autre_personne_est_refuse(self):
        ctx = self.preparer()
        with self.assertRaises(Refus) as refus:
            photos_cadre.agir(ctx, 'photos_cadre', 'faire', None, {'album': ID_DE_LUC, 'nuit': '22-7'})
        self.assertEqual(refus.exception.code, 'perime')

    def test_un_lien_refuse_ne_change_rien(self):
        ctx = self.preparer()
        self.immich.reponses[('POST', '/api/shared-links')] = (403, {'message': 'Forbidden'})
        with self.assertRaises(Refus) as refus:
            photos_cadre.agir(ctx, 'photos_cadre', 'faire', None, {'album': ID_ALBUM, 'nuit': '22-7'})
        self.assertEqual(refus.exception.message, photos_cadre.MESSAGE_RATE)
        self.assertEqual(photos_cadre.cadres(ctx), [])

    def test_montrer_et_couper_un_cadre(self):
        cadre = {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'nuit': 'non'}
        ctx = self.preparer([cadre])
        self.docker.sql[photos_invites.SQL_LIENS] = [[ID_LIEN, 'Vacances 2026', '240']]
        carte, = photos_cadre.cartes(ctx)
        element, = carte['elements']
        self.assertEqual(element['texte'], 'Écran toujours allumé. 240\u00a0photos dans l’album.')
        self.assertEqual([a.get('annulable') for a in element['actions']],
                         [None, 'Coupure du cadre «\u00a0Vacances 2026\u00a0»'])
        self.immich.reponses[('GET', f'/api/shared-links/{ID_LIEN}')] = (200, {'id': ID_LIEN, 'key': CLE})
        reponse = photos_cadre.agir(ctx, 'photos_cadre', 'montrer', ID_LIEN, {}, lancer=QrEssai())
        self.assertEqual(reponse['fiche']['adresse'], 'http://hako-photos.local/cadre/#' + CLE + '&nuit=non')
        self.immich.reponses[('DELETE', f'/api/shared-links/{ID_LIEN}')] = (200, None)
        reponse = photos_cadre.agir(ctx, 'photos_cadre', 'couper', ID_LIEN, {})
        self.assertIn('le cadre est coupé', reponse['message'])
        self.assertEqual(photos_cadre.cadres(ctx), [])
        self.assertEqual(self.mots(), ['cadre photo coupé'])

    def test_un_cadre_fait_pendant_la_lecture_de_la_carte_est_garde(self):
        # Sinon son lien, sans date de fin, resterait ouvert sans bouton « Couper le cadre ».
        self.docker = BasePendantLaLecture()
        ancien = {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'nuit': '22-7'}
        nouveau = {'lien': ID_LIEN_2, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'nuit': '22-7'}
        ctx = self.preparer([ancien])
        self.docker.sql[photos_invites.SQL_LIENS] = []          # l'ancien a été effacé dans Mes photos
        self.docker.pendant = lambda: ctx.reglages.ecrire('photos_cadre.cadres', [ancien, nouveau])
        photos_cadre.cartes(ctx)
        self.assertEqual([c['lien'] for c in photos_cadre.cadres(ctx)], [ID_LIEN_2])

    def test_le_dernier_mois_le_cadre_se_prolonge(self):
        cadre = {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'nuit': '22-7',
                 'fin': '2027-01-20T23:59:00+01:00'}
        ctx = self.preparer([cadre])
        self.docker.sql[photos_invites.SQL_LIENS] = [[ID_LIEN, 'Vacances 2026', '240']]
        element, = photos_cadre.cartes(ctx)[0]['elements']
        self.assertEqual(element['etat'], {'niveau': 'attention',
                                           'phrase': 'Allumé jusqu’au mercredi 20 janvier 2027.'})
        self.assertEqual([a['id'] for a in element['actions']], ['prolonger', 'montrer', 'couper'])
        rappel, = photos_cadre.a_faire(ctx)
        self.assertEqual(rappel['titre'], 'Un cadre photo s’arrête bientôt.')
        sans_donnee_personnelle(self, [rappel['titre'], rappel['texte']], 'Vacances', ID_LIEN)
        self.immich.reponses[('PATCH', f'/api/shared-links/{ID_LIEN}')] = (200, {'id': ID_LIEN})
        reponse = photos_cadre.agir(ctx, 'photos_cadre', 'prolonger', ID_LIEN, {})
        (_, corps), = self.immich.faits('PATCH')
        self.assertEqual(corps, {'expiresAt': '2027-12-28T22:59:00.000Z'})
        self.assertIn('La tablette n’a rien à refaire', reponse['message'])
        self.assertEqual(photos_cadre.cadres(ctx)[0]['fin'], '2027-12-28T23:59:00+01:00')
        self.assertEqual(photos_cadre.a_faire(ctx), [])
        self.assertEqual(self.mots(), ['cadre photo prolongé'])

    def test_un_cadre_fini_le_dit(self):
        cadre = {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'nuit': '22-7',
                 'fin': '2026-12-01T23:59:00+01:00'}
        ctx = self.preparer([cadre])
        rappel, = photos_cadre.a_faire(ctx)
        self.assertEqual(rappel['titre'], 'Un cadre photo n’affiche plus rien.')
        etat, prolonger = photos_cadre.etat_cadre(cadre, self.horloge())
        self.assertTrue(prolonger)
        self.assertEqual(etat['phrase'], 'Arrêté depuis le mardi 1er décembre.')

    def test_un_lien_pas_prolonge_ne_change_rien(self):
        cadre = {'lien': ID_LIEN, 'album': ID_ALBUM, 'proprietaire': ID_RESPONSABLE, 'nuit': '22-7',
                 'fin': '2027-01-20T23:59:00+01:00'}
        ctx = self.preparer([cadre])
        self.immich.reponses[('PATCH', f'/api/shared-links/{ID_LIEN}')] = (400, {'message': 'non'})
        with self.assertRaises(Refus) as refus:
            photos_cadre.agir(ctx, 'photos_cadre', 'prolonger', ID_LIEN, {})
        self.assertEqual(refus.exception.message, photos_cadre.MESSAGE_PROLONGE_RATE)
        self.assertEqual(photos_cadre.cadres(ctx)[0]['fin'], '2027-01-20T23:59:00+01:00')

    def test_un_cadre_inconnu_est_perime(self):
        with self.assertRaises(Refus) as refus:
            photos_cadre.agir(self.preparer(), 'photos_cadre', 'couper', ID_LIEN, {})
        self.assertEqual(refus.exception.code, 'perime')


if __name__ == '__main__':
    unittest.main()
