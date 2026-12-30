"""« Gérer ma HAKO » : connecter un téléphone par un QR code (A2 ; rubrique « personnes »).

Une carte, « Connecter un téléphone », un élément par personne (comptes actifs d'Immich, comme la carte
des personnes ; « Léa (lea2) » quand deux personnes ont le même prénom), avec deux gestes :
  connecter    un mot de passe d'application de Nextcloud pour le compte de la personne (occ
               user:auth-tokens:add --name « Téléphone connecté par la HAKO le … », sans le mot de
               passe de la personne, que la HAKO ne connaît pas : Nextcloud le dit « aux capacités
               limitées », ce qui ne gêne pas l'application des téléphones ; essayé dans la VM : il
               ouvre Mes fichiers ; Nextcloud y recopie le mot de passe dès que la personne se
               connecte en le tapant, et « Nouveau mot de passe » le met à jour : voir
               personnes._garder_appareils), puis la fiche à l'écran avec son QR code
               « nc://login/user:<identifiant>&password:<mot de passe d'application>&server:
               http://hako-fichiers.local », le texte que Nextcloud 35 met lui-même dans le QR code de
               ses réglages (« Appareils et sessions », dist/settings-vue-settings-personal-security.js,
               qrUrl), que ses applications Android et iOS lisent à l'écran de connexion. La fiche est
               « secret » : la page ne l'imprime pas et la ferme à la fin de la session ; la HAKO ne
               garde pas le mot de passe d'application. Sans qrencode, il est retiré et rien n'est
               montré. Au plus MAX_PAR_PERSONNE mots de passe d'application de la HAKO par personne ;
  deconnecter  confirmé : chaque mot de passe d'application que la HAKO a créé pour la personne (relevé,
               ou nommé comme les siens) est retiré (occ user:auth-tokens:delete <identifiant> <id>),
               puis la liste est relue pour vérifier qu'il est parti : les téléphones connectés ainsi
               n'ouvrent plus Mes fichiers. Les autres appareils (ordinateur, téléphone connecté avec le
               mot de passe) et Mes photos ne changent pas : les textes le disent.
Pour Mes photos, l'application Immich ne lit pas de QR code de connexion : la fiche donne l'adresse et
l'identifiant ; le mot de passe est celui de la fiche de secours.

La HAKO ne retire jamais d'elle-même un mot de passe d'application : elle ne peut pas savoir s'il a servi
(Nextcloud ne réécrit lastActivity qu'une minute au moins après la précédente,
PublicKeyTokenProvider::updateTokenActivity : un téléphone qui ne sert que dans la première minute ne se
distingue pas d'un QR code jamais scanné). Une fois par jour, la veille relève dans un petit fil à part
les mots de passe d'application des personnes qui en ont reçu un (occ user:auth-tokens:list
--output=json : id, name, lastActivity, type, scope, d'après ListCommand.php et
PublicKeyToken::jsonSerialize de Nextcloud 35.0.4), et oublie ceux qui n'existent plus (retirés dans Mes
fichiers, appareil effacé à distance, compte effacé). La carte dit donc « QR codes donnés », jamais
« téléphones connectés ».

Lit : l'API d'Immich par la session (comptes actifs, pour la carte et les gestes), occ (mots de passe
d'application, user:list quand un compte manque), reglages.json.
Écrit : reglages.json (« telephones.jetons » : liste de {compte : identifiant de Nextcloud, jeton : id du
mot de passe d'application ou None, nom, cree : date ISO} ; « telephones.releve » : date du dernier
relevé complet) ; journal.json par ctx.historique (« QR code donné pour un téléphone », « déconnexion de
téléphones »). Le mot de passe d'application ne passe que par la mémoire, la sortie d'occ, l'entrée
standard de qrencode et la réponse à la page ; jamais la ligne de commande, le disque ni le journal.

Non vérifié (rien n'a tourné sur un Pi 5 ni sur un vrai téléphone) : la lecture du QR code par les
applications Nextcloud d'Android et d'iOS avec une adresse en http:// (pas https) et un nom en .local ;
le nom des boutons dans ces applications ; la durée d'occ sur un Pi 5.
"""

import json
import re
import threading
from datetime import datetime, timedelta

import personnes
import photos_invites
from contexte import ESPACE, Echec, Refus

NOM = 'telephones'
RUBRIQUE = 'personnes'
CARTE = 'telephones'
CLE_JETONS = 'telephones.jetons'
CLE_RELEVE = 'telephones.releve'
ADRESSE_FICHIERS = personnes.ADRESSE_FICHIERS
ADRESSE_PHOTOS = personnes.ADRESSE_PHOTOS
PREFIXE = 'Téléphone connecté par la HAKO'
MAX_PAR_PERSONNE = 10                    # mots de passe d'application de la HAKO, par personne
MAX_RELEVES = 200                        # garde-fou : 8 personnes × 10, et des comptes retirés
RELEVE_COMPLET = timedelta(days=1)
ESSAI_RELEVE = timedelta(minutes=30)     # après un relevé raté (Nextcloud en panne)
ATTENTE_VERROU = 20                      # s, pour une demande de la page
ATTENTE_VERROU_RELEVE = 5                # s, pour le fil de relevé, compte par compte
RECENT = timedelta(minutes=10)           # relevé tout neuf : gardé même s'il n'est pas encore lu
JETON = re.compile(r'^app password:\s*\n\s*([A-Za-z0-9]{72})\s*$', re.MULTILINE)
TYPE_EFFACEMENT = 2                      # IToken::WIPE_TOKEN : effacement à distance demandé

TEXTE = ('Le téléphone scanne un QR code dans l’application Nextcloud, et Mes fichiers s’y ouvre sans rien '
         'taper. Montrez le QR code sur un autre écran que ce téléphone (ordinateur, tablette). Il vaut un '
         'mot de passe\u00a0: montrez-le seulement à la personne concernée.')
NOTE_FICHE = ('Ce QR code ouvre Mes fichiers comme un mot de passe\u00a0: ne le montrez qu’à la personne '
              'concernée, et ne le prenez pas en photo. Il disparaît de l’écran quand vous fermez cette '
              'fiche, mais il reste valable jusqu’à «\u00a0Déconnecter ses téléphones\u00a0». Pour un autre '
              'téléphone, demandez-en un nouveau.')
MESSAGE_OCCUPE = 'La HAKO s’occupe déjà des téléphones. Réessayez dans un instant.'
MESSAGE_RATE = 'La HAKO n’a pas pu préparer le QR code. Réessayez dans un moment.'
MESSAGE_DESSIN = 'La HAKO n’a pas pu dessiner le QR code. Rien n’a été changé. Réessayez dans un moment.'
MESSAGE_DESSIN_RESTE = ('La HAKO n’a pas pu dessiner le QR code. Appuyez sur «\u00a0Déconnecter ses '
                        'téléphones\u00a0», puis réessayez dans un moment.')
MESSAGE_INCONNU = 'La HAKO ne connaît pas cette demande. Mettez la page à jour, puis recommencez.'

_VERROU = threading.Lock()   # un geste à la fois ; le relevé le prend compte par compte
_RELEVE = {'fil': False, 'essai': None}


# Textes et petites règles (fonctions pures) ------------------------------------------------------------

def nom_jeton(maintenant):
    """Nom du mot de passe d'application, vu dans les réglages de Mes fichiers ; unique à la seconde."""
    return f'{PREFIXE} le {maintenant:%d/%m/%Y à %H:%M:%S}'


def texte_qr(identifiant, jeton):
    return f'nc://login/user:{identifiant}&password:{jeton}&server:{ADRESSE_FICHIERS}'


def lire_jeton(sortie):
    """Sortie de « occ user:auth-tokens:add » → le mot de passe d'application ; None si elle surprend."""
    trouve = JETON.search(sortie or '')
    return trouve.group(1) if trouve else None


def _entier(valeur):
    return valeur if isinstance(valeur, int) and not isinstance(valeur, bool) else None


def lire_liste(sortie):
    """Sortie de « occ user:auth-tokens:list --output=json » → {id : {'nom', 'type'}}.

    ValueError si elle ne se lit pas.
    """
    liste = json.loads(sortie or '[]')
    if isinstance(liste, dict):
        liste = list(liste.values())
    if not isinstance(liste, list):
        raise ValueError('liste attendue')
    jetons = {}
    for jeton in liste:
        if not isinstance(jeton, dict):
            continue
        ident, nom = _entier(jeton.get('id')), jeton.get('name')
        if ident is None or not isinstance(nom, str):
            continue
        jetons[ident] = {'nom': nom, 'type': _entier(jeton.get('type'))}
    return jetons


def de_la_hako(jeton):
    return jeton['nom'].startswith(PREFIXE)


def date_de(texte):
    try:
        lu = datetime.fromisoformat(texte) if isinstance(texte, str) else None
    except ValueError:
        return None
    return lu if lu is not None and lu.tzinfo is not None else None


def lire_releves(valeur):
    """Relevés gardés dans reglages.json, nettoyés : un relevé abîmé est laissé de côté."""
    propres = []
    for releve in valeur if isinstance(valeur, list) else []:
        if not isinstance(releve, dict):
            continue
        compte, jeton, nom = releve.get('compte'), releve.get('jeton'), releve.get('nom')
        if not personnes.compte_valide(compte) or not isinstance(nom, str) or not nom.startswith(PREFIXE):
            continue
        if jeton is not None and _entier(jeton) is None:
            continue
        if date_de(releve.get('cree')) is None:
            continue
        propres.append({'compte': compte, 'jeton': jeton, 'nom': nom, 'cree': releve['cree']})
    return propres


def siens(releves, utilisateur):
    """Les relevés de cette personne : même identifiant, et pas d'avant son compte d'Immich.

    Un identifiant libéré (personne effacée) peut être redonné à une nouvelle personne : elle n'hérite
    pas des relevés de l'ancienne. Une date de compte illisible garde tout.
    """
    identifiant = personnes.identifiant_de(utilisateur)
    texte = utilisateur.get('createdAt')
    try:
        depuis = datetime.fromisoformat(texte) if isinstance(texte, str) else None
    except ValueError:
        depuis = None
    if depuis is not None and depuis.tzinfo is None:
        depuis = None
    return [r for r in releves if r['compte'] == identifiant
            and (depuis is None or date_de(r['cree']) >= depuis - timedelta(minutes=1))]


def jeton_de(releve, jetons):
    """L'id du mot de passe d'application d'un relevé dans une liste lue ; None s'il n'y est pas."""
    if releve['jeton'] is not None:
        return releve['jeton'] if releve['jeton'] in jetons else None
    ids = [ident for ident, jeton in jetons.items() if jeton['nom'] == releve['nom']]
    return max(ids) if ids else None


def phrase_element(releves, maintenant):
    if not releves:
        return 'Pas encore de QR code donné par la HAKO.'
    n = len(releves)
    dernier = personnes.jour_lisible(max(date_de(r['cree']) for r in releves), maintenant)
    if n == 1:
        return f'Un QR code donné par la HAKO, le {dernier}.'
    return f'{n}{ESPACE}QR codes donnés par la HAKO, le dernier le {dernier}.'


def fiche(libelle, identifiant, qr):
    return {'titre': f'Connecter le téléphone de {libelle}', 'note': NOTE_FICHE, 'qr': qr, 'secret': True,
            'lignes': [{'libelle': 'Mes fichiers',
                        'valeur': ('Ouvrez l’application Nextcloud, choisissez de scanner un QR code à '
                                   'l’écran de connexion, puis visez celui-ci.')},
                       {'libelle': 'Mes photos',
                        'valeur': (f'Dans l’application Immich, tapez l’adresse {ADRESSE_PHOTOS}, puis '
                                   'l’identifiant ci-dessous et le mot de passe de la fiche de secours.')},
                       {'libelle': 'Identifiant', 'valeur': identifiant}]}


# Lectures et petits gestes ----------------------------------------------------------------------------

def releves(ctx):
    return lire_releves(ctx.reglages.lire(CLE_JETONS))


def _ecrire(ctx, liste):
    if len(liste) > MAX_RELEVES:
        ctx.journal(f'téléphones : {len(liste) - MAX_RELEVES} relevés laissés de côté')
    ctx.reglages.ecrire(CLE_JETONS, liste[-MAX_RELEVES:])


def lister(ctx, identifiant):
    sortie = personnes.occ(ctx, 'user:auth-tokens:list', '--output=json', identifiant,
                           quoi='liste des appareils')
    try:
        return lire_liste(sortie)
    except ValueError:
        raise Echec('Nextcloud : liste des appareils illisible') from None


def retirer(ctx, identifiant, ident):
    personnes.occ(ctx, 'user:auth-tokens:delete', identifiant, str(ident), quoi="retrait d'un appareil")


def _compte_manque(ctx, identifiant):
    """Vrai si Nextcloud n'a pas (ou plus) ce compte ; faux s'il l'a, ou si on ne peut pas le savoir."""
    try:
        return identifiant not in personnes.comptes_fichiers(ctx)
    except Echec:
        return False


class _Verrou:
    def __init__(self, attente):
        self.attente = attente

    def __enter__(self):
        if not _VERROU.acquire(timeout=self.attente):
            raise Refus(409, 'occupe', MESSAGE_OCCUPE)

    def __exit__(self, *_):
        _VERROU.release()


# La carte ---------------------------------------------------------------------------------------------

def _actifs(ctx):
    return [u for u in personnes.lire_utilisateurs(ctx, supprimes=False)
            if personnes.identifiant_de(u) is not None]


def _personne(ctx, ident):
    utilisateurs = _actifs(ctx)
    utilisateur = personnes._trouver(utilisateurs, ident)
    return (utilisateur, personnes.libelle_personne(utilisateur, utilisateurs),
            personnes._identifiant_de(utilisateur))


def cartes(ctx):
    if ctx.immich is None or ctx.nextcloud is None:
        return []
    maintenant = ctx.maintenant()
    tous = releves(ctx)
    utilisateurs = _actifs(ctx)
    elements = []
    for utilisateur in utilisateurs:
        libelle = personnes.libelle_personne(utilisateur, utilisateurs)
        # « Déconnecter » est toujours là : il retrouve aussi, par leur nom, ceux qu'aucun relevé ne garde.
        actions = [{'id': 'connecter', 'libelle': 'Connecter un téléphone', 'style': 'principal',
                    'confirmer': None, 'champs': []},
                   {'id': 'deconnecter', 'libelle': 'Déconnecter ses téléphones', 'style': 'danger',
                    'champs': [], 'annulable': f'Déconnexion des téléphones de {libelle}',
                    'confirmer': {'titre': f'Déconnecter les téléphones de {libelle}',
                                  'bouton': 'Déconnecter',
                                  'texte': ('Les téléphones connectés par un QR code de la HAKO n’ouvriront '
                                            f'plus Mes fichiers de {libelle}. Attention, Mes photos reste '
                                            'ouvert sur ces téléphones, et les autres appareils ne changent '
                                            'pas. Pour reconnecter un téléphone, il faudra un nouveau QR '
                                            'code.')}}]
        elements.append({'id': utilisateur['id'], 'titre': libelle, 'etat': None,
                         'texte': phrase_element(siens(tous, utilisateur), maintenant), 'actions': actions})
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 20, 'titre': 'Connecter un téléphone',
             'texte': TEXTE, 'etat': None, 'lignes': [], 'choix': [], 'actions': [], 'elements': elements}]


# Les gestes -------------------------------------------------------------------------------------------

def agir(ctx, carte, action, element, champs, lancer=None):
    if carte != CARTE or element is None or ctx.immich is None or ctx.nextcloud is None:
        raise Refus(404, 'inconnu', MESSAGE_INCONNU)
    if action == 'connecter':
        return _connecter(ctx, element, lancer)
    if action == 'deconnecter':
        return _deconnecter(ctx, element)
    raise Refus(404, 'inconnu', MESSAGE_INCONNU)


def _connecter(ctx, ident, lancer):
    utilisateur, libelle, identifiant = _personne(ctx, ident)
    with _Verrou(ATTENTE_VERROU):
        liste = releves(ctx)
        if len(siens(liste, utilisateur)) >= MAX_PAR_PERSONNE:
            raise Refus(409, 'plein', f'{libelle} a déjà reçu {MAX_PAR_PERSONNE}{ESPACE}QR codes de la HAKO. '
                                      'Appuyez sur «\u00a0Déconnecter ses téléphones\u00a0» (tous ses '
                                      'téléphones connectés par la HAKO seront déconnectés), puis '
                                      'recommencez.')
        maintenant = ctx.maintenant()
        releve = {'compte': identifiant, 'jeton': None, 'nom': nom_jeton(maintenant),
                  'cree': maintenant.isoformat(timespec='seconds')}
        # Gardé AVANT la création : un occ qui dépasse son délai peut créer le mot de passe d'application
        # quand même (le php continue dans le conteneur) ; le relevé le retrouvera par son nom.
        _ecrire(ctx, liste + [releve])
        try:
            sortie = personnes.occ(ctx, 'user:auth-tokens:add', '--name', releve['nom'], identifiant,
                                   quoi="mot de passe d'application")
        except Echec as erreur:
            ctx.journal(f"téléphones : mot de passe d'application refusé ({erreur})")
            if _compte_manque(ctx, identifiant):
                _ecrire(ctx, liste)
                raise Refus(500, 'sans_compte', f'Le compte des fichiers de {libelle} manque. Dans '
                                                '«\u00a0Les personnes de la maison\u00a0», appuyez d’abord '
                                                'sur «\u00a0Nouveau mot de passe\u00a0»\u00a0: la HAKO le '
                                                'refera.') from None
            # Délai dépassé : le php a pu continuer dans le conteneur et créer le mot de passe
            # d'application plus tard ; s'il n'est pas encore là, le relevé reste pour le retrouver.
            _annuler(ctx, identifiant, releve, liste, garder_si_absent=str(erreur).endswith('trop long'))
            raise Refus(500, 'echec', MESSAGE_RATE) from None
        jeton = lire_jeton(sortie)
        if jeton is None:
            ctx.journal("téléphones : sortie d'occ inattendue à la création")
            _annuler(ctx, identifiant, releve, liste)
            raise Refus(500, 'echec', MESSAGE_RATE)
        try:
            jetons = lister(ctx, identifiant)
        except Echec as erreur:
            ctx.journal(f'téléphones : liste des appareils illisible après la création ({erreur})')
            jetons = None
        if jetons is not None and jeton_de(releve, jetons) is not None:
            releve['jeton'] = jeton_de(releve, jetons)
            try:
                _ecrire(ctx, liste + [releve])
            except OSError:
                _annuler(ctx, identifiant, releve, liste)
                raise
        qr = photos_invites.code_qr(ctx, texte_qr(identifiant, jeton), lancer)
        if qr is None:
            retire = _annuler(ctx, identifiant, releve, liste)
            raise Refus(500, 'echec', MESSAGE_DESSIN if retire else MESSAGE_DESSIN_RESTE)
    ctx.historique('QR code donné pour un téléphone')
    return {'message': f'Voici le QR code pour le téléphone de {libelle}.',
            'fiche': fiche(libelle, identifiant, qr)}


def _annuler(ctx, identifiant, releve, liste, garder_si_absent=False):
    """Retire le mot de passe d'application qui vient d'être créé, et son relevé une fois vérifié parti.

    Vrai si c'est fait. Si Nextcloud ne répond pas, le relevé reste (jeton retrouvé par son nom) :
    « Déconnecter » ou le relevé de la veille s'en occuperont. garder_si_absent : un mot de passe
    d'application pas encore là peut encore arriver (occ trop long) ; le relevé reste.
    """
    try:
        ident = jeton_de(releve, lister(ctx, identifiant))
        if ident is None and garder_si_absent:
            return False
        if ident is not None:
            retirer(ctx, identifiant, ident)
            if jeton_de({**releve, 'jeton': ident}, lister(ctx, identifiant)) is not None:
                raise Echec('Nextcloud : appareil toujours là')
        _ecrire(ctx, liste)
        return True
    except (Echec, OSError) as erreur:
        ctx.journal(f"téléphones : mot de passe d'application pas retiré ({erreur})")
        return False


def _deconnecter(ctx, ident):
    _, libelle, identifiant = _personne(ctx, ident)
    with _Verrou(ATTENTE_VERROU):
        liste = releves(ctx)
        a_lui = [r for r in liste if r['compte'] == identifiant]
        try:
            jetons = lister(ctx, identifiant)
        except Echec as erreur:
            ctx.journal(f'téléphones : liste des appareils illisible ({erreur})')
            raise Refus(500, 'echec', f'La HAKO n’a pas pu lire les appareils de {libelle}. Rien n’a été '
                                      'changé. Réessayez dans un moment.') from None
        a_elle = {jeton_de(r, jetons) for r in a_lui} - {None}
        # Un appareil dont l'effacement à distance est demandé reste à Nextcloud, qui le retirera.
        cibles = sorted(i for i, j in jetons.items()
                        if (i in a_elle or de_la_hako(j)) and j['type'] != TYPE_EFFACEMENT)
        for cible in cibles:
            try:
                retirer(ctx, identifiant, cible)
            except Echec as erreur:
                ctx.journal(f'téléphones : appareil pas retiré ({erreur})')
        # Relu : delete rend 0 même quand il n'a rien retiré (identifiant d'un autre compte).
        try:
            restes = set(lister(ctx, identifiant)) & set(cibles)
        except Echec as erreur:
            ctx.journal(f'téléphones : liste des appareils illisible après le retrait ({erreur})')
            restes = set(cibles)
        gardes = [r for r in a_lui if jeton_de(r, jetons) in restes]
        _ecrire(ctx, [r for r in liste if r['compte'] != identifiant] + gardes)
    faits = len(cibles) - len(restes)
    if faits:
        ctx.historique('déconnexion de téléphones', appareils=faits)
    if restes:
        raise Refus(500, 'a_moitie', f'La HAKO n’a pas pu déconnecter tous les téléphones de {libelle}. '
                                     'Réessayez dans un moment.')
    if not cibles:
        return {'message': f'Aucun téléphone de {libelle} n’était plus connecté par un QR code de la HAKO.'}
    return {'message': f'Les téléphones de {libelle} connectés par un QR code de la HAKO sont déconnectés '
                       'de Mes fichiers.'}


# La veille --------------------------------------------------------------------------------------------

def _demarrer_fil(cible):
    threading.Thread(target=cible, name='telephones', daemon=True).start()


DEMARRER_FIL = _demarrer_fil


def a_relever(liste, maintenant, releve_complet, dernier_essai):
    """Vrai s'il faut relever maintenant : une fois par jour, et pas plus d'un essai par demi-heure."""
    if not liste:
        return False
    if dernier_essai is not None and timedelta(0) <= maintenant - dernier_essai < ESSAI_RELEVE:
        return False
    # Une date dans le futur (heure de la box corrigée en arrière) fait relever tout de suite.
    return releve_complet is None or not timedelta(0) <= maintenant - releve_complet < RELEVE_COMPLET


def veille(ctx, maintenant):
    if ctx.nextcloud is None or _RELEVE['fil']:
        return
    if not a_relever(releves(ctx), maintenant, date_de(ctx.reglages.lire(CLE_RELEVE)), _RELEVE['essai']):
        return
    _RELEVE.update(fil=True, essai=maintenant)
    try:
        DEMARRER_FIL(lambda: _relever(ctx, maintenant))
    except BaseException:
        _RELEVE['fil'] = False
        raise


def _relever(ctx, maintenant):
    try:
        if _relever_tout(ctx):
            ctx.reglages.ecrire(CLE_RELEVE, maintenant.isoformat(timespec='seconds'))
    except Exception as erreur:   # noqa: BLE001 : le fil ne doit pas mourir en silence
        ctx.journal(f'téléphones : relevé impossible ({type(erreur).__name__})')
    finally:
        _RELEVE['fil'] = False


def _relever_tout(ctx):
    """Oublie les relevés dont le mot de passe d'application n'existe plus. Vrai si tout a été lu.

    occ tourne hors du verrou ; le verrou n'est pris que pour mettre à jour les relevés d'un compte,
    relus à ce moment-là (un geste de la page a pu passer entre-temps).
    """
    complet = True
    connus = None
    for compte in sorted({r['compte'] for r in releves(ctx)}):
        lu_a = ctx.maintenant()
        try:
            jetons = lister(ctx, compte)
        except Echec as erreur:
            if connus is None:
                try:
                    connus = personnes.comptes_fichiers(ctx)
                except Echec:
                    connus = False
            if connus is False or compte in connus:
                ctx.journal(f'téléphones : liste des appareils illisible ({erreur})')
                complet = False
                continue
            jetons = {}       # compte effacé : ses relevés sont oubliés
        if not oublier_partis(ctx, compte, jetons, lu_a):
            complet = False
    return complet


def oublier_partis(ctx, compte, jetons, lu_a):
    """Relevés du compte mis à jour d'après jetons (liste lue à lu_a). Faux si le verrou n'est pas venu."""
    if not _VERROU.acquire(timeout=ATTENTE_VERROU_RELEVE):
        return False
    try:
        garder_releves(ctx, compte, jetons, lu_a)
    finally:
        _VERROU.release()
    return True


def verrou():
    """Le verrou des gestes de la carte, pour « Déconnecter ses appareils » (personnes)."""
    return _Verrou(ATTENTE_VERROU)


def garder_releves(ctx, compte, jetons, lu_a, sous_verrou=False):
    """Relevés du compte d'après jetons, lus à lu_a ; verrou déjà pris.

    sous_verrou : la liste a été lue verrou pris (aucune création n'a pu passer entre-temps) ; un
    relevé dont le jeton est connu et absent est alors oublié même tout neuf.
    """
    garder = []
    for releve in releves(ctx):
        if releve['compte'] != compte:
            garder.append(releve)
            continue
        ident = jeton_de(releve, jetons)
        if ident is None:
            # Un relevé tout neuf (occ add peut prendre 180 s, hors de la liste lue) est gardé.
            connu = sous_verrou and releve['jeton'] is not None
            if not connu and abs(lu_a - date_de(releve['cree'])) < RECENT:
                garder.append(releve)
            continue
        if jetons[ident]['type'] == TYPE_EFFACEMENT:
            continue  # effacement à distance demandé : Nextcloud le retirera
        garder.append({**releve, 'jeton': ident})
    _ecrire(ctx, garder)
