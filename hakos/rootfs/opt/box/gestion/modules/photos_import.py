"""« Gérer ma HAKO » : ranger les photos d'une carte mémoire ou d'une clé (PH4 ; conception, § 7.4).

Rubrique « photos ». Quand un disque USB lisible est branché et qu'il n'est pas un disque de secours,
la HAKO regarde ce qu'il contient, par un travail court (sorte « lecture_disque ») : le disque est
ouvert en lecture seule, photos et vidéos comptées (envoi_photos.compter_medias, une minute au plus),
place libre notée, puis le disque est refermé s'il ne l'était pas avant. S'il porte des photos, une
carte « Vous venez de brancher une carte mémoire. 312 photos et 14 vidéos. » propose :
  ranger       « Ranger ces photos chez… » (une personne de la HAKO) : travail long, sorte « import » ;
               le disque est rouvert en lecture seule, les photos envoyées par envoi_photos.envoyer
               avec une clé temporaire de la personne (Immich saute celles qu'elle a déjà) ; rien
               n'est jamais écrit ni effacé sur le disque ; à la fin, le disque est éjecté ;
  rien         « Rien pour l'instant » : la carte disparaît tant que ce disque reste branché ;
  debrancher   éjecte le disque.
Ce que la lecture a vu sert aussi à modules/photos_export.py (disques_libres, lecture).

Disques de secours : ceux de ctx.reglages « copie.disques » (écrit par le module de la copie ; une
liste, ou un objet, d'identifiants de disques ou d'objets portant « cle » ou « uuid » : toutes ces
formes sont lues ; la clé absente = aucun disque de secours), et tout disque qui porte
HAKO/.hako/disque.json (même d'une autre HAKO : c'est la copie qui s'en occupe).

Lit : les disques branchés (ctx.disques), le disque en lecture seule, la liste des personnes
d'Immich (personnes.lire_utilisateurs, par la session : pour la carte seulement), reglages.json
(« copie.disques »). Écrit : rien sur le disque ; dans Immich, les photos envoyées ; journal.json
(« photos rangées depuis un disque », nombres seulement). Ce que la lecture a vu reste en mémoire
(perdu au redémarrage du service : le disque est alors relu). Titres des travaux, avancement et carte
« À faire » sans prénom ; la phrase de fin, qui dit chez qui les photos sont rangées, n'est montrée
qu'à la personne responsable ; sa consigne (disque éjecté ou pas, travaux.CONSIGNES), un mot fixe, est
montrée même sans mot de passe. Le journal n'a que des mots fixes et des nombres.

Aucun lien symbolique lu sur le disque n'est suivi (envoi_photos.lister_medias ; marque du disque de
secours lue dossier par dossier, sans suivre de lien). os.path.ismount du point est vérifié après
l'ouverture : sans disque ouvert, rien n'est lu (le dossier vide du point ne contient rien de toute
façon, mais la carte dirait « aucune photo »). Un disque refermé pendant le compte (par un autre fil qui
l'avait ouvert) est relu plus tard. Pendant le rangement, avant chaque fichier, toujours_la() regarde que
le disque est encore dans /sys et ouvert : sinon le rangement s'arrête (« La HAKO ne lit plus la carte. »)
au lieu de compter chaque fichier restant comme illisible.

Non vérifié (rien n'a tourné dans la VM ni sur un Pi 5) : durée de la lecture d'une carte de 64 Go sur
un Pi 5 ; dossiers MISC/ et PRIVATE/ de certaines marques (lus comme les autres) ; mot « carte
mémoire » choisi d'après la présence d'un dossier DCIM à la racine (un téléphone branché en USB n'est
pas un disque : il n'apparaît pas) ; forme exacte de « copie.disques » (module de la copie, écrit en
même temps) ; carte « À faire » encore montrée jusqu'à une minute après le débranchement (la veille
oublie les disques partis chaque minute) ; disparition de /sys/block/<nom> dès qu'un disque USB est
arraché.
"""

import contextlib
import hashlib
import os
import stat
import threading
import time
import uuid
from pathlib import Path

import envoi_photos
import exports_fichiers
import exports_photos
import moteur_copie
import personnes
from contexte import ESPACE, Echec, Refus
from disques import DEBRANCHE, EJECTE, OCCUPE, OUVERTURE, ErreurDisque, liste_ou_rien, sans_debranchez
from moteur_copie import nombre
from travaux import DEBRANCHER_NON, DEBRANCHER_OUI, PHRASE_RATE, Interruption, avec_consigne

NOM = 'photos_import'
RUBRIQUE = 'photos'
LIEN = '/gerer/#photos'
SORTE = 'import'
SORTE_EXPORT = 'export'            # celle de photos_export, qui la prend ici
SORTES_DISQUE = (SORTE, SORTE_EXPORT, 'demenagement', 'demenagement_fichiers')   # les déménageurs aussi
SORTE_LECTURE = 'lecture_disque'
CLE_SECOURS = 'copie.disques'
MARQUE_SECOURS = ('HAKO', '.hako', 'disque.json')
DUREE_LECTURE = 60                  # secondes : au-delà, la HAKO ne compte plus (« beaucoup »)
NOM_CLE = 'import'                  # nom de la clé d'API temporaire (hakos-import-…)
ORDRE = 10
O_DOSSIER = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)

# États d'une lecture.
A_LIRE, EN_COURS, LUE, BEAUCOUP, ILLISIBLE, SECOURS, RANGEMENT = (
    'a_lire', 'en_cours', 'lue', 'beaucoup', 'illisible', 'secours', 'rangement')
VUES = (LUE, BEAUCOUP)

TITRE_LECTURE = 'Lecture d’un disque branché'
TITRE_RANGEMENT = 'Rangement des photos d’un disque'
PHRASE_LECTURE = 'La HAKO regarde ce que contient le disque branché.'
FIN_LECTURE = 'La HAKO a regardé le disque branché.'
MESSAGE_COMMENCE = f'Le rangement commence. Vous pouvez fermer cette page{ESPACE}: il continue.'
MESSAGE_RIEN = 'D’accord. Vous pouvez débrancher le disque quand vous voulez.'
MESSAGE_AUCUNE = 'La HAKO n’a trouvé aucune photo sur ce disque.'
MESSAGE_PERSONNE = ('Cette personne n’est plus dans la HAKO. La page vient de se mettre à jour\u00a0: choisissez '
                    'de nouveau, puis recommencez.')
MESSAGE_SECOURS = 'Ce disque est un disque de secours. Ses photos se remettent depuis la copie de secours.'
MESSAGE_LISTE = 'La liste des personnes ne se lit pas pour l’instant. Réessayez dans un moment.'
MESSAGE_ATTENTE = 'La HAKO regardera ce que contient ce disque quand elle aura fini le travail en cours.'
MESSAGE_SANS_CLE = ('L’application des photos ne répond pas. Rien n’a été rangé. Réessayez dans '
                    'quelques minutes.')
PLUS_LU = 'La HAKO ne lit plus {quoi}. '

_VERROU = threading.Lock()
_LECTURES = {}          # clé du disque → ce que la lecture a vu (dict) ; en mémoire seulement


class _Referme(Exception):
    """Le disque a été refermé pendant la lecture (par un autre fil qui l'avait ouvert) : à relire."""


# Fonctions pures ------------------------------------------------------------------------------------

def cles_secours(valeur):
    """Identifiants des disques de secours tirés de « copie.disques », quelle que soit sa forme."""
    trouvees = set()

    def prendre(element):
        if isinstance(element, str) and element:
            trouvees.add(element)
        elif isinstance(element, dict):
            for nom in ('cle', 'uuid', 'cle_disque'):
                if isinstance(element.get(nom), str) and element[nom]:
                    trouvees.add(element[nom])

    if isinstance(valeur, dict):
        for cle, element in valeur.items():
            prendre(cle)
            prendre(element)
    elif isinstance(valeur, list):
        for element in valeur:
            prendre(element)
    return trouvees


def ident_carte(cle):
    """Identifiant stable de la carte d'un disque (12 chiffres hexadécimaux de l'empreinte de sa clé)."""
    return hashlib.sha256(str(cle).encode('utf-8', 'surrogatepass')).hexdigest()[:12]


def texte_compte(photos, videos):
    """« 312 photos et 14 vidéos », « 1 photo », « 14 vidéos »."""
    morceaux = []
    if photos or not videos:
        morceaux.append(f'{nombre(photos)} {"photo" if photos <= 1 else "photos"}')
    if videos:
        morceaux.append(f'{nombre(videos)} {"vidéo" if videos <= 1 else "vidéos"}')
    return ' et '.join(morceaux)


def mots_disque(lecture):
    """(titre de la carte, « la carte » ou « le disque ») selon que le disque a un dossier DCIM."""
    if lecture and lecture.get('carte'):
        return 'Vous venez de brancher une carte mémoire.', 'la carte'
    return 'Vous venez de brancher une clé ou un disque.', 'le disque'


def a_des_photos(lecture):
    """Vrai si la carte « Vous venez de brancher… » est à montrer. Les photos d'un export de Google ou
    d'Apple, que range le déménageur (modules/photos_demenager.py), ne sont pas comptées : la carte ne
    vient que pour les autres photos du disque."""
    if not lecture or lecture.get('ignore'):
        return False
    if lecture.get('etat') == BEAUCOUP:
        return True
    return lecture.get('etat') == LUE and (lecture.get('photos', 0) + lecture.get('videos', 0)) > 0


def phrase_fin(resultat, prenom, quoi, consigne):
    """Phrase de fin du rangement (montrée à la personne responsable seulement) ; sa fin suit la consigne
    (consigne_disque, suite_retirer)."""
    envoyees, deja = resultat.get('envoyees', 0), resultat.get('deja_la', 0)
    ratees = resultat.get('refusees', 0) + resultat.get('illisibles', 0)
    if envoyees == 0 and deja and not ratees:
        phrase = f'Toutes ces photos étaient déjà chez {prenom}.'
    else:
        phrase = f'{envoi_photos.photos_rangees(envoyees)} chez {prenom}'
        if deja:
            phrase += f', {nombre(deja)} {"était déjà là" if deja <= 1 else "étaient déjà là"}'
        phrase += '.'
    if ratees:
        phrase += (f' {nombre(ratees)} {"fichier n’a" if ratees <= 1 else "fichiers n’ont"} pas pu être '
                   f'{"rangé" if ratees <= 1 else "rangés"}{ESPACE}: '
                   f'{"il est resté" if ratees <= 1 else "ils sont restés"} sur {quoi}.')
    return phrase + suite_retirer(quoi, consigne)


# Disques ---------------------------------------------------------------------------------------------

def _sans_lien(racine, parties):
    """Vrai si racine/parties… existe, chaque dossier ouvert sans suivre de lien."""
    try:
        dossier = os.open(racine, O_DOSSIER)
    except OSError:
        return False
    try:
        for partie in parties[:-1]:
            suivant = os.open(partie, O_DOSSIER, dir_fd=dossier)
            os.close(dossier)
            dossier = suivant
        mesure = os.stat(parties[-1], dir_fd=dossier, follow_symlinks=False)
        return stat.S_ISREG(mesure.st_mode)
    except OSError:
        return False
    finally:
        os.close(dossier)


def porte_marque_secours(point):
    """Vrai si le disque ouvert sous point est un disque de secours d'une HAKO (HAKO/.hako/disque.json)."""
    return _sans_lien(str(point), MARQUE_SECOURS)


def a_un_dcim(point):
    """Vrai si la racine du disque a un dossier DCIM (appareil photo), sans suivre de lien."""
    try:
        with os.scandir(point) as lecture:
            return any(e.name.casefold() == 'dcim' and e.is_dir(follow_symlinks=False) for e in lecture)
    except OSError:
        return False


def est_secours(ctx, disque):
    connues = cles_secours(ctx.reglages.lire(CLE_SECOURS, None))
    if disque.cle in connues:
        return True
    principale = getattr(disque, 'principale', None)
    return bool(getattr(principale, 'uuid', '')) and principale.uuid in connues


def lecture(disque):
    """Ce que la lecture a vu de ce disque (copie), ou None."""
    with _VERROU:
        vue = _LECTURES.get(disque.cle)
        return dict(vue) if vue else None


def _noter(cle, **valeurs):
    with _VERROU:
        _LECTURES.setdefault(cle, {}).update(valeurs)


MESSAGE_DEJA = 'La HAKO travaille déjà sur ce disque. Réessayez quand ce sera fini.'


def marquer_rangement(cle, **plus):
    """Début d'un rangement : le disque passe « en rangement » ; son état d'avant est gardé. Refus si un
    autre rangement de ce disque est en cours : sa marque n'est jamais reprise ni défaite par celui-ci."""
    with _VERROU:
        vue = _LECTURES.setdefault(cle, {})
        if vue.get('etat') == RANGEMENT:
            raise Refus(409, 'occupe', MESSAGE_DEJA)
        vue['avant'] = vue.get('etat', LUE)
        vue.update(etat=RANGEMENT, **plus)


def _remettre(cle):
    """Fin d'un rangement : le disque, s'il est encore là, reprend son état d'avant (« lu », ou
    « beaucoup » pour un disque trop long à compter)."""
    with _VERROU:
        vue = _LECTURES.get(cle)
        if vue and vue.get('etat') == RANGEMENT:
            vue['etat'] = vue.get('avant') or LUE
        if vue:
            vue.pop('demenagement', None)
            vue.pop('range_fichiers', None)
            vue.pop('avant', None)


def oublier(cle):
    """Le disque a été éjecté (par ce module ou par photos_export) : sa carte disparaît aussitôt."""
    with _VERROU:
        _LECTURES.pop(cle, None)


def toujours_la(ctx, disque, point, monte=os.path.ismount):
    """Vrai tant que le disque est dans /sys et ouvert sous point (rien de lent : deux stat).

    Un disque arraché reste ouvert pour le noyau tant que personne ne le ferme : seul /sys le dit.
    """
    sysfs = getattr(ctx.disques, 'sysfs', None)
    if sysfs is not None and not (Path(sysfs) / 'block' / disque.nom).exists():
        return False
    return monte(str(point))


def _oublier_partis(presents):
    with _VERROU:
        for cle in [c for c in _LECTURES if c not in presents]:
            del _LECTURES[cle]


def disques_libres(ctx):
    """[(disque, lecture)] : disques branchés, lisibles, qui ne sont pas des disques de secours."""
    branches = list(ctx.disques.liste())
    _oublier_partis({d.cle for d in branches})
    rendus = []
    for disque in branches:
        if not disque.lisible or est_secours(ctx, disque):
            continue
        vue = lecture(disque)
        if vue and vue.get('etat') in (SECOURS, ILLISIBLE):
            continue
        rendus.append((disque, vue))
    return rendus


def trouver(ctx, carte, prefixe=NOM):
    """Le disque branché (tel que liste() le rend maintenant) de la carte « <prefixe>-<ident> »."""
    for disque, vue in disques_libres(ctx):
        if carte == f'{prefixe}-{ident_carte(disque.cle)}':
            return disque, vue
    raise Refus(409, 'debranche', DEBRANCHE)


def lire_disque(ctx, disque, arret, monte=os.path.ismount, horloge=time.monotonic, duree=DUREE_LECTURE):
    """Ouvre le disque en lecture seule, compte ses photos, note sa place ; le referme s'il était fermé.

    Rend {'etat', 'photos', 'videos', 'carte', 'libre'}. ErreurDisque si le disque ne s'ouvre pas ;
    Interruption si arret() (le compte trop long, lui, donne l'état « beaucoup »).
    """
    deja = monte(str(ctx.disques.point(disque)))
    point = ctx.disques.monter(disque, ecriture=False)
    try:
        if not monte(str(point)):
            raise ErreurDisque(OUVERTURE, 'lecture : point pas ouvert')
        if porte_marque_secours(point):
            return {'etat': SECOURS, 'photos': 0, 'videos': 0, 'carte': False, 'libre': None}
        # L'export d'abord, avec son propre temps : ses dossiers sont ensuite sautés par le compte.
        fin_export = horloge() + duree
        trouve = reconnaitre_export(point, arret, lambda: horloge() > fin_export)
        tout, ignorer = exports_photos.hors_rangement_ordinaire(point, trouve)
        fin = horloge() + duree
        try:
            photos, videos = (0, 0) if tout else \
                envoi_photos.compter_medias(point, lambda: arret() or horloge() > fin, ignorer)
            etat = LUE
        except Interruption:
            if arret():
                raise
            photos, videos, etat = 0, 0, BEAUCOUP
        if trouve is None:
            # Recherche trop longue : le déménageur la refera sans limite si on le lui demande.
            export = {'sortes': [], 'tgz': 0, 'incomplet': True}
        else:
            export = trouve.resume() if not (trouve.vide() and not trouve.tgz) else None
        # Les fichiers, pour le déménageur de fichiers (modules/fichiers_demenager.py), avec leur propre temps.
        fin_fichiers = horloge() + duree
        fichiers = exports_fichiers.lire(point, trouve, arret, lambda: horloge() > fin_fichiers)
        if not monte(str(point)):
            # Un autre fil (la copie qui regarde ce disque) l'a refermé pendant le compte : le compte
            # ne vaut rien (dossier vide), le disque sera relu.
            raise _Referme()
        try:
            libre = ctx.disques.place(point)[1]
        except (ErreurDisque, OSError):
            libre = None
        vue = {'etat': etat, 'photos': photos, 'videos': videos, 'carte': a_un_dcim(point), 'libre': libre,
               'fichiers': fichiers}
        if export:
            vue['export'] = export
        return vue
    finally:
        if not deja:
            with contextlib.suppress(ErreurDisque, OSError):
                ctx.disques.demonter(disque)


def reconnaitre_export(point, arret, trop_long):
    """Les exports de Google ou d'Apple posés sur le disque (exports_photos.Reconnaissance), ou None si la
    recherche a été trop longue (trop_long()). Interruption si arret()."""
    try:
        return exports_photos.reconnaitre(point, lambda: arret() or trop_long())
    except Interruption:
        if arret():
            raise
        return None


def _lancer_lecture(ctx, disque):
    """Lance la lecture du disque ; s'il y a déjà un travail, la veille réessaiera."""
    _noter(disque.cle, etat=EN_COURS)

    def fonction(avancement, arret):
        avancement(etape='Lecture', phrase=PHRASE_LECTURE)
        try:
            vue = lire_disque(ctx, disque, arret)
        except Interruption:
            _noter(disque.cle, etat=BEAUCOUP, photos=0, videos=0)
            raise
        except _Referme:
            ctx.journal('photos d’un disque : disque refermé pendant la lecture, nouvel essai')
            _noter(disque.cle, etat=A_LIRE)
            return {'phrase': FIN_LECTURE, 'nombres': {}}
        except ErreurDisque as erreur:
            ctx.journal(f'photos d’un disque : lecture impossible ({erreur.detail or "disque"})')
            _noter(disque.cle, etat=ILLISIBLE)
            return {'phrase': FIN_LECTURE, 'nombres': {}}
        except BaseException:
            _noter(disque.cle, etat=ILLISIBLE)
            raise
        _noter(disque.cle, **{'export': None, **vue})       # un export vu avant, puis retiré, est oublié
        return {'phrase': FIN_LECTURE, 'nombres': {'photos': vue['photos'], 'videos': vue['videos']}}

    try:
        ctx.travaux.lancer(SORTE_LECTURE, TITRE_LECTURE, fonction)
    except Refus:
        _noter(disque.cle, etat=A_LIRE)
    except BaseException:
        _noter(disque.cle, etat=A_LIRE)     # sinon « La HAKO regarde… » resterait pour toujours
        raise


def disque_branche(ctx, disque):
    if not disque.lisible:
        return
    with _VERROU:
        _LECTURES[disque.cle] = {'etat': A_LIRE, 'photos': 0, 'videos': 0, 'carte': False, 'libre': None}
    if est_secours(ctx, disque):
        _noter(disque.cle, etat=SECOURS)
        return
    _lancer_lecture(ctx, disque)


def veille(ctx, maintenant):
    """Disques partis oubliés ; un disque pas encore lu l'est dès qu'aucun travail ne tourne."""
    oublier_consigne(ctx)           # le disque pas fermé a été débranché depuis : rien à attendre
    for disque, vue in disques_libres(ctx):
        if vue and vue.get('etat') == A_LIRE and ctx.travaux.en_cours() is None:
            _lancer_lecture(ctx, disque)
            return


# Cartes et actions -------------------------------------------------------------------------------------

def options_personnes(ctx):
    """[{'valeur': id du compte d'Immich, 'libelle': prénom, « Léa (lea2) » s'il revient}] dans l'ordre
    de l'écran ; Echec sinon."""
    utilisateurs = personnes.lire_utilisateurs(ctx)
    return [{'valeur': u['id'], 'libelle': personnes.libelle_personne(u, utilisateurs)} for u in utilisateurs]


def _actions(options, quoi):
    actions = []
    if options:
        actions.append({'id': 'ranger', 'libelle': 'Ranger ces photos chez…', 'style': 'principal',
                        'confirmer': None,
                        'champs': [{'id': 'qui', 'libelle': 'Chez qui', 'type': 'choix', 'options': options,
                                    'aide': 'Les photos vont dans Mes photos de cette personne.'}]})
    actions.append({'id': 'rien', 'libelle': 'Rien pour l’instant', 'style': 'normal', 'confirmer': None,
                    'champs': []})
    actions.append({'id': 'debrancher', 'libelle': f'Débrancher {quoi}', 'style': 'normal', 'confirmer': None,
                    'champs': []})
    return actions


def _carte(disque, vue, options, liste_lue, occupe=False):
    titre, quoi = mots_disque(vue)
    base = {'id': f'{NOM}-{ident_carte(disque.cle)}', 'rubrique': RUBRIQUE, 'ordre': ORDRE, 'titre': titre,
            'lignes': [], 'choix': [], 'elements': []}
    etat = vue.get('etat') if vue else A_LIRE
    if etat == A_LIRE and occupe:
        # Un autre travail tourne (une copie de secours peut durer des heures) : la lecture attend.
        base.update(texte=MESSAGE_ATTENTE, etat={'niveau': 'attente', 'phrase': 'En attente.'}, actions=[])
        return base
    if etat in (A_LIRE, EN_COURS):
        base.update(texte='La HAKO regarde ce que contient ce disque. Cela prend un instant.',
                    etat={'niveau': 'attente', 'phrase': 'Lecture du disque.'}, actions=[])
        return base
    if etat == RANGEMENT:
        base.update(texte=f'La HAKO range les photos. Ne débranchez pas {quoi}.',
                    etat={'niveau': 'attente', 'phrase': 'Rangement en cours.'}, actions=[])
        return base
    if etat == BEAUCOUP:
        texte = 'Ce disque contient beaucoup de fichiers. La HAKO compte ses photos en les rangeant.'
    else:
        texte = f'{texte_compte(vue["photos"], vue["videos"])}.'
    texte += (' La HAKO les range chez la personne que vous choisissez, et laisse de côté celles qu’elle '
              f'a déjà. {quoi[:1].upper() + quoi[1:]} n’est pas modifié{"e" if quoi == "la carte" else ""}.')
    if not liste_lue:
        texte += ' ' + MESSAGE_LISTE
    base.update(texte=texte, etat=None, actions=_actions(options, quoi))
    return base


def cartes(ctx):
    if ctx.immich is None:
        return []
    montres = [(d, v) for d, v in disques_libres(ctx)
               if a_des_photos(v) or (v or {}).get('etat') in (A_LIRE, EN_COURS)
               or ((v or {}).get('etat') == RANGEMENT and not (v or {}).get('demenagement'))]
    if not montres:
        return []
    try:
        options, liste_lue = options_personnes(ctx), True
    except Echec as erreur:
        ctx.journal(f'photos d’un disque : liste des personnes illisible ({erreur})')
        options, liste_lue = [], False
    occupe = ctx.travaux.en_cours() is not None
    return [_carte(d, v, options, liste_lue, occupe) for d, v in montres]


def a_faire(ctx):
    """Sans prénom ni nom de fichier : ce que la lecture a vu, gardé en mémoire (rien de lent)."""
    with _VERROU:
        vues = [(cle, dict(v)) for cle, v in _LECTURES.items()]
    cartes_ = []
    for cle, vue in vues:
        if not a_des_photos(vue):
            continue
        titre, _ = mots_disque(vue)
        texte = ('Il contient des photos.' if vue.get('etat') == BEAUCOUP
                 else f'{texte_compte(vue["photos"], vue["videos"])}.')
        cartes_.append({'id': f'{NOM}-{ident_carte(cle)}', 'niveau': 'attente', 'titre': titre,
                        'texte': f'{texte} Ouvrez «{ESPACE}Gérer ma HAKO{ESPACE}» pour les ranger.',
                        'lien': LIEN})
    return cartes_


def ejecter(ctx, disque):
    """Débrancher : refusé pendant un travail (il peut lire ou écrire ce disque) ; rend la phrase."""
    if ctx.travaux.en_cours() is not None:
        raise Refus(409, 'occupe', OCCUPE)
    try:
        phrase = ctx.disques.ejecter(disque)
    except ErreurDisque as erreur:
        ctx.journal(f'photos d’un disque : éjection impossible ({erreur.detail or "disque"})')
        raise Refus(409, 'disque', erreur.message) from None
    with _VERROU:
        _LECTURES.pop(disque.cle, None)
    oublier_consigne(ctx, sauf=disque.cle)    # « Ne débranchez pas encore » ne vaut plus
    return phrase or EJECTE


def _autres_branches(ctx, sauf):
    """Disques branchés autres que sauf, sans les disques de secours ; None si la liste ne se lit pas
    (montages illisibles compris : liste() rendrait alors [], comme si plus rien n'était branché)."""
    branches = liste_ou_rien(ctx.disques)
    if branches is None:
        return None
    try:
        return [d for d in branches if d.cle != sauf and not est_secours(ctx, d)]
    except Exception:  # noqa: BLE001 : on ne sait pas, rien n'est décidé là-dessus
        return None


def oublier_consigne(ctx, sauf=None):
    """Plus aucun disque de photos branché (sauf : la clé de celui qu'on vient de débrancher ; les disques
    de secours ne comptent pas) : la consigne de fin des rangements et des copies de photos ne vaut plus
    (travaux.oublier_consigne). Un autre disque de photos encore branché la garde : elle ne dit pas de
    quel disque elle parle, et mieux vaut un « Ne débranchez pas encore » de trop.
    """
    if _autres_branches(ctx, sauf) == []:
        ctx.travaux.oublier_consigne(SORTES_DISQUE)


def suite_retirer(quoi, consigne):
    """Ce que la phrase de fin d'un rangement ajoute pour cette consigne (consigne_disque)."""
    if consigne == DEBRANCHER_OUI:
        return f' Vous pouvez retirer {quoi}.'
    return pas_ferme(quoi) if consigne == DEBRANCHER_NON else ''


def pas_ferme(quoi):
    """Ce que dit une fin dont le disque n'a pas pu être fermé (consigne DEBRANCHER_NON) ; le bouton nommé
    est celui de la carte (« Débrancher la carte »), comme la consigne de la page le promet."""
    return (' La HAKO n’a pas pu fermer ce disque. Ne le débranchez pas encore. Attendez une minute, '
            f'puis appuyez sur «{ESPACE}Débrancher {quoi}{ESPACE}».')


def phrase_pas_ferme(message, quoi):
    """Un refus dont le disque n'a pas pu être fermé : sans son conseil « Débranchez-le », puis pas_ferme."""
    return sans_debranchez(message) + pas_ferme(quoi)


def consigne_disque(ctx, disque, ejecte, parti=False):
    """La consigne de fin d'un travail sur ce disque : DEBRANCHER_OUI s'il est éjecté ; DEBRANCHER_NON s'il
    est encore branché sans être fermé ; None s'il est parti (arraché : rien à attendre). Liste des
    disques illisible : DEBRANCHER_NON (mieux vaut attendre pour rien que débrancher un disque ouvert).
    """
    if ejecte:
        return DEBRANCHER_OUI
    autres = None if parti else _autres_branches(ctx, None)
    if parti or (autres is not None and all(d.cle != disque.cle for d in autres)):
        return None
    return DEBRANCHER_NON


def agir(ctx, carte, action, element, champs):
    disque, vue = trouver(ctx, carte)
    if action == 'rien':
        _noter(disque.cle, ignore=True)
        return {'message': MESSAGE_RIEN}
    if action == 'debrancher':
        return {'message': ejecter(ctx, disque)}
    if action != 'ranger':
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    qui = champs.get('qui', '')
    try:
        qui = str(uuid.UUID(qui))
    except ValueError:
        raise Refus(409, 'perime', MESSAGE_PERSONNE) from None
    try:
        trouvee = next((o for o in options_personnes(ctx) if o['valeur'] == qui), None)
    except Echec as erreur:
        ctx.journal(f'photos d’un disque : liste des personnes illisible ({erreur})')
        raise Refus(503, 'photos', MESSAGE_LISTE) from None
    if trouvee is None:
        raise Refus(409, 'perime', MESSAGE_PERSONNE)
    _, quoi = mots_disque(vue)
    prenom = trouvee['libelle']

    def fonction(avancement, arret):
        try:
            return ranger(ctx, disque, qui, prenom, quoi, avancement, arret)
        finally:
            _remettre(disque.cle)

    marquer_rangement(disque.cle)
    try:
        ctx.travaux.lancer(SORTE, TITRE_RANGEMENT, fonction, debrancher=f'Ne débranchez pas {quoi}.')
    except BaseException:
        _remettre(disque.cle)
        raise
    return {'message': MESSAGE_COMMENCE}


def _finir(ctx, disque):
    """Éjecte le disque ouvert par le rangement ; vrai si la famille peut le retirer."""
    try:
        ctx.disques.ejecter(disque)
    except (ErreurDisque, OSError) as erreur:
        ctx.journal(f'photos d’un disque : éjection impossible ({getattr(erreur, "detail", "") or "disque"})')
        return False
    oublier(disque.cle)
    return True


def ranger(ctx, disque, id_compte, prenom, quoi, avancement, arret, monte=os.path.ismount, base=None):
    """Le travail « import » : lecture seule, envoi dans Immich, éjection ; rend {'phrase', 'nombres'}."""
    avancement(etape='Lecture', phrase=PHRASE_LECTURE)
    try:
        point = ctx.disques.monter(disque, ecriture=False)
    except ErreurDisque as erreur:
        ctx.journal(f'photos d’un disque : ouverture impossible ({erreur.detail or "disque"})')
        raise Refus(409, 'disque', erreur.message) from None
    ejecte, parti = False, []
    try:
        if not monte(str(point)):
            raise Refus(409, 'disque', OUVERTURE)
        if porte_marque_secours(point):
            raise Refus(409, 'secours', MESSAGE_SECOURS)
        # Un export de Google ou d'Apple sur le même disque reste au déménageur (dates, albums, corbeille).
        tout, ignorer = exports_photos.hors_rangement_ordinaire(
            point, reconnaitre_export(point, arret, lambda: False))
        fichiers = [] if tout else envoi_photos.lister_medias(point, arret, ignorer)

        def arret_ou_parti():
            # Disque arraché ou refermé : sans cela, chaque fichier restant serait compté « illisible »
            # et la phrase dirait qu'ils sont restés sur la carte.
            if arret():
                return True
            if not toujours_la(ctx, disque, point, monte):
                parti.append(True)
                return True
            return False

        if not fichiers:
            ejecte = _finir(ctx, disque)
            consigne = consigne_disque(ctx, disque, ejecte)
            return {'phrase': MESSAGE_AUCUNE + suite_retirer(quoi, consigne), 'nombres': {'envoyees': 0},
                    'debrancher': consigne}
        try:
            resultat = envoi_photos.envoyer(ctx, id_compte, fichiers, avancement, arret_ou_parti,
                                            nom=NOM_CLE, base=base,
                                            tient=moteur_copie.garde_place(
                                                lambda: moteur_copie.libre(ctx.chemins.immich)))
        except envoi_photos.EchecEnvoi as erreur:
            ctx.journal(f'photos d’un disque : envoi arrêté ({erreur})')
            ejecte = _finir(ctx, disque)
            consigne = consigne_disque(ctx, disque, ejecte, parti)
            raise avec_consigne(Refus(503, 'photos', erreur.phrase + suite_retirer(quoi, consigne)),
                                consigne) from None
        except Echec as erreur:
            # La clé temporaire n'a pas pu être écrite (base des photos arrêtée) : rien n'est parti.
            ctx.journal(f'photos d’un disque : envoi impossible ({erreur})')
            ejecte = _finir(ctx, disque)
            consigne = consigne_disque(ctx, disque, ejecte, parti)
            raise avec_consigne(Refus(503, 'photos', MESSAGE_SANS_CLE + suite_retirer(quoi, consigne)),
                                consigne) from None
        ejecte = _finir(ctx, disque)
    except Interruption as interruption:
        if not ejecte:
            ejecte = _finir(ctx, disque)
        texte = str(interruption) or 'Arrêté à votre demande.'
        if parti:
            texte = PLUS_LU.format(quoi=quoi) + texte
        consigne = consigne_disque(ctx, disque, ejecte, parti)
        raise avec_consigne(Interruption(texte + suite_retirer(quoi, consigne)), consigne) from None
    except Refus as refus:
        if hasattr(refus, 'debrancher'):
            raise       # déjà fermé plus haut, consigne posée
        ejecte = _finir(ctx, disque)
        consigne = consigne_disque(ctx, disque, ejecte, parti)
        if consigne == DEBRANCHER_NON:
            raise avec_consigne(Refus(refus.statut, refus.code, phrase_pas_ferme(refus.message, quoi),
                                      **refus.plus), consigne) from None
        raise avec_consigne(refus, consigne)
    except Exception as erreur:
        # Ni Interruption ni Refus (défaut, erreur d'E/S) : « raté », avec la consigne si le disque est là.
        if not ejecte:
            ejecte = _finir(ctx, disque)
        consigne = consigne_disque(ctx, disque, ejecte, parti)
        if consigne is None:
            raise
        ctx.journal(f'photos d’un disque : rangement pas allé au bout ({type(erreur).__name__})')
        raise avec_consigne(Refus(500, 'rate', PHRASE_RATE + suite_retirer(quoi, consigne)), consigne) \
            from None
    except BaseException:
        if not ejecte:
            _finir(ctx, disque)
        raise
    ctx.historique('photos rangées depuis un disque', photos=resultat['envoyees'],
                   deja_la=resultat['deja_la'])
    nombres = {cle: resultat[cle] for cle in ('envoyees', 'deja_la', 'refusees', 'illisibles')}
    consigne = consigne_disque(ctx, disque, ejecte)
    return {'phrase': phrase_fin(resultat, prenom, quoi, consigne), 'nombres': nombres,
            'debrancher': consigne}
