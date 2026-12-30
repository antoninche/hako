"""Les modules de « Gérer ma HAKO » : liste fixe et rubriques de l'écran (conception, § 3).

Pas de chargement dynamique de fichiers : un module n'existe que s'il est importé et rangé dans
MODULES ci-dessous. Le dossier modules/ est dans sys.path (gestion.py, tests/gestion/commun.py) :
un module s'importe par son nom court (« import personnes »), et ses voisins de même ; jamais par
« modules.personnes », qui en ferait une seconde copie. Un nom déjà pris par la bibliothèque
standard ou par gestion/ (session, travaux, disques…) masquerait le module : à éviter.

Ce qu'un module définit (fichier modules/<nom>.py) :
  NOM = 'personnes'          nom court, lettres minuscules, chiffres et _ ; ses cartes s'appellent
                             « personnes » ou « personnes-… », ses réglages « personnes.… »
  RUBRIQUE = 'personnes'     facultatif : rubrique de la carte « ne répond pas » si cartes() échoue
  def cartes(ctx) -> list[dict]                           session ouverte : les cartes du module
  def agir(ctx, carte, action, element, champs) -> dict   {'message', 'fiche'?, 'travail'?}
  def choisir(ctx, carte, choix, valeur) -> dict          facultatif ; sinon le socle range la
                                                          valeur (True / False) sous « <NOM>.<choix> »
  def a_faire(ctx) -> list[dict]                          facultatif ; sans session : jamais de prénom
  def veille(ctx, maintenant) -> None                     facultatif ; une fois par minute
  def disque_branche(ctx, disque) -> None                 facultatif ; un disque USB vient d'apparaître
carte, action, element et choix sont les identifiants reçus de la page (textes) ; le socle a déjà
vérifié qu'ils figurent dans ce que cartes() rend, et que champs ne contient que les champs
déclarés par l'action, tous présents (texte vide pour un champ que la page n'a pas envoyé ; pour
un champ « choix », une des options, dont les valeurs sont donc des textes). Identifiant d'une
carte : lettres minuscules, chiffres, « - » et « _ » (80 au plus) ; d'un choix : lettres
minuscules, chiffres et « _ » (40 au plus). Une carte qui ne s'écrit pas en JSON (date, chemin…)
n'est pas montrée.
Refus vient de contexte.py (« from contexte import Refus »), Interruption de travaux.py.

À savoir en écrivant un module :
  - il peut être appelé par plusieurs fils à la fois (une requête par fil, la veille, les travaux) ;
  - ctx.immich (le jeton de la personne responsable) ne vaut que le temps de la session, 10 minutes
    sans rien faire au plus : un travail long agit avec ctx.immich_cle, jamais avec ctx.immich ;
  - veille et disque_branche tournent dans le fil de veille, qui voit aussi les disques toutes les
    3 s : rendre la main vite, et lancer ce qui est long par ctx.travaux.lancer ;
  - une minute de veille peut manquer (veille lente, heure de la box corrigée) : une tâche « vers
    3 h » compare l'heure à sa dernière exécution (gardée dans ctx.reglages), jamais à 3 h 00 pile ;
  - disque_branche est aussi appelé, au démarrage du service, pour chaque disque déjà branché ;
  - a_faire est appelé à chaque lecture de la page d'accueil, sans mot de passe ni frein : rendre
    vite, sans rien de lent (ni Immich, ni smartctl) ; garder plutôt ce qu'a vu la veille ;
  - titre d'un travail, avancement et cartes « À faire » se lisent sans mot de passe, sur la page
    d'accueil : jamais de prénom ni de nom de fichier ; la phrase de fin d'un travail, elle, n'est
    montrée qu'à la personne responsable ;
  - la copie de secours est le module NOM = 'copie', et ses copies sont des travaux de sorte
    « copie » : la page d'accueil montre la date de la dernière qui est allée au bout.
"""

# Les cinq rubriques, dans l'ordre de l'écran : identifiant (adresse /gerer/#<id>), titre, phrase.
RUBRIQUES = (
    ('copie', 'Copie de secours',
     'Une deuxième copie de vos photos et de vos fichiers, sur un disque à vous.'),
    ('personnes', 'Les personnes',
     'Ajouter quelqu’un, donner un nouveau mot de passe, connecter un téléphone, retirer quelqu’un.'),
    ('photos', 'Photos', 'Ranger les photos d’une carte ou de Google et d’Apple, faire une clé souvenir, un '
     'cadre photo.'),
    ('fichiers', 'Fichiers', 'Recopier les fichiers d’un disque ou d’un service en ligne, la place prise '
     'par chacun, la corbeille.'),
    ('hako', 'Ma HAKO', 'Santé du disque, chaleur, éteindre, aide.'),
)

# Les modules, dans l'ordre où leurs cartes sont demandées (et où disque_branche est appelé : la
# copie de secours avant les photos). Importés par leur nom court (voir plus haut).
import copie  # noqa: E402
import personnes  # noqa: E402
import telephones  # noqa: E402
import photos_import  # noqa: E402
import photos_demenager  # noqa: E402
import photos_famille  # noqa: E402
import photos_invites  # noqa: E402
import photos_cadre  # noqa: E402
import photos_export  # noqa: E402
import fichiers  # noqa: E402
import fichiers_demenager  # noqa: E402
import sante  # noqa: E402
import boitier  # noqa: E402
import mises_a_jour  # noqa: E402

MODULES = (copie, personnes, telephones, photos_import, photos_demenager, photos_famille, photos_invites,
           photos_cadre, photos_export, fichiers, fichiers_demenager, sante, boitier, mises_a_jour)
