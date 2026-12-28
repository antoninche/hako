"""« Ma HAKO » : santé du disque de la HAKO (S5), chaleur, alimentation et ventilateur (S6).

Module de « Gérer ma HAKO » (modules/__init__.py ; conception, § 7.3), rubrique « hako ». Deux cartes,
« sante-disque » et « sante-chaleur », sans action ; des cartes « À faire » quand le disque va mal
ou que le ventilateur ne tourne pas alors qu'il le devrait.

Ce qu'il lit :
  - « smartctl --json -a /dev/nvme0 » (smartmontools) : usure (percentage_used), réserve
    (available_spare, available_spare_threshold), erreurs du support (media_errors), alertes
    (critical_warning), température, heures de marche. Au plus une fois par heure, par la veille,
    dans un petit fil à part : un disque malade peut faire attendre smartctl, et la veille doit
    rendre la main vite. Jamais par a_faire ni par cartes ;
  - « vcgencmd measure_temp » et « vcgencmd get_throttled » (raspi-utils), lus par les fonctions de
    /opt/box/etat/etat.py (lire_temperature, lire_ralentissement), sans les changer ; relus au plus
    toutes les 20 s, quand la page demande les cartes ;
  - le ventilateur : /sys/class/hwmon/hwmon*/ dont « name » vaut « pwmfan » (pilote pwm-fan),
    fan1_input (tours par minute, absent sans compte-tours) et pwm1 (commande, de 0 à 255) ; chaque
    minute par la veille, et à chaque lecture des cartes.
Ce qu'il écrit : la dernière lecture réussie du disque dans les réglages (« sante.disque » : verdict,
nombres et date), pour que la carte « À faire » soit là dès le démarrage du service ; une ligne
d'historique quand le verdict du disque change, ou quand le ventilateur s'arrête alors qu'il devrait
tourner ; au journal, des mots fixes et des nombres.

Verdicts du disque (verdict()) :
  - erreurs : media_errors > 0, ou un bit de critical_warning autre que la température (réserve
    sous son seuil, fiabilité dégradée, disque passé en lecture seule, sauvegarde de la mémoire
    ratée), ou « disque en panne » (bit 3 du code de smartctl) sans critical_warning lisible ;
  - chaud : seul le bit de température de critical_warning ;
  - s_use : usure de 80 % ou plus, ou réserve à 10 points ou moins de son seuil (seuil non nul) ;
  - bon : le reste. Pas de journal de santé dans la sortie : pas de mesure (None).
Le journal des erreurs de commande (num_err_log_entries, bit 6 du code de smartctl) n'est pas une
panne : beaucoup de disques NVMe en remplissent sans rien avoir. Les seuils (80 %, 10 points ;
70 et 80 °C comme la page d'accueil, accueil.js ; deux minutes pour le ventilateur) sont des
propositions, à mesurer sur le vrai Pi 5 dans son boîtier.

Chaque commande passe par executer(arguments, delai), sans shell et avec un délai (disques.lancer
par défaut : code 124 si trop long, 127 si la commande manque, sortie d'erreur jetée). Les essais
donnent leur propre executer, leur dossier /sys et leur façon de lancer le fil (classe Sante).

Lu dans le code source ou la documentation, non vérifié sur la box : clés de la sortie JSON de
smartctl pour un disque NVMe (smartmontools 7.4, nvmeprint.cpp ; sortie réelle de smartctl 7.1
publiée par un autre projet) ; version de smartmontools de Debian trixie ; sens des bits du code de
sortie (page de manuel de smartctl) ; nom « pwmfan » du pilote pwm-fan (noyau rpi-6.18.y,
drivers/hwmon/pwm-fan.c) ; bits de get_throttled (documentation de Raspberry Pi). Rien n'a tourné
sur un Pi 5 ni dans la VM (non vérifié) : accès de smartctl à /dev/nvme0 depuis le service durci
(la commande d'administration NVMe demande CAP_SYS_ADMIN), accès de vcgencmd à /dev/vcio, présence
de fan1_input avec le ventilateur du boîtier, et ce que montre /sys sans ventilateur branché.
"""

import json
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from contexte import ESPACE, Refus
from disques import lancer

_BOITE = Path(__file__).resolve().parents[2]     # /opt/box
if str(_BOITE / 'etat') not in sys.path:
    sys.path.append(str(_BOITE / 'etat'))

import etat  # noqa: E402 : après le chemin de /opt/box/etat

NOM = 'sante'
RUBRIQUE = 'hako'
LIEN = '/gerer/#hako'
DISQUE = '/dev/nvme0'
COMMANDE_DISQUE = ('smartctl', '--json', '-a', DISQUE)
COMMANDE_TEMPERATURE = ('vcgencmd', 'measure_temp')
COMMANDE_RALENTISSEMENT = ('vcgencmd', 'get_throttled')
DELAI_DISQUE = 60                    # secondes : un disque malade peut répondre lentement
DELAI_VCGENCMD = 2                   # la page attend : vcgencmd répond d'ordinaire bien plus vite
INTERVALLE_DISQUE = timedelta(hours=1)
FRAICHEUR_CHALEUR = timedelta(seconds=20)
CLE_DISQUE = 'sante.disque'
USURE_ATTENTION = 80                 # % de la durée de vie annoncée par le fabricant
MARGE_RESERVE = 10                   # points au-dessus du seuil de la réserve
CHAUDE, TROP_CHAUDE = 70, 80         # °C, comme la page d'accueil (accueil.js)
VENTILATEUR = 'pwmfan'               # « name » du pilote pwm-fan dans /sys/class/hwmon
MINUTES_VENTILATEUR = 2              # tours de veille de suite : commande > 0, mais 0 tour par minute

# Bits de critical_warning (NVMe), d'après nvmeprint.cpp (smartmontools 7.4).
ALERTE_TEMPERATURE = 0x02
# Bits du code de sortie de smartctl (page de manuel) : 3 = « le disque se dit en panne ».
SORTIE_PANNE = 0x08
VERDICTS = ('bon', 's_use', 'chaud', 'erreurs')
CHIFFRES = re.compile(r'[0-9]{1,40}')

# Pour le journal et l'historique : mots fixes.
MOTS_VERDICT = {'bon': 'en bonne santé', 's_use': 'usure avancée', 'chaud': 'trop chaud',
                'erreurs': 'erreurs signalées'}
HISTORIQUE_VERDICT = {'bon': 'disque de la HAKO de nouveau en bonne santé',
                      's_use': 'disque de la HAKO : il s’use',
                      'chaud': 'disque de la HAKO trop chaud',
                      'erreurs': 'disque de la HAKO : erreurs signalées'}

# Textes pour la famille (docs/chantier/preparation/page-et-ton.md, S5 et S6).
TITRE_DISQUE = 'Santé du disque'
TEXTE_DISQUE = ('Toutes les heures, la HAKO lit ce que son disque dit de sa santé. Elle vous prévient '
                's’il annonce une panne.')
PHRASES_DISQUE = {
    'bon': f'Disque{ESPACE}: en bonne santé.',
    's_use': f'Disque{ESPACE}: il s’use. Prévoyez un nouveau disque dans l’année.',
    'chaud': f'Disque{ESPACE}: trop chaud. Vérifiez que rien ne couvre la HAKO.',
    'erreurs': f'Disque{ESPACE}: il a des erreurs. Faites une copie de secours tout de suite.',
    None: f'Santé du disque{ESPACE}: pas de mesure pour le moment.',
}
NIVEAUX_DISQUE = {'bon': 'ok', 's_use': 'attention', 'chaud': 'attention', 'erreurs': 'probleme',
                  None: 'attente'}
TITRE_CHALEUR = 'Chaleur et ventilateur'
TEXTE_CHALEUR = ('Si elle a trop chaud, la HAKO ralentit d’elle-même. Laissez de l’air autour '
                 'd’elle, loin d’un radiateur.')
ALIMENTATION = (f'Alimentation trop faible{ESPACE}: utilisez le bloc d’alimentation livré avec '
                'la HAKO.')
ALIMENTATION_DEPUIS = (f'Alimentation trop faible depuis le démarrage{ESPACE}: utilisez le bloc '
                       'd’alimentation livré avec la HAKO.')
VENTILATEUR_ARRETE = ('Le ventilateur devrait tourner, mais il est à l’arrêt. Vérifiez que rien ne '
                      'bloque l’air autour de la HAKO, puis écrivez-nous.')
VALEURS_VENTILATEUR = {
    'repos': 'à l’arrêt, la HAKO est fraîche',
    'commande': 'mis en marche par la HAKO',
    'demarre': 'il se met en marche',
    'panne': 'à l’arrêt, alors qu’il devrait tourner',
}
MOIS = ('janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre',
        'octobre', 'novembre', 'décembre')


# --- Textes : nombres, heures, dates ---

def nombre(valeur):
    """1204 → « 1 204 » (espace insécable entre les milliers) ; 2.5 → « 2,5 »."""
    if isinstance(valeur, float) and not valeur.is_integer():
        return f'{valeur:,.1f}'.replace(',', ESPACE).replace('.', ',')
    return f'{int(valeur):,}'.replace(',', ESPACE)


def majuscule(texte):
    return texte[:1].upper() + texte[1:]


def heure(date):
    """datetime → « 14 h 05 »."""
    return f'{date.hour}{ESPACE}h{ESPACE}{date.minute:02d}'


def lire_date(valeur):
    """Date ISO 8601 avec fuseau (ou datetime avec fuseau) → datetime ; None sinon."""
    if isinstance(valeur, str):
        try:
            valeur = datetime.fromisoformat(valeur)
        except ValueError:
            return None
    if not isinstance(valeur, datetime) or valeur.tzinfo is None:
        return None
    return valeur


def quand(date, maintenant):
    """« aujourd’hui à 14 h 05 », « hier à 3 h 04 », « le 26 décembre à 3 h 04 » ; None si illisible."""
    date = lire_date(date)
    if date is None:
        return None
    date = date.astimezone(maintenant.tzinfo)
    jours = (maintenant.date() - date.date()).days
    if jours == 0:
        jour = 'aujourd’hui'
    elif jours == 1:
        jour = 'hier'
    else:
        jour = f'le {"1er" if date.day == 1 else date.day} {MOIS[date.month - 1]}'
        if date.year != maintenant.year:
            jour += f' {date.year}'
    return f'{jour} à {heure(date)}'


# --- Disque : smartctl ---

def _entier(valeur):
    """Entier positif ou nul de smartctl : nombre, ou texte de chiffres (compteurs de 128 bits)."""
    if isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return valeur if valeur >= 0 else None
    if isinstance(valeur, str) and CHIFFRES.fullmatch(valeur):
        return int(valeur)
    return None


def _objet(donnees, cle):
    valeur = donnees.get(cle)
    return valeur if isinstance(valeur, dict) else {}


def verdict(mesures):
    """Mesures du disque → 'bon', 's_use', 'chaud' ou 'erreurs' (voir l'en-tête du fichier)."""
    alerte = mesures.get('alerte')
    if (mesures.get('erreurs_media') or 0) > 0:
        return 'erreurs'
    if alerte is not None and alerte & ~ALERTE_TEMPERATURE:
        return 'erreurs'
    if alerte is None and (mesures.get('code_sortie') or 0) & SORTIE_PANNE:
        return 'erreurs'
    if alerte is not None and alerte & ALERTE_TEMPERATURE:
        return 'chaud'
    usure, reserve, seuil = mesures.get('usure'), mesures.get('reserve'), mesures.get('seuil_reserve')
    if usure is not None and usure >= USURE_ATTENTION:
        return 's_use'
    if reserve is not None and seuil and reserve <= seuil + MARGE_RESERVE:
        return 's_use'
    return 'bon'


def lire_smartctl(texte):
    """Sortie de « smartctl --json -a /dev/nvme0 » → mesures et verdict ; None sans journal de santé.

    Le code de sortie de smartctl n'empêche pas la lecture : il vaut souvent 64 (journal des erreurs
    de commande non vide) sur un disque en bonne santé. Il est gardé (code_sortie) pour le rapport.
    """
    try:
        donnees = json.loads(texte or '')
    except ValueError:
        return None
    if not isinstance(donnees, dict):
        return None
    sante = donnees.get('nvme_smart_health_information_log')
    if not isinstance(sante, dict):
        return None
    temperature = _entier(sante.get('temperature'))
    if temperature is None:
        temperature = _entier(_objet(donnees, 'temperature').get('current'))
    heures = _entier(sante.get('power_on_hours'))
    if heures is None:
        heures = _entier(_objet(donnees, 'power_on_time').get('hours'))
    mesures = {
        'usure': _entier(sante.get('percentage_used')),
        'reserve': _entier(sante.get('available_spare')),
        'seuil_reserve': _entier(sante.get('available_spare_threshold')),
        'erreurs_media': _entier(sante.get('media_errors')),
        'alerte': _entier(sante.get('critical_warning')),
        'temperature': temperature,
        'heures': heures,
        'code_sortie': _entier(_objet(donnees, 'smartctl').get('exit_status')) or 0,
    }
    mesures['verdict'] = verdict(mesures)
    return mesures


def disque_propre(valeur):
    """Lecture gardée dans les réglages, vérifiée (fichier abîmé, ancienne version) ; None sinon."""
    if not isinstance(valeur, dict) or valeur.get('verdict') not in VERDICTS \
            or lire_date(valeur.get('date')) is None:
        return None
    propre = {'verdict': valeur['verdict'], 'date': valeur['date']}
    for cle in ('usure', 'reserve', 'seuil_reserve', 'erreurs_media', 'alerte', 'temperature', 'heures',
                'code_sortie'):
        propre[cle] = _entier(valeur.get(cle)) if not isinstance(valeur.get(cle), str) else None
    return propre


# --- Chaleur, alimentation, ventilateur ---

def _lire_texte(chemin):
    try:
        return Path(chemin).read_text(encoding='ascii', errors='replace').strip()
    except OSError:
        return None


def _lire_entier(chemin):
    texte = _lire_texte(chemin)
    return int(texte) if texte and CHIFFRES.fullmatch(texte) else None


def lire_ventilateur(sysfs):
    """{'tours', 'commande'} du ventilateur (None pour ce qui ne se lit pas), ou None sans ventilateur.

    tours : fan1_input, en tours par minute (absent si le ventilateur n'a pas de compte-tours) ;
    commande : pwm1, de 0 (arrêt) à 255.
    """
    try:
        dossiers = sorted((Path(sysfs) / 'class' / 'hwmon').iterdir())
    except OSError:
        return None
    for dossier in dossiers:
        if _lire_texte(dossier / 'name') == VENTILATEUR:
            return {'tours': _lire_entier(dossier / 'fan1_input'), 'commande': _lire_entier(dossier / 'pwm1')}
    return None


def etat_ventilateur(ventilateur, temperature, bloque):
    """None (pas de ventilateur), 'tourne', 'repos', 'commande', 'demarre' ou 'panne'.

    Un ventilateur arrêté quand la HAKO est fraîche n'est pas en panne (le microprogramme ne le met
    en marche qu'à partir de 50 °C, d'après docs/chantier/preparation/briques-systeme.md) : panne
    seulement s'il est commandé (pwm1 > 0) et ne tourne pas depuis MINUTES_VENTILATEUR tours de
    veille, ou tout de suite si la HAKO dépasse 70 °C. Sans compte-tours : 'commande' ou 'repos'.
    """
    if ventilateur is None:
        return None
    tours, commande = ventilateur.get('tours'), ventilateur.get('commande')
    if tours:
        return 'tourne'
    if not commande:
        return 'repos'
    if tours is None:
        return 'commande'
    if bloque >= MINUTES_VENTILATEUR or (temperature is not None and temperature > CHAUDE):
        return 'panne'
    return 'demarre'


def etat_chaleur(temperature, ralentissement, ventilateur):
    """(niveau, phrase) de la carte « Chaleur et ventilateur ». ventilateur : etat_ventilateur()."""
    ralentissement = ralentissement or {}
    if ralentissement.get('alimentation'):
        return 'probleme', ALIMENTATION
    if ventilateur == 'panne':
        return 'probleme', VENTILATEUR_ARRETE
    if ralentissement.get('chaleur') or (temperature is not None and temperature >= TROP_CHAUDE):
        return 'probleme', f'Trop chaude{ESPACE}: vérifiez que rien ne couvre la HAKO.'
    if temperature is not None and temperature >= CHAUDE:
        return 'attention', f'Chaude{ESPACE}: vérifiez que rien ne couvre la HAKO.'
    if ralentissement.get('alimentation_depuis_demarrage'):
        return 'attention', ALIMENTATION_DEPUIS
    if ralentissement.get('chaleur_depuis_demarrage'):
        return 'attention', (f'La HAKO a eu trop chaud depuis le démarrage{ESPACE}: vérifiez que rien '
                             'ne la couvre.')
    if temperature is None:
        return 'attente', f'Température{ESPACE}: pas de mesure pour le moment.'
    return 'ok', f'Température{ESPACE}: normale.'


def _demarrer_fil(cible):
    threading.Thread(target=cible, name='sante-disque', daemon=True).start()


class Sante:
    """Le module, avec ce qui parle au système donné au constructeur (les essais donnent le leur)."""

    NOM = NOM
    RUBRIQUE = RUBRIQUE

    def __init__(self, executer=None, sysfs=Path('/sys'), demarrer_fil=None):
        self._executer = executer or lancer
        self._sysfs = Path(sysfs)
        self._demarrer_fil = demarrer_fil or _demarrer_fil
        self._verrou = threading.Lock()
        self._disque = None      # dernière lecture réussie (disque_propre)
        self._charge = False     # réglages déjà lus
        self._lecture = False    # un fil lit le disque en ce moment
        self._essai = None       # heure du dernier essai de lecture
        self._echecs = 0         # lectures ratées de suite
        self._chaleur = None     # (heure, mesures) : dernière lecture de vcgencmd
        self._bloque = 0         # tours de veille de suite : commande > 0, 0 tour par minute

    # --- Ce que lit la veille ---

    def _charger(self, ctx):
        with self._verrou:
            if not self._charge:
                self._disque = disque_propre(ctx.reglages.lire(CLE_DISQUE))
                self._charge = True

    def veille(self, ctx, maintenant):
        self._charger(ctx)
        self._surveiller_ventilateur(ctx)
        with self._verrou:
            if self._lecture:
                return
            derniere = self._essai or lire_date(self._disque['date'] if self._disque else None)
            # Une heure de la box corrigée en arrière (date dans le futur) relit tout de suite.
            if derniere is not None and timedelta(0) <= maintenant - derniere < INTERVALLE_DISQUE:
                return
            self._lecture = True
            self._essai = maintenant
        try:
            self._demarrer_fil(lambda: self._lire_disque(ctx, maintenant))
        except BaseException:
            with self._verrou:
                self._lecture = False
            raise

    def _lire_disque(self, ctx, maintenant):
        try:
            resultat = self._executer(COMMANDE_DISQUE, DELAI_DISQUE)
            mesures = lire_smartctl(resultat.stdout)
            if mesures is None:
                with self._verrou:
                    self._echecs += 1
                    premier = self._echecs == 1
                if premier:
                    ctx.journal(f'santé du disque : lecture impossible (code {resultat.returncode})')
                return
            mesures['date'] = maintenant.isoformat(timespec='seconds')
            with self._verrou:
                avant = self._disque['verdict'] if self._disque else None
                self._disque = disque_propre(mesures)
                self._echecs = 0
            ctx.reglages.ecrire(CLE_DISQUE, self._disque)
            apres = mesures['verdict']
            if apres != avant:
                ctx.journal(f'santé du disque : {MOTS_VERDICT[apres]}')
                if avant is not None or apres != 'bon':
                    nombres = {}
                    if apres == 's_use' and mesures['usure'] is not None:
                        nombres['usure'] = mesures['usure']
                    if apres == 'erreurs' and mesures['erreurs_media']:
                        nombres['erreurs'] = mesures['erreurs_media']
                    ctx.historique(HISTORIQUE_VERDICT[apres], **nombres)
        except Exception as erreur:  # noqa: BLE001 : un fil à part, que rien d'autre ne surveille
            ctx.journal(f'santé du disque : erreur ({type(erreur).__name__})')
        finally:
            with self._verrou:
                self._lecture = False

    def _surveiller_ventilateur(self, ctx):
        ventilateur = lire_ventilateur(self._sysfs)
        bloque = bool(ventilateur and ventilateur['tours'] == 0 and ventilateur['commande'])
        with self._verrou:
            avant = self._bloque
            self._bloque = avant + 1 if bloque else 0
            apres = self._bloque
        if apres == MINUTES_VENTILATEUR:
            ctx.journal("ventilateur : à l'arrêt alors qu'il devrait tourner")
            ctx.historique('ventilateur à l’arrêt alors qu’il devrait tourner')
        elif apres == 0 and avant >= MINUTES_VENTILATEUR:
            ctx.journal('ventilateur : il tourne de nouveau')

    # --- Ce que lit la page ---

    def _sortie(self, arguments, delai):
        resultat = self._executer(arguments, delai)
        return resultat.stdout if resultat.returncode == 0 else None

    def chaleur(self, maintenant, delai=DELAI_VCGENCMD):
        """{'temperature', 'ralentissement', 'ventilateur', 'bloque'} ; vcgencmd relu après 20 s au plus.

        delai : secondes laissées à chacune des deux commandes vcgencmd ; None (le rapport n'a plus
        le temps) : la dernière lecture gardée, même ancienne, sans rien relancer.
        """
        with self._verrou:
            garde = self._chaleur
        if garde is not None and (delai is None or timedelta(0) <= maintenant - garde[0] < FRAICHEUR_CHALEUR):
            mesures = dict(garde[1])
        elif delai is None:
            mesures = {'temperature': None, 'ralentissement': None}
        else:
            mesures = {
                'temperature': etat.lire_temperature(self._sortie(COMMANDE_TEMPERATURE, delai)),
                'ralentissement': etat.lire_ralentissement(self._sortie(COMMANDE_RALENTISSEMENT, delai)),
            }
            with self._verrou:
                self._chaleur = (maintenant, dict(mesures))
        mesures['ventilateur'] = lire_ventilateur(self._sysfs)
        with self._verrou:
            mesures['bloque'] = self._bloque
        return mesures

    def disque(self, ctx):
        """Dernière lecture réussie du disque (verdict, nombres, date), ou None."""
        self._charger(ctx)
        with self._verrou:
            return dict(self._disque) if self._disque else None

    def cartes(self, ctx):
        maintenant = ctx.maintenant()
        return [self._carte_disque(ctx, maintenant), self._carte_chaleur(maintenant)]

    def _carte_disque(self, ctx, maintenant):
        disque = self.disque(ctx)
        resultat = disque['verdict'] if disque else None
        lignes = []
        if disque:
            if disque['usure'] is not None:
                lignes.append({'libelle': 'Usure', 'valeur': f'{nombre(disque["usure"])}{ESPACE}%'})
            if disque['erreurs_media'] is not None:
                erreurs = disque['erreurs_media']
                lignes.append({'libelle': 'Erreurs', 'valeur': nombre(erreurs) if erreurs else 'aucune'})
            if disque['temperature'] is not None:
                lignes.append({'libelle': 'Température du disque',
                               'valeur': f'{nombre(disque["temperature"])}{ESPACE}°C'})
            if disque['heures'] is not None:
                lignes.append({'libelle': 'Heures de marche', 'valeur': f'{nombre(disque["heures"])} heures'})
            lue = quand(disque['date'], maintenant)
            if lue:
                lignes.append({'libelle': 'Dernière lecture', 'valeur': lue})
        return {'id': 'sante-disque', 'rubrique': RUBRIQUE, 'ordre': 10, 'titre': TITRE_DISQUE,
                'texte': TEXTE_DISQUE,
                'etat': {'niveau': NIVEAUX_DISQUE[resultat], 'phrase': PHRASES_DISQUE[resultat]},
                'lignes': lignes, 'choix': [], 'actions': [], 'elements': []}

    def _carte_chaleur(self, maintenant):
        mesures = self.chaleur(maintenant)
        temperature, ralentissement = mesures['temperature'], mesures['ralentissement']
        ventilateur = etat_ventilateur(mesures['ventilateur'], temperature, mesures['bloque'])
        niveau, phrase = etat_chaleur(temperature, ralentissement, ventilateur)
        lignes = []
        if temperature is not None:
            lignes.append({'libelle': 'Température', 'valeur': f'{nombre(round(temperature))}{ESPACE}°C'})
        if ventilateur == 'tourne':
            tours = mesures['ventilateur']['tours']
            lignes.append({'libelle': 'Ventilateur',
                           'valeur': f'il tourne ({nombre(tours)} tours par minute)'})
        elif ventilateur is not None:
            lignes.append({'libelle': 'Ventilateur', 'valeur': VALEURS_VENTILATEUR[ventilateur]})
        if ralentissement is not None:
            if ralentissement['alimentation']:
                valeur = 'trop faible en ce moment'
            elif ralentissement['alimentation_depuis_demarrage']:
                valeur = 'trop faible depuis le démarrage'
            else:
                valeur = 'bonne'
            lignes.append({'libelle': 'Alimentation', 'valeur': valeur})
        return {'id': 'sante-chaleur', 'rubrique': RUBRIQUE, 'ordre': 20, 'titre': TITRE_CHALEUR,
                'texte': TEXTE_CHALEUR, 'etat': {'niveau': niveau, 'phrase': phrase},
                'lignes': lignes, 'choix': [], 'actions': [], 'elements': []}

    def agir(self, ctx, carte, action, element, champs):
        # Aucune carte de ce module n'a d'action : le socle n'appelle jamais ceci.
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')

    def a_faire(self, ctx):
        """Sans session et sans rien de lent : la dernière lecture gardée, l'état vu par la veille."""
        disque = self.disque(ctx)
        with self._verrou:
            bloque = self._bloque
        cartes = []
        resultat = disque['verdict'] if disque else None
        if resultat == 's_use':
            usure = disque['usure']
            if usure is not None and usure >= 100:
                debut = 'Il a passé la durée de vie prévue par son fabricant.'
            elif usure is not None and usure >= USURE_ATTENTION:
                debut = f'{nombre(usure)}{ESPACE}% de sa durée de vie est passée.'
            else:
                debut = 'Sa réserve de secours diminue.'
            cartes.append({'id': 'sante-disque', 'niveau': 'attention',
                           'titre': 'Le disque de la HAKO s’use.',
                           'texte': f'{debut} Prévoyez un nouveau disque dans l’année{ESPACE}: faites une '
                                    'copie de secours, et écrivez-nous pour le remplacer.',
                           'lien': LIEN})
        elif resultat == 'chaud':
            cartes.append({'id': 'sante-disque', 'niveau': 'attention',
                           'titre': 'Le disque de la HAKO est trop chaud.',
                           'texte': 'Vérifiez que rien ne couvre la HAKO et que l’air passe autour d’elle.',
                           'lien': LIEN})
        elif resultat == 'erreurs':
            cartes.append({'id': 'sante-disque', 'niveau': 'probleme',
                           'titre': 'Le disque de la HAKO signale des erreurs.',
                           'texte': 'Faites une copie de secours tout de suite, puis écrivez-nous.',
                           'lien': LIEN})
        if bloque >= MINUTES_VENTILATEUR:
            cartes.append({'id': 'sante-ventilateur', 'niveau': 'probleme',
                           'titre': 'Le ventilateur de la HAKO ne tourne pas.', 'texte': VENTILATEUR_ARRETE,
                           'lien': LIEN})
        return cartes

    # --- Pour le rapport de l'assistance (boitier.py) ---

    def pour_rapport(self, ctx, delai=DELAI_VCGENCMD):
        """Lignes de texte : santé du disque, chaleur, ventilateur ; des nombres et des mots fixes.

        delai : comme pour chaleur() (le rapport le prend sur son budget de temps).
        """
        lignes = []
        disque = self.disque(ctx)
        if disque is None:
            lignes.append('Santé du disque : pas de mesure.')
        else:
            lignes.append(f'Santé du disque : {MOTS_VERDICT[disque["verdict"]]} (lu le {disque["date"]})')
            details = (('usure (%)', 'usure'), ('réserve (%)', 'reserve'), ('seuil de la réserve (%)',
                       'seuil_reserve'), ('erreurs du support', 'erreurs_media'),
                       ('alertes (critical_warning)', 'alerte'), ('température (°C)', 'temperature'),
                       ('heures de marche', 'heures'), ('code de smartctl', 'code_sortie'))
            lignes.append('  ' + ', '.join(f'{libelle} {"?" if disque[cle] is None else disque[cle]}'
                                           for libelle, cle in details))
        with self._verrou:
            echecs = self._echecs
        if echecs:
            lignes.append(f'  lectures ratées de suite depuis : {echecs}')
        mesures = self.chaleur(ctx.maintenant(), delai)
        temperature, ralentissement = mesures['temperature'], mesures['ralentissement']
        lignes.append(f'Température : {"pas de mesure" if temperature is None else f"{temperature} °C"}')
        if ralentissement is None:
            lignes.append('Ralentissement et alimentation : pas de mesure.')
        else:
            mots = {True: 'oui', False: 'non'}
            lignes.append(f'Ralentie par la chaleur : {mots[ralentissement["chaleur"]]} (depuis le '
                          f'démarrage : {mots[ralentissement["chaleur_depuis_demarrage"]]})')
            lignes.append(f'Alimentation trop faible : {mots[ralentissement["alimentation"]]} (depuis le '
                          f'démarrage : {mots[ralentissement["alimentation_depuis_demarrage"]]})')
        ventilateur = mesures['ventilateur']
        if ventilateur is None:
            lignes.append('Ventilateur : aucun dans /sys/class/hwmon.')
        else:
            tours = '?' if ventilateur['tours'] is None else ventilateur['tours']
            commande = '?' if ventilateur['commande'] is None else ventilateur['commande']
            lignes.append(f'Ventilateur : {tours} tours par minute, commande {commande} sur 255, '
                          f'minutes à l\'arrêt alors que commandé : {mesures["bloque"]}')
        return lignes


# Le module de la box : une seule instance, celle que range modules/__init__.py.
_SANTE = Sante()


def cartes(ctx):
    return _SANTE.cartes(ctx)


def agir(ctx, carte, action, element, champs):
    return _SANTE.agir(ctx, carte, action, element, champs)


def a_faire(ctx):
    return _SANTE.a_faire(ctx)


def veille(ctx, maintenant):
    _SANTE.veille(ctx, maintenant)


def pour_rapport(ctx, delai=DELAI_VCGENCMD):
    return _SANTE.pour_rapport(ctx, delai)
