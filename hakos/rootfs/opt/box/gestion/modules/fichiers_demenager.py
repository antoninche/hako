"""« Gérer ma HAKO » : recopier dans Mes fichiers les fichiers d'un disque branché (déménageur de fichiers).

Rubrique « fichiers ». La famille branche un disque : l'ancien disque dur d'un ordinateur, une clé USB,
ou un disque où elle a posé l'export de ses fichiers en ligne (Google Drive par Google Takeout, iCloud
Drive, OneDrive, Dropbox, ou le dossier de synchronisation de pCloud, MEGA, Proton Drive, kDrive, Box,
Nextcloud ou Synology Drive copié tel quel). La lecture du disque (modules/photos_import.py, travail
« lecture_disque ») compte ce qu'il y a (exports_fichiers.lire) ; la carte propose :
  ranger       « Recopier dans Mes fichiers de… » (une personne de la HAKO) et, si le disque a aussi
               des photos, « Quoi » : tous les fichiers, ou tout sauf les photos et les vidéos (elles
               vont alors dans Mes photos par la carte des photos) ; travail long, sorte
               « demenagement_fichiers » : le disque est rouvert en lecture seule, chaque export
               recopié dans un dossier à son nom (« Google Drive », « OneDrive »…), le reste du disque
               dans « Disque <nom du disque> », dans le dossier « files » du compte de Nextcloud de la
               personne (exports_fichiers.Rangement), puis Nextcloud les voit (occ files:scan sur ces
               dossiers) ; rien n'est jamais écrit ni effacé sur le disque, éjecté à la fin ;
  rien         « Rien pour l'instant » ;
  debrancher   éjecte le disque.
Recommencer après un arrêt ne recopie rien deux fois (même nom, même taille, même date : sauté).

Place : avant chaque fichier, la place libre du disque de la HAKO (là où Nextcloud range les fichiers)
est regardée ; quand le prochain ne tient plus (MARGE gardée), la recopie s'arrête, et ce qui est
recopié le reste.

Lit : le disque, en lecture seule ; la liste des personnes d'Immich (pour la carte et l'identifiant de
Nextcloud, qui est le même) et occ user:list ; la place libre de /opt/box/nextcloud. Écrit : dans
nextcloud/html/data/<identifiant>/files, au propriétaire de ce dossier ; journal.json (« fichiers
recopiés depuis un disque », nombres seulement). Titres, avancement et « À faire » sans prénom ni nom de
fichier ; la phrase de fin, qui nomme la personne, n'est montrée qu'à la personne responsable.

Non vérifié (rien n'a tourné sur un Pi 5) : durée pour 100 000 fichiers ; durée d'occ files:scan (une
heure au plus) ; vrais exports de chaque service.
"""

import contextlib
import os
import threading
import uuid

import exports_fichiers
import personnes
import photos_import
from contexte import ESPACE, Echec, Refus
from disques import OUVERTURE, ErreurDisque
from moteur_copie import ErreurCopie, nombre, taille_lisible
from travaux import DEBRANCHER_NON, PHRASE_RATE, Interruption, avec_consigne

NOM = 'fichiers_demenager'
RUBRIQUE = 'fichiers'
LIEN = '/gerer/#fichiers'
SORTE = 'demenagement_fichiers'
ORDRE = 5
MARGE = 2 * 10 ** 9                 # octets gardés libres sur le disque de la HAKO
MESURE_PLACE = 1024 ** 3            # octets recopiés entre deux mesures de la place libre
DELAI_SCAN = 3600                   # secondes laissées à occ files:scan
QUOI = 'le disque'
TOUT, DOCUMENTS = 'tout', 'documents'

TITRE = 'Recopie de fichiers dans Mes fichiers'
ETAPE = 'Recopie'
PHRASE_LECTURE = 'La HAKO lit le disque.'
PHRASE_SCAN = 'La HAKO range les fichiers dans Mes fichiers.'
MESSAGE_COMMENCE = f'La recopie commence. Vous pouvez fermer cette page{ESPACE}: elle continue.'
MESSAGE_RIEN = photos_import.MESSAGE_RIEN
MESSAGE_PERSONNE = photos_import.MESSAGE_PERSONNE
MESSAGE_LISTE = photos_import.MESSAGE_LISTE
MESSAGE_SANS_COMPTE = ('Cette personne n’a pas encore de place dans Mes fichiers. Qu’elle ouvre Mes fichiers une '
                       'fois avec son mot de passe, puis recommencez.')
MESSAGE_AUCUN = 'La HAKO n’a trouvé aucun fichier à recopier sur ce disque.'
MESSAGE_PLEINE = (f'La HAKO n’a plus de place pour les fichiers{ESPACE}: rien n’a été recopié. Faites de la place, '
                  'puis recommencez.')
MESSAGE_PARTI = 'Rien n’a été recopié.'
PLEIN = ('La HAKO n’a plus de place pour les fichiers{e}: {fait} sur {total}. Ceux qui sont recopiés le '
         'restent. Faites de la place, puis recommencez{e}: la HAKO saute ceux qu’elle a déjà.')
ARRET = ('Arrêté à votre demande{e}: {fait} sur {total}. Recommencez quand vous voulez{e}: la HAKO saute les '
         'fichiers qu’elle a déjà.')

_VERROU = threading.Lock()
_EN_COURS = set()                   # clés des disques en cours de recopie


# Textes -----------------------------------------------------------------------------------------------

def fichiers(n):
    return f'{nombre(n)} {"fichier" if n <= 1 else "fichiers"}'


def liste_noms(noms):
    """['Google Drive', 'OneDrive', 'Dropbox'] → « Google Drive, OneDrive et Dropbox »."""
    if len(noms) <= 1:
        return ''.join(noms)
    return ', '.join(noms[:-1]) + ' et ' + noms[-1]


def titre_carte(vue):
    resume = (vue or {}).get('fichiers') or {}
    sortes = resume.get('sortes') or []
    if sortes:
        noms = [exports_fichiers.NOMS[s] for s in sortes if s in exports_fichiers.NOMS]
        liste = liste_noms(noms)
        # « d’iCloud Drive », mais « de OneDrive » (dit « wane ») : pas d'élision devant le o.
        de = 'd’' if liste[:1] and liste[:1].casefold() in 'aeiuéè' else 'de '
        return f'Vous venez de brancher des fichiers {de}{liste}.'
    return 'Ce disque contient des fichiers.'


def nom_dossier_disque(disque):
    """« Disque <étiquette> » ; sans étiquette, « Disque <modèle> » ; sinon « Disque branché »."""
    etiquette = (getattr(disque.principale, 'etiquette', '') or '').strip()
    nom = exports_fichiers.nom_pour_nextcloud(etiquette or (disque.modele or '').strip())
    return f'Disque {nom}' if nom and nom != '_' else 'Disque branché'


def texte_carte(vue):
    resume = vue.get('fichiers') or {}
    if resume.get('incomplet'):
        return ('Ce disque contient beaucoup de fichiers. La HAKO les compte en les recopiant dans Mes fichiers '
                'de la personne que vous choisissez, bien rangés par dossier, et laisse de côté ceux qu’elle a '
                'déjà. Le disque n’est pas modifié.')
    total = resume.get('documents', 0) + resume.get('medias', 0) + resume.get('exports', 0)
    if resume.get('internes'):
        # Archives dans l'archive (iCloud Drive) : leurs fichiers ne sont comptés qu'en les recopiant.
        morceaux = [f'{taille_lisible(resume.get("octets", 0))} de fichiers.']
    else:
        morceaux = [f'{fichiers(total)}, {taille_lisible(resume.get("octets", 0))}.']
    if resume.get('sortes'):
        morceaux.append('Chaque service a son dossier, et le reste du disque le sien.' if resume.get('documents')
                        or resume.get('medias') else 'Chaque service a son dossier.')
    morceaux.append('La HAKO les recopie dans Mes fichiers de la personne que vous choisissez, avec leurs '
                    'dossiers, et laisse de côté ceux qu’elle a déjà. Le disque n’est pas modifié.')
    if resume.get('en_ligne'):
        n = resume['en_ligne']
        morceaux.append(f'{fichiers(n)} {"n’est" if n <= 1 else "ne sont"} qu’en ligne{ESPACE}: '
                        + ('téléchargez-le d’abord sur l’ordinateur pour l’avoir.' if n <= 1 else
                           'téléchargez-les d’abord sur l’ordinateur pour les avoir.'))
    return ' '.join(morceaux)


def _texte_place(libre, taille):
    if libre is None or not taille or taille <= libre - MARGE:
        return ''
    return (f'Ces fichiers font {taille_lisible(taille)} et la HAKO a {taille_lisible(max(0, libre - MARGE))} '
            f'de libre{ESPACE}: elle recopie ce qui tient.')


def phrase_fin(resultat, prenom, consigne):
    copies, deja = resultat.get('copies', 0), resultat.get('deja_la', 0)
    rates = resultat.get('illisibles', 0) + resultat.get('archives_illisibles', 0) + \
        resultat.get('dossiers_illisibles', 0)
    if copies == 0 and deja and not rates:
        phrase = (f'Ce fichier était déjà dans Mes fichiers de {prenom}.' if deja == 1 else
                  f'Tous ces fichiers étaient déjà dans Mes fichiers de {prenom}.')
    elif copies == 0 and not deja:
        phrase = f'Aucun fichier n’a pu être recopié chez {prenom}.'
    elif copies == 0:
        phrase = f'{fichiers(deja)} {"était déjà" if deja <= 1 else "étaient déjà"} chez {prenom}.'
    else:
        phrase = (f'C’est fait{ESPACE}: {fichiers(copies)} {"recopié" if copies <= 1 else "recopiés"} dans Mes '
                  f'fichiers de {prenom}.')
        if deja:
            phrase += f' {nombre(deja)} {"était déjà" if deja <= 1 else "étaient déjà"} dans la HAKO.'
    if resultat.get('pas_vus') and (copies or deja):
        phrase += (f' Mes fichiers ne les montre pas encore{ESPACE}: recommencez la recopie plus tard, la HAKO '
                   'saute ceux qu’elle a déjà et redemande à Nextcloud de les voir.')
    return phrase + complements(resultat) + photos_import.suite_retirer(QUOI, consigne)


def complements(resultat):
    """Ce qui n'a pas été recopié, et pourquoi (fin d'un travail, même quand rien n'a été recopié)."""
    phrase = ''
    if resultat.get('illisibles'):
        n = resultat['illisibles']
        phrase += (f' {fichiers(n)} {"ne se lit" if n <= 1 else "ne se lisent"} pas{ESPACE}: '
                   f'{"il est resté" if n <= 1 else "ils sont restés"} sur le disque.')
    if resultat.get('dossiers_illisibles'):
        n = resultat['dossiers_illisibles']
        phrase += (f' {"Un dossier du disque ne se lit" if n <= 1 else f"{nombre(n)} dossiers du disque ne se lisent"}'
                   f' pas{ESPACE}: {"ses" if n <= 1 else "leurs"} fichiers sont restés sur le disque.')
    if resultat.get('archives_illisibles'):
        n = resultat['archives_illisibles']
        quoi = ('Une archive de l’export ne s’ouvre' if n <= 1
                else f'{nombre(n)} archives de l’export ne s’ouvrent')
        phrase += f' {quoi} pas{ESPACE}: téléchargez-{"la" if n <= 1 else "les"} à nouveau.'
    if resultat.get('en_ligne'):
        n = resultat['en_ligne']
        phrase += (f' {fichiers(n)} {"n’était" if n <= 1 else "n’étaient"} qu’en ligne et '
                   f'{"n’a" if n <= 1 else "n’ont"} pas pu être {"recopié" if n <= 1 else "recopiés"}.')
    if resultat.get('medias'):
        n = resultat['medias']
        phrase += (f' {nombre(n)} {"photo ou vidéo est laissée" if n <= 1 else "photos et vidéos sont laissées"} '
                   'pour Mes photos.')
    if resultat.get('autres_takeout'):
        phrase += (' Les autres données de Google Takeout (Keep, Gmail…) restent dans l’archive, sur le '
                   'disque.')
    return phrase


# Ce que la lecture du disque a vu -------------------------------------------------------------------------

def a_des_fichiers(vue):
    resume = (vue or {}).get('fichiers') or {}
    return bool(resume.get('incomplet') or resume.get('sortes') or resume.get('documents'))


def montrees(ctx):
    """[(disque, vue)] des disques branchés lus qui portent des fichiers à recopier."""
    return [(d, v) for d, v in photos_import.disques_libres(ctx)
            if v and (v.get('etat') in photos_import.VUES or (v.get('etat') == photos_import.RANGEMENT
                                                                and v.get('range_fichiers')))
            and a_des_fichiers(v) and not v.get('ignore_fichiers')]


def _en_cours(cle):
    with _VERROU:
        return cle in _EN_COURS


# Cartes et actions -------------------------------------------------------------------------------------

def _actions(options, choix_photos):
    actions = []
    if options:
        champs = [{'id': 'qui', 'libelle': 'Chez qui', 'type': 'choix', 'options': options,
                   'aide': 'Les fichiers vont dans Mes fichiers de cette personne.'}]
        if choix_photos:
            champs.append({'id': 'quoi', 'libelle': 'Quoi', 'type': 'choix',
                           'options': [{'valeur': TOUT, 'libelle': 'Tous les fichiers'},
                                       {'valeur': DOCUMENTS, 'libelle': 'Tout sauf les photos et les vidéos'}],
                           'aide': 'Les photos et les vidéos peuvent aller dans Mes photos à la place.'})
        actions.append({'id': 'ranger', 'libelle': 'Recopier dans Mes fichiers de…', 'style': 'principal',
                        'confirmer': None, 'champs': champs})
    actions.append({'id': 'rien', 'libelle': 'Rien pour l’instant', 'style': 'normal', 'confirmer': None,
                    'champs': []})
    actions.append({'id': 'debrancher', 'libelle': 'Débrancher le disque', 'style': 'normal', 'confirmer': None,
                    'champs': []})
    return actions


def _carte(disque, vue, options, liste_lue, libre):
    base = {'id': f'{NOM}-{photos_import.ident_carte(disque.cle)}', 'rubrique': RUBRIQUE, 'ordre': ORDRE,
            'titre': titre_carte(vue), 'lignes': [], 'choix': [], 'elements': []}
    if _en_cours(disque.cle) or vue.get('etat') == photos_import.RANGEMENT:
        base.update(texte='La HAKO recopie les fichiers. Ne débranchez pas le disque.',
                    etat={'niveau': 'attente', 'phrase': 'Recopie en cours.'}, actions=[])
        return base
    resume = vue.get('fichiers') or {}
    texte = texte_carte(vue)
    place = _texte_place(libre, resume.get('octets', 0))
    if place:
        texte += ' ' + place
    if not liste_lue:
        texte += ' ' + MESSAGE_LISTE
    choix_photos = bool(resume.get('medias') or vue.get('photos') or vue.get('videos'))
    base.update(texte=texte, etat=None, actions=_actions(options, choix_photos))
    return base


def cartes(ctx):
    if ctx.immich is None:
        return []
    vues = montrees(ctx)
    if not vues:
        return []
    try:
        options, liste_lue = photos_import.options_personnes(ctx), True
    except Echec as erreur:
        ctx.journal(f'déménageur de fichiers : liste des personnes illisible ({erreur})')
        options, liste_lue = [], False
    libre = place_libre(ctx)
    return [_carte(d, v, options, liste_lue, libre) for d, v in vues]


def a_faire(ctx):
    """Sans prénom ni nom de fichier, depuis ce que la lecture a gardé en mémoire."""
    rendues = []
    for disque in list(ctx.disques.liste()):
        vue = photos_import.lecture(disque)
        if not vue or vue.get('ignore_fichiers') or vue.get('etat') not in photos_import.VUES \
                or not a_des_fichiers(vue) or _en_cours(disque.cle):
            continue
        rendues.append({'id': f'{NOM}-{photos_import.ident_carte(disque.cle)}', 'niveau': 'attente',
                        'titre': titre_carte(vue),
                        'texte': f'Ouvrez «{ESPACE}Gérer ma HAKO{ESPACE}» pour les recopier dans Mes fichiers.',
                        'lien': LIEN})
    return rendues


def _personne(ctx, qui):
    """(prénom affiché, identifiant de Nextcloud) de la personne choisie ; Refus sinon."""
    try:
        qui = str(uuid.UUID(qui))
    except ValueError:
        raise Refus(409, 'perime', MESSAGE_PERSONNE) from None
    try:
        utilisateurs = personnes.lire_utilisateurs(ctx)
        comptes = personnes.comptes_fichiers(ctx)
    except Echec as erreur:
        ctx.journal(f'déménageur de fichiers : liste des personnes illisible ({erreur})')
        raise Refus(503, 'fichiers', MESSAGE_LISTE) from None
    utilisateur = next((u for u in utilisateurs if u['id'] == qui), None)
    if utilisateur is None:
        raise Refus(409, 'perime', MESSAGE_PERSONNE)
    identifiant = utilisateur['email'].lower()
    if not personnes.compte_valide(identifiant) or identifiant not in comptes:
        raise Refus(409, 'perime', MESSAGE_PERSONNE)
    return personnes.libelle_personne(utilisateur, utilisateurs), identifiant


def agir(ctx, carte, action, element, champs):
    disque, vue = photos_import.trouver(ctx, carte, NOM)
    if action == 'rien':
        photos_import._noter(disque.cle, ignore_fichiers=True)      # les cartes des photos, elles, restent
        return {'message': MESSAGE_RIEN}
    if action == 'debrancher':
        return {'message': photos_import.ejecter(ctx, disque)}
    if action != 'ranger':
        raise Refus(404, 'inconnu', 'La HAKO ne connaît pas cette demande.')
    if not a_des_fichiers(vue):
        raise Refus(409, 'fichiers', MESSAGE_AUCUN)
    prenom, identifiant = _personne(ctx, champs.get('qui', ''))
    sans_medias = champs.get('quoi', TOUT) == DOCUMENTS
    dossier = nom_dossier_disque(disque)

    def fonction(avancement, arret):
        try:
            return recopier(ctx, disque, identifiant, prenom, dossier, sans_medias, avancement, arret)
        finally:
            with _VERROU:
                _EN_COURS.discard(disque.cle)
            photos_import._remettre(disque.cle)

    with _VERROU:
        if disque.cle in _EN_COURS:
            raise Refus(409, 'occupe', 'La HAKO recopie déjà les fichiers de ce disque.')
        _EN_COURS.add(disque.cle)
    # Les cartes des photos de ce disque se cachent pendant la recopie (pas de « Débrancher » au milieu).
    try:
        photos_import.marquer_rangement(disque.cle, demenagement=True, range_fichiers=True)
    except Refus:
        with _VERROU:
            _EN_COURS.discard(disque.cle)
        raise
    try:
        ctx.travaux.lancer(SORTE, TITRE, fonction, debrancher='Ne débranchez pas le disque.')
    except BaseException:
        with _VERROU:
            _EN_COURS.discard(disque.cle)
        photos_import._remettre(disque.cle)
        raise
    return {'message': MESSAGE_COMMENCE}


# Le travail ----------------------------------------------------------------------------------------------

def place_libre(ctx):
    """Octets libres du disque de la HAKO (là où Nextcloud range les fichiers) ; None s'il ne se mesure pas."""
    try:
        mesure = os.statvfs(ctx.chemins.nextcloud)
    except OSError:
        return None
    return mesure.f_bavail * mesure.f_frsize


def _dossier_personne(ctx, identifiant):
    """(descripteur du dossier « files » de la personne, (uid, gid) de Nextcloud) ; Refus s'il n'existe pas.
    Chaque dossier du chemin est ouvert dans le précédent sans suivre de lien, et le descripteur sert à tout
    le travail : un dossier remplacé par un lien pendant la recopie ne mène jamais l'écriture ailleurs."""
    if not personnes.compte_valide(identifiant):
        raise Refus(409, 'perime', MESSAGE_PERSONNE)
    try:
        descripteur = exports_fichiers.ouvrir_dossiers(ctx.chemins.nextcloud, ('html', 'data', identifiant, 'files'))
    except OSError:
        raise Refus(409, 'compte', MESSAGE_SANS_COMPTE) from None
    mesure = os.fstat(descripteur)
    return descripteur, (mesure.st_uid, mesure.st_gid)


def nom_d_arrivee(sorte, ouverte, dossier_disque):
    """Le dossier de Mes fichiers où va une source : celui du disque ; le nom du dossier de synchronisation
    (« OneDrive - Personal » et « OneDrive - Travail » restent séparés) ; sinon celui du service."""
    if sorte == exports_fichiers.DISQUE:
        return dossier_disque
    source = getattr(ouverte, 'source', None)
    if source is not None and source.genre == exports_fichiers.DOSSIER:
        dernier = source.chemin.rsplit('/', 1)[-1]
        # Pas iCloud Drive : « iCloud Drive 2 » ou « (Archive) » sont des morceaux du même export.
        if sorte != exports_fichiers.ICLOUD_DRIVE and (exports_fichiers.sorte_dossier(dernier, None) == sorte or (
                exports_fichiers.EQUIPE_DROPBOX.match(dernier) and sorte == exports_fichiers.DROPBOX)):
            return exports_fichiers.nom_pour_nextcloud(dernier)
    return exports_fichiers.NOMS[sorte]


def _voir(ctx, identifiant, dossiers):
    """occ files:scan sur les dossiers recopiés ; vrai si Nextcloud les a tous vus."""
    vus = True
    for dossier in dossiers:
        try:
            personnes.occ(ctx, 'files:scan', f'--path=/{identifiant}/files/{dossier}', quoi='analyse des fichiers',
                          delai=DELAI_SCAN)
        except Echec as erreur:
            ctx.journal(f'déménageur de fichiers : fichiers pas encore vus par Nextcloud ({erreur})')
            vus = False
    return vus


def recopier(ctx, disque, identifiant, prenom, dossier_disque, sans_medias, avancement, arret,
             monte=os.path.ismount):
    """Le travail « demenagement_fichiers » : lecture seule, recopie, Nextcloud, éjection."""
    avancement(etape='Lecture', phrase=PHRASE_LECTURE)
    destination, proprietaire = _dossier_personne(ctx, identifiant)
    try:
        point = ctx.disques.monter(disque, ecriture=False)
    except ErreurDisque as erreur:
        os.close(destination)
        ctx.journal(f'déménageur de fichiers : ouverture impossible ({erreur.detail or "disque"})')
        raise Refus(409, 'disque', erreur.message) from None
    except BaseException:
        os.close(destination)
        raise
    ejecte, parti, ouvertes, faits = False, [], [], []
    compte = {'total': 0}             # fichiers à recopier : grandit quand une archive intérieure est ouverte
    resultat = {'copies': 0, 'deja_la': 0, 'illisibles': 0, 'renommes': 0, 'octets': 0, 'en_ligne': 0,
                'medias': 0, 'archives_illisibles': 0, 'dossiers_illisibles': 0, 'autres_takeout': 0,
                'pas_vus': False}
    ouvert = [True]                   # le descripteur destination, fermé une seule fois
    non_lus = [0]                     # fichiers et dossiers du disque qui ne se lisent pas, vus en listant

    def arret_ou_parti():
        if arret():
            return True
        if not photos_import.toujours_la(ctx, disque, point, monte):
            parti.append(True)
            return True
        return False

    def finir():
        for _, ouverte in ouvertes:
            if ouverte is not None:
                ouverte.fermer()
        ouvertes.clear()
        if ouvert:
            ouvert.clear()
            with contextlib.suppress(OSError):
                os.close(destination)
        # Le disque d'abord : il peut être débranché pendant que Nextcloud regarde les fichiers.
        ejecte_ = photos_import._finir(ctx, disque)
        # Jamais de quoi défaire la recopie ni la consigne du disque : erreurs notées, pas relevées.
        try:
            if faits:
                # Même sans fichier recopié cette fois : une recopie d'avant n'a peut-être pas été vue.
                avancement(etape='Nextcloud', phrase=PHRASE_SCAN, debrancher='' if ejecte_ else None)
                resultat['pas_vus'] = not _voir(ctx, identifiant, faits)
        except Exception as erreur:
            ctx.journal(f'déménageur de fichiers : Nextcloud pas prévenu ({type(erreur).__name__})')
            resultat['pas_vus'] = True
        try:
            if resultat['copies']:
                ctx.historique('fichiers recopiés depuis un disque', fichiers=resultat['copies'],
                               deja_la=resultat['deja_la'], octets=resultat['octets'])
        except Exception as erreur:
            ctx.journal(f'déménageur de fichiers : historique pas écrit ({type(erreur).__name__})')
        return ejecte_

    def reporter(rangement):
        faits[:] = rangement.arrivees
        resultat.update({k: rangement.nombres[k] for k in ('copies', 'deja_la', 'renommes', 'octets')})
        resultat['illisibles'] = rangement.nombres['illisibles'] + non_lus[0]

    try:
        if not monte(str(point)):
            raise Refus(409, 'disque', OUVERTURE)
        if photos_import.porte_marque_secours(point):
            raise Refus(409, 'secours', photos_import.MESSAGE_SECOURS)
        photos = photos_import.reconnaitre_export(point, arret_ou_parti, lambda: False)
        trouve = exports_fichiers.reconnaitre(point, arret_ou_parti, photos)
        ouvertes.extend(exports_fichiers.ouvrir(point, trouve, photos, sans_medias))
        resultat['archives_illisibles'] = sum(1 for _, o in ouvertes if o is None)
        listes = []
        for sorte, ouverte in ouvertes:
            entrees = ouverte.entrees(arret_ou_parti) if ouverte is not None else []
            if ouverte is not None:
                resultat['en_ligne'] += ouverte.en_ligne
                resultat['medias'] += ouverte.medias
                non_lus[0] += getattr(ouverte, 'illisibles', 0)
                resultat['dossiers_illisibles'] += getattr(ouverte, 'dossiers_illisibles', 0)
                resultat['autres_takeout'] += getattr(ouverte, 'autres', 0)
            nom = nom_d_arrivee(sorte, ouverte, dossier_disque)
            if entrees or getattr(ouverte, 'internes', None):
                listes.append((nom, ouverte, entrees))
        total = sum(len(e) + len(getattr(o, 'internes', ())) for _, o, e in listes)
        compte['total'] = total
        octets = sum(x.taille for _, _, e in listes for x in e)
        resultat['illisibles'] = non_lus[0]
        if not total:
            if arret_ou_parti():
                raise Interruption()
            ejecte = finir()
            consigne = photos_import.consigne_disque(ctx, disque, ejecte)
            reste = {k: resultat[k] for k in ('illisibles', 'dossiers_illisibles', 'archives_illisibles', 'en_ligne',
                                              'medias') if resultat[k]}
            return {'phrase': MESSAGE_AUCUN + complements(resultat) + photos_import.suite_retirer(QUOI, consigne),
                    'nombres': reste, 'debrancher': consigne}
        place = {'libre': place_libre(ctx), 'depuis': 0}
        if place['libre'] is not None and place['libre'] < MARGE:
            raise Refus(507, 'place', MESSAGE_PLEINE)

        def tient(taille):
            if place['libre'] is None:
                return True
            if place['libre'] - place['depuis'] - taille >= MARGE and place['depuis'] < MESURE_PLACE:
                place['depuis'] += taille
                return True
            place['libre'], place['depuis'] = place_libre(ctx), taille
            return place['libre'] is None or place['libre'] - taille >= MARGE

        rangement = exports_fichiers.Rangement(avancement, arret_ou_parti, proprietaire, total, octets, tient,
                                               etape=ETAPE)
        compte['rangement'] = rangement
        try:
            for nom, ouverte, entrees in listes:
                arrivee = rangement.ranger(destination, nom, ouverte, entrees)['arrivee']
                for interne in getattr(ouverte, 'internes', ()):
                    if not tient(interne.taille):
                        raise exports_fichiers.Plein()
                    with exports_fichiers.ouvrir_interne(ouverte, interne, ctx.chemins.nextcloud,
                                                         arret_ou_parti) as sous:
                        rangement.fait += 1
                        if sous is None:
                            resultat['archives_illisibles'] += 1
                            continue
                        dedans = sous.entrees(arret_ou_parti)
                        resultat['en_ligne'] += sous.en_ligne
                        rangement.total += len(dedans)
                        compte['total'] = rangement.total
                        rangement.ranger(destination, arrivee, sous, dedans)
        except exports_fichiers.Plein:
            reporter(rangement)
            ejecte = finir()
            consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
            fait = fichiers(resultat['copies'] + resultat['deja_la'])
            phrase = PLEIN.format(e=ESPACE, fait=fait, total=nombre(compte['total']))
            raise avec_consigne(Refus(507, 'place', phrase + photos_import.suite_retirer(QUOI, consigne)),
                                consigne) from None
        finally:
            reporter(rangement)
        ejecte = finir()
    except Interruption:
        if not ejecte:
            ejecte = finir()
        if parti:
            texte = photos_import.PLUS_LU.format(quoi=QUOI) + (MESSAGE_PARTI if not resultat['copies'] else
                                                               'Les fichiers déjà recopiés le restent.')
        elif compte['total']:
            texte = ARRET.format(e=ESPACE, fait=fichiers(resultat['copies'] + resultat['deja_la']),
                                 total=nombre(compte['total']))
        else:
            texte = f'Arrêté à votre demande. {MESSAGE_PARTI}'
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        raise avec_consigne(Interruption(texte + photos_import.suite_retirer(QUOI, consigne)), consigne) from None
    except ErreurCopie as erreur:
        if not ejecte:
            ejecte = finir()
        ctx.journal(f'déménageur de fichiers : recopie arrêtée ({erreur.cause})')
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        raise avec_consigne(Refus(507, 'place', erreur.message + photos_import.suite_retirer(QUOI, consigne)),
                            consigne) from None
    except Refus as refus:
        if hasattr(refus, 'debrancher'):
            raise
        if not ejecte:
            ejecte = finir()
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        if consigne == DEBRANCHER_NON:
            raise avec_consigne(Refus(refus.statut, refus.code, photos_import.phrase_pas_ferme(refus.message, QUOI),
                                      **refus.plus), consigne) from None
        raise avec_consigne(refus, consigne)
    except Exception as erreur:
        if not ejecte:
            ejecte = finir()
        consigne = photos_import.consigne_disque(ctx, disque, ejecte, parti)
        if consigne is None:
            raise
        ctx.journal(f'déménageur de fichiers : recopie pas allée au bout ({type(erreur).__name__})')
        raise avec_consigne(Refus(500, 'rate', PHRASE_RATE + photos_import.suite_retirer(QUOI, consigne)),
                            consigne) from None
    except BaseException:
        if not ejecte:
            finir()
        raise
    consigne = photos_import.consigne_disque(ctx, disque, ejecte)
    nombres = {k: resultat[k] for k in ('copies', 'deja_la', 'illisibles', 'en_ligne', 'medias')}
    return {'phrase': phrase_fin(resultat, prenom, consigne), 'nombres': nombres, 'debrancher': consigne}
