"""Module « sante » de « Gérer ma HAKO » : santé du disque (smartctl), chaleur, alimentation, ventilateur.

Sorties de smartctl : RÉELLES, relevées par un autre projet et publiées dans ses essais
(prometheus-community/smartctl_exporter, testdata/KXG60ZNV512G_TOSHIBA_2.json et
INTEL_SSDPE2KX080T8_1.json, dernier commit du fichier a1c3448, smartctl 7.3, numéros de série
retirés par ce projet) ; seules les clés que lit sante.py sont reprises ici, valeurs inchangées.
Les variantes (usure, erreurs, alertes) sont cette sortie réelle MODIFIÉE à la main : non relevées.
Sorties de vcgencmd (« temp=52.1'C », « throttled=0x50005 ») : reconstituées d'après la documentation
de Raspberry Pi (graphics-utilities.adoc), non relevées. Dossier /sys du ventilateur : reconstitué
d'après drivers/hwmon/pwm-fan.c et Documentation/hwmon/pwm-fan.rst, non relevé sur un Pi 5.
"""

import json
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from commun import DockerEssai, HorlogeMur

import sante
from contexte import ESPACE, Chemins, Contexte
from reglages import Historique, Reglages
from travaux import Travaux

TOSHIBA = {
    'json_format_version': [1, 0],
    'smartctl': {'version': [7, 3], 'exit_status': 0},
    'device': {'name': '/dev/nvme0', 'type': 'nvme', 'protocol': 'NVMe'},
    'model_name': 'KXG60ZNV512G TOSHIBA',
    'smart_status': {'nvme': {'value': 0}, 'passed': True},
    'nvme_smart_health_information_log': {
        'available_spare': 100,
        'available_spare_threshold': 10,
        'controller_busy_time': 463,
        'critical_comp_time': 0,
        'critical_warning': 0,
        'data_units_read': 15794760,
        'data_units_written': 3861802,
        'host_reads': 97929810,
        'host_writes': 99025670,
        'media_errors': 0,
        'num_err_log_entries': 0,
        'percentage_used': 1,
        'power_cycles': 30,
        'power_on_hours': 12173,
        'temperature': 37,
        'temperature_sensors': [37],
        'unsafe_shutdowns': 15,
        'warning_temp_time': 0,
    },
    'temperature': {'current': 37},
    'power_on_time': {'hours': 12173},
}
INTEL_SANTE = {
    'available_spare': 100,
    'available_spare_threshold': 10,
    'controller_busy_time': 165,
    'critical_comp_time': 0,
    'critical_warning': 0,
    'data_units_read': 20126802,
    'data_units_written': 184919244,
    'host_reads': 134106494,
    'host_writes': 4922206599,
    'media_errors': 0,
    'num_err_log_entries': 0,
    'percentage_used': 0,
    'power_cycles': 22,
    'power_on_hours': 12164,
    'temperature': 29,
    'unsafe_shutdowns': 8,
    'warning_temp_time': 0,
}
# Reconstituée (non relevée) : smartctl qui n'a pas pu ouvrir le disque (bit 1 du code de sortie).
SANS_DISQUE = {
    'json_format_version': [1, 0],
    'smartctl': {
        'version': [7, 4],
        'exit_status': 2,
        'messages': [
            {'string': 'Smartctl open device: /dev/nvme0 failed: Permission denied', 'severity': 'error'}
        ],
    },
}
TEMPERATURE = "temp=52.1'C\n"
CHAUD = "temp=72.0'C\n"
FRAIS = 'throttled=0x0\n'
SOUS_TENSION = 'throttled=0x50005\n'  # sous-tension et ralentie maintenant, et depuis le démarrage
SOUS_TENSION_AVANT = 'throttled=0x50000\n'  # seulement depuis le démarrage


def variante(**sante_):
    """La sortie réelle du disque Toshiba, avec des valeurs changées à la main (non relevée)."""
    donnees = json.loads(json.dumps(TOSHIBA))
    code = sante_.pop('exit_status', None)
    if code is not None:
        donnees['smartctl']['exit_status'] = code
    donnees['nvme_smart_health_information_log'].update(sante_)
    return json.dumps(donnees)


class Executeur:
    """executer(arguments, delai) : réponses préparées par commande, appels notés."""

    def __init__(self, sorties=None):
        self.sorties = dict(sorties or {})
        self.appels = []

    def __call__(self, arguments, delai):
        self.appels.append((tuple(arguments), delai))
        code, sortie = self.sorties.get(tuple(arguments), (127, ''))
        return subprocess.CompletedProcess(list(arguments), code, sortie, '')

    def combien(self, arguments):
        return sum(1 for appel in self.appels if appel[0] == tuple(arguments))


def fabriquer_contexte(dossier, horloge, lignes):
    chemins = Chemins.depuis(dossier / 'box', dossier / 'etat', dossier / 'disques')
    chemins.gestion.mkdir(parents=True)
    return Contexte(
        base=None,
        docker=DockerEssai(),
        nextcloud=None,
        reglages=Reglages(chemins.gestion / 'reglages.json'),
        historique=Historique(chemins.gestion / 'journal.json', horloge),
        travaux=Travaux(
            chemins.gestion / 'travaux.json', horloge, lignes.append, demarrer_fil=lambda cible: cible()
        ),
        disques=None,
        chemins=chemins,
        horloge=horloge,
        journal=lignes.append,
    )


def ecrire_ventilateur(sysfs, tours, commande):
    """/sys/class/hwmon : un capteur du processeur et le ventilateur (pwmfan), reconstitués."""
    for nom, fichiers in (
        ('hwmon0', {'name': 'cpu_thermal\n', 'temp1_input': '52100\n'}),
        (
            'hwmon2',
            {
                'name': 'pwmfan\n',
                'pwm1': f'{commande}\n',
                **({} if tours is None else {'fan1_input': f'{tours}\n'}),
            },
        ),
    ):
        dossier = Path(sysfs) / 'class' / 'hwmon' / nom
        dossier.mkdir(parents=True, exist_ok=True)
        for fichier, contenu in fichiers.items():
            (dossier / fichier).write_text(contenu)


class LectureDeSmartctl(unittest.TestCase):
    def test_sortie_reelle_en_bonne_sante(self):
        mesures = sante.lire_smartctl(json.dumps(TOSHIBA))
        self.assertEqual(
            mesures,
            {
                'usure': 1,
                'reserve': 100,
                'seuil_reserve': 10,
                'erreurs_media': 0,
                'alerte': 0,
                'temperature': 37,
                'heures': 12173,
                'code_sortie': 0,
                'verdict': 'bon',
            },
        )

    def test_seconde_sortie_reelle(self):
        donnees = dict(
            TOSHIBA,
            nvme_smart_health_information_log=INTEL_SANTE,
            temperature={'current': 29},
            power_on_time={'hours': 12164},
        )
        mesures = sante.lire_smartctl(json.dumps(donnees))
        self.assertEqual(
            (mesures['usure'], mesures['temperature'], mesures['heures'], mesures['verdict']),
            (0, 29, 12164, 'bon'),
        )

    def test_usure_avancee_ou_reserve_basse(self):
        self.assertEqual(sante.lire_smartctl(variante(percentage_used=85))['verdict'], 's_use')
        self.assertEqual(sante.lire_smartctl(variante(percentage_used=79))['verdict'], 'bon')
        self.assertEqual(sante.lire_smartctl(variante(available_spare=20))['verdict'], 's_use')
        self.assertEqual(sante.lire_smartctl(variante(available_spare=21))['verdict'], 'bon')
        # Seuil nul (disque qui n'en annonce pas) : la réserve seule ne dit rien.
        self.assertEqual(
            sante.lire_smartctl(variante(available_spare=5, available_spare_threshold=0))['verdict'], 'bon'
        )

    def test_erreurs_et_alertes(self):
        self.assertEqual(sante.lire_smartctl(variante(media_errors=3))['verdict'], 'erreurs')
        self.assertEqual(sante.lire_smartctl(variante(critical_warning=0x04))['verdict'], 'erreurs')
        self.assertEqual(sante.lire_smartctl(variante(critical_warning=0x02))['verdict'], 'chaud')
        self.assertEqual(sante.lire_smartctl(variante(critical_warning=0x06))['verdict'], 'erreurs')

    def test_journal_des_erreurs_de_commande_n_est_pas_une_panne(self):
        mesures = sante.lire_smartctl(variante(num_err_log_entries=12, exit_status=64))
        self.assertEqual((mesures['verdict'], mesures['code_sortie']), ('bon', 64))

    def test_disque_en_panne_sans_alerte_lisible(self):
        donnees = json.loads(variante(exit_status=8))
        del donnees['nvme_smart_health_information_log']['critical_warning']
        self.assertEqual(sante.lire_smartctl(json.dumps(donnees))['verdict'], 'erreurs')

    def test_compteurs_en_texte(self):
        mesures = sante.lire_smartctl(variante(media_errors='0', power_on_hours='12173'))
        self.assertEqual((mesures['erreurs_media'], mesures['heures']), (0, 12173))

    def test_sans_journal_de_sante(self):
        self.assertIsNone(sante.lire_smartctl(json.dumps(SANS_DISQUE)))
        self.assertIsNone(sante.lire_smartctl(''))
        self.assertIsNone(sante.lire_smartctl('pas du JSON'))
        self.assertIsNone(sante.lire_smartctl('[1, 2]'))

    def test_lecture_gardee_abimee(self):
        self.assertIsNone(sante.disque_propre({'verdict': 'bon'}))
        self.assertIsNone(sante.disque_propre({'verdict': 'inconnu', 'date': '2026-12-28T14:00:05+01:00'}))
        self.assertIsNone(sante.disque_propre({'verdict': 'bon', 'date': '2026-12-28T14:00:05'}))
        propre = sante.disque_propre({'verdict': 'bon', 'date': '2026-12-28T14:00:05+01:00', 'usure': 'Léa'})
        self.assertIsNone(propre['usure'])


class ChaleurEtVentilateur(unittest.TestCase):
    def test_etat_du_ventilateur(self):
        self.assertIsNone(sante.etat_ventilateur(None, 50, 0))
        self.assertEqual(sante.etat_ventilateur({'tours': 2400, 'commande': 75}, 55, 0), 'tourne')
        self.assertEqual(sante.etat_ventilateur({'tours': 0, 'commande': 0}, 45, 0), 'repos')
        self.assertEqual(sante.etat_ventilateur({'tours': None, 'commande': 75}, 55, 0), 'commande')
        self.assertEqual(sante.etat_ventilateur({'tours': 0, 'commande': 75}, 55, 1), 'demarre')
        self.assertEqual(sante.etat_ventilateur({'tours': 0, 'commande': 75}, 55, 2), 'panne')
        self.assertEqual(sante.etat_ventilateur({'tours': 0, 'commande': 75}, 71, 0), 'panne')

    def test_phrases_de_la_chaleur(self):
        self.assertEqual(
            sante.etat_chaleur(
                52.1,
                {
                    'chaleur': False,
                    'chaleur_depuis_demarrage': False,
                    'alimentation': False,
                    'alimentation_depuis_demarrage': False,
                },
                'repos',
            ),
            ('ok', f'Température{ESPACE}: normale.'),
        )
        self.assertEqual(
            sante.etat_chaleur(72, None, 'tourne'),
            ('attention', f'Chaude{ESPACE}: vérifiez que rien ne couvre la HAKO.'),
        )
        self.assertEqual(sante.etat_chaleur(81, None, 'tourne')[0], 'probleme')
        self.assertEqual(
            sante.etat_chaleur(52, {'alimentation': True}, None), ('probleme', sante.ALIMENTATION)
        )
        self.assertEqual(
            sante.etat_chaleur(52, {'alimentation_depuis_demarrage': True}, None),
            ('attention', sante.ALIMENTATION_DEPUIS),
        )
        self.assertEqual(sante.etat_chaleur(None, None, None)[0], 'attente')

    def test_ventilateur_lu_dans_sys(self):
        with tempfile.TemporaryDirectory() as dossier:
            self.assertIsNone(sante.lire_ventilateur(dossier))
            ecrire_ventilateur(dossier, 2400, 75)
            self.assertEqual(sante.lire_ventilateur(dossier), {'tours': 2400, 'commande': 75})
            ecrire_ventilateur(dossier, None, 0)
            (Path(dossier) / 'class' / 'hwmon' / 'hwmon2' / 'fan1_input').unlink()
            self.assertEqual(sante.lire_ventilateur(dossier), {'tours': None, 'commande': 0})


class LeModule(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        racine = Path(self.dossier.name)
        self.sysfs = racine / 'sys'
        self.horloge = HorlogeMur()
        self.lignes = []
        self.ctx = fabriquer_contexte(racine, self.horloge, self.lignes)
        self.executer = Executeur(
            {
                sante.COMMANDE_DISQUE: (0, json.dumps(TOSHIBA)),
                sante.COMMANDE_TEMPERATURE: (0, TEMPERATURE),
                sante.COMMANDE_RALENTISSEMENT: (0, FRAIS),
            }
        )
        self.fils = []
        self.module = self.nouveau()

    def nouveau(self):
        return sante.Sante(executer=self.executer, sysfs=self.sysfs, demarrer_fil=self.fils.append)

    def tearDown(self):
        self.dossier.cleanup()

    def veiller(self, module=None):
        (module or self.module).veille(self.ctx, self.horloge())
        while self.fils:
            self.fils.pop(0)()

    def historique(self):
        return [ligne['mot'] for ligne in self.ctx._historique.dernieres(100)]

    def test_disque_lu_au_plus_une_fois_par_heure(self):
        self.veiller()
        self.veiller()
        self.assertEqual(self.executer.combien(sante.COMMANDE_DISQUE), 1)
        self.assertEqual(self.executer.appels[0][1], sante.DELAI_DISQUE)
        self.horloge.avancer(3599)
        self.veiller()
        self.assertEqual(self.executer.combien(sante.COMMANDE_DISQUE), 1)
        self.horloge.avancer(1)
        self.veiller()
        self.assertEqual(self.executer.combien(sante.COMMANDE_DISQUE), 2)
        # Bonne santé dès la première lecture : rien dans l'historique, une ligne au journal.
        self.assertEqual(self.historique(), [])
        self.assertEqual(self.lignes, ['santé du disque : en bonne santé'])

    def test_lecture_gardee_dans_les_reglages_et_reprise_au_demarrage(self):
        self.veiller()
        garde = self.ctx.reglages.lire(sante.CLE_DISQUE)
        self.assertEqual(
            (garde['verdict'], garde['usure'], garde['date']), ('bon', 1, '2026-12-28T14:00:05+01:00')
        )
        # Service relancé une demi-heure plus tard : rien à relire avant l'heure.
        self.horloge.avancer(1800)
        autre = self.nouveau()
        self.veiller(autre)
        self.assertEqual(self.executer.combien(sante.COMMANDE_DISQUE), 1)
        self.assertEqual(autre.disque(self.ctx)['verdict'], 'bon')

    def test_un_disque_qui_a_des_erreurs_donne_une_carte_a_faire(self):
        self.veiller()
        self.assertEqual(self.module.a_faire(self.ctx), [])
        self.executer.sorties[sante.COMMANDE_DISQUE] = (0, variante(media_errors=3))
        self.horloge.avancer(3600)
        self.veiller()
        cartes = self.module.a_faire(self.ctx)
        self.assertEqual(
            [(c['id'], c['niveau'], c['lien']) for c in cartes],
            [('sante-disque', 'probleme', '/gerer/#hako')],
        )
        self.assertIn('copie de secours tout de suite', cartes[0]['texte'])
        self.assertEqual(self.historique(), ['disque de la HAKO : erreurs signalées'])
        self.assertEqual(self.ctx._historique.dernieres(1)[0]['nombres'], {'erreurs': 3})
        carte = self.module.cartes(self.ctx)[0]
        self.assertEqual(
            carte['etat'],
            {
                'niveau': 'probleme',
                'phrase': f'Disque{ESPACE}: il a des erreurs. Faites une copie de secours tout de suite.',
            },
        )

    def test_un_disque_qui_s_use(self):
        self.executer.sorties[sante.COMMANDE_DISQUE] = (0, variante(percentage_used=86))
        self.veiller()
        carte = self.module.a_faire(self.ctx)[0]
        self.assertEqual((carte['niveau'], carte['titre']), ('attention', 'Le disque de la HAKO s’use.'))
        self.assertIn(f'86{ESPACE}% de sa durée de vie est passée.', carte['texte'])
        self.assertEqual(self.ctx._historique.dernieres(1)[0]['nombres'], {'usure': 86})

    def test_lecture_impossible_notee_une_seule_fois(self):
        self.executer.sorties[sante.COMMANDE_DISQUE] = (2, json.dumps(SANS_DISQUE))
        self.veiller()
        self.horloge.avancer(3600)
        self.veiller()
        self.assertEqual(self.executer.combien(sante.COMMANDE_DISQUE), 2)
        self.assertEqual(self.lignes, ['santé du disque : lecture impossible (code 2)'])
        self.assertIsNone(self.module.disque(self.ctx))
        carte = self.module.cartes(self.ctx)[0]
        self.assertEqual(carte['etat']['niveau'], 'attente')
        self.assertIn('lectures ratées de suite depuis : 2', '\n'.join(self.module.pour_rapport(self.ctx)))

    def test_smartctl_absent(self):
        self.executer.sorties.pop(sante.COMMANDE_DISQUE)
        self.veiller()
        self.assertEqual(self.lignes, ['santé du disque : lecture impossible (code 127)'])

    def test_ventilateur_commande_qui_ne_tourne_pas(self):
        ecrire_ventilateur(self.sysfs, 0, 75)
        self.veiller()
        self.assertEqual([c['id'] for c in self.module.a_faire(self.ctx)], [])
        self.horloge.avancer(60)
        self.veiller()
        self.assertEqual([c['id'] for c in self.module.a_faire(self.ctx)], ['sante-ventilateur'])
        self.assertIn('ventilateur à l’arrêt alors qu’il devrait tourner', self.historique())
        chaleur = self.module.cartes(self.ctx)[1]
        self.assertEqual(chaleur['etat'], {'niveau': 'probleme', 'phrase': sante.VENTILATEUR_ARRETE})
        ecrire_ventilateur(self.sysfs, 2400, 75)
        self.horloge.avancer(60)
        self.veiller()
        self.assertEqual(self.module.a_faire(self.ctx), [])
        self.assertEqual(self.lignes[-1], 'ventilateur : il tourne de nouveau')

    def test_ventilateur_a_l_arret_quand_la_hako_est_fraiche(self):
        ecrire_ventilateur(self.sysfs, 0, 0)
        for _ in range(3):
            self.veiller()
            self.horloge.avancer(60)
        self.assertEqual(self.module.a_faire(self.ctx), [])
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in self.module.cartes(self.ctx)[1]['lignes']}
        self.assertEqual(lignes['Ventilateur'], 'à l’arrêt, la HAKO est fraîche')

    def test_carte_chaleur_et_relecture_toutes_les_20_secondes(self):
        ecrire_ventilateur(self.sysfs, 2400, 75)
        carte = self.module.cartes(self.ctx)[1]
        self.assertEqual(carte['etat'], {'niveau': 'ok', 'phrase': f'Température{ESPACE}: normale.'})
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in carte['lignes']}
        self.assertEqual(
            lignes,
            {
                'Température': f'52{ESPACE}°C',
                'Ventilateur': f'il tourne (2{ESPACE}400 tours par minute)',
                'Alimentation': 'bonne',
            },
        )
        self.module.cartes(self.ctx)
        self.assertEqual(self.executer.combien(sante.COMMANDE_TEMPERATURE), 1)
        self.assertEqual(self.executer.appels[0][1], sante.DELAI_VCGENCMD)
        self.horloge.avancer(20)
        self.executer.sorties[sante.COMMANDE_TEMPERATURE] = (0, CHAUD)
        self.assertEqual(self.module.cartes(self.ctx)[1]['etat']['niveau'], 'attention')
        self.assertEqual(self.executer.combien(sante.COMMANDE_TEMPERATURE), 2)

    def test_rapport_sans_temps_ne_relance_pas_vcgencmd(self):
        # Le rapport prend vcgencmd sur son budget : sans temps (None), la dernière lecture gardée,
        # même vieille de plus de 20 s ; avec un délai, c'est celui-là qui est donné à la commande.
        self.assertIn('Température : pas de mesure', self.module.pour_rapport(self.ctx, None))
        self.assertEqual(self.executer.combien(sante.COMMANDE_TEMPERATURE), 0)
        self.module.pour_rapport(self.ctx, 0.5)
        self.assertEqual([appel[1] for appel in self.executer.appels], [0.5, 0.5])
        self.horloge.avancer(60)
        self.assertIn('Température : 52.1 °C', self.module.pour_rapport(self.ctx, None))
        self.assertEqual(self.executer.combien(sante.COMMANDE_TEMPERATURE), 1)

    def test_alimentation_trop_faible(self):
        self.executer.sorties[sante.COMMANDE_RALENTISSEMENT] = (0, SOUS_TENSION)
        carte = self.module.cartes(self.ctx)[1]
        self.assertEqual(carte['etat'], {'niveau': 'probleme', 'phrase': sante.ALIMENTATION})
        self.horloge.avancer(20)
        self.executer.sorties[sante.COMMANDE_RALENTISSEMENT] = (0, SOUS_TENSION_AVANT)
        carte = self.module.cartes(self.ctx)[1]
        self.assertEqual(carte['etat'], {'niveau': 'attention', 'phrase': sante.ALIMENTATION_DEPUIS})

    def test_sans_vcgencmd_ni_ventilateur(self):
        self.executer.sorties.clear()
        carte = self.module.cartes(self.ctx)[1]
        self.assertEqual((carte['etat']['niveau'], carte['lignes']), ('attente', []))

    def test_cartes_et_rapport_sans_rien_de_personnel(self):
        self.veiller()
        cartes = self.module.cartes(self.ctx)
        self.assertEqual([c['id'] for c in cartes], ['sante-disque', 'sante-chaleur'])
        json.dumps(cartes)
        lignes = {ligne['libelle']: ligne['valeur'] for ligne in cartes[0]['lignes']}
        self.assertEqual(lignes['Usure'], f'1{ESPACE}%')
        self.assertEqual(lignes['Erreurs'], 'aucune')
        self.assertEqual(lignes['Heures de marche'], f'12{ESPACE}173 heures')
        self.assertEqual(lignes['Dernière lecture'], f'aujourd’hui à 14{ESPACE}h{ESPACE}00')
        rapport = '\n'.join(self.module.pour_rapport(self.ctx))
        self.assertIn('Santé du disque : en bonne santé (lu le 2026-12-28T14:00:05+01:00)', rapport)
        self.assertIn('usure (%) 1, réserve (%) 100', rapport)
        self.assertIn('Température : 52.1 °C', rapport)
        self.assertIn('Ventilateur : aucun dans /sys/class/hwmon.', rapport)
        self.assertNotIn('TOSHIBA', rapport)


class Dates(unittest.TestCase):
    def test_quand(self):
        maintenant = HorlogeMur()()
        self.assertEqual(
            sante.quand('2026-12-28T09:07:00+01:00', maintenant), f'aujourd’hui à 9{ESPACE}h{ESPACE}07'
        )
        self.assertEqual(
            sante.quand(maintenant - timedelta(days=1, hours=11), maintenant), f'hier à 3{ESPACE}h{ESPACE}00'
        )
        self.assertEqual(
            sante.quand('2026-12-01T03:04:00+01:00', maintenant), f'le 1er décembre à 3{ESPACE}h{ESPACE}04'
        )
        self.assertEqual(
            sante.quand('2025-12-26T03:04:00+01:00', maintenant),
            f'le 26 décembre 2025 à 3{ESPACE}h{ESPACE}04',
        )
        self.assertIsNone(sante.quand('hier', maintenant))
        self.assertIsNone(sante.quand('2026-12-28T09:07:00', maintenant))


if __name__ == '__main__':
    unittest.main()
