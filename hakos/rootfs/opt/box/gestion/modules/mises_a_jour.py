"""« Mises à jour » : voir la version, lancer une mise à jour, régler la recherche (P13).

Module de « Gérer ma HAKO » (modules/__init__.py), rubrique « hako ». Une carte, « mises_a_jour » :
la version installée, la version prête (notes, taille, durée), le dernier résultat, deux choix et
deux actions. Le module ne fait rien lui-même : il dépose une demande dans /var/lib/hakos-maj, que
le service root hakos-maj (maj/maj.py) revérifie contre l'index signé avant de l'appliquer.
  installer  écrit demande.json {version, origine « responsable », le} ; la session de la personne
             responsable (mot de passe vérifié par le socle) est la seule preuve demandée (décision 3) ;
  chercher   écrit demande-recherche : hakos-maj-chercher lit l'index tout de suite.
Les choix vont dans maj/reglages.json, que le service lit :
  chaque_jour    chercher une nouvelle version chaque jour (décision 2 : oui par défaut) ;
  securite_auto  installer seuls, la nuit, les correctifs de sécurité (CRA, préparé : non par défaut).
L'état vient de maj/public/etat.json, écrit par le service (versions, étape, mots fixes, jamais de
prénom) et servi tel quel à http://hako.local/api/maj ; un choix y est reporté tout de suite, pour que
la page d'accueil le montre sans attendre le service (qui le relit de reglages.json à chaque écriture).
"""

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from contexte import ESPACE, Refus

NOM = 'mises_a_jour'
RUBRIQUE = 'hako'
CARTE = 'mises_a_jour'
TITRE = 'Mises à jour'
MESSAGE_INCONNU = 'La HAKO ne connaît pas cette demande.'
MESSAGE_OCCUPEE = 'Une mise à jour est déjà en cours. Suivez-la sur la page d’accueil.'
MESSAGE_AUCUNE = 'Il n’y a pas de mise à jour à installer.'
MESSAGE_LANCEE = ('L’installation commence. Vous pouvez fermer cette page : elle continue. Suivez-la '
                  'sur la page d’accueil, http://hako.local.')
MESSAGE_CHERCHE = 'La HAKO regarde s’il existe une nouvelle version. Revenez dans une minute.'


# À part de /var/lib/hakos (au compte hakos-assistant) : root seulement, jusqu'au bout du chemin.
DOSSIER = '/var/lib/hakos-maj'


def dossier(ctx):
    return Path(os.environ.get('HAKOS_MAJ', DOSSIER))


def lire(chemin):
    try:
        lu = json.loads(Path(chemin).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return lu if isinstance(lu, dict) else {}


def ecrire(chemin, donnees, mode=0o600):
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    descripteur, provisoire = tempfile.mkstemp(dir=chemin.parent, prefix=f'.{chemin.name}.')
    try:
        with os.fdopen(descripteur, 'w', encoding='utf-8') as fichier:
            json.dump(donnees, fichier, ensure_ascii=False)
            fichier.flush()
            os.fsync(fichier.fileno())
        os.chmod(provisoire, mode)
        os.replace(provisoire, chemin)
    except BaseException:
        Path(provisoire).unlink(missing_ok=True)
        raise


def taille_lisible(octets):
    if not isinstance(octets, int) or octets <= 0:
        return None
    if octets >= 1000 ** 3:
        return f'{octets / 1000 ** 3:.1f}'.replace('.', ',') + f'{ESPACE}Go'
    return f'{max(1, round(octets / 1000 ** 2))}{ESPACE}Mo'


def reglages(ctx):
    lus = lire(dossier(ctx) / 'reglages.json')
    return {'chaque_jour': lus.get('chaque_jour') is not False, 'securite_auto': lus.get('securite_auto') is True}


def phrase(etat):
    """(niveau, phrase) de la carte, d'après l'état écrit par le service."""
    sorte = etat.get('etat')
    proposee = etat.get('proposee') if isinstance(etat.get('proposee'), dict) else None
    if sorte == 'en_cours':
        return 'attente', f'Installation en cours de la version {etat.get("cible") or ""}. Ne débranchez pas la HAKO.'
    if sorte == 'revenue':
        return 'attention', (f'La dernière mise à jour n’a pas pu aller au bout. La HAKO est revenue à la '
                             f'version {etat.get("revenue_a") or ""}. Rien n’est perdu.')
    if sorte == 'erreur':
        return 'probleme', etat.get('message') or 'La dernière mise à jour a eu un problème. Écrivez-nous.'
    if sorte == 'refusee' and etat.get('message'):
        return 'attention', etat['message']
    if proposee and sorte in ('prete', 'refusee'):
        return 'attention', f'Une mise à jour est prête{ESPACE}: version {proposee.get("version")}.'
    return 'ok', 'Votre HAKO est à jour.'


def cartes(ctx):
    if ctx.immich is None:
        return []
    etat = lire(dossier(ctx) / 'public' / 'etat.json')
    choix = reglages(ctx)
    niveau, texte_etat = phrase(etat)
    proposee = etat.get('proposee') if isinstance(etat.get('proposee'), dict) else None
    lignes = [{'libelle': 'Version installée', 'valeur': str(etat.get('version') or '—')}]
    derniere = etat.get('derniere') if isinstance(etat.get('derniere'), dict) else None
    if derniere and derniere.get('version'):
        lignes.append({'libelle': 'Dernière mise à jour', 'valeur': str(derniere['version'])})
    recherche = etat.get('recherche') if isinstance(etat.get('recherche'), dict) else None
    if recherche and recherche.get('resultat') not in (None, 'ok') and recherche.get('message'):
        lignes.append({'libelle': 'Dernière recherche', 'valeur': str(recherche['message'])})
    actions = []
    texte = ('La HAKO demande chaque jour s’il existe une nouvelle version. Elle n’envoie ni photo, ni '
             'fichier, ni nom. Rien ne s’installe sans vous.')
    if proposee and etat.get('etat') in ('prete', 'refusee', 'revenue'):
        taille = taille_lisible(proposee.get('taille'))
        notes = str(proposee.get('notes') or '')
        texte = (f'{notes} {taille + ". " if taille else ""}Pendant l’installation, environ 10{ESPACE}minutes, '
                 'les photos et les fichiers ne s’ouvrent pas. Une copie de sécurité est faite avant : si '
                 'quelque chose se passe mal, la HAKO revient seule à la version d’avant, sans rien perdre.'
                 ).strip()
        actions.append({'id': 'installer', 'libelle': 'Installer maintenant', 'style': 'normal', 'champs': [],
                        'confirmer': {'titre': f'Installer la version {proposee.get("version")}',
                                      'texte': ('Les photos et les fichiers ne s’ouvriront pas pendant '
                                                'environ 10 minutes. Ne débranchez pas la HAKO.'),
                                      'bouton': 'Installer'}})
    if etat.get('etat') != 'en_cours':
        actions.append({'id': 'chercher', 'libelle': 'Chercher maintenant', 'style': 'normal', 'champs': [],
                        'confirmer': None})
    return [{'id': CARTE, 'rubrique': RUBRIQUE, 'ordre': 5, 'titre': TITRE, 'texte': texte,
             'etat': {'niveau': niveau, 'phrase': texte_etat}, 'lignes': lignes, 'elements': [],
             'actions': actions,
             'choix': [{'id': 'chaque_jour', 'titre': 'Chercher les mises à jour chaque jour',
                        'aide': ('La HAKO demande seulement s’il existe une nouvelle version. GitHub, qui '
                                 'garde la liste, voit l’adresse internet de la maison.'),
                        'valeur': choix['chaque_jour'], 'conseil': f'Conseillé. Par défaut{ESPACE}: oui.'},
                       {'id': 'securite_auto', 'titre': 'Installer seuls les correctifs de sécurité, la nuit',
                        'aide': ('Quand une version corrige une faille, la HAKO l’installe la nuit, entre 2 et '
                                 '6 heures, avec la même copie de sécurité.'),
                        'valeur': choix['securite_auto'], 'conseil': f'Par défaut{ESPACE}: non.'}]}]


def agir(ctx, carte, action, element, champs):
    if carte != CARTE or ctx.immich is None:
        raise Refus(404, 'inconnu', MESSAGE_INCONNU)
    ici = dossier(ctx)
    etat = lire(ici / 'public' / 'etat.json')
    if etat.get('etat') == 'en_cours' or (ici / 'journal.json').exists() or (ici / 'demande.json').exists():
        raise Refus(409, 'occupee', MESSAGE_OCCUPEE)
    if action == 'chercher':
        ici.mkdir(parents=True, exist_ok=True)
        (ici / 'demande-recherche').touch()
        return {'message': MESSAGE_CHERCHE}
    if action == 'installer':
        proposee = etat.get('proposee') if isinstance(etat.get('proposee'), dict) else None
        if not proposee or not isinstance(proposee.get('version'), str):
            raise Refus(409, 'aucune', MESSAGE_AUCUNE)
        ecrire(ici / 'demande.json', {'version': proposee['version'], 'origine': 'responsable',
                                      'le': datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')})
        ctx.historique('mise à jour lancée')
        return {'message': MESSAGE_LANCEE}
    raise Refus(404, 'inconnu', MESSAGE_INCONNU)


def choisir(ctx, carte, choix, valeur):
    if carte != CARTE or choix not in ('chaque_jour', 'securite_auto') or ctx.immich is None:
        raise Refus(404, 'inconnu', MESSAGE_INCONNU)
    ici = dossier(ctx)
    lus = lire(ici / 'reglages.json')
    lus[choix] = bool(valeur)
    ecrire(ici / 'reglages.json', lus)
    public = lire(ici / 'public' / 'etat.json')
    public[choix] = bool(valeur)
    ecrire(ici / 'public' / 'etat.json', public, 0o644)
    if choix == 'chaque_jour':
        return {'message': 'C’est noté. La HAKO cherchera chaque jour.' if valeur else
                'C’est noté. La HAKO ne cherchera plus seule : pensez à « Chercher maintenant ».'}
    return {'message': 'C’est noté. Les correctifs de sécurité s’installeront seuls, la nuit.' if valeur else
            'C’est noté. Rien ne s’installera sans vous.'}
