"""Tests des disques USB : lecture de blkid et de mountinfo, faux /sys, ouverture, préparation, contrôle."""

import contextlib
import io
import os
import re
import stat
import sys
import tempfile
import threading
import unittest

from commun import CLE, GUID_DONNEES, GUID_EFI, MIO, SERIE, TO, Box, sortie_blkid
import disques
from disques import Disque, ErreurDisque, Montage, Partition

# Sorties reconstituées d'après blkid.c (util-linux 2.41), pas relevées : à remplacer par des sorties
# de « blkid -o export -p /dev/sdX1 » relevées dans la VM puis sur le Pi 5.
BLKID_EXFAT = ('DEVNAME=/dev/sda1\n'
               'LABEL=T7\\ Shield\n'
               'UUID=6A8B-1F2C\n'
               'VERSION=1.0\n'
               'BLOCK_SIZE=512\n'
               'TYPE=exfat\n'
               'USAGE=filesystem\n'
               'PART_ENTRY_SCHEME=gpt\n'
               'PART_ENTRY_NAME=T7\\ Shield\n'
               'PART_ENTRY_UUID=5f0a3c1e-8b2d-4e57-9a61-2c4d8e0f1b3a\n'
               'PART_ENTRY_TYPE=ebd0a0a2-b9e5-4433-87c0-68b6b72699c7\n'
               'PART_ENTRY_NUMBER=1\n'
               'PART_ENTRY_OFFSET=2048\n'
               'PART_ENTRY_SIZE=1953519616\n'
               'PART_ENTRY_DISK=8:0\n')
BLKID_CARTE = ('DEVNAME=/dev/sdb1\n'
               'LABEL=EOS_DIGITAL\n'
               'UUID=3238-6435\n'
               'VERSION=FAT32\n'
               'BLOCK_SIZE=512\n'
               'TYPE=vfat\n'
               'USAGE=filesystem\n'
               'PART_ENTRY_SCHEME=dos\n'
               'PART_ENTRY_UUID=3a5b7c9d-01\n'
               'PART_ENTRY_TYPE=0xc\n'
               'PART_ENTRY_NUMBER=1\n'
               'PART_ENTRY_OFFSET=8192\n'
               'PART_ENTRY_SIZE=62325760\n'
               'PART_ENTRY_DISK=8:16\n')
BLKID_NTFS = ('DEVNAME=/dev/sda2\n'
              'LABEL=Photos\\ d\\\'M-CM-)tM-CM-)\n'
              'UUID=4E1AEA7B1AEA6083\n'
              'BLOCK_SIZE=512\n'
              'TYPE=ntfs\n'
              'USAGE=filesystem\n'
              'PART_ENTRY_SCHEME=gpt\n'
              'PART_ENTRY_NAME=Basic\\ data\\ partition\n'
              'PART_ENTRY_TYPE=ebd0a0a2-b9e5-4433-87c0-68b6b72699c7\n'
              'PART_ENTRY_NUMBER=2\n')
BLKID_EFI_MAC = ('DEVNAME=/dev/sda1\n'
                 'LABEL_FATBOOT=EFI\n'
                 'LABEL=EFI\n'
                 'UUID=67E3-17ED\n'
                 'VERSION=FAT32\n'
                 'BLOCK_SIZE=512\n'
                 'TYPE=vfat\n'
                 'USAGE=filesystem\n'
                 'PART_ENTRY_SCHEME=gpt\n'
                 'PART_ENTRY_NAME=EFI\\ System\\ Partition\n'
                 'PART_ENTRY_TYPE=c12a7328-f81f-11d2-ba4b-00a0c93ec93b\n'
                 'PART_ENTRY_NUMBER=1\n')
BLKID_APFS = ('DEVNAME=/dev/sda2\n'
              'VERSION=1\n'
              'UUID=2B6F1C3E-8D4A-4F0B-9E2D-7A1C5B3E9F60\n'
              'BLOCK_SIZE=4096\n'
              'TYPE=apfs\n'
              'USAGE=filesystem\n'
              'PART_ENTRY_SCHEME=gpt\n'
              'PART_ENTRY_TYPE=7c3457ef-0000-11aa-aa11-00306543ecac\n'
              'PART_ENTRY_NUMBER=2\n')
# Exemple de la page proc(5) (section /proc/pid/mountinfo), recopié tel quel.
LIGNE_PROC5 = '36 35 98:0 /mnt1 /mnt2 rw,noatime master:1 - ext3 /dev/root rw,errors=continue'
OPTIONS_EXFAT = ('nosuid,nodev,noexec,noatime,uid=0,gid=0,fmask=0177,dmask=0077,iocharset=utf8,'
                 'errors=remount-ro')
OPTIONS_VFAT = ('nosuid,nodev,noexec,noatime,uid=0,gid=0,fmask=0177,dmask=0077,utf8=1,shortname=mixed,flush,'
                'tz=UTC,errors=remount-ro')
OPTIONS_NTFS = 'nosuid,nodev,noexec,noatime,uid=0,gid=0,fmask=0177,dmask=0077,windows_names'
MESSAGES = ('ILLISIBLE', 'DEBRANCHE', 'SYSTEME', 'PROTEGE', 'OCCUPE', 'OUVERTURE', 'ECRITURE',
            'ECRITURE_WINDOWS', 'PREPARATION_AVANT', 'PREPARATION', 'ABIME', 'A_VERIFIER',
            'CONTROLE_IMPOSSIBLE', 'FERMETURE', 'CHANGE', 'EJECTE')


class Decodage(unittest.TestCase):
    def test_echappements_de_blkid(self):
        for ecrit, attendu in (
                ('T7\\ Shield', 'T7 Shield'),
                ('Photos\\ d\\\'M-CM-)tM-CM-)', 'Photos d\'été'),   # é : C3 A9
                ('LM-CM-\\ ', 'Là'),                                    # à : C3 A0, A0 donne « M-\ »
                ('M-CM-^F', 'Æ'),                                       # Æ : C3 86, 86 donne « M-^F »
                ('M-bM-^BM-,', '€'),                                    # € : E2 82 AC
                ('M-pM-^_M-^SM-7', '\U0001f4f7'),                      # appareil photo : F0 9F 93 B7
                ('a\\\\b\\$c\\`d\\<e\\>f\\"g', 'a\\b$c`d<e>f"g')):
            with self.subTest(ecrit=ecrit):
                self.assertEqual(disques.decoder_blkid(ecrit), attendu)

    def test_m_tiret_laisse_tel_quel(self):
        # « M- » écrit par la personne, pas par blkid : rien ne se décode en un caractère valide.
        for ecrit, attendu in (('CAM-01', 'CAM-01'), ('M-', 'M-'), ('M-Cx', 'M-Cx'), ('M-\\ x', 'M- x'),
                               ('NUM-^A', 'NUM-^A'), ('M-^a', 'M-^a')):
            with self.subTest(ecrit=ecrit):
                self.assertEqual(disques.decoder_blkid(ecrit), attendu)

    def test_aucun_caractere_de_controle(self):
        # « ^J » (fin de ligne dans l'étiquette) reste deux caractères visibles.
        self.assertEqual(disques.decoder_blkid('a^Jb'), 'a^Jb')
        self.assertEqual(disques.decoder_blkid('M-^@'), 'M-^@')   # octet 0x80 seul : pas d'UTF-8


class Blkid(unittest.TestCase):
    def test_partition_exfat(self):
        self.assertEqual(disques.lire_blkid(BLKID_EXFAT), {
            'LABEL': 'T7 Shield', 'UUID': '6A8B-1F2C', 'VERSION': '1.0', 'BLOCK_SIZE': '512', 'TYPE': 'exfat',
            'USAGE': 'filesystem', 'PART_ENTRY_SCHEME': 'gpt', 'PART_ENTRY_NAME': 'T7 Shield',
            'PART_ENTRY_UUID': '5f0a3c1e-8b2d-4e57-9a61-2c4d8e0f1b3a', 'PART_ENTRY_TYPE': GUID_DONNEES,
            'PART_ENTRY_NUMBER': '1', 'PART_ENTRY_OFFSET': '2048', 'PART_ENTRY_SIZE': '1953519616',
            'PART_ENTRY_DISK': '8:0'})

    def test_carte_et_ntfs(self):
        carte = disques.lire_blkid(BLKID_CARTE)
        self.assertEqual((carte['TYPE'], carte['LABEL'], carte['UUID'], carte['PART_ENTRY_TYPE']),
                         ('vfat', 'EOS_DIGITAL', '3238-6435', '0xc'))
        ntfs = disques.lire_blkid(BLKID_NTFS)
        self.assertEqual((ntfs['TYPE'], ntfs['LABEL']), ('ntfs', 'Photos d\'été'))

    def test_sorties_vides_ou_etranges(self):
        for sortie in (None, '', 'blkid: erreur', 'DEVNAME=/dev/sda1\n', '=x\ntype=exfat\n1A=b\n'):
            self.assertEqual(disques.lire_blkid(sortie), {}, sortie)
        # La première valeur d'une clé compte ; « = » dans une valeur est gardé.
        self.assertEqual(disques.lire_blkid('TYPE=exfat\nTYPE=ntfs\nLABEL=a=b\n'),
                         {'TYPE': 'exfat', 'LABEL': 'a=b'})


class Mountinfo(unittest.TestCase):
    def test_exemple_de_proc5(self):
        self.assertEqual(disques.lire_montages(LIGNE_PROC5),
                         [Montage('98:0', '/mnt2', False, 'ext3', '/dev/root')])

    def test_espaces_lecture_seule_et_fuse(self):
        texte = ('41 25 8:1 / /run/hakos-disques/Mes\\040photos rw,nosuid shared:9 - exfat /dev/sda1 rw\n'
                 '42 25 8:17 / /mnt ro,relatime - vfat /dev/sdb1 ro,fmask=0177\n'
                 '43 25 8:33 / /x rw,relatime - exfat /dev/sdc1 ro,errors=remount-ro\n'
                 '44 25 0:57 / /y rw,nosuid,nodev,relatime shared:10 - fuseblk /dev/sdd1 rw,user_id=0\n')
        self.assertEqual(disques.lire_montages(texte), [
            Montage('8:1', '/run/hakos-disques/Mes photos', False, 'exfat', '/dev/sda1'),
            Montage('8:17', '/mnt', True, 'vfat', '/dev/sdb1'),
            Montage('8:33', '/x', True, 'exfat', '/dev/sdc1'),   # remis en lecture seule après une erreur
            Montage('0:57', '/y', False, 'fuseblk', '/dev/sdd1')])

    def test_lignes_abimees_sautees(self):
        texte = f'\nabc\n1 2 3 4 5 6\n1 2 3 4 5 6 -\n{LIGNE_PROC5}\n'
        self.assertEqual([m.point for m in disques.lire_montages(texte)], ['/mnt2'])
        self.assertEqual(disques.lire_montages(None), [])


class Reglages(unittest.TestCase):
    def test_options_par_systeme(self):
        self.assertEqual(disques.options_montage('exfat'), f'ro,{OPTIONS_EXFAT}')
        self.assertEqual(disques.options_montage('exfat', ecriture=True), OPTIONS_EXFAT)
        self.assertEqual(disques.options_montage('vfat', ecriture=True), OPTIONS_VFAT)
        self.assertEqual(disques.options_montage('ntfs'), f'ro,{OPTIONS_NTFS}')
        self.assertEqual(disques.TYPES_MONTAGE, {'exfat': 'exfat', 'vfat': 'vfat', 'ntfs': 'ntfs-3g'})

    def test_dates_fat_en_temps_universel(self):
        # Sans tz=UTC, l'heure des fichiers d'un disque FAT bougerait au changement d'heure.
        for ecriture in (False, True):
            options = disques.options_montage('vfat', ecriture=ecriture).split(',')
            self.assertEqual(options.count('tz=UTC'), 1)
        for systeme in ('exfat', 'ntfs'):
            self.assertNotIn('tz=UTC', disques.options_montage(systeme).split(','))

    def test_modele_lisible(self):
        for vendeur, modele, attendu in (('Samsung ', 'PSSD T7         ', 'Samsung PSSD T7'),
                                         ('ATA     ', 'Samsung SSD 870 EVO 1TB ', 'Samsung SSD 870 EVO 1TB'),
                                         ('SanDisk ', 'SanDisk 3.2Gen1', 'SanDisk 3.2Gen1'),
                                         ('', 'Generic', 'Generic'), ('', '', '')):
            with self.subTest(modele=modele):
                self.assertEqual(disques.lire_modele(vendeur, modele), attendu)

    def test_partition_principale(self):
        efi = Partition('sda1', 'vfat', 'EFI', '67E3-17ED', 200 * MIO, GUID_EFI)
        apfs = Partition('sda2', 'apfs', '', '2B6F', TO, '7c3457ef-0000-11aa-aa11-00306543ecac')
        msr = Partition('sda1', '', '', '', 16 * MIO, 'e3c9e316-0b5c-4db8-817d-f92df00215ae')
        ntfs = Partition('sda2', 'ntfs', 'Photos', '4E1A', TO, GUID_DONNEES)
        petite = Partition('sda1', 'exfat', '', 'A', 8 * MIO, GUID_DONNEES)
        grande = Partition('sda2', 'exfat', '', 'B', TO, GUID_DONNEES)
        efi_mbr = Partition('sda1', 'vfat', '', 'C', 100 * MIO, '0xef')
        self.assertIs(disques.choisir_principale([efi, apfs]), apfs)   # disque de Mac : illisible
        self.assertIs(disques.choisir_principale([msr, ntfs]), ntfs)   # disque de Windows
        self.assertIs(disques.choisir_principale([petite, grande]), grande)
        self.assertIs(disques.choisir_principale([apfs, petite]), petite)   # lisible avant plus grand
        self.assertIsNone(disques.choisir_principale([efi]))
        self.assertIsNone(disques.choisir_principale([efi_mbr, msr]))
        self.assertIsNone(disques.choisir_principale([]))


class Cles(unittest.TestCase):
    def test_numero_de_serie_puis_uuid_puis_nom(self):
        usb = {'serie': SERIE, 'vendeur': '04e8', 'produit': '4001'}
        principale = Partition('sda1', 'exfat', '', '6A8B-1F2C', TO)
        self.assertEqual(disques.calculer_cle('sda', usb, 0, principale), CLE)
        self.assertEqual(disques.calculer_cle('sda', usb, 2, principale), f'{CLE}-2')
        self.assertEqual(disques.calculer_cle('sda', dict(usb, serie=''), 0, principale), 'uuid-6A8B-1F2C')
        self.assertEqual(disques.calculer_cle('sda', None, 0, None), 'nom-sda')

    def test_dossier_sur_et_sans_collision(self):
        self.assertEqual(disques.nettoyer_cle(CLE), CLE)
        cles = ('usb-1-2-A é', 'usb-1-2-A è', 'x' * 200, 'x' * 201, '..', '', '../../etc', 'usb-1-2-A/B')
        noms = [disques.nettoyer_cle(cle) for cle in cles]
        self.assertEqual(len(set(noms)), len(noms))
        for nom in noms:
            with self.subTest(nom=nom):
                self.assertRegex(nom, r'\A[A-Za-z0-9_-][A-Za-z0-9._-]{0,79}\Z')

    def test_meme_cle_departagee_sans_toucher_aux_originaux(self):
        a = Disque('sda', CLE, 'x', TO, [], None)
        b = Disque('sdb', CLE, 'x', TO, [], None)
        c = Disque('sdc', 'autre', 'x', TO, [], None)
        self.assertEqual([d.cle for d in disques.departager([a, b, c])],
                         [f'{CLE}-sda', f'{CLE}-sdb', 'autre'])
        self.assertEqual(a.cle, CLE)


class Verdicts(unittest.TestCase):
    def test_codes_de_sortie(self):
        for systeme, code, relecture, attendu in (
                ('exfat', 0, None, 'propre'), ('exfat', 1, None, 'repare'), ('exfat', 4, None, 'abime'),
                ('exfat', 5, None, 'abime'), ('exfat', 8, None, 'impossible'),
                ('exfat', 16, None, 'impossible'),
                ('vfat', 0, None, 'propre'), ('vfat', 1, 0, 'repare'), ('vfat', 1, 1, 'abime'),
                ('vfat', 1, None, 'impossible'), ('vfat', 1, 124, 'impossible'),
                ('vfat', 2, None, 'impossible'),
                ('ntfs', 0, None, 'propre'), ('ntfs', 1, None, 'a_verifier'),
                ('exfat', 124, None, 'impossible'), ('ntfs', 127, None, 'impossible'),
                ('vfat', -9, None, 'impossible')):
            with self.subTest(systeme=systeme, code=code, relecture=relecture):
                self.assertEqual(disques.lire_controle(systeme, code, relecture), attendu)


class Commandes(unittest.TestCase):
    """La vraie fonction lancer, avec de vrais programmes du Mac ou de la box."""

    def test_sortie_lue_en_texte(self):
        resultat = disques.lancer([sys.executable, '-c', 'print("été")'], 20)
        self.assertEqual((resultat.returncode, resultat.stdout, resultat.stderr), (0, 'été\n', ''))

    def test_sortie_d_erreur_jetee(self):
        programme = 'import sys; sys.stderr.write("Léa.jpg"); sys.exit(3)'
        resultat = disques.lancer([sys.executable, '-c', programme], 20)
        self.assertEqual((resultat.returncode, resultat.stdout, resultat.stderr), (3, '', ''))

    def test_commande_introuvable_ou_trop_longue(self):
        self.assertEqual(disques.lancer(['/chemin/introuvable/hakos-rien'], 5).returncode,
                         disques.CODE_ABSENTE)
        resultat = disques.lancer([sys.executable, '-c', 'import time; time.sleep(30)'], 0.5)
        self.assertEqual(resultat.returncode, disques.CODE_DELAI)


class SurUneBox(unittest.TestCase):
    """Une HAKO d'essai par essai : faux /sys et /dev, mountinfo, exécuteur qui note les commandes."""

    def setUp(self):
        self._dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self._dossier.cleanup)
        self.box = Box(self._dossier.name)
        self.d = self.box.disques()

    def brancher(self, sortie=None, taille=TO - 2 * MIO, **reglages):
        sortie = sortie_blkid('exfat', 'T7\\ Shield', '6A8B-1F2C') if sortie is None else sortie
        self.box.ajouter('sda', TO, [(taille, sortie)], **reglages)
        return self.seul()

    def seul(self):
        trouves = self.d.liste()
        self.assertEqual(len(trouves), 1)
        return trouves[0]

    def appareil(self, nom):
        return f'{self.box.dev}/{nom}'

    def commandes(self, depuis=0):
        """Les commandes lancées, sans les lectures de blkid."""
        return [arguments for arguments, _ in self.box.appels[depuis:] if arguments[0] != 'blkid']

    def ouverts(self):
        return [m for m in disques.lire_montages(self.box.mountinfo.read_text()) if m.point.startswith(
            str(self.box.points))]


class Liste(SurUneBox):
    def test_disque_usb_lu_en_entier(self):
        partition = Partition('sda1', 'exfat', 'T7 Shield', '6A8B-1F2C', TO - 2 * MIO, GUID_DONNEES, '8:1')
        self.assertEqual(self.brancher(), Disque('sda', CLE, 'Samsung PSSD T7', TO, [partition], partition,
                                                 False, '8:0'))
        self.assertEqual(self.box.appels, [(['blkid', '-o', 'export', '-p', self.appareil('sda1')], 30)])

    def test_disques_qui_ne_sont_pas_montres(self):
        self.box.ajouter('sdb', TO, [(TO - 2 * MIO, BLKID_EXFAT)], usb=False, mineur=16)    # SATA, sans USB
        self.box.ajouter('sdc', 0, (), port='3-2', mineur=32)                                # lecteur vide
        self.box.ajouter('loop3', 4 * TO, [(TO, BLKID_EXFAT)])                               # boucle
        self.assertEqual(self.d.liste(), [])

    def test_jamais_le_disque_du_systeme(self):
        self.box.ajouter('sda', TO, [(256 * MIO, BLKID_EFI_MAC), (TO - 300 * MIO, BLKID_EXFAT)])
        sda2 = self.appareil('sda2')
        for numero, appareil in (('8:2', sda2), ('0:26', sda2), ('8:2', '/dev/root')):
            with self.subTest(numero=numero, appareil=appareil):
                self.box.systeme_sur(numero, appareil)   # btrfs : numéro anonyme ; /dev/root : numéro seul
                self.assertEqual(self.d.liste(), [])
        self.box.systeme_sur('259:2', '/dev/nvme0n1p2')
        sda1 = self.appareil('sda1')
        self.box.lignes[1] = f'23 22 8:1 / /boot/firmware rw,relatime shared:2 - vfat {sda1} rw'
        self.box.ecrire_montages()
        self.assertEqual(self.d.liste(), [])

    def test_disque_ouvert_ailleurs_ou_tenu_par_un_autre_pilote(self):
        self.brancher()
        self.box.ajouter_montage('8:1', '/media/cle', self.appareil('sda1'))
        self.assertEqual(self.d.liste(), [])
        self.box.lignes.pop()
        self.box.ecrire_montages()
        self.assertEqual(len(self.d.liste()), 1)
        self.box.tenir('sda', 'sda1')
        self.assertEqual(self.d.liste(), [])

    def test_sans_mountinfo_aucun_disque(self):
        # liste() n'en montre aucun ; liste_sure() dit qu'on ne sait pas (None), pas « plus rien de
        # branché » : une consigne « Ne débranchez pas encore » ne doit pas s'oublier pour ça.
        disque = self.brancher()
        self.assertEqual(self.d.liste_sure(), [disque])
        self.assertEqual(disques.liste_ou_rien(self.d), [disque])
        self.box.mountinfo.write_text(LIGNE_PROC5 + '\n')   # aucune ligne pour « / »
        self.assertEqual(self.d.liste(), [])
        self.assertIsNone(self.d.liste_sure())
        self.box.mountinfo.unlink()
        self.assertEqual(self.d.liste(), [])
        self.assertIsNone(self.d.liste_sure())
        self.assertIsNone(disques.liste_ou_rien(self.d))

    def test_sans_debranchez(self):
        self.assertEqual(disques.sans_debranchez(disques.OUVERTURE), 'La HAKO n’a pas pu ouvrir ce disque.')
        self.assertEqual(disques.sans_debranchez(disques.FERMETURE), disques.FERMETURE)

    def test_boucles_seulement_en_essai(self):
        self.box.ajouter('loop3', 4 * TO, [(TO, sortie_blkid('exfat', 'HAKO-COPIE', '1111-2222'))])
        avec = self.box.disques(boucles=True).liste()
        self.assertEqual([(d.nom, d.cle, d.modele, d.principale.nom) for d in avec],
                         [('loop3', 'uuid-1111-2222', 'Disque d’essai', 'loop3p1')])
        ancien = os.environ.get('HAKOS_DISQUES_BOUCLE')
        os.environ['HAKOS_DISQUES_BOUCLE'] = '1'
        try:
            par_variable = disques.Disques(executer=self.box, sysfs=self.box.sys, dev=self.box.dev,
                                           points=self.box.points, montages=self.box.mountinfo)
        finally:
            if ancien is None:
                del os.environ['HAKOS_DISQUES_BOUCLE']
            else:
                os.environ['HAKOS_DISQUES_BOUCLE'] = ancien
        self.assertEqual([d.nom for d in par_variable.liste()], ['loop3'])

    def test_cle_sans_table_de_partitions(self):
        entier = sortie_blkid('vfat', 'NIKON', '1234-ABCD', type_entree='', appareil='/dev/sda')
        self.box.ajouter('sda', 32 * 1000 ** 3, entier=entier, serie='')
        disque = self.seul()
        entiere = Partition('sda', 'vfat', 'NIKON', '1234-ABCD', 32 * 1000 ** 3, '', '8:0')
        self.assertEqual(disque.partitions, [entiere])
        self.assertIs(disque.principale, disque.partitions[0])
        self.assertEqual(disque.cle, 'uuid-1234-ABCD')

    def test_sans_numero_de_serie(self):
        self.assertEqual(self.brancher(serie='').cle, 'uuid-6A8B-1F2C')   # pas celui du concentrateur
        self.box.debrancher('sda')
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, sortie_blkid(''))], serie='')
        self.assertEqual(self.seul().cle, 'nom-sda')

    def test_numero_de_serie_recopie_et_lecteur_a_deux_cartes(self):
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, BLKID_EXFAT)])
        self.box.ajouter('sdb', TO, [(TO - 2 * MIO, BLKID_EXFAT)], port='3-2', mineur=16)
        self.assertEqual([d.cle for d in self.d.liste()], [f'{CLE}-sda', f'{CLE}-sdb'])
        self.box.debrancher('sdb')
        self.box.ajouter('sdb', 64 * 1000 ** 3, [(64 * 1000 ** 3 - 4 * MIO, BLKID_CARTE)], lun=1, hote=0,
                         mineur=16)
        self.assertEqual([d.cle for d in self.d.liste()], [CLE, f'{CLE}-1'])

    def test_disque_de_mac_et_carte_protegee(self):
        self.box.ajouter('sda', TO, [(200 * MIO, BLKID_EFI_MAC), (TO - 300 * MIO, BLKID_APFS)])
        disque = self.seul()
        self.assertEqual((disque.principale.nom, disque.principale.systeme, disque.lisible),
                         ('sda2', 'apfs', False))
        self.box.debrancher('sda')
        self.box.ajouter('sda', 64 * 1000 ** 3, [(64 * 1000 ** 3 - 4 * MIO, BLKID_CARTE)], protege=True)
        disque = self.seul()
        self.assertEqual((disque.protege, disque.lisible, disque.principale.etiquette),
                         (True, True, 'EOS_DIGITAL'))

    def test_blkid_une_fois_par_branchement(self):
        self.brancher()
        for _ in range(3):
            self.d.liste()
        self.assertEqual(len(self.box.appels), 1)
        (self.box.blocs['sda'] / 'diskseq').write_text('99\n')   # débranché puis rebranché
        self.d.liste()
        self.assertEqual(len(self.box.appels), 2)

    def test_sans_diskseq_relu_a_chaque_fois(self):
        self.brancher(sequence='')
        self.d.liste()
        self.assertEqual(len(self.box.appels), 2)

    def test_relu_apres_un_controle(self):
        disque = self.brancher()
        self.d.reparer(disque)
        self.d.liste()
        self.assertEqual(self.box.programmes(), ['blkid', 'fsck.exfat', 'blkid'])

    def test_rien_reconnu_relu_au_bout_d_une_minute(self):
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, None)])
        self.assertFalse(self.seul().lisible)
        self.box.temps[0] += 59
        self.d.liste()
        self.assertEqual(len(self.box.appels), 1)
        self.box.blkid[self.appareil('sda1')] = BLKID_EXFAT   # le disque répond enfin
        self.box.temps[0] += 2
        self.assertTrue(self.seul().lisible)
        self.assertEqual(len(self.box.appels), 2)

    def test_disque_qui_ne_repond_pas_relu_au_bout_d_une_minute(self):
        self.box.codes['blkid'] = disques.CODE_DELAI
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, BLKID_EXFAT)])
        self.assertFalse(self.seul().lisible)
        del self.box.codes['blkid']
        self.box.temps[0] += 59
        self.assertFalse(self.seul().lisible)   # pas relu à chaque tour : chaque essai attendrait 30 s
        self.box.temps[0] += 2
        self.assertTrue(self.seul().lisible)
        self.assertEqual(self.box.programmes(), ['blkid', 'blkid'])

    def test_disque_qui_ne_repond_pas_ne_ralentit_pas_les_autres(self):
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, BLKID_EXFAT)])
        self.box.ajouter('sdb', TO, [(TO - 2 * MIO, BLKID_CARTE)], port='3-2', mineur=16)
        bloque = self.appareil('sdb1')
        self.box.codes_blkid[bloque] = disques.CODE_DELAI
        sda = next(d for d in self.d.liste() if d.nom == 'sda')
        for _ in range(3):
            self.d.monter(sda, ecriture=True)
            self.d.demonter(sda)
            self.d.liste()
        self.assertEqual(sum(1 for arguments, _ in self.box.appels if arguments[-1] == bloque), 1)


class Ouverture(SurUneBox):
    def test_lecture_seule_par_defaut(self):
        point = self.d.monter(self.brancher())
        self.assertEqual(point, self.box.points / CLE)
        self.assertEqual(self.box.appels[-1], (['mount', '-t', 'exfat', '-o', f'ro,{OPTIONS_EXFAT}',
                                                self.appareil('sda1'), str(point)], 120))
        self.assertEqual(stat.S_IMODE(os.stat(point).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.box.points).st_mode), 0o700)
        self.assertEqual([(m.point, m.lecture_seule) for m in self.ouverts()], [(str(point), True)])

    def test_deja_ouvert_rien_ne_change(self):
        disque = self.brancher()
        point = self.d.monter(disque)
        avant = len(self.box.appels)
        self.assertEqual(self.d.monter(disque), point)
        self.assertEqual(self.commandes(avant), [])

    def test_ecriture_apres_lecture(self):
        disque = self.brancher()
        point = str(self.d.monter(disque))
        avant = len(self.box.appels)
        self.d.monter(disque, ecriture=True)
        self.assertEqual(self.commandes(avant), [
            ['sync', '--file-system', point], ['umount', point],
            ['mount', '-w', '-t', 'exfat', '-o', OPTIONS_EXFAT, self.appareil('sda1'), point]])
        self.assertEqual([m.lecture_seule for m in self.ouverts()], [False])

    def test_regarder_ne_coupe_pas_une_copie(self):
        disque = self.brancher()
        self.d.monter(disque, ecriture=True)
        avant = len(self.box.appels)
        self.d.monter(disque)
        self.assertEqual(self.commandes(avant), [])
        self.assertEqual([m.lecture_seule for m in self.ouverts()], [False])

    def test_fat_et_ntfs(self):
        disque = self.brancher(BLKID_CARTE)
        point = str(self.d.monter(disque, ecriture=True))
        self.assertEqual(self.box.appels[-1][0], ['mount', '-w', '-t', 'vfat', '-o', OPTIONS_VFAT,
                                                  self.appareil('sda1'), point])
        self.d.demonter(disque)
        self.box.debrancher('sda')
        disque = self.brancher(BLKID_NTFS)
        point = str(self.d.monter(disque))
        self.assertEqual(self.box.appels[-1][0], ['mount', '-t', 'ntfs-3g', '-o', f'ro,{OPTIONS_NTFS}',
                                                  self.appareil('sda1'), point])
        avant = len(self.box.appels)
        self.d.monter(disque)   # FUSE : reconnu par sa source, pas par son numéro
        self.assertEqual(self.commandes(avant), [])

    def test_disque_laisse_en_veille_par_windows(self):
        disque = self.brancher(BLKID_NTFS)
        self.box.lecture_seule_forcee = True
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.monter(disque, ecriture=True)
        self.assertEqual(erreur.exception.message, disques.ECRITURE_WINDOWS)
        self.assertEqual(self.ouverts(), [])
        self.assertFalse((self.box.points / CLE).exists())

    def test_refus(self):
        disque = self.brancher(BLKID_APFS)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.monter(disque)
        self.assertEqual(erreur.exception.message, disques.ILLISIBLE)
        self.box.debrancher('sda')
        disque = self.brancher(BLKID_CARTE, protege=True)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.monter(disque, ecriture=True)
        self.assertEqual(erreur.exception.message, disques.PROTEGE)
        self.box.debrancher('sda')
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.monter(disque)
        self.assertEqual(erreur.exception.message, disques.DEBRANCHE)
        self.assertNotIn('mount', self.box.programmes())

    def test_ouverture_ratee(self):
        disque = self.brancher()
        self.box.codes['mount'] = 32
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.monter(disque)
        self.assertEqual((erreur.exception.message, erreur.exception.detail),
                         (disques.OUVERTURE, 'mount : code 32'))
        self.assertFalse((self.box.points / CLE).exists())

    def test_point_pris_par_un_disque_arrache(self):
        disque = self.brancher()
        point = str(self.box.points / CLE)
        self.box.ajouter_montage('8:33', point, self.appareil('sdc1'))   # ce disque-là n'est plus dans /sys
        avant = len(self.box.appels)
        self.d.monter(disque)
        self.assertEqual(self.commandes(avant), [
            ['umount', '--lazy', point],
            ['mount', '-t', 'exfat', '-o', f'ro,{OPTIONS_EXFAT}', self.appareil('sda1'), point]])


class Fermeture(SurUneBox):
    def test_demonter(self):
        disque = self.brancher()
        point = str(self.d.monter(disque, ecriture=True))
        avant = len(self.box.appels)
        self.d.demonter(disque)
        self.assertEqual(self.box.appels[avant:], [(['sync', '--file-system', point], 900),
                                                   (['umount', point], 900)])
        self.assertEqual(self.ouverts(), [])
        self.assertFalse(os.path.exists(point))

    def test_disque_encore_utilise(self):
        disque = self.brancher()
        self.d.monter(disque)
        self.box.codes['umount'] = 32
        for action in (self.d.demonter, self.d.ejecter):
            with self.subTest(action=action.__name__):
                with self.assertRaises(ErreurDisque) as erreur:
                    action(disque)
                self.assertEqual((erreur.exception.message, erreur.exception.detail),
                                 (disques.OCCUPE, 'umount : code 32'))
        self.assertEqual((self.box.blocs['sda'] / 'device' / 'delete').read_text(), '')

    def test_ejecter(self):
        disque = self.brancher()
        point = str(self.d.monter(disque, ecriture=True))
        avant = len(self.box.appels)
        self.assertEqual(self.d.ejecter(disque), 'Vous pouvez débrancher le disque.')
        self.assertEqual(self.commandes(avant), [['sync', '--file-system', point], ['umount', point]])
        self.assertEqual((self.box.blocs['sda'] / 'device' / 'delete').read_text(), '1')

    def test_sans_mountinfo_jamais_debranchez(self):
        disque = self.brancher()
        point = str(self.d.monter(disque, ecriture=True))
        lignes = self.box.mountinfo.read_text()
        self.box.mountinfo.unlink()   # illisible (trop de fichiers ouverts, par exemple)
        avant = len(self.box.appels)
        for action in (self.d.demonter, self.d.ejecter):
            with self.subTest(action=action.__name__):
                with self.assertRaises(ErreurDisque) as erreur:
                    action(disque)
                self.assertEqual((erreur.exception.message, erreur.exception.detail),
                                 (disques.FERMETURE, 'fermeture : montages illisibles'))
        self.assertEqual(self.commandes(avant), [])
        self.assertEqual((self.box.blocs['sda'] / 'device' / 'delete').read_text(), '')
        self.box.mountinfo.write_text(lignes)
        self.assertEqual([m.point for m in self.ouverts()], [point])

    def test_ejecter_un_disque_deja_parti(self):
        disque = self.brancher()
        point = str(self.d.monter(disque, ecriture=True))
        self.box.debrancher('sda')
        avant = len(self.box.appels)
        self.assertEqual(self.d.ejecter(disque), disques.EJECTE)
        self.assertEqual(self.commandes(avant), [['umount', '--lazy', point]])
        self.assertEqual(self.ouverts(), [])

    def test_place(self):
        disque = self.brancher()
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.place(self.box.points / CLE)
        self.assertEqual(erreur.exception.message, disques.DEBRANCHE)
        total, libre = self.d.place(self.d.monter(disque))   # mesure du dossier d'essai, sur le Mac
        self.assertGreater(total, 0)
        self.assertTrue(0 <= libre <= total)


class Preparation(SurUneBox):
    def test_preparer_un_disque_de_mac(self):
        self.box.ajouter('sda', TO, [(200 * MIO, BLKID_EFI_MAC), (TO - 300 * MIO, BLKID_APFS)])
        avant = self.seul()
        debut = len(self.box.appels)
        nouveau = self.d.preparer(avant)
        partition = Partition('sda1', 'exfat', 'HAKO', '7E1F-0C2A', TO - 2 * MIO, GUID_DONNEES, '8:1')
        self.assertEqual(nouveau, Disque('sda', CLE, 'Samsung PSSD T7', TO, [partition], partition, False,
                                         '8:0'))
        lances = [(arguments, delai) for arguments, delai in self.box.appels[debut:]
                  if arguments[0] != 'blkid']
        self.assertEqual(lances, [
            (['wipefs', '--all', self.appareil('sda1'), self.appareil('sda2'), self.appareil('sda')], 120),
            (['parted', '--script', self.appareil('sda'), 'mklabel', 'gpt', 'mkpart', 'HAKO', '1MiB', '100%',
              'set', '1', 'msftdata', 'on'], 120),
            (['udevadm', 'settle', '--timeout=30'], 30),
            (['mkfs.exfat', '-L', 'HAKO', self.appareil('sda1')], 900)])
        self.assertEqual(self.d.liste(), [nouveau])

    def test_disque_ouvert_ferme_d_abord(self):
        disque = self.brancher()
        point = str(self.d.monter(disque))
        debut = len(self.box.appels)
        self.d.preparer(disque, etiquette='Chez mamie')
        self.assertEqual(self.commandes(debut)[:3], [
            ['sync', '--file-system', point], ['umount', point],
            ['wipefs', '--all', self.appareil('sda1'), self.appareil('sda')]])
        self.assertEqual(self.commandes(debut)[-1], ['mkfs.exfat', '-L', 'Chez mamie', self.appareil('sda1')])

    def test_cle_sans_table_et_sans_numero_de_serie(self):
        entier = sortie_blkid('vfat', 'NIKON', '1234-ABCD', type_entree='', appareil='/dev/sda')
        self.box.ajouter('sda', 32 * 1000 ** 3, entier=entier, serie='')
        nouveau = self.d.preparer(self.seul())
        self.assertEqual(self.commandes()[0], ['wipefs', '--all', self.appareil('sda')])
        self.assertEqual((nouveau.cle, nouveau.principale.nom), ('uuid-7E1F-0C2A', 'sda1'))

    def test_jamais_le_disque_du_systeme(self):
        disque = self.brancher()
        for numero, appareil in (('8:1', '/dev/root'), ('0:26', self.appareil('sda1'))):
            with self.subTest(numero=numero):
                self.box.systeme_sur(numero, appareil)
                with self.assertRaises(ErreurDisque) as erreur:
                    self.d.preparer(disque)
                self.assertEqual(erreur.exception.message, disques.SYSTEME)
        systeme = Disque('nvme0n1', 'nom-nvme0n1', 'x', TO, [], None, numero='259:0')
        self.box.systeme_sur('259:2', '/dev/nvme0n1p2')
        (self.box.sys / 'block' / 'nvme0n1' / 'nvme0n1p2').mkdir(parents=True)
        (self.box.sys / 'block' / 'nvme0n1' / 'nvme0n1p2' / 'partition').write_text('2\n')
        (self.box.sys / 'block' / 'nvme0n1' / 'nvme0n1p2' / 'dev').write_text('259:2\n')
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.preparer(systeme)
        self.assertEqual(erreur.exception.message, disques.SYSTEME)
        self.assertEqual(self.commandes(), [])

    def test_refus_avant_d_effacer(self):
        disque = self.brancher(BLKID_CARTE, protege=True)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.preparer(disque)
        self.assertEqual(erreur.exception.message, disques.PROTEGE)
        self.box.mountinfo.unlink()
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.preparer(disque)
        self.assertEqual(erreur.exception.message, disques.PREPARATION_AVANT)
        for etiquette in ('', ' HAKO', 'HAKO ', 'A' * 12, 'HAKO/x', 'Été'):
            with self.subTest(etiquette=etiquette), self.assertRaises(ValueError):
                self.d.preparer(disque, etiquette)
        self.assertEqual(self.commandes(), [])

    def test_etape_ratee(self):
        for programme, suivant in (('wipefs', 'parted'), ('parted', 'udevadm'), ('mkfs.exfat', None)):
            with self.subTest(programme=programme):
                if 'sda' in self.box.blocs:
                    self.box.debrancher('sda')
                disque = self.brancher()
                self.box.codes = {programme: 1}
                debut = len(self.box.appels)
                with self.assertRaises(ErreurDisque) as erreur:
                    self.d.preparer(disque)
                self.assertEqual((erreur.exception.message, erreur.exception.detail),
                                 (disques.PREPARATION, f'{programme} : code 1'))
                if suivant:
                    self.assertNotIn(suivant, [a[0] for a in self.commandes(debut)])

    def test_lecture_ratee_jamais_effacee(self):
        # Première lecture ratée (gardée une minute) : la famille voit un disque illisible et confirme.
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, None)])
        vu = self.seul()
        self.assertFalse(vu.lisible)
        self.box.blkid[self.appareil('sda1')] = BLKID_EXFAT   # le disque répond : il porte des photos
        self.box.temps[0] += 30
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.preparer(vu)
        self.assertEqual((erreur.exception.message, erreur.exception.detail),
                         (disques.CHANGE, 'préparation : contenu différent de celui montré'))
        self.assertEqual(self.commandes(), [])
        self.assertTrue(self.seul().lisible)

    def test_disques_echanges_jamais_le_mauvais(self):
        a = sortie_blkid('exfat', 'A', 'AAAA-0001')
        b = sortie_blkid('exfat', 'B', 'BBBB-0002')
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, a)])
        self.box.ajouter('sdb', TO, [(TO - 2 * MIO, b)], port='3-2', mineur=16)   # même numéro de série
        confirme = next(d for d in self.d.liste() if d.nom == 'sdb')
        self.assertEqual((confirme.cle, confirme.principale.etiquette), (f'{CLE}-sdb', 'B'))
        self.box.debrancher('sda')
        self.box.debrancher('sdb')
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, b)], port='3-2')                # rebranchés à l'envers
        self.box.ajouter('sdb', TO, [(TO - 2 * MIO, a)], port='3-1', mineur=16)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.preparer(confirme)
        self.assertEqual(erreur.exception.message, disques.CHANGE)
        self.assertNotIn('wipefs', self.box.programmes())

    def test_meme_disque_rebranche_avec_un_autre_numero(self):
        # Le noyau donne un autre majeur:mineur au même disque rebranché : son contenu n'a pas changé.
        a = sortie_blkid('exfat', 'A', 'AAAA-0001')
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, a)])
        vu = self.seul()
        self.box.debrancher('sda')
        self.box.ajouter('sda', TO, [(TO - 2 * MIO, a)], mineur=32)
        self.assertNotEqual([p.numero for p in self.seul().partitions], [p.numero for p in vu.partitions])
        self.d.preparer(vu)
        self.assertIn('wipefs', self.box.programmes())

    def test_partition_jamais_apparue(self):
        disque = self.brancher()
        self.box.sans_partition = True
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.preparer(disque)
        self.assertEqual((erreur.exception.message, erreur.exception.detail),
                         (disques.PREPARATION, 'préparation : nouvelle partition absente'))
        self.assertGreaterEqual(self.box.temps[0], 30)
        self.assertNotIn('mkfs.exfat', self.box.programmes())

    def test_les_autres_fils_voient_la_vue_d_avant(self):
        self.box.ajouter('sda', TO, [(200 * MIO, BLKID_EFI_MAC), (TO - 300 * MIO, BLKID_APFS)])
        avant = self.d.liste()
        vus = []

        def regarder(_):
            # La veille du service, pendant que parted écrit la nouvelle table.
            fil = threading.Thread(target=lambda: vus.append((len(self.box.appels), self.d.liste(),
                                                              len(self.box.appels))))
            fil.start()
            fil.join(10)

        self.box.pendant['parted'] = regarder
        nouveau = self.d.preparer(avant[0])
        debut, vue, fin = vus[0]
        self.assertEqual(vue, avant)
        self.assertEqual(debut, fin)   # aucune lecture du disque pendant qu'il change
        apres = []
        fil = threading.Thread(target=lambda: apres.extend(self.d.liste()))
        fil.start()
        fil.join(10)
        self.assertEqual(apres, [nouveau])


class Controle(SurUneBox):
    def test_exfat(self):
        for code, verdict in ((0, 'propre'), (1, 'repare')):
            with self.subTest(code=code):
                self.box.codes = {'fsck.exfat': code}
                disque = self.brancher() if not self.box.blocs else self.seul()
                self.assertEqual(self.d.reparer(disque), verdict)
                self.assertEqual(self.box.appels[-1], (['fsck.exfat', '-p', self.appareil('sda1')], 3600))
        for code, message in ((4, disques.ABIME), (8, disques.CONTROLE_IMPOSSIBLE),
                              (disques.CODE_DELAI, disques.CONTROLE_IMPOSSIBLE)):
            with self.subTest(code=code):
                self.box.codes = {'fsck.exfat': code}
                with self.assertRaises(ErreurDisque) as erreur:
                    self.d.reparer(self.seul())
                self.assertEqual((erreur.exception.message, erreur.exception.detail),
                                 (message, f'fsck.exfat : code {code}'))

    def test_fat_reparee_puis_relue(self):
        disque = self.brancher(BLKID_CARTE)
        self.box.codes = {'fsck.vfat': [1, 0]}
        self.assertEqual(self.d.reparer(disque), 'repare')
        self.assertEqual(self.commandes(), [['fsck.vfat', '-a', self.appareil('sda1')],
                                            ['fsck.vfat', '-n', self.appareil('sda1')]])
        self.box.codes = {'fsck.vfat': [1, 1]}
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual((erreur.exception.message, erreur.exception.detail),
                         (disques.ABIME, 'fsck.vfat : code 1, relecture 1'))
        self.box.codes = {'fsck.vfat': [0]}
        debut = len(self.box.appels)
        self.assertEqual(self.d.reparer(disque), 'propre')
        self.assertEqual(self.commandes(debut), [['fsck.vfat', '-a', self.appareil('sda1')]])

    def test_ntfs_en_lecture_seulement(self):
        disque = self.brancher(BLKID_NTFS, protege=True)
        self.assertEqual(self.d.reparer(disque), 'propre')
        self.assertEqual(self.commandes(), [['ntfsfix', '-n', self.appareil('sda1')]])
        self.box.codes = {'ntfsfix': 1}
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual(erreur.exception.message, disques.A_VERIFIER)

    def test_jamais_sur_un_disque_ouvert(self):
        disque = self.brancher()
        self.d.monter(disque)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual(erreur.exception.message, disques.OCCUPE)
        self.assertNotIn('fsck.exfat', self.box.programmes())

    def test_jamais_sans_savoir_s_il_est_ouvert(self):
        disque = self.brancher()
        point = str(self.box.points / CLE)
        self.box.ajouter_montage('8:33', point, self.appareil('sdc1'))   # reste d'un disque arraché
        # Pendant ce umount, mountinfo devient illisible : la HAKO l'efface au lieu de le réécrire.
        self.box.pendant['umount'] = lambda _: setattr(self.box, 'ecrire_montages',
                                                       lambda: self.box.mountinfo.unlink(missing_ok=True))
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual((erreur.exception.message, erreur.exception.detail),
                         (disques.CONTROLE_IMPOSSIBLE, 'contrôle : montages illisibles'))
        self.assertNotIn('fsck.exfat', self.box.programmes())

    def test_debranche_pendant_le_controle(self):
        def arracher(_):
            if 'sda' in self.box.blocs:
                self.box.debrancher('sda')

        for programme, sortie, codes in (('fsck.vfat', BLKID_CARTE, [1, 1]), ('fsck.exfat', None, [8]),
                                         ('ntfsfix', BLKID_NTFS, [1])):
            with self.subTest(programme=programme):
                disque = self.brancher(sortie)
                self.box.codes = {programme: codes}
                self.box.pendant = {programme: arracher}
                with self.assertRaises(ErreurDisque) as erreur:
                    self.d.reparer(disque)
                self.assertEqual((erreur.exception.message, erreur.exception.detail),
                                 (disques.DEBRANCHE, 'contrôle : disque parti pendant le contrôle'))
        # Débranché puis rebranché sous le même nom pendant le contrôle : le code ne dit rien de lui.
        disque = self.brancher()
        self.box.codes = {'fsck.exfat': [4]}
        self.box.pendant = {'fsck.exfat': lambda _: (self.box.debrancher('sda'), self.box.ajouter(
            'sda', TO, [(TO - 2 * MIO, BLKID_EXFAT)]))}
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual(erreur.exception.message, disques.DEBRANCHE)

    def test_reste_d_un_debranchement_en_pleine_copie(self):
        disque = self.brancher()
        point = str(self.box.points / CLE)
        self.box.ajouter_montage('8:33', point, self.appareil('sdc1'))
        self.assertEqual(self.d.reparer(disque), 'propre')
        self.assertEqual(self.commandes(), [['umount', '--lazy', point],
                                            ['fsck.exfat', '-p', self.appareil('sda1')]])

    def test_refus(self):
        disque = self.brancher(BLKID_CARTE, protege=True)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual(erreur.exception.message, disques.PROTEGE)
        self.box.debrancher('sda')
        disque = self.brancher(BLKID_APFS)
        with self.assertRaises(ErreurDisque) as erreur:
            self.d.reparer(disque)
        self.assertEqual(erreur.exception.message, disques.ILLISIBLE)
        self.assertEqual(self.commandes(), [])


class Discretion(SurUneBox):
    def test_ni_etiquette_ni_numero_de_serie_au_journal(self):
        serie = 'LEA-SERIE-42'
        disque = self.brancher(sortie_blkid('exfat', 'Photos\\ de\\ Lea', 'AAAA-0001'), serie=serie)
        details = []
        sortie = io.StringIO()
        with contextlib.redirect_stdout(sortie), contextlib.redirect_stderr(sortie):
            for programme, action in (('mount', lambda: self.d.monter(disque)),
                                      ('fsck.exfat', lambda: self.d.reparer(disque)),
                                      ('wipefs', lambda: self.d.preparer(disque)),
                                      ('umount', lambda: (self.d.monter(disque), self.d.ejecter(disque)))):
                self.box.codes = {programme: 32}
                try:
                    action()
                except ErreurDisque as erreur:
                    details.append(erreur.detail)
        self.assertEqual(len(details), 4)
        self.assertEqual(sortie.getvalue(), '')
        for detail in details:
            with self.subTest(detail=detail):
                self.assertNotIn(serie, detail)
                self.assertNotIn('Lea', detail)
                self.assertNotIn('AAAA', detail)
                self.assertNotIn(str(self.box.points), detail)

    def test_textes_pour_la_famille(self):
        interdits = re.compile(r'monter|démonter|éjecter|formater|partition|système de fichiers|exfat|ntfs|'
                               r'fat32|ext4|serveur|\bapi\b|synchronis|jeton|erreur|échec|invalide|'
                               r'périphérique|volume|\bbox\b|administrateur|sauvegarde|mount|fsck|blkid',
                               re.IGNORECASE)
        for nom in MESSAGES:
            texte = getattr(disques, nom)
            with self.subTest(nom=nom):
                self.assertIsNone(interdits.search(texte), texte)
                self.assertNotIn('!', texte)
                self.assertNotIn("'", texte)               # apostrophe typographique ’
                self.assertIsNone(re.search(r' [:;?]', texte), texte)   # espace insécable avant « : »
                self.assertTrue(texte.endswith('.'), texte)
                self.assertLessEqual(max(len(p.split()) for p in re.split(r'(?<=\.) ', texte)), 25)


if __name__ == '__main__':
    unittest.main()
