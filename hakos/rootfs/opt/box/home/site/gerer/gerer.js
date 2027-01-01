/*
 * « Gérer ma HAKO » (http://hako.local/gerer/) : la page de la personne responsable.
 *
 * Elle ne parle qu'au service hakos-gestion, par /api/gestion/ (politique de contenu :
 * connect-src 'self'). Le service décrit les rubriques et leurs cartes en JSON
 * (docs/chantier/conception.md, § 2.2 et 3) ; la page les dessine, sans rien savoir de ce que fait
 * chaque carte. Aucun texte reçu n'est lu comme du HTML (textContent seulement), aucun style n'est
 * posé par le script.
 *
 * Le jeton de la session (en-tête X-Hako-Session) reste dans la mémoire de la page : ni cookie,
 * ni stockage. Recharger la page, ou la quitter, ferme la session. Chaque POST et chaque DELETE
 * porte X-Requested-With: hako. GET /travail, relu toutes les 2 s pendant un travail, part avec le
 * jeton (le service rend alors la phrase de fin) mais ne compte pas comme un geste : le service ne
 * prolonge pas la session pour lui, la page non plus. Sans session, la fin d'un travail n'a pas sa
 * phrase, mais sa consigne fixe (« debrancher » : oui ou non) : « Ne débranchez pas encore le
 * disque » reste à l'écran quand la session finit avant une longue copie. Après un rechargement, seule
 * une fin récente (FIN_RECENTE) qui dit « Ne débranchez pas encore » (consigne « non ») est remontrée,
 * jusqu'à « Fermer ce message » : un « Vous pouvez débrancher » remontré chaque matin, après la copie
 * de nuit, ferait débrancher le disque de secours qui doit rester branché pour elle. La dernière fin
 * en « non » (« attente ») passe avant toute fin plus récente d'un autre travail. Après le mot de
 * passe, GET /travail est relu pour montrer sa phrase entière. Une fois le disque débranché sans risque
 * (« Débrancher le disque », ou disque parti), le service oublie la consigne : la fin n'est plus montrée.
 * Tant qu'une session est ouverte et que la page se voit, GET /resume est relu toutes les 5 s, sans
 * jeton ; si son nombre « changement » a bougé (disque branché, travail commencé ou fini, « À faire »
 * changé), la vue est relue avec X-Hako-Relecture: auto, qui ne prolonge pas la session non plus.
 * Une action peut donner un fichier à enregistrer (« telecharger ») : lien <a download> vers une
 * adresse blob: faite par la page (la politique de contenu ne règle pas les téléchargements), et le
 * texte dans une boîte à copier. Une fiche peut porter un QR code (« qr »), dessiné dans un <canvas>.
 * Une fiche « secret » (QR code de connexion d'un téléphone) ne s'imprime pas (bouton caché, QR code
 * masqué à l'impression) et se ferme quand la session finit.
 * La rubrique ouverte est dans l'adresse (/gerer/#copie) : la flèche de retour marche.
 *
 * Quand la HAKO refuse ou ne répond pas, la phrase dit ce qui s'est passé et quoi vérifier, et des
 * boutons proposent la suite (remedes) : « Réessayer » (la même demande, quand la refaire ne change
 * rien de plus), « Mettre la page à jour » (une action dont on ne sait pas si elle est faite : la vue
 * relue le montre ; jamais un rechargement, qui fermerait la session), « Demander de l'aide » (la
 * carte du rapport pour notre équipe, sinon « Nous écrire »). Chaque appel a un délai (DELAI_LECTURE,
 * DELAI_ACTION) : un Wi-Fi perdu en route ne laisse pas la page attendre sans fin.
 * Une grosse action (« annulable » dans sa carte : retirer quelqu'un, effacer un disque, éteindre…)
 * part après un compte à rebours de DECOMPTE secondes, avec « Annuler » (bande #annuler) : annulée,
 * elle n'est jamais envoyée. Seul « Annuler » (ou Échap) l'annule : la personne reste libre de changer
 * de rubrique, de passer à une autre application ou de quitter la page. Page cachée ou quittée pendant
 * le compte : l'action part tout de suite, en keepalive pour aller au bout même si la page se ferme.
 * Icônes : Heroicons 2.2.0 (MIT, licences/heroicons-LICENSE.txt), dessinées par le script dans la
 * page, sans fichier à charger. Vibration courte (Android seulement : Safari sur iPhone n'en a pas)
 * pour une action faite ou refusée, jamais pour une lecture.
 */
'use strict';

const $ = (id) => document.getElementById(id);
const ESPACE = '\u00a0';
const API = '/api/gestion/';
const RELECTURE_TRAVAIL = 2000;        // ms, pendant un travail
const RELECTURE_APRES_ECHEC = 5000;    // ms, si la HAKO n'a pas répondu pendant un travail
const VERIFICATION_SESSION = 10_000;   // ms, fin de session vue par la page
const RELECTURE_CHANGEMENT = 5000;     // ms, GET /resume tant que la session est ouverte et la page vue
const QR_MIN = 21;                     // lignes d'un QR code, marge comprise (comme gestion.py)
const QR_MAX = 177;
const PIXELS_QR = 8;                   // pixels de la toile par point du QR code : net à l'impression
const LONGUEUR_CHAMP = 200;            // comme le service (champs_valides)
const FIN_RECENTE = 12 * 3600 * 1000;  // ms : fin d'un travail sur un disque remontrée après un rechargement
const DELAI_LECTURE = 15_000;          // ms : GET /resume et /travail sans réponse, la HAKO ne répond pas
const DELAI_ACTION = 65_000;           // ms : nginx répond 504 à 60 s ; au-delà, la connexion est perdue
const ATTENTE_MONTREE = 700;           // ms : « La HAKO s'en occupe… »
const ATTENTE_LONGUE = 10_000;         // ms : « C'est plus long que d'habitude »
const DECOMPTE = 3;                    // secondes avant qu'une grosse action parte (« Annuler »)
const REUSSITE = 2500;                 // ms : la coche reste sur le bouton d'une action faite
const ANNULE_MONTRE = 3500;            // ms : « Annulé : rien n'a été fait. »
const CARTE_RAPPORT = 'boitier-rapport';   // le rapport pour notre équipe (modules/boitier.py)
const ADRESSE_CONTACT = 'https://antoninche.github.io/hako/contact/';
const nombre = new Intl.NumberFormat('fr-FR');
const jour = new Intl.DateTimeFormat('fr-FR', { dateStyle: 'long' });
const grandEcran = window.matchMedia('(min-width: 56rem)');
const toucher = window.matchMedia('(pointer: coarse)');
const mouvementReduit = window.matchMedia('(prefers-reduced-motion: reduce)');

const TEXTES = {
	vide: 'Tapez le mot de passe de la personne responsable, tel qu’il est écrit sur votre fiche.',
	faux: 'Ce n’est pas ce mot de passe. Comparez avec votre fiche, mot par mot, sans oublier les tirets (-).',
	encoreFaux: 'Toujours pas. Le mot de passe a peut-être changé depuis votre fiche. Demandez à la '
		+ 'personne responsable, ou écrivez-nous.',
	frein: (attente) => `Trop d’essais à la suite. Par sécurité, attendez ${attente} avant de réessayer.`,
	verification: 'Vérification…',
	oubliOuvert: (minutes) => `Le bouton a été appuyé. Pendant encore ${minutes} minute${minutes > 1 ? 's' : ''}, `
		+ 'vous pouvez donner un nouveau mot de passe à la personne responsable. L’ancien ne marchera plus.',
	oubliPasVu: 'La HAKO n’a pas vu d’appui. Appuyez une fois, brièvement, sur le bouton de la box, puis '
		+ 'réessayez.',
	continuer: 'Continuer',
	expiree: 'Pour continuer, tapez de nouveau le mot de passe de la personne responsable.',
	terminee: 'C’est terminé. Pour agir de nouveau, tapez le mot de passe de la personne responsable.',
	// Une action, un choix arrivés après la fin de la session : le service les a refusés avant tout.
	expireeAction: `Vous n’agissiez plus comme personne responsable${ESPACE}: rien n’a été fait. Tapez de `
		+ 'nouveau le mot de passe de la personne responsable, puis recommencez.',
	relance: 'La HAKO relance cette partie. Réessayez dans une minute.',
	lente: 'La HAKO n’a pas répondu à temps. Attendez une minute, puis réessayez.',
	// Une action sans réponse a peut-être été faite : la refaire en ajouterait une deuxième.
	lenteAction: `La HAKO n’a pas répondu à temps. Elle a peut-être fini quand même${ESPACE}: attendez une `
		+ 'minute, puis mettez la page à jour pour le voir.',
	reseau: 'La HAKO ne répond pas. Vérifiez que cet appareil est relié au Wi-Fi de la maison, puis réessayez.',
	reseauAction: 'La HAKO ne répond pas. Vérifiez que cet appareil est relié au Wi-Fi de la maison, puis '
		+ `mettez la page à jour${ESPACE}: vous verrez si c’est fait.`,
	inconnu: 'La HAKO n’a pas pu le faire. Réessayez dans un instant.',
	aJour: 'La page est à jour. Regardez si c’est fait avant de recommencer.',
	aideRapport: `Préparez ce rapport, puis envoyez-le-nous avec «${ESPACE}Nous écrire${ESPACE}», en bas de la `
		+ 'page. Dites-nous ce que vous faisiez quand c’est arrivé.',
	reessayer: 'Réessayer',
	mettreAJour: 'Mettre la page à jour',
	demanderAide: 'Demander de l’aide',
	nousEcrire: 'Nous écrire',
	fait: 'C’est fait.',
	attente: 'La HAKO s’en occupe…',
	attenteLongue: 'C’est plus long que d’habitude. La HAKO s’en occupe encore.',
	decompte: (quoi, n) => `${quoi} dans ${n}${ESPACE}seconde${n > 1 ? 's' : ''}`,
	decompteLu: (quoi, n) => `${quoi} dans ${n}${ESPACE}secondes. Pour l’empêcher, touchez «${ESPACE}Annuler${ESPACE}».`,
	annule: `Annulé${ESPACE}: rien n’a été fait.`,
	annuleSession: `Annulé${ESPACE}: vous n’agissiez plus comme personne responsable. Rien n’a été fait.`,
	taper: (mot) => `Pour confirmer, tapez «${ESPACE}${mot}${ESPACE}».`,
	taperFaux: (mot) => `Ce n’est pas tout à fait ça. Tapez «${ESPACE}${mot}${ESPACE}», comme écrit au-dessus.`,
	ficheGardee: 'Cochez la case une fois la fiche imprimée, enregistrée ou recopiée.',
	ficheFaite: (date) => `Fiche faite le ${date}.`,
	ouvrir: (titre) => `Ouvrir «${ESPACE}${titre}${ESPACE}»`,
	fichierPret: (nom) => `Fichier prêt${ESPACE}: ${nom}`,
	voirTexte: 'Voir le texte',
	cacherTexte: 'Cacher le texte',
	copie: 'C’est copié.',
	copieRatee: 'La copie n’a pas marché. Touchez le texte, sélectionnez-le en entier, puis copiez-le.',
	erreur: `Erreur${ESPACE}: `,
	oui: 'Oui',
	non: 'Non',
	travailSansTitre: 'Travail de la HAKO',
	enCours: 'En cours.',
	arretDemande: 'Arrêt demandé.',
	etape: (nom) => `Étape${ESPACE}: ${nom}`,
	debrancherHako: 'Ne débranchez pas la HAKO.',
	debrancher: (quoi) => `Ne débranchez pas ${quoi}.`,
	// Consigne de fin d'un travail sur un disque (travaux.CONSIGNES), montrée quand la phrase de fin
	// n'est pas là (sans mot de passe) : la session finit souvent avant une longue copie.
	consignes: {
		oui: 'Vous pouvez débrancher le disque.',
		// Sans le support (disque, clé, carte), le nom exact du bouton n'est pas connu : la phrase de fin,
		// montrée après le mot de passe, le donne.
		non: `Ne débranchez pas encore le disque${ESPACE}: la HAKO n’a pas pu le fermer. Dans une minute, `
			+ `tapez le mot de passe${ESPACE}: la HAKO vous dira comment le débrancher sans risque.`,
	},
	resultats: {
		fini: 'Terminé.',
		rate: 'N’a pas pu aller au bout.',
		interrompu: 'Arrêté avant la fin.',
	},
	arreter: {
		libelle: 'Arrêter',
		titre: 'Arrêter ce travail ?',
		// « la HAKO s'arrête » ferait croire qu'elle va s'éteindre.
		texte: (titre) => `${titre}${ESPACE}: la HAKO arrête ce travail dès qu’elle le peut. Elle reste allumée.`,
		bouton: 'Arrêter ce travail',
	},
};

const POINTS = { ok: 'dot', attention: 'dot warn', probleme: 'dot bad', attente: 'dot attente' };
const RANGS = { probleme: 3, attention: 2, attente: 1, ok: 0 };
const POINTS_FIN = { fini: 'dot', rate: 'dot bad', interrompu: 'dot warn' };
const CLASSES_BOUTON = { principal: 'btn primary', normal: 'btn ghost', danger: 'btn danger' };
// Carte du socle (gestion.py) : son action « arreter » arrête le travail en cours.
const CARTE_TRAVAIL = 'travail';

// Icônes Heroicons 2.2.0 (24 px, MIT, licences/heroicons-LICENSE.txt) : tracés des fichiers
// optimized/24/outline et optimized/24/solid du paquet, recopiés tels quels. Un tracé qui commence par
// « * » a fill-rule et clip-rule « evenodd ».
const ICONES = {
	'shield-check': ['M9 12.75 11.25 15 15 9.75m-3-7.036A11.959 11.959 0 0 1 3.598 6 11.99 11.99 0 0 0 3 9.749c0 5.592 3.824 10.29 9 11.623 5.176-1.332 9-6.03 9-11.622 0-1.31-.21-2.571-.598-3.751h-.152c-3.196 0-6.1-1.248-8.25-3.285Z'],
	users: ['M15 19.128a9.38 9.38 0 0 0 2.625.372 9.337 9.337 0 0 0 4.121-.952 4.125 4.125 0 0 0-7.533-2.493M15 19.128v-.003c0-1.113-.285-2.16-.786-3.07M15 19.128v.106A12.318 12.318 0 0 1 8.624 21c-2.331 0-4.512-.645-6.374-1.766l-.001-.109a6.375 6.375 0 0 1 11.964-3.07M12 6.375a3.375 3.375 0 1 1-6.75 0 3.375 3.375 0 0 1 6.75 0Zm8.25 2.25a2.625 2.625 0 1 1-5.25 0 2.625 2.625 0 0 1 5.25 0Z'],
	photo: ['m2.25 15.75 5.159-5.159a2.25 2.25 0 0 1 3.182 0l5.159 5.159m-1.5-1.5 1.409-1.409a2.25 2.25 0 0 1 3.182 0l2.909 2.909m-18 3.75h16.5a1.5 1.5 0 0 0 1.5-1.5V6a1.5 1.5 0 0 0-1.5-1.5H3.75A1.5 1.5 0 0 0 2.25 6v12a1.5 1.5 0 0 0 1.5 1.5Zm10.5-11.25h.008v.008h-.008V8.25Zm.375 0a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0Z'],
	folder: ['M2.25 12.75V12A2.25 2.25 0 0 1 4.5 9.75h15A2.25 2.25 0 0 1 21.75 12v.75m-8.69-6.44-2.12-2.12a1.5 1.5 0 0 0-1.061-.44H4.5A2.25 2.25 0 0 0 2.25 6v12a2.25 2.25 0 0 0 2.25 2.25h15A2.25 2.25 0 0 0 21.75 18V9a2.25 2.25 0 0 0-2.25-2.25h-5.379a1.5 1.5 0 0 1-1.06-.44Z'],
	cube: ['m21 7.5-9-5.25L3 7.5m18 0-9 5.25m9-5.25v9l-9 5.25M3 7.5l9 5.25M3 7.5v9l9 5.25m0-9v9'],
	check: ['m4.5 12.75 6 6 9-13.5'],
	'check-circle': ['M9 12.75 11.25 15 15 9.75M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z'],
	'exclamation-triangle': ['M12 9v3.75m-9.303 3.376c-.866 1.5.217 3.374 1.948 3.374h14.71c1.73 0 2.813-1.874 1.948-3.374L13.949 3.378c-.866-1.5-3.032-1.5-3.898 0L2.697 16.126ZM12 15.75h.007v.008H12v-.008Z'],
	'arrow-path': ['M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0 3.181 3.183a8.25 8.25 0 0 0 13.803-3.7M4.031 9.865a8.25 8.25 0 0 1 13.803-3.7l3.181 3.182m0-4.991v4.99'],
	lifebuoy: ['M16.712 4.33a9.027 9.027 0 0 1 1.652 1.306c.51.51.944 1.064 1.306 1.652M16.712 4.33l-3.448 4.138m3.448-4.138a9.014 9.014 0 0 0-9.424 0M19.67 7.288l-4.138 3.448m4.138-3.448a9.014 9.014 0 0 1 0 9.424m-4.138-5.976a3.736 3.736 0 0 0-.88-1.388 3.737 3.737 0 0 0-1.388-.88m2.268 2.268a3.765 3.765 0 0 1 0 2.528m-2.268-4.796a3.765 3.765 0 0 0-2.528 0m4.796 4.796c-.181.506-.475.982-.88 1.388a3.736 3.736 0 0 1-1.388.88m2.268-2.268 4.138 3.448m0 0a9.027 9.027 0 0 1-1.306 1.652c-.51.51-1.064.944-1.652 1.306m0 0-3.448-4.138m3.448 4.138a9.014 9.014 0 0 1-9.424 0m5.976-4.138a3.765 3.765 0 0 1-2.528 0m0 0a3.736 3.736 0 0 1-1.388-.88 3.737 3.737 0 0 1-.88-1.388m2.268 2.268L7.288 19.67m0 0a9.024 9.024 0 0 1-1.652-1.306 9.027 9.027 0 0 1-1.306-1.652m0 0 4.138-3.448M4.33 16.712a9.014 9.014 0 0 1 0-9.424m4.138 5.976a3.765 3.765 0 0 1 0-2.528m0 0c.181-.506.475-.982.88-1.388a3.736 3.736 0 0 1 1.388-.88m-2.268 2.268L4.33 7.288m6.406 1.18L7.288 4.33m0 0a9.024 9.024 0 0 0-1.652 1.306A9.025 9.025 0 0 0 4.33 7.288'],
	'arrow-uturn-left': ['M9 15 3 9m0 0 6-6M3 9h12a6 6 0 0 1 0 12h-3'],
	'chevron-right': ['m8.25 4.5 7.5 7.5-7.5 7.5'],
	clock: ['M12 6v6h4.5m4.5 0a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z'],
	'information-circle': ['m11.25 11.25.041-.02a.75.75 0 0 1 1.063.852l-.708 2.836a.75.75 0 0 0 1.063.853l.041-.021M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-9-3.75h.008v.008H12V8.25Z'],
};
const ICONES_PLEINES = {
	'shield-check': ['*M12.516 2.17a.75.75 0 0 0-1.032 0 11.209 11.209 0 0 1-7.877 3.08.75.75 0 0 0-.722.515A12.74 12.74 0 0 0 2.25 9.75c0 5.942 4.064 10.933 9.563 12.348a.749.749 0 0 0 .374 0c5.499-1.415 9.563-6.406 9.563-12.348 0-1.39-.223-2.73-.635-3.985a.75.75 0 0 0-.722-.516l-.143.001c-2.996 0-5.717-1.17-7.734-3.08Zm3.094 8.016a.75.75 0 1 0-1.22-.872l-3.236 4.53L9.53 12.22a.75.75 0 0 0-1.06 1.06l2.25 2.25a.75.75 0 0 0 1.14-.094l3.75-5.25Z'],
	users: ['M4.5 6.375a4.125 4.125 0 1 1 8.25 0 4.125 4.125 0 0 1-8.25 0ZM14.25 8.625a3.375 3.375 0 1 1 6.75 0 3.375 3.375 0 0 1-6.75 0ZM1.5 19.125a7.125 7.125 0 0 1 14.25 0v.003l-.001.119a.75.75 0 0 1-.363.63 13.067 13.067 0 0 1-6.761 1.873c-2.472 0-4.786-.684-6.76-1.873a.75.75 0 0 1-.364-.63l-.001-.122ZM17.25 19.128l-.001.144a2.25 2.25 0 0 1-.233.96 10.088 10.088 0 0 0 5.06-1.01.75.75 0 0 0 .42-.643 4.875 4.875 0 0 0-6.957-4.611 8.586 8.586 0 0 1 1.71 5.157v.003Z'],
	photo: ['*M1.5 6a2.25 2.25 0 0 1 2.25-2.25h16.5A2.25 2.25 0 0 1 22.5 6v12a2.25 2.25 0 0 1-2.25 2.25H3.75A2.25 2.25 0 0 1 1.5 18V6ZM3 16.06V18c0 .414.336.75.75.75h16.5A.75.75 0 0 0 21 18v-1.94l-2.69-2.689a1.5 1.5 0 0 0-2.12 0l-.88.879.97.97a.75.75 0 1 1-1.06 1.06l-5.16-5.159a1.5 1.5 0 0 0-2.12 0L3 16.061Zm10.125-7.81a1.125 1.125 0 1 1 2.25 0 1.125 1.125 0 0 1-2.25 0Z'],
	folder: ['M19.5 21a3 3 0 0 0 3-3v-4.5a3 3 0 0 0-3-3h-15a3 3 0 0 0-3 3V18a3 3 0 0 0 3 3h15ZM1.5 10.146V6a3 3 0 0 1 3-3h5.379a2.25 2.25 0 0 1 1.59.659l2.122 2.121c.14.141.331.22.53.22H19.5a3 3 0 0 1 3 3v1.146A4.483 4.483 0 0 0 19.5 9h-15a4.483 4.483 0 0 0-3 1.146Z'],
	cube: ['M12.378 1.602a.75.75 0 0 0-.756 0L3 6.632l9 5.25 9-5.25-8.622-5.03ZM21.75 7.93l-9 5.25v9l8.628-5.032a.75.75 0 0 0 .372-.648V7.93ZM11.25 22.18v-9l-9-5.25v8.57a.75.75 0 0 0 .372.648l8.628 5.033Z'],
};
// L'icône de chaque rubrique (gestion/modules/__init__.py, RUBRIQUES) ; une rubrique inconnue n'en a pas.
const ICONES_RUBRIQUES = {
	copie: 'shield-check', personnes: 'users', photos: 'photo', fichiers: 'folder', hako: 'cube',
};
const ICONES_MESSAGES = {
	ok: 'check-circle', erreur: 'exclamation-triangle', attente: 'clock', info: 'information-circle',
};

const session = { jeton: null, inactivite: 600, dureeMax: 3600, debut: 0, derniere: 0 };
const page = {
	vue: null,
	essaisFaux: 0,
	connexion: false,          // une connexion attend sa réponse
	occupes: new Set(),        // zones (carte, élément, choix) qui attendent une réponse
	envois: 0,                 // demandes qui changent quelque chose, parties et pas encore répondues
	sortie: false,             // la page se cache ou se ferme : la demande envoyée est en keepalive
	messages: new Map(),       // zone → { texte, sorte } : réponses à garder d'un dessin à l'autre
	ficheOuverte: false,
	ficheUnique: false,        // la fiche ouverte ne sera plus montrée : la case la garde
	ficheSecrete: false,       // la fiche vaut un mot de passe à montrer une fois : ni impression, ni reste
	avantFiche: null,          // l'élément qui avait le focus avant la fiche
	heureBox: null,            // heure de la HAKO (en-tête Date de sa dernière réponse)
	compteur: 0,               // identifiants des éléments dessinés
	lectures: 0,               // GET /vue demandés
	dessinee: 0,               // numéro du dernier GET /vue dessiné
	changement: null,          // « changement » de la dernière vue dessinée
	minuterieChangement: 0,    // prochaine lecture de GET /resume
	fichierAdresse: '',        // adresse blob: du fichier à enregistrer, rendue à la fermeture
	reussites: new Map(),      // bouton (data-cle) → heure de la réponse : la coche reste REUSSITE ms
	cartesVues: new Set(),     // « rubrique|carte » déjà dessinées : une carte nouvelle apparaît en fondu
	rubriqueDessinee: '',      // la rubrique du dernier dessin
	aide: false,               // « Demander de l'aide » : ouvrir la carte du rapport, une fois dessinée
};
// La grosse action qui attend la fin de son compte à rebours (une seule à la fois), ou null.
let enAttente = null;
// Le travail suivi : sa sorte et son titre servent à dire la fin (GET /travail ne rend alors que
// « dernier »). consigne : celle de la fin affichée ; fin : « sorte|date » de cette fin ; fermee : la
// fin fermée par « Fermer ce message » (pas remontrée) ; finLue : dernière fin annoncée.
const suivi = {
	minuterie: 0, enCours: false, finAffichee: false, arretDemande: false, sorte: '', titre: '', signe: '',
	consigne: '', fin: '', fermee: '', finLue: '',
};

// --- Petits outils ---

class Refus extends Error {
	constructor(statut, code, phrase, attente) {
		super(code || String(statut));
		this.statut = statut;
		this.code = code || '';
		this.phrase = phrase || '';
		this.attente = attente || 0;
	}
}

function texte(valeur) {
	if (typeof valeur === 'string') return valeur;
	if (typeof valeur === 'number' && Number.isFinite(valeur)) return nombre.format(valeur);
	return '';
}

function objet(valeur) {
	return valeur && typeof valeur === 'object' && !Array.isArray(valeur) ? valeur : null;
}

function liste(valeur) {
	return Array.isArray(valeur) ? valeur.filter((x) => objet(x)) : [];
}

function identifiant(valeur) {
	return typeof valeur === 'string' && valeur !== '';
}

function element(balise, classe, contenu) {
	const noeud = document.createElement(balise);
	if (classe) noeud.className = classe;
	if (contenu) noeud.textContent = contenu;
	return noeud;
}

function nouvelId(prefixe) {
	page.compteur += 1;
	return `${prefixe}-${page.compteur}`;
}

function minutes(secondes) {
	const n = Math.max(1, Math.ceil(secondes / 60));
	return `${n}${ESPACE}minute${n > 1 ? 's' : ''}`;
}

function annoncer(phrase) {
	const zone = $('annonce');
	zone.textContent = '';
	// Un court délai : le lecteur d'écran voit un changement même si la phrase est la même.
	setTimeout(() => { zone.textContent = phrase; }, 50);
}

// Une icône (ICONES), pleine si demandé et si elle existe (ICONES_PLEINES), cachée aux lecteurs
// d'écran : le texte à côté dit tout. Taille et couleur viennent de la feuille de style (.icone).
function icone(nom, pleine = false) {
	const traces = (pleine && ICONES_PLEINES[nom]) || ICONES[nom];
	const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
	svg.setAttribute('class', `icone${pleine && ICONES_PLEINES[nom] ? ' pleine' : ''}`);
	svg.setAttribute('viewBox', '0 0 24 24');
	svg.setAttribute('aria-hidden', 'true');
	svg.setAttribute('focusable', 'false');
	for (const trace of traces || []) {
		const chemin = document.createElementNS('http://www.w3.org/2000/svg', 'path');
		if (trace.startsWith('*')) {
			chemin.setAttribute('fill-rule', 'evenodd');
			chemin.setAttribute('clip-rule', 'evenodd');
		}
		chemin.setAttribute('d', trace.replace(/^\*/, ''));
		svg.append(chemin);
	}
	return svg;
}

// Une vibration courte, sur un téléphone qui sait le faire (Android : Safari sur iPhone n'a pas
// navigator.vibrate). Seulement pour une action faite (ok) ou refusée (erreur).
function vibrer(sorte) {
	if (typeof navigator === 'undefined' || typeof navigator.vibrate !== 'function' || !toucher.matches) return;
	try {
		navigator.vibrate(sorte === 'erreur' ? [30, 60, 30] : 15);
	} catch {
		// Le navigateur refuse (réglage, économie d'énergie) : rien à dire.
	}
}

// Un bouton qui attend la réponse de la HAKO : grisé, avec son petit sablier (.btn[aria-busy]).
function occuper(bouton, occupe) {
	if (!bouton || !bouton.isConnected) return;
	if (occupe) {
		bouton.setAttribute('aria-disabled', 'true');
		bouton.setAttribute('aria-busy', 'true');
	} else {
		bouton.removeAttribute('aria-disabled');
		bouton.removeAttribute('aria-busy');
	}
}

// Une animation courte, relancée à chaque appel (classe .apparait de la feuille de style).
function faireApparaitre(noeud) {
	if (!noeud) return;
	noeud.classList.remove('apparait');
	void noeud.offsetWidth;
	noeud.classList.add('apparait');
}

// Le mot à taper pour confirmer : sans tenir compte des majuscules ni des accents (clavier de téléphone).
function normaliser(mot) {
	return mot.normalize('NFD').replace(/\p{M}/gu, '').trim().replace(/\s+/g, ' ').toLocaleLowerCase('fr-FR');
}

// --- Appels à la HAKO ---

// options.session : envoyer le jeton (oui par défaut) ; options.geste : la réponse compte comme un
// geste de la personne et repousse la fin de session vue par la page (oui par défaut) ;
// options.entetes : en-têtes de plus. Sans réponse avant le délai, Refus(0, 'delai'). page.envois compte
// les demandes qui changent quelque chose (pas GET) encore sans réponse : la session n'est pas fermée
// sous elles.
async function appeler(methode, route, corps, options = {}) {
	const avecSession = options.session !== false;
	const geste = options.geste !== false;
	const entetes = { Accept: 'application/json', ...(options.entetes || {}) };
	if (methode !== 'GET') entetes['X-Requested-With'] = 'hako';
	if (corps !== undefined) entetes['Content-Type'] = 'application/json';
	const jeton = avecSession ? session.jeton : null;
	if (jeton) entetes['X-Hako-Session'] = jeton;
	const controle = new AbortController();
	const lecture = methode === 'GET' && route !== 'vue';
	const minuterie = setTimeout(() => controle.abort(), lecture ? DELAI_LECTURE : DELAI_ACTION);
	const envoi = methode !== 'GET';
	if (envoi) page.envois += 1;
	let reponse;
	let donnees = null;
	try {
		try {
			reponse = await fetch(API + route, {
				method: methode,
				headers: entetes,
				body: corps === undefined ? undefined : JSON.stringify(corps),
				cache: 'no-store',
				credentials: 'omit',
				keepalive: page.sortie,
				signal: controle.signal,
			});
		} catch {
			throw new Refus(0, controle.signal.aborted ? 'delai' : 'reseau');
		}
		const heure = Date.parse(reponse.headers.get('Date') || '');
		if (heure) page.heureBox = heure;
		if ((reponse.headers.get('Content-Type') || '').includes('json')) {
			try {
				donnees = await reponse.json();
			} catch {
				// Réponse coupée en route (délai, Wi-Fi perdu) : la suite le dit d'après le statut.
				donnees = null;
			}
		}
	} finally {
		clearTimeout(minuterie);
		if (envoi) page.envois -= 1;
	}
	donnees = objet(donnees) || {};
	if (!reponse.ok) {
		const attente = Number(donnees.attente) || 0;
		throw new Refus(reponse.status, texte(donnees.erreur), texte(donnees.message), attente);
	}
	if (jeton && geste && jeton === session.jeton) session.derniere = Date.now();
	return donnees;
}

// La phrase à montrer quand la HAKO refuse ou ne répond pas. action : la demande changeait quelque
// chose (sans réponse, on ne sait pas si c'est fait).
function phraseRefus(refus, action = false) {
	if (!(refus instanceof Refus)) return TEXTES.inconnu;
	if (refus.statut === 0 && refus.code === 'delai') return action ? TEXTES.lenteAction : TEXTES.lente;
	if (refus.statut === 0) return action ? TEXTES.reseauAction : TEXTES.reseau;
	if (refus.statut === 502) return TEXTES.relance;
	if (refus.statut === 503) return refus.phrase || TEXTES.relance;
	if (refus.statut === 504) return action ? TEXTES.lenteAction : TEXTES.lente;
	return refus.phrase || TEXTES.inconnu;
}

// Ce que la personne peut faire sous un refus. sorte : 'action' (POST /agir), 'choix' (un
// interrupteur : le renvoyer ne change rien de plus) ou 'lecture'.
//   reessayer   : la même demande ; mettreAJour : relire la vue (jamais recharger : la session finirait) ;
//   aide        : la carte du rapport pour notre équipe, ou « Nous écrire ».
// Rien quand la phrase suffit : page déjà relue (perime), travail en cours (occupe), frein (429).
function remedes(refus, sorte) {
	if (!(refus instanceof Refus)) return sorte === 'lecture' ? ['reessayer'] : ['mettreAJour'];
	const { statut, code } = refus;
	if (statut === 0 || statut === 504) return sorte === 'action' ? ['mettreAJour'] : ['reessayer'];
	if (statut === 502 || statut === 503) return ['reessayer'];
	if (statut === 507) return ['aide'];
	// Une action ou un choix refusés en route (500) ont pu être faits en partie : on regarde d'abord.
	if (statut >= 500) return sorte === 'lecture' ? ['reessayer', 'aide'] : ['mettreAJour', 'aide'];
	if (['invalide', 'inconnu', 'methode', 'trop_long'].includes(code)) return ['mettreAJour'];
	return [];
}

function sessionFinie(refus) {
	return refus instanceof Refus && refus.statut === 401;
}

// --- Écrans ---

function montrerEcrans() {
	const fiche = page.ficheOuverte;
	const connecte = Boolean(session.jeton);
	$('ecran-fiche').hidden = !fiche;
	$('ecran-mot').hidden = fiche || connecte;
	$('ecran-gestion').hidden = fiche || !connecte;
	$('bande-session').hidden = !connecte;
	document.body.classList.toggle('fiche-ouverte', fiche);
	boutonArreter();
}

// Le préfixe « Erreur : » est pour les lecteurs d'écran ; à l'écran, la phrase seule.
function ecrireErreur(zone, phrase) {
	zone.replaceChildren();
	if (phrase) zone.append(element('span', 'pour-lecteur', TEXTES.erreur), phrase);
}

function erreurMot(phrase) {
	ecrireErreur($('mot-erreur'), phrase);
	if (phrase) $('mot').setAttribute('aria-invalid', 'true');
	else $('mot').removeAttribute('aria-invalid');
}

// Le focus va au titre de l'écran visible : fiche, mot de passe, erreur, rubrique, ou la page.
function focusEcran() {
	if (page.ficheOuverte) $('fiche-titre').focus();
	else if (!session.jeton) $('mot-titre').focus();
	else if (!$('vue-erreur').hidden) $('vue-erreur-texte').focus();
	else if (!$('rubrique').hidden) $('rubrique-titre').focus();
	else $('titre-page').focus();
}

// --- Mot de passe oublié : le bouton de la box ---
// Un appui sur le bouton ouvre, pendant 10 minutes, un nouveau mot de passe pour la personne
// responsable (GET /resume le dit dans « bouton », sans session ; POST /bouton le donne).

function montrerOubli(etat) {
	const ouvert = Boolean(etat && etat.ouvert === true);
	$('oubli-ferme').hidden = ouvert;
	$('oubli-ouvert').hidden = !ouvert;
	if (ouvert) $('oubli-texte').textContent = TEXTES.oubliOuvert(Math.max(1, Number(etat.minutes) || 1));
	return ouvert;
}

async function lireOubli(annoncer) {
	const bouton = $('oubli-verifier');
	if (annoncer) occuper(bouton, true);
	ecrireErreur($('oubli-erreur'), '');
	try {
		const resume = await appeler('GET', 'resume', undefined, { session: false, geste: false });
		const ouvert = montrerOubli(objet(resume.bouton));
		if (annoncer && !ouvert) ecrireErreur($('oubli-erreur'), TEXTES.oubliPasVu);
		if (annoncer && ouvert) $('oubli-bouton').focus();
	} catch (refus) {
		if (annoncer) ecrireErreur($('oubli-erreur'), phraseRefus(refus));
	} finally {
		if (annoncer) occuper(bouton, false);
	}
}

async function donnerNouveauMot() {
	const bouton = $('oubli-bouton');
	if (bouton.getAttribute('aria-busy') === 'true') return;
	occuper(bouton, true);
	ecrireErreur($('oubli-erreur'), '');
	try {
		const reponse = await appeler('POST', 'bouton', {}, { session: false });
		const fiche = objet(reponse.fiche);
		vibrer('ok');
		montrerOubli(null);
		if (fiche) ouvrirFiche(fiche, bouton);
		if (page.ficheOuverte) $('fiche-titre').focus();
	} catch (refus) {
		vibrer('erreur');
		ecrireErreur($('oubli-erreur'), phraseRefus(refus, true));
		if (refus instanceof Refus && refus.code === 'bouton') montrerOubli(null);
	} finally {
		occuper(bouton, false);
	}
}

// --- Session de la personne responsable ---

async function seConnecter(evenement) {
	evenement.preventDefault();
	if (page.connexion) return;
	const champ = $('mot');
	const mot = champ.value;
	if (!mot) {
		erreurMot(TEXTES.vide);
		champ.focus();
		return;
	}
	page.connexion = true;
	const bouton = $('mot-bouton');
	bouton.setAttribute('aria-disabled', 'true');
	bouton.textContent = TEXTES.verification;
	erreurMot('');
	try {
		const reponse = await appeler('POST', 'session', { mot_de_passe: mot }, { session: false });
		if (!identifiant(reponse.jeton)) throw new Refus(500, '');
		champ.value = '';
		$('mot-afficher').checked = false;
		champ.type = 'password';
		ouvrirSession(reponse);
		await lireVue();
		// La fin d'un travail montrée sans sa phrase (session finie, page rechargée) : la phrase entière.
		if (!suivi.enCours) await lireTravail();
		focusEcran();
	} catch (refus) {
		if (refus instanceof Refus && refus.statut === 401) {
			// La phrase du service d'abord : il compte les essais faux même après un rechargement.
			page.essaisFaux += 1;
			erreurMot(refus.phrase || (page.essaisFaux >= 3 ? TEXTES.encoreFaux : TEXTES.faux));
			champ.focus();
		} else if (refus instanceof Refus && refus.statut === 429) {
			// Frein du service (attente en secondes) ou de nginx (page sans JSON : une minute).
			erreurMot(refus.phrase || TEXTES.frein(minutes(refus.attente || 60)));
		} else {
			erreurMot(phraseRefus(refus));
		}
	} finally {
		page.connexion = false;
		bouton.removeAttribute('aria-disabled');
		bouton.textContent = TEXTES.continuer;
	}
}

function ouvrirSession(reponse) {
	const duree = (valeur, defaut) => (Number.isFinite(valeur) && valeur > 0 ? valeur : defaut);
	session.jeton = reponse.jeton;
	session.inactivite = duree(reponse.inactivite, 600);
	session.dureeMax = duree(reponse.duree_max, 3600);
	session.debut = Date.now();
	session.derniere = session.debut;
	page.essaisFaux = 0;
	page.changement = null;
	$('mot-raison').hidden = true;
	montrerEcrans();
	programmerChangement();
}

function sessionPerimee() {
	const maintenant = Date.now();
	return maintenant - session.derniere > session.inactivite * 1000
		|| maintenant - session.debut > session.dureeMax * 1000;
}

// Ferme la session dans la page. raison : 'expiree', 'terminee' ou 'action' (une action ou un choix
// refusés parce que la session était finie : rien n'a été fait). La fiche ouverte reste là, sauf une
// fiche « secret » (QR code de connexion d'un téléphone), fermée. Une grosse action qui attendait son
// compte à rebours est annulée.
function finirSession(raison) {
	if (!session.jeton) return;
	if (enAttente) enAttente.finir(false, TEXTES.annuleSession);
	session.jeton = null;
	page.vue = null;
	page.changement = null;
	clearTimeout(page.minuterieChangement);
	page.minuterieChangement = 0;
	page.messages.clear();
	page.occupes.clear();
	page.reussites.clear();
	page.cartesVues.clear();
	page.rubriqueDessinee = '';
	page.aide = false;
	fermerFichier();
	// Plus rien des personnes dans la page.
	for (const id of ['rubriques-liste', 'rubrique-cartes', 'a-faire-liste']) $(id).replaceChildren();
	$('rubrique-titre').textContent = '';
	$('rubrique-texte').textContent = '';
	$('rubrique').hidden = true;
	$('a-faire').hidden = true;
	$('tout-va-bien').hidden = true;
	$('vue-erreur').hidden = true;
	$('travail-message').hidden = true;
	// La phrase de fin d'un travail n'est donnée qu'avec le mot de passe : elle peut citer un prénom.
	// Sa consigne fixe reste : « Ne débranchez pas encore le disque » ne doit pas disparaître.
	if (suivi.finAffichee) {
		$('travail-phrase').textContent = '';
		$('travail-phrase').hidden = true;
		$('travail-debrancher').textContent = phraseConsigne(suivi.consigne);
	}
	if ($('fenetre').open) $('fenetre').close();
	// Un QR code de connexion vaut un mot de passe : il ne reste pas à l'écran sans session.
	if (page.ficheOuverte && page.ficheSecrete) fermerFiche();
	const raisonTexte = { terminee: TEXTES.terminee, action: TEXTES.expireeAction }[raison] || TEXTES.expiree;
	$('mot-raison').textContent = raisonTexte;
	$('mot-raison').hidden = false;
	document.title = 'Gérer ma HAKO';
	montrerEcrans();
	if (!page.ficheOuverte) {
		$('mot-titre').focus();
		annoncer(raisonTexte);
	}
}

function fermerSessionSurLaHako(sortie = false) {
	const jeton = session.jeton;
	if (!jeton) return Promise.resolve();
	return fetch(`${API}session`, {
		method: 'DELETE',
		headers: { 'X-Requested-With': 'hako', 'X-Hako-Session': jeton, Accept: 'application/json' },
		cache: 'no-store',
		credentials: 'omit',
		keepalive: sortie,
	}).catch(() => {});
}

async function terminer() {
	if (ficheAGarder()) {
		demanderFicheGardee();
		return;
	}
	// Une action qui attendait son compte à rebours part tout de suite (seul « Annuler » l'annule). Une
	// demande partie n'est pas coupée en route : la session finit alors seule (10 minutes sans geste).
	if (enAttente) enAttente.finir(true);
	if (page.envois === 0) await fermerSessionSurLaHako();
	finirSession('terminee');
}

function verifierSession() {
	if (session.jeton && sessionPerimee() && page.envois === 0) {
		fermerSessionSurLaHako();
		finirSession('expiree');
	}
}

// --- Tout l'écran : GET /api/gestion/vue ---

// options.auto : relecture parce que « changement » a bougé ; ni geste, ni message d'erreur (la
// lecture suivante de GET /resume réessaiera), et les cartes nouvelles sont annoncées.
async function lireVue(options = {}) {
	if (!session.jeton) return false;
	const auto = options.auto === true;
	// Deux lectures peuvent se croiser (un choix, puis un autre) : une réponse plus ancienne que
	// celle déjà dessinée est jetée, sinon un interrupteur reviendrait à son état d'avant.
	const jeton = session.jeton;
	page.lectures += 1;
	const numero = page.lectures;
	let vue;
	try {
		vue = await appeler('GET', 'vue', undefined,
			auto ? { geste: false, entetes: { 'X-Hako-Relecture': 'auto' } } : {});
	} catch (refus) {
		if (session.jeton !== jeton || numero < page.dessinee) return false;
		if (sessionFinie(refus)) {
			finirSession('expiree');
			return false;
		}
		if (auto) return false;
		$('vue-erreur-texte').textContent = phraseRefus(refus);
		if ($('vue-erreur').hidden) faireApparaitre($('vue-erreur'));
		$('vue-erreur').hidden = false;
		return false;
	}
	if (session.jeton !== jeton || numero < page.dessinee) return false;
	page.dessinee = numero;
	$('vue-erreur').hidden = true;
	const avant = page.vue ? cartesConnues(page.vue) : null;
	page.vue = vue;
	page.changement = Number.isSafeInteger(vue.changement) ? vue.changement : null;
	dessinerGestion();
	if (auto && avant) annoncerNouvelles(avant, cartesConnues(vue));
	// Un travail commencé ailleurs (copie de nuit, autre appareil), ou fini pendant ce temps.
	const travail = objet(vue.travail);
	if (travail && !suivi.minuterie) {
		dessinerTravail(travail);
		programmerTravail(RELECTURE_TRAVAIL);
	} else if (!travail && suivi.enCours) {
		lireTravail();
	}
	return true;
}

// --- Ce qui change sans geste : GET /api/gestion/resume toutes les 5 s ---

function programmerChangement() {
	clearTimeout(page.minuterieChangement);
	page.minuterieChangement = session.jeton && !document.hidden
		? setTimeout(regarderChangement, RELECTURE_CHANGEMENT) : 0;
}

// Quelqu'un tape dans un champ d'une carte (un prénom, un nom) ou choisit dans une liste : redessiner
// remplacerait ce champ sous ses doigts (sur un téléphone, le clavier se fermerait au milieu du mot).
function saisieEnCours() {
	const actif = document.activeElement;
	return Boolean(actif && actif.closest && actif.closest('#rubrique-cartes')
		&& actif.matches('input[type="text"], select'));
}

// Pas de relecture pendant une confirmation, pendant qu'une demande attend sa réponse, ni pendant
// une saisie : la lecture suivante s'en chargera (« changement » n'a pas été pris en compte).
async function regarderChangement() {
	page.minuterieChangement = 0;
	if (!session.jeton || document.hidden) return;
	try {
		const resume = await appeler('GET', 'resume', undefined, { session: false, geste: false });
		const libre = !$('fenetre').open && page.occupes.size === 0 && !page.connexion && !saisieEnCours();
		if (libre && session.jeton && Number.isSafeInteger(resume.changement)
			&& resume.changement !== page.changement) {
			await lireVue({ auto: true });
		}
	} catch {
		// La HAKO ne répond pas (elle relance cette partie) : rien à dire, on regarde de nouveau.
	} finally {
		programmerChangement();
	}
}

// Les titres des cartes de l'écran, par carte : « À faire » d'abord, puis les rubriques.
function cartesConnues(vue) {
	const connues = new Map();
	for (const carte of liste(vue.a_faire)) {
		if (identifiant(carte.id) && texte(carte.titre)) connues.set(`a|${carte.id}`, texte(carte.titre));
	}
	for (const rubrique of rubriquesDe(vue)) {
		for (const carte of rubrique.cartes) {
			if (texte(carte.titre)) connues.set(`c|${carte.id}`, texte(carte.titre));
		}
	}
	return connues;
}

// Une carte apparue seule (« Vous venez de brancher… ») est lue aux lecteurs d'écran.
function annoncerNouvelles(avant, apres) {
	const nouvelles = [...apres].filter(([cle]) => !avant.has(cle));
	const aFaire = nouvelles.filter(([cle]) => cle.startsWith('a|'));
	const titres = [...new Set((aFaire.length ? aFaire : nouvelles).map(([, titre]) => titre))];
	if (titres.length) annoncer(titres.slice(0, 2).join(' '));
}

function rubriquesDe(vue) {
	return liste(vue.rubriques)
		.filter((r) => identifiant(r.id))
		.map((r) => ({
			id: r.id,
			titre: texte(r.titre) || r.id,
			texte: texte(r.texte),
			cartes: liste(r.cartes)
				.filter((c) => identifiant(c.id))
				.sort((a, b) => (Number(a.ordre) || 0) - (Number(b.ordre) || 0)),
		}));
}

// L'état d'une rubrique dans la liste : celui de sa carte la plus inquiète (attention ou problème).
function etatDeRubrique(rubrique) {
	let pire = null;
	for (const carte of rubrique.cartes) {
		const etat = objet(carte.etat);
		if (!etat || !texte(etat.phrase) || (RANGS[etat.niveau] || 0) < 2) continue;
		if (!pire || RANGS[etat.niveau] > RANGS[pire.niveau]) pire = etat;
	}
	return pire;
}

function idDemande() {
	try {
		return decodeURIComponent(location.hash.slice(1));
	} catch {
		return '';
	}
}

function dessinerGestion() {
	const vue = page.vue;
	if (!vue) return;
	const rubriques = rubriquesDe(vue);
	// Aucune rubrique (aucune partie de la HAKO n'a de carte) : le dire, plutôt qu'un écran vide.
	$('rubriques-vide').hidden = rubriques.length > 0;
	let ouverte = rubriques.find((r) => r.id === idDemande()) || null;
	if (!ouverte && grandEcran.matches) ouverte = rubriques[0] || null;
	dessinerAFaire(vue.a_faire, rubriques);
	dessinerListe(rubriques, ouverte);
	dessinerRubrique(ouverte);
	$('ecran-gestion').classList.toggle('ouverte', Boolean(ouverte));
	document.title = ouverte ? `${ouverte.titre} · Gérer ma HAKO` : 'Gérer ma HAKO';
}

function dessinerAFaire(cartes, rubriques) {
	const triees = liste(cartes)
		.filter((c) => texte(c.titre))
		.sort((a, b) => (RANGS[b.niveau] || 0) - (RANGS[a.niveau] || 0));
	$('a-faire').hidden = triees.length === 0;
	// Rien à faire : une phrase calme et le logo plutôt qu'un vide.
	$('tout-va-bien').hidden = triees.length > 0 || rubriques.length === 0;
	$('a-faire-liste').replaceChildren(...triees.map((carte) => {
		const li = element('li', 'a-faire-carte');
		const titreId = nouvelId('af');
		const ligne = element('p', 'status');
		const point = element('span', POINTS[carte.niveau] || POINTS.attention);
		point.setAttribute('aria-hidden', 'true');
		const titre = element('span', '', texte(carte.titre));
		titre.id = titreId;
		ligne.append(point, titre);
		li.append(ligne);
		if (texte(carte.texte)) li.append(element('p', '', texte(carte.texte)));
		// Seulement une rubrique de cette page : jamais un lien venu d'ailleurs.
		const trouve = /^\/gerer\/#([A-Za-z0-9_-]+)$/.exec(texte(carte.lien));
		const rubrique = trouve && rubriques.find((r) => r.id === trouve[1]);
		if (rubrique) {
			const lien = element('a', 'btn ghost', TEXTES.ouvrir(rubrique.titre));
			lien.href = `#${rubrique.id}`;
			lien.setAttribute('aria-describedby', titreId);
			li.append(lien);
		}
		return li;
	}));
}

function dessinerListe(rubriques, ouverte) {
	$('rubriques-liste').replaceChildren(...rubriques.map((rubrique) => {
		const li = document.createElement('li');
		const lien = element('a', 'rubrique-lien');
		lien.href = `#${encodeURIComponent(rubrique.id)}`;
		lien.dataset.rubrique = rubrique.id;
		const active = Boolean(ouverte && ouverte.id === rubrique.id);
		if (active) lien.setAttribute('aria-current', 'page');
		// Seule la rubrique ouverte a son icône pleine.
		const tete = element('span', 'rubrique-lien-tete');
		if (ICONES_RUBRIQUES[rubrique.id]) tete.append(icone(ICONES_RUBRIQUES[rubrique.id], active));
		tete.append(element('span', 'rubrique-lien-titre', rubrique.titre));
		lien.append(tete);
		const fleche = icone('chevron-right');
		fleche.classList.add('rubrique-lien-fleche');
		lien.append(fleche);
		if (rubrique.texte) lien.append(element('span', 'rubrique-lien-texte', rubrique.texte));
		const etat = etatDeRubrique(rubrique);
		if (etat) {
			const ligne = element('span', 'rubrique-lien-etat');
			const point = element('span', POINTS[etat.niveau] || POINTS.attente);
			point.setAttribute('aria-hidden', 'true');
			ligne.append(point, element('span', '', texte(etat.phrase)));
			lien.append(ligne);
		}
		li.append(lien);
		return li;
	}));
}

// Redessine la rubrique ouverte en gardant le focus, ce qui est tapé et les réponses déjà reçues.
function dessinerRubrique(rubrique) {
	const panneau = $('rubrique');
	const conteneur = $('rubrique-cartes');
	const actif = document.activeElement;
	const cleActive = actif && actif.dataset ? actif.dataset.cle : '';
	const tapes = new Map();
	for (const champ of conteneur.querySelectorAll('[data-cle]')) {
		if (champ.matches('input[type="text"], select')) tapes.set(champ.dataset.cle, champ.value);
	}
	panneau.hidden = !rubrique;
	panneau.dataset.rubrique = rubrique ? rubrique.id : '';
	if (!rubrique) {
		conteneur.replaceChildren();
		return;
	}
	$('rubrique-titre').textContent = rubrique.titre;
	$('rubrique-texte').textContent = rubrique.texte;
	$('rubrique-texte').hidden = !rubrique.texte;
	const cartes = rubrique.cartes.map(dessinerCarte);
	// Une carte arrivée seule dans la rubrique déjà ouverte (disque branché, travail fini) apparaît en
	// fondu ; au premier dessin et au changement de rubrique, rien ne bouge.
	const memeRubrique = page.rubriqueDessinee === rubrique.id;
	rubrique.cartes.forEach((carte, rang) => {
		const cle = `${rubrique.id}|${carte.id}`;
		if (memeRubrique && !page.cartesVues.has(cle)) cartes[rang].classList.add('apparait');
		page.cartesVues.add(cle);
	});
	page.rubriqueDessinee = rubrique.id;
	conteneur.replaceChildren(...cartes);
	for (const champ of conteneur.querySelectorAll('[data-cle]')) {
		if (tapes.has(champ.dataset.cle) && champ.matches('input[type="text"], select')) {
			const valeur = tapes.get(champ.dataset.cle);
			// Une liste qui a changé (personne retirée) : on garde le premier choix plutôt qu'un vide.
			if (champ.tagName !== 'SELECT' || [...champ.options].some((o) => o.value === valeur)) champ.value = valeur;
		}
	}
	afficherMessages();
	if (cleActive) {
		const cible = [...conteneur.querySelectorAll('[data-cle]')].find((n) => n.dataset.cle === cleActive);
		if (cible) cible.focus({ preventScroll: true });
		else focusSansControle(cleActive);
	}
}

// Le bouton ou le champ qui avait le focus a disparu (carte finie, travail lancé) : le focus va à la
// réponse de sa carte, sinon à la réponse en tête de la rubrique, sinon au titre de la rubrique.
function focusSansControle(cleActive) {
	if (cleActive.startsWith('remede|')) {
		const cleReponse = cleActive.split('|').slice(1, -1).join('|');
		const zone = [...$('rubrique-cartes').querySelectorAll('[data-zone]')]
			.find((z) => z.dataset.zone === cleReponse && !z.hidden);
		if (zone) zone.focus();
		else $('rubrique-titre').focus();
		return;
	}
	const [sorte, carteId, , elementId] = cleActive.split('|');
	const cleReponse = sorte !== 'choix' && elementId
		? cleZone('element', carteId, elementId)
		: cleZone('carte', carteId);
	const zones = [...$('rubrique-cartes').querySelectorAll('[data-zone]')];
	const reponse = zones.find((zone) => zone.dataset.zone === cleReponse && !zone.hidden);
	if (reponse) reponse.focus();
	else if (!$('rubrique-message').hidden) $('rubrique-message').focus();
	else $('rubrique-titre').focus();
}

// --- Une carte ---

function cleZone(...morceaux) {
	return morceaux.map((m) => (m === null || m === undefined ? '' : String(m))).join('|');
}

function zoneMessage(cle) {
	const zone = element('div', 'message');
	zone.dataset.zone = cle;
	zone.tabIndex = -1;
	zone.hidden = true;
	return zone;
}

function ligneEtat(etat) {
	const ligne = element('p', 'status petit');
	const point = element('span', POINTS[etat.niveau] || POINTS.attente);
	point.setAttribute('aria-hidden', 'true');
	ligne.append(point, element('span', '', texte(etat.phrase)));
	return ligne;
}

function dessinerCarte(carte) {
	const section = element('section', 'carte');
	const titreId = nouvelId('carte');
	section.setAttribute('aria-labelledby', titreId);
	const titre = element('h3', '', texte(carte.titre));
	titre.id = titreId;
	section.append(titre);
	const etat = objet(carte.etat);
	if (etat && texte(etat.phrase)) section.append(ligneEtat(etat));
	if (texte(carte.texte)) section.append(element('p', 'carte-texte', texte(carte.texte)));
	const lignes = liste(carte.lignes);
	if (lignes.length) section.append(dessinerLignes(lignes));
	const elements = liste(carte.elements).filter((e) => identifiant(e.id));
	if (elements.length) section.append(dessinerElements(carte, elements));
	for (const choix of liste(carte.choix)) {
		if (identifiant(choix.id)) section.append(dessinerChoix(carte, choix));
	}
	section.append(dessinerActions(carte, null, liste(carte.actions)));
	section.append(zoneMessage(cleZone('carte', carte.id)));
	return section;
}

function dessinerLignes(lignes) {
	const dl = element('dl', 'lignes');
	for (const ligne of lignes) {
		const div = element('div', 'ligne');
		div.append(element('dt', '', texte(ligne.libelle)), element('dd', '', texte(ligne.valeur)));
		dl.append(div);
	}
	return dl;
}

function dessinerElements(carte, elements) {
	const ul = element('ul', 'elements');
	for (const objetListe of elements) {
		const li = element('li', 'element');
		const actions = liste(objetListe.actions);
		// Un titre seulement pour un élément qui a des boutons : les lecteurs d'écran s'y repèrent.
		li.append(element(actions.length ? 'h4' : 'p', 'element-titre', texte(objetListe.titre)));
		const etat = objet(objetListe.etat);
		if (etat && texte(etat.phrase)) li.append(ligneEtat(etat));
		if (texte(objetListe.texte)) li.append(element('p', 'element-texte', texte(objetListe.texte)));
		li.append(dessinerActions(carte, objetListe, actions));
		li.append(zoneMessage(cleZone('element', carte.id, objetListe.id)));
		ul.append(li);
	}
	return ul;
}

// --- Les choix (interrupteurs) : l'interrupteur ne bouge qu'après la réponse de la HAKO ---

function dessinerChoix(carte, choix) {
	const id = nouvelId('choix');
	const bloc = element('div', 'choix');
	const ligne = element('label', 'choix-ligne');
	const titre = element('span', 'choix-titre', texte(choix.titre) || choix.id);
	titre.id = `${id}-titre`;
	const interrupteur = element('span', 'interrupteur');
	const entree = document.createElement('input');
	entree.type = 'checkbox';
	entree.id = id;
	entree.setAttribute('role', 'switch');
	entree.setAttribute('aria-labelledby', titre.id);
	entree.checked = choix.valeur === true;
	entree.dataset.cle = cleZone('choix', carte.id, choix.id);
	const piste = element('span', 'interrupteur-piste');
	piste.setAttribute('aria-hidden', 'true');
	interrupteur.append(entree, piste);
	const mot = element('span', 'interrupteur-etat', entree.checked ? TEXTES.oui : TEXTES.non);
	mot.setAttribute('aria-hidden', 'true');
	ligne.append(titre, interrupteur, mot);
	bloc.append(ligne);
	const decrits = [];
	if (texte(choix.aide)) {
		const aide = element('p', 'aide', texte(choix.aide));
		aide.id = `${id}-aide`;
		decrits.push(aide.id);
		bloc.append(aide);
	}
	if (texte(choix.conseil)) {
		const conseil = element('p', 'muted', texte(choix.conseil));
		conseil.id = `${id}-conseil`;
		decrits.push(conseil.id);
		bloc.append(conseil);
	}
	if (decrits.length) entree.setAttribute('aria-describedby', decrits.join(' '));
	bloc.append(zoneMessage(entree.dataset.cle));
	entree.addEventListener('click', (evenement) => {
		// Le navigateur a déjà basculé la case : on lit le souhait, puis on la remet comme avant.
		const voulu = entree.checked;
		evenement.preventDefault();
		changerChoix(carte, choix, entree, mot, voulu);
	});
	return bloc;
}

async function changerChoix(carte, choix, entree, mot, voulu) {
	const cle = entree.dataset.cle;
	if (page.occupes.has(cle)) return;
	page.occupes.add(cle);
	entree.setAttribute('aria-disabled', 'true');
	page.messages.delete(cle);
	afficherMessages();
	const attente = montrerAttente(cle);
	const jeton = session.jeton;
	try {
		const reponse = await appeler('POST', 'choix', { carte: carte.id, choix: choix.id, valeur: voulu });
		attente.arreter();
		entree.checked = voulu;
		mot.textContent = voulu ? TEXTES.oui : TEXTES.non;
		ecrireMessage(cle, texte(reponse.message) || TEXTES.fait, 'ok', true);
		await lireVue();
	} catch (refus) {
		attente.arreter();
		if (session.jeton !== jeton && !sessionFinie(refus)) return;   // session finie entre-temps
		// « Réessayer » renvoie le même souhait, sur l'interrupteur redessiné entre-temps.
		refuse(cle, refus, 'choix', () => {
			const vivant = controleDe(cle);
			if (vivant) vivant.focus({ preventScroll: true });
			if (vivant) changerChoix(carte, choix, vivant, vivant.closest('.choix-ligne').querySelector('.interrupteur-etat'), voulu);
		});
	} finally {
		page.occupes.delete(cle);
		if (entree.isConnected) entree.removeAttribute('aria-disabled');
	}
}

// « La HAKO s'en occupe… » si la réponse tarde, puis « C'est plus long que d'habitude » : la personne
// voit que sa demande avance. arreter() les retire (la réponse remplace le message).
function montrerAttente(cle) {
	const jeton = session.jeton;
	const ecrire = (phrase, dire) => {
		if (session.jeton === jeton) ecrireMessage(cle, phrase, 'attente', dire);
	};
	const courte = setTimeout(() => ecrire(TEXTES.attente, false), ATTENTE_MONTREE);
	const longue = setTimeout(() => ecrire(TEXTES.attenteLongue, true), ATTENTE_LONGUE);
	return {
		arreter() {
			clearTimeout(courte);
			clearTimeout(longue);
		},
	};
}

// Le bouton, le champ ou l'interrupteur qui porte cette clé (data-cle) dans la rubrique dessinée.
function controleDe(cle) {
	return [...$('rubrique-cartes').querySelectorAll('[data-cle]')].find((n) => n.dataset.cle === cle) || null;
}

// Une demande refusée : fin de session, ou la phrase sous la carte avec ce qu'on peut faire (remedes) ;
// une page plus à jour se relit. refaire : la même demande, pour « Réessayer ».
function refuse(cle, refus, sorte = 'action', refaire = null) {
	if (sessionFinie(refus)) {
		finirSession('action');
		return;
	}
	ecrireMessage(cle, phraseRefus(refus, sorte === 'action'), 'erreur', true, remedes(refus, sorte), refaire);
	// « La HAKO termine d’abord un travail » : effacé quand ce travail finit (dessinerFin).
	if (refus instanceof Refus && refus.code === 'occupe') page.messages.get(cle).occupe = true;
	if (sorte === 'action' && !(refus instanceof Refus && refus.code === 'perime')) vibrer('erreur');
	if (refus instanceof Refus && refus.code === 'perime') lireVue();
}

// --- Les actions : boutons, champs, confirmation ---

function dessinerActions(carte, objetListe, actions) {
	const fragment = document.createDocumentFragment();
	const rangee = element('div', 'row');
	for (const action of actions) {
		if (!identifiant(action.id)) continue;
		const champs = liste(action.champs).filter((c) => identifiant(c.id));
		if (champs.length) fragment.append(formulaireAction(carte, objetListe, action, champs));
		else rangee.append(boutonAction(carte, objetListe, action, 'button'));
	}
	if (rangee.childElementCount) fragment.append(rangee);
	return fragment;
}

function boutonAction(carte, objetListe, action, type) {
	const bouton = element('button', CLASSES_BOUTON[action.style] || CLASSES_BOUTON.normal);
	bouton.type = type;
	const libelle = texte(action.libelle) || action.id;
	bouton.append(libelle);
	// « Retirer » d'une liste de personnes : le lecteur d'écran entend « Retirer Léa ».
	const objetTitre = objetListe ? texte(objetListe.titre) : '';
	if (objetTitre && !libelle.includes(objetTitre)) {
		bouton.append(element('span', 'pour-lecteur', ` ${objetTitre}`));
	}
	bouton.dataset.cle = cleZone('action', carte.id, action.id, objetListe ? objetListe.id : '');
	// Une action faite il y a peu : le bouton redessiné garde sa coche.
	const faite = page.reussites.get(bouton.dataset.cle);
	if (faite && Date.now() - faite < REUSSITE) marquerReussite(bouton);
	if (type === 'button') bouton.addEventListener('click', () => agir(carte, objetListe, action, {}, bouton));
	return bouton;
}

// La coche sur le bouton d'une action faite, le temps de la voir (REUSSITE).
function marquerReussite(bouton) {
	if (!bouton || bouton.classList.contains('reussi')) return;
	bouton.classList.add('reussi');
	bouton.prepend(icone('check'));
}

function reussir(cleBouton) {
	page.reussites.set(cleBouton, Date.now());
	marquerReussite(controleDe(cleBouton));
	setTimeout(() => {
		page.reussites.delete(cleBouton);
		const bouton = controleDe(cleBouton);
		if (!bouton || !bouton.classList.contains('reussi')) return;
		bouton.classList.remove('reussi');
		const coche = bouton.querySelector('.icone');
		if (coche) coche.remove();
	}, REUSSITE);
}

function formulaireAction(carte, objetListe, action, champs) {
	const formulaire = element('form', 'action-formulaire');
	formulaire.noValidate = true;
	const lecteurs = [];
	for (const champ of champs) {
		const id = nouvelId('champ');
		const bloc = element('div', 'champ');
		const etiquette = element('label', '', texte(champ.libelle) || champ.id);
		etiquette.htmlFor = id;
		bloc.append(etiquette);
		let aideId = '';
		if (texte(champ.aide)) {
			const aide = element('p', 'aide', texte(champ.aide));
			aideId = `${id}-aide`;
			aide.id = aideId;
			bloc.append(aide);
		}
		let entree;
		if (champ.type === 'choix') {
			entree = document.createElement('select');
			// La valeur de l'option elle-même, pas son rang : une liste redessinée (personne retirée
			// entre-temps) ne doit jamais faire glisser le choix sur quelqu'un d'autre. Le service
			// n'accepte que des textes, égaux à la valeur d'une option.
			for (const option of liste(champ.options)) {
				const valeur = String(option.valeur ?? '');
				const choix = element('option', '', texte(option.libelle) || valeur);
				choix.value = valeur;
				entree.append(choix);
			}
			lecteurs.push([champ.id, () => entree.value]);
		} else {
			entree = document.createElement('input');
			entree.type = 'text';
			entree.autocomplete = 'off';
			entree.spellcheck = false;
			entree.maxLength = LONGUEUR_CHAMP;
			lecteurs.push([champ.id, () => entree.value]);
		}
		entree.id = id;
		entree.name = champ.id;
		if (aideId) entree.setAttribute('aria-describedby', aideId);
		entree.dataset.cle = cleZone('champ', carte.id, action.id, objetListe ? objetListe.id : '', champ.id);
		bloc.append(entree);
		formulaire.append(bloc);
	}
	const bouton = boutonAction(carte, objetListe, action, 'submit');
	formulaire.append(bouton);
	formulaire.addEventListener('submit', (evenement) => {
		evenement.preventDefault();
		agir(carte, objetListe, action, Object.fromEntries(lecteurs.map(([id, lire]) => [id, lire()])), bouton);
	});
	return formulaire;
}

// confirmee : la personne a déjà confirmé (« Réessayer » après un refus) ; la fenêtre ne revient pas,
// le compte à rebours d'une grosse action, si.
async function agir(carte, objetListe, action, champs, declencheur, confirmee = false) {
	const cle = objetListe ? cleZone('element', carte.id, objetListe.id) : cleZone('carte', carte.id);
	if (page.occupes.has(cle)) return;
	const demande = objet(action.confirmer);
	if (demande && !confirmee && !(await confirmer(action, demande, declencheur))) return;
	if (page.occupes.has(cle) || !session.jeton) return;
	page.occupes.add(cle);
	const cleBouton = declencheur.dataset.cle;
	occuper(declencheur, true);
	page.messages.delete(cle);
	afficherMessages();
	try {
		// Une grosse action part après le compte à rebours ; annulée, rien n'est envoyé. L'envoi part
		// au moment même où le compte finit (decompter appelle envoyer) : page cachée ou quittée, il est
		// déjà en route quand la page se ferme.
		let jeton = session.jeton;
		let envoi = null;
		const envoyer = () => {
			jeton = session.jeton;
			envoi = appeler('POST', 'agir', {
				carte: carte.id,
				action: action.id,
				element: objetListe ? objetListe.id : null,
				champs,
			});
		};
		const quoi = texte(action.annulable);
		if (quoi) {
			if (!(await decompter(quoi, cleBouton, envoyer))) return;
		} else {
			envoyer();
		}
		const attente = montrerAttente(cle);
		let reponse;
		try {
			reponse = await envoi;
		} catch (refus) {
			attente.arreter();
			if (session.jeton !== jeton && !sessionFinie(refus)) return;   // session finie entre-temps
			// « Réessayer » : la même demande, sur le bouton redessiné entre-temps, sans redemander.
			refuse(cle, refus, 'action', () => {
				const vivant = controleDe(cleBouton);
				if (!vivant) return;
				vivant.focus({ preventScroll: true });
				agir(carte, objetListe, action, champs, vivant, true);
			});
			return;
		}
		attente.arreter();
		// Ce qui suit dessine la réponse : une erreur ici ne doit jamais faire renvoyer l'action.
		// Fait : les champs tapés pour cette action repartent vides (un prénom ajouté, un nom…).
		const bouton = declencheur.isConnected ? declencheur : controleDe(cleBouton);
		if (bouton && bouton.form) {
			for (const champ of bouton.form.querySelectorAll('input[type="text"]')) champ.value = '';
		}
		const fiche = objet(reponse.fiche);
		const fichier = fichierRecu(reponse.telecharger);
		ecrireMessage(cle, texte(reponse.message) || TEXTES.fait, 'ok', !fiche);
		vibrer('ok');
		// La fiche et le fichier d'abord : ils ne doivent jamais dépendre de la suite.
		if (fichier) montrerFichier(fichier);
		if (fiche) ouvrirFiche(fiche, declencheur);
		// « Débrancher » fait : une fin « Ne débranchez pas encore » affichée est relue (elle disparaît).
		if (reponse.travail || (action.id === 'debrancher' && suivi.finAffichee)) lireTravail();
		reussir(cleBouton);
		await lireVue();
		if (fiche && page.ficheOuverte) $('fiche-titre').focus();
		else if (fichier && !$('fichier').hidden) $('fichier-titre').focus();
	} finally {
		page.occupes.delete(cle);
		occuper(declencheur, false);
		occuper(controleDe(cleBouton), false);
	}
}

// Écrit une réponse sous sa carte (ou en tête de la rubrique si la carte a disparu) et la garde.
// liste : ce que la personne peut faire (remedes) ; refaire : la demande à renvoyer pour « Réessayer ».
function ecrireMessage(cle, phrase, sorte, dire, liste = [], refaire = null) {
	page.messages.set(cle, { cle, texte: phrase, sorte, remedes: liste, refaire, vu: false });
	afficherMessages();
	if (dire) annoncer(sorte === 'erreur' ? TEXTES.erreur + phrase : phrase);
}

function afficherMessages() {
	const actif = document.activeElement;
	const cleActive = actif && actif.dataset && (actif.dataset.cle || '').startsWith('remede|') ? actif.dataset.cle : '';
	const zones = new Map();
	for (const zone of $('rubrique-cartes').querySelectorAll('[data-zone]')) zones.set(zone.dataset.zone, zone);
	const orphelins = [];
	for (const zone of zones.values()) zone.hidden = true;
	for (const [cle, message] of page.messages) {
		const zone = zones.get(cle);
		if (zone) remplirMessage(zone, message);
		else orphelins.push(message);
	}
	const tete = $('rubrique-message');
	tete.hidden = true;
	if (orphelins.length) remplirMessage(tete, orphelins[orphelins.length - 1]);
	if (cleActive && document.activeElement !== actif) {
		const cible = [...document.querySelectorAll('.message-boutons [data-cle]')].find((b) => b.dataset.cle === cleActive);
		if (cible) cible.focus({ preventScroll: true });
	}
}

// Une réponse : son icône, sa phrase, puis ce que la personne peut faire (boutons). Elle apparaît en
// fondu la première fois seulement : redessinée (relecture de la vue), elle ne bouge plus.
function remplirMessage(zone, message) {
	zone.className = `message${message.sorte === 'ok' ? '' : ` ${message.sorte}`}`;
	if (!message.vu) {
		message.vu = true;
		faireApparaitre(zone);
	}
	zone.replaceChildren();
	const ligne = element('p', 'message-texte');
	ligne.append(icone(ICONES_MESSAGES[message.sorte] || ICONES_MESSAGES.ok));
	const phrase = element('span', '');
	if (message.sorte === 'erreur') phrase.append(element('span', 'pour-lecteur', TEXTES.erreur));
	phrase.append(message.texte);
	ligne.append(phrase);
	zone.append(ligne);
	const boutons = boutonsRemedes(message);
	if (boutons) zone.append(boutons);
	zone.hidden = false;
}

function petitBouton(nom, libelle, quand, cle = '') {
	const bouton = element('button', 'btn ghost petit');
	bouton.type = 'button';
	if (cle) bouton.dataset.cle = cle;
	bouton.append(icone(nom), libelle);
	bouton.addEventListener('click', () => quand(bouton));
	return bouton;
}

// Les boutons sous un refus (remedes). « Demander de l'aide » mène à la carte du rapport quand la
// vue en a une ; sinon, « Nous écrire » (le site HAKO).
function boutonsRemedes(message) {
	const liste = Array.isArray(message.remedes) ? message.remedes : [];
	const rangee = element('div', 'row message-boutons');
	const cle = (nom) => `remede|${message.cle}|${nom}`;
	// Sous la carte du rapport, « Demander de l'aide » renverrait au geste qui vient de rater.
	const surLeRapport = message.cle === cleZone('carte', CARTE_RAPPORT);
	for (const remede of liste) {
		if (remede === 'reessayer' && message.refaire) {
			rangee.append(petitBouton('arrow-path', TEXTES.reessayer, () => {
				page.messages.delete(message.cle);
				afficherMessages();
				message.refaire();
			}, cle(remede)));
		} else if (remede === 'mettreAJour') {
			rangee.append(petitBouton('arrow-path', TEXTES.mettreAJour, (bouton) => mettreAJour(message, bouton),
				cle(remede)));
		} else if (remede === 'aide' && !surLeRapport && rubriqueDuRapport()) {
			rangee.append(petitBouton('lifebuoy', TEXTES.demanderAide, () => demanderAide(), cle(remede)));
		} else if (remede === 'aide') {
			const lien = element('a', 'btn ghost petit');
			lien.href = ADRESSE_CONTACT;
			lien.append(icone('lifebuoy'), TEXTES.nousEcrire);
			rangee.append(lien);
		}
	}
	return rangee.childElementCount ? rangee : null;
}

// « Mettre la page à jour » : la vue relue montre où en est la HAKO (une action peut-être faite).
async function mettreAJour(message, bouton) {
	if (bouton.getAttribute('aria-busy') === 'true') return;
	occuper(bouton, true);
	const travail = message.cle === CARTE_TRAVAIL;
	if (travail) lireTravail();
	const relue = await lireVue();
	occuper(bouton, false);
	if (relue && travail && !$('travail-message').hidden) {
		remplirMessage($('travail-message'), { cle: CARTE_TRAVAIL, texte: TEXTES.aJour, sorte: 'info' });
		annoncer(TEXTES.aJour);
	} else if (relue && page.messages.get(message.cle) === message) {
		ecrireMessage(message.cle, TEXTES.aJour, 'info', true);
	}
}

// La rubrique qui a la carte du rapport pour notre équipe (Ma HAKO), ou null.
function rubriqueDuRapport() {
	if (!page.vue) return null;
	return rubriquesDe(page.vue).find((r) => r.cartes.some((c) => c.id === CARTE_RAPPORT)) || null;
}

// « Demander de l'aide » : la rubrique du rapport s'ouvre, la carte dit quoi faire, le focus va sur
// son bouton. Depuis une autre rubrique, c'est fait au dessin qui suit le changement d'adresse.
function demanderAide() {
	const rubrique = rubriqueDuRapport();
	if (!rubrique) return;
	page.aide = true;
	if (idDemande() === rubrique.id && $('rubrique').dataset.rubrique === rubrique.id) montrerAide();
	else location.hash = encodeURIComponent(rubrique.id);
}

function montrerAide() {
	if (!page.aide) return;
	page.aide = false;
	const cle = cleZone('carte', CARTE_RAPPORT);
	ecrireMessage(cle, TEXTES.aideRapport, 'info', true);
	const zone = [...$('rubrique-cartes').querySelectorAll('[data-zone]')].find((z) => z.dataset.zone === cle);
	const carte = zone ? zone.closest('.carte') : null;
	if (!carte) return;
	carte.scrollIntoView({ block: 'start', behavior: mouvementReduit.matches ? 'auto' : 'smooth' });
	const bouton = carte.querySelector('button');
	if (bouton) bouton.focus({ preventScroll: true });
}

// --- Un fichier à enregistrer (« telecharger » d'une action) ---

// {nom, texte} si la réponse a la forme que le service laisse passer (gestion.fichier_propre).
function fichierRecu(valeur) {
	const fichier = objet(valeur);
	if (!fichier || typeof fichier.nom !== 'string' || typeof fichier.texte !== 'string') return null;
	if (!/^[a-z0-9][a-z0-9.-]{0,79}$/.test(fichier.nom)) return null;
	return { nom: fichier.nom, texte: fichier.texte };
}

function montrerFichier(fichier) {
	fermerFichier();
	page.fichierAdresse = URL.createObjectURL(new Blob([fichier.texte], { type: 'text/plain;charset=utf-8' }));
	const lien = $('fichier-enregistrer');
	lien.href = page.fichierAdresse;
	lien.download = fichier.nom;
	$('fichier-titre').textContent = TEXTES.fichierPret(fichier.nom);
	$('fichier-texte').value = fichier.texte;
	$('fichier').hidden = false;
}

// Le texte du fichier quitte la page ; l'adresse blob: est rendue au navigateur.
function fermerFichier() {
	if (page.fichierAdresse) URL.revokeObjectURL(page.fichierAdresse);
	page.fichierAdresse = '';
	$('fichier').hidden = true;
	$('fichier-enregistrer').removeAttribute('href');
	$('fichier-titre').textContent = '';
	$('fichier-texte').value = '';
	montrerTexteFichier(false);
}

function montrerTexteFichier(montrer) {
	$('fichier-copie').hidden = !montrer;
	$('fichier-voir').setAttribute('aria-expanded', String(montrer));
	$('fichier-voir').textContent = montrer ? TEXTES.cacherTexte : TEXTES.voirTexte;
	$('fichier-copie-message').hidden = true;
}

// Sans HTTPS, navigator.clipboard n'existe pas : la page sélectionne le texte et demande la copie.
async function copierFichier() {
	const zone = $('fichier-texte');
	let copie = false;
	try {
		if (window.isSecureContext && navigator.clipboard) {
			await navigator.clipboard.writeText(zone.value);
			copie = true;
		}
	} catch {
		copie = false;
	}
	if (!copie) {
		zone.focus();
		zone.select();
		try {
			copie = document.execCommand('copy');
		} catch {
			copie = false;
		}
	}
	const message = $('fichier-copie-message');
	remplirMessage(message, { texte: copie ? TEXTES.copie : TEXTES.copieRatee, sorte: copie ? 'ok' : 'erreur' });
	annoncer(message.textContent);
}

// La fenêtre de confirmation. Rend vrai si la personne confirme.
let reponseFenetre = null;

function confirmer(action, demande, declencheur) {
	const fenetre = $('fenetre');
	const mot = texte(demande.taper).trim();
	$('fenetre-titre').textContent = texte(demande.titre) || texte(action.libelle) || action.id;
	$('fenetre-texte').textContent = texte(demande.texte);
	$('fenetre-texte').hidden = !texte(demande.texte);
	$('fenetre-taper').hidden = !mot;
	$('fenetre-mot-libelle').textContent = mot ? TEXTES.taper(mot) : '';
	$('fenetre-mot').value = '';
	$('fenetre-erreur').replaceChildren();
	const oui = $('fenetre-oui');
	oui.textContent = texte(demande.bouton) || texte(action.libelle) || action.id;
	oui.className = action.style === 'danger' ? CLASSES_BOUTON.danger : CLASSES_BOUTON.principal;
	fenetre.dataset.mot = mot;
	fenetre.returnValue = '';
	return new Promise((resoudre) => {
		reponseFenetre = (accepte) => {
			reponseFenetre = null;
			if (declencheur.isConnected) declencheur.focus();
			resoudre(accepte);
		};
		fenetre.showModal();
		// Une action qui efface : le focus va sur le mot à taper, ou sur « Annuler ».
		if (mot) $('fenetre-mot').focus();
		else if (action.style === 'danger') $('fenetre-non').focus();
		else oui.focus();
	});
}

function validerFenetre(evenement) {
	evenement.preventDefault();
	const fenetre = $('fenetre');
	const mot = fenetre.dataset.mot || '';
	if (mot && normaliser($('fenetre-mot').value) !== normaliser(mot)) {
		ecrireErreur($('fenetre-erreur'), TEXTES.taperFaux(mot));
		$('fenetre-mot').focus();
		return;
	}
	fenetre.close('oui');
}

// --- La fiche à imprimer : montrée une seule fois ---

function ouvrirFiche(fiche, declencheur) {
	// Un QR code de connexion arrivé après la fin de la session n'est pas montré.
	if (fiche.secret === true && !session.jeton) return;
	$('fiche-titre').textContent = texte(fiche.titre);
	$('fiche-lignes').replaceChildren(...liste(fiche.lignes).map((ligne) => {
		const div = element('div', 'ligne');
		div.append(element('dt', '', texte(ligne.libelle)), element('dd', '', texte(ligne.valeur)));
		return div;
	}));
	$('fiche-note').textContent = texte(fiche.note);
	$('fiche-note').hidden = !texte(fiche.note);
	dessinerQr(fiche.qr);
	$('fiche-qr').setAttribute('aria-label', texte(fiche.adresse) ? 'QR code de l’adresse écrite dessous'
		: 'QR code à scanner avec le téléphone');
	page.ficheSecrete = fiche.secret === true;
	$('fiche').classList.toggle('fiche-secrete', page.ficheSecrete);
	$('fiche-imprimer-rangee').hidden = page.ficheSecrete;
	$('fiche-adresse').textContent = texte(fiche.adresse);
	$('fiche-adresse').hidden = !texte(fiche.adresse);
	$('fiche-date').textContent = TEXTES.ficheFaite(jour.format(new Date(page.heureBox || Date.now())));
	// Seule une fiche que la HAKO ne remontrera pas (un mot de passe : « unique ») demande d'être gardée.
	page.ficheUnique = fiche.unique === true;
	$('fiche-unique').hidden = !page.ficheUnique;
	$('fiche-case').hidden = !page.ficheUnique;
	$('fiche-gardee').checked = false;
	$('fiche-erreur').replaceChildren();
	page.avantFiche = declencheur;
	page.ficheOuverte = true;
	montrerEcrans();
	window.scrollTo(0, 0);
	$('fiche-titre').focus();
	annoncer(texte(fiche.titre));
}

// Lignes de 0 et de 1 (1 = point noir), carré, marge comprise (comme gestion.qr_valide).
function qrValide(lignes) {
	return Array.isArray(lignes) && lignes.length >= QR_MIN && lignes.length <= QR_MAX
		&& lignes.every((ligne) => typeof ligne === 'string' && ligne.length === lignes.length && /^[01]+$/.test(ligne));
}

// Le QR code dans la toile : tailles par les attributs width et height (pas de style posé), points
// noirs sur fond blanc, agrandi par la feuille de style sans flou (image-rendering).
function dessinerQr(lignes) {
	const toile = $('fiche-qr');
	const dessin = qrValide(lignes) ? toile.getContext('2d') : null;
	$('fiche-qr-bloc').hidden = !dessin;
	if (!dessin) {
		toile.width = 0;
		toile.height = 0;
		return;
	}
	const cote = lignes.length * PIXELS_QR;
	toile.width = cote;
	toile.height = cote;
	dessin.fillStyle = '#fff';
	dessin.fillRect(0, 0, cote, cote);
	dessin.fillStyle = '#000';
	lignes.forEach((ligne, y) => {
		for (let x = 0; x < ligne.length; x += 1) {
			if (ligne[x] === '1') dessin.fillRect(x * PIXELS_QR, y * PIXELS_QR, PIXELS_QR, PIXELS_QR);
		}
	});
}

// Vrai si une fiche « unique » est ouverte sans que la case soit cochée : on ne la quitte pas.
function ficheAGarder() {
	return page.ficheOuverte && page.ficheUnique && !$('fiche-gardee').checked;
}

function demanderFicheGardee() {
	ecrireErreur($('fiche-erreur'), TEXTES.ficheGardee);
	$('fiche-gardee').focus();
}

function fermerFiche() {
	if (ficheAGarder()) {
		demanderFicheGardee();
		return;
	}
	// Le mot de passe quitte la page.
	$('fiche-titre').textContent = '';
	$('fiche-lignes').replaceChildren();
	$('fiche-note').textContent = '';
	$('fiche-adresse').textContent = '';
	dessinerQr(null);
	page.ficheOuverte = false;
	page.ficheUnique = false;
	page.ficheSecrete = false;
	$('fiche').classList.remove('fiche-secrete');
	$('fiche-imprimer-rangee').hidden = false;
	montrerEcrans();
	const avant = page.avantFiche;
	page.avantFiche = null;
	// Retour au bouton qui a donné la fiche : les cartes ont pu être redessinées entre-temps.
	const cle = avant && avant.dataset ? avant.dataset.cle : '';
	const controles = [...$('rubrique-cartes').querySelectorAll('[data-cle]')];
	const meme = cle ? controles.find((n) => n.dataset.cle === cle) : null;
	if (!session.jeton) focusEcran();
	else if (avant && avant.isConnected) avant.focus();
	else if (meme) meme.focus();
	else if (cle && !$('rubrique').hidden) focusSansControle(cle);
	else focusEcran();
}

// --- Le travail en cours : GET /api/gestion/travail ---
// {"travail": {sorte, titre, debut, etape, fait, total, phrase, debrancher, arret_demande} ou null,
//  "dernier": {sorte, fin, resultat, titre, debrancher ('oui', 'non' ou null), phrase et nombres (avec
//  la session seulement)} ou null, "attente": la dernière fin en « non » (même forme) ou null}

function phraseDebrancher(valeur) {
	if (valeur === true) return TEXTES.debrancherHako;
	const quoi = texte(valeur).trim();
	if (!quoi) return '';
	return /^ne\s/i.test(quoi) ? quoi : TEXTES.debrancher(quoi.replace(/\.$/, ''));
}

function consigneConnue(valeur) {
	return typeof valeur === 'string' && Object.hasOwn(TEXTES.consignes, valeur) ? valeur : '';
}

function phraseConsigne(consigne) {
	return consigneConnue(consigne) ? TEXTES.consignes[consigne] : '';
}

// « sorte|date » : ce qui distingue une fin d'une autre (suivi.fin, suivi.fermee).
function cleFin(dernier) {
	return `${texte(dernier.sorte)}|${texte(dernier.fin)}`;
}

// Une fin qu'on ne suivait pas (page rechargée, travail fini ailleurs) : montrée seulement si elle
// dit « Ne débranchez pas encore » (le seul cas dangereux : « Vous pouvez débrancher » remontré après
// la copie de nuit ferait débrancher le disque de secours), si elle est récente et si « Fermer ce
// message » ne l'a pas fermée ici.
function finAMontrer(dernier) {
	if (consigneConnue(dernier.debrancher) !== 'non') return false;
	if (cleFin(dernier) === suivi.fermee) return false;
	const fin = Date.parse(texte(dernier.fin));
	return Number.isFinite(fin) && (page.heureBox || Date.now()) - fin < FIN_RECENTE;
}

function boutonArreter() {
	$('travail-arreter').hidden = !(session.jeton && suivi.enCours && !suivi.arretDemande);
}

function dessinerTravail(travail) {
	const bande = $('bande-travail');
	suivi.enCours = true;
	suivi.finAffichee = false;
	suivi.finLue = '';
	suivi.sorte = texte(travail.sorte);
	suivi.titre = texte(travail.titre) || TEXTES.travailSansTitre;
	suivi.arretDemande = travail.arret_demande === true;
	bande.hidden = false;
	bande.classList.remove('travail-fini', 'travail-rate');
	$('travail-point').className = POINTS.attention;
	$('travail-titre').textContent = suivi.titre;
	$('travail-etat').textContent = suivi.arretDemande ? TEXTES.arretDemande : TEXTES.enCours;
	const debrancher = phraseDebrancher(travail.debrancher);
	$('travail-debrancher').textContent = debrancher;
	const barre = $('travail-barre');
	barre.hidden = false;
	const total = Number(travail.total);
	const fait = Number(travail.fait);
	if (total > 0 && fait >= 0) {
		barre.max = total;
		barre.value = Math.min(fait, total);
	} else {
		barre.removeAttribute('value');
	}
	const phrase = texte(travail.phrase);
	$('travail-phrase').textContent = phrase;
	$('travail-phrase').hidden = !phrase;
	const etape = texte(travail.etape);
	$('travail-etape').textContent = etape ? TEXTES.etape(etape) : '';
	$('travail-etape').hidden = !etape;
	$('travail-fermer-page').hidden = false;
	$('travail-fermer').hidden = true;
	boutonArreter();
	// Une annonce par étape franchie, pas une par photo copiée.
	const signe = `${suivi.sorte}|${etape}|${suivi.arretDemande}`;
	if (signe !== suivi.signe) {
		suivi.signe = signe;
		const etapeLue = etape ? `${TEXTES.etape(etape)}.` : '';
		const lus = [`${suivi.titre}.`, $('travail-etat').textContent, etapeLue, debrancher];
		annoncer(lus.filter(Boolean).join(' '));
	}
}

// La fin du travail qu'on suivait, ou d'une fin à montrer (finAMontrer). Sans la session, le service
// ne rend pas la phrase de fin : la consigne fixe dit quand même s'il faut attendre pour débrancher.
function dessinerFin(dernier) {
	const resultat = Object.hasOwn(TEXTES.resultats, dernier.resultat) ? dernier.resultat : 'fini';
	const bande = $('bande-travail');
	suivi.enCours = false;
	suivi.finAffichee = true;
	suivi.signe = '';
	suivi.sorte = texte(dernier.sorte);
	suivi.titre = texte(dernier.titre) || suivi.titre;
	suivi.consigne = consigneConnue(dernier.debrancher);
	suivi.fin = cleFin(dernier);
	const avaitFocus = bande.contains(document.activeElement);
	let occupes = 0;
	for (const [cle, message] of page.messages) {
		if (message.occupe) {
			page.messages.delete(cle);
			occupes += 1;
		}
	}
	if (occupes) afficherMessages();
	bande.hidden = false;
	bande.classList.toggle('travail-fini', resultat === 'fini');
	bande.classList.toggle('travail-rate', resultat === 'rate');
	$('travail-point').className = POINTS_FIN[resultat];
	$('travail-message').hidden = true;
	$('travail-titre').textContent = suivi.titre || TEXTES.travailSansTitre;
	$('travail-etat').textContent = TEXTES.resultats[resultat];
	const phrase = texte(dernier.phrase);
	// La phrase de fin dit déjà s'il faut débrancher : la consigne seulement sans elle.
	const consigne = phrase ? '' : phraseConsigne(suivi.consigne);
	$('travail-debrancher').textContent = consigne;
	$('travail-barre').hidden = true;
	$('travail-phrase').textContent = phrase;
	$('travail-phrase').hidden = !phrase;
	$('travail-etape').hidden = true;
	$('travail-fermer-page').hidden = true;
	$('travail-fermer').hidden = false;
	boutonArreter();
	if (avaitFocus) $('travail-fermer').focus({ preventScroll: true });
	// Relue au retour sur la page : annoncée seulement si elle a changé (la phrase après le mot de passe).
	const lue = [`${suivi.titre}.`, TEXTES.resultats[resultat], phrase || consigne].filter(Boolean).join(' ');
	if (lue !== suivi.finLue) {
		suivi.finLue = lue;
		annoncer(lue);
	}
}

function cacherTravail() {
	suivi.enCours = false;
	suivi.signe = '';
	if (!suivi.finAffichee) $('bande-travail').hidden = true;
	boutonArreter();
}

function programmerTravail(delai) {
	clearTimeout(suivi.minuterie);
	suivi.minuterie = document.hidden ? 0 : setTimeout(lireTravail, delai);
}

async function lireTravail() {
	clearTimeout(suivi.minuterie);
	suivi.minuterie = 0;
	const avant = suivi.enCours;
	let reponse;
	try {
		reponse = await appeler('GET', 'travail', undefined, { geste: false });
	} catch {
		// La bande reste comme elle est : « Ne débranchez pas » ne doit pas disparaître sur un raté.
		if (avant) programmerTravail(RELECTURE_APRES_ECHEC);
		return;
	}
	const travail = objet(reponse.travail);
	if (travail) {
		dessinerTravail(travail);
		programmerTravail(RELECTURE_TRAVAIL);
		return;
	}
	const dernier = objet(reponse.dernier);
	const attente = objet(reponse.attente);
	const affichee = suivi.finAffichee ? suivi.fin : '';
	if (attente && consigneConnue(attente.debrancher) === 'non'
		&& (cleFin(attente) === affichee || finAMontrer(attente))) {
		// « Ne débranchez pas encore » d'abord : la plus récente pas oubliée, même si un autre travail a
		// fini après elle (lecture d'une clé, copie de nuit qui dirait « Vous pouvez débrancher »).
		dessinerFin(attente);
	} else if (affichee && suivi.consigne === 'non') {
		// « Ne débranchez pas encore » affiché, puis le disque débranché sans risque (le service a oublié
		// la consigne) : la fin n'a plus rien à dire, elle disparaît.
		suivi.finAffichee = false;
		cacherTravail();
	} else if (dernier && ((avant && texte(dernier.sorte) === suivi.sorte) || cleFin(dernier) === affichee)) {
		// La fin du travail suivi, ou celle déjà affichée (relue avec le jeton, elle a sa phrase) : la même
		// fin seulement, pas une autre de la même sorte finie depuis (la copie de nuit, le lendemain).
		dessinerFin(dernier);
	} else if (dernier && !avant && finAMontrer(dernier)) {
		// Une fin récente qui dit quoi faire du disque (page rechargée, travail fini sans cette page).
		dessinerFin(dernier);
	} else {
		cacherTravail();
	}
	// Fin d'un travail : les cartes ont changé (copie faite, carte rangée…).
	if (avant && session.jeton) await lireVue();
}

// confirmee : « Réessayer » sous un refus, sans redemander.
async function arreterTravail(confirmee = false) {
	const bouton = $('travail-arreter');
	if (page.occupes.has(CARTE_TRAVAIL)) return;
	const action = { id: 'arreter', libelle: TEXTES.arreter.libelle, style: 'normal' };
	const demande = {
		titre: TEXTES.arreter.titre, texte: TEXTES.arreter.texte(suivi.titre), bouton: TEXTES.arreter.bouton,
	};
	if (!confirmee && !(await confirmer(action, demande, bouton))) return;
	if (page.occupes.has(CARTE_TRAVAIL) || !session.jeton) return;
	page.occupes.add(CARTE_TRAVAIL);
	occuper(bouton, true);
	const message = $('travail-message');
	try {
		// Arrêter est le côté sûr (ce qui est fait reste fait), déjà confirmé : pas de compte à rebours.
		const corps = { carte: CARTE_TRAVAIL, action: 'arreter', element: null, champs: {} };
		const reponse = await appeler('POST', 'agir', corps);
		remplirMessage(message, { texte: texte(reponse.message) || TEXTES.fait, sorte: 'ok' });
		// « Arrêter » va disparaître : le focus passe à la réponse, qui est lue à ce moment-là.
		message.focus();
	} catch (refus) {
		if (sessionFinie(refus)) {
			finirSession('action');
		} else {
			// « Mettre la page à jour » relit le travail : il est peut-être déjà arrêté.
			remplirMessage(message, { cle: CARTE_TRAVAIL, texte: phraseRefus(refus, true), sorte: 'erreur',
				remedes: remedes(refus, 'action'), refaire: () => arreterTravail(true) });
			annoncer(message.textContent);
			vibrer('erreur');
		}
	} finally {
		page.occupes.delete(CARTE_TRAVAIL);
		occuper(bouton, false);
	}
	lireTravail();
}

// --- « Annuler » : une grosse action part après un compte à rebours ---

// Montre la bande #annuler pendant DECOMPTE secondes. Rend vrai quand l'action part : compte au bout,
// page cachée ou quittée (envoyerAttente), autre grosse action lancée (une seule à la fois), « Terminer ».
// Rend faux si la personne a annulé, ou si la session a fini (plus rien ne peut partir). envoyer est
// appelé au moment même où l'action part, avant que la page ne se ferme. Le focus va sur « Annuler »
// (le clavier et les lecteurs d'écran l'atteignent dans les 3 s), puis revient au bouton de l'action.
let tourAnnuler = 0;              // chaque compte à rebours a son numéro : « Annulé » cache la bande du sien seulement

function decompter(quoi, cleBouton = '', envoyer = null) {
	if (enAttente) enAttente.finir(true);
	tourAnnuler += 1;
	const tour = tourAnnuler;
	const bande = $('annuler');
	const texteBande = $('annuler-texte');
	const annuler = $('annuler-bouton');
	return new Promise((resoudre) => {
		let reste = DECOMPTE;
		let minuterie = 0;
		const attente = {
			finir(partir, phrase = TEXTES.annule) {
				if (enAttente !== attente) return;
				enAttente = null;
				clearInterval(minuterie);
				// Le focus quitte « Annuler » avant qu'il disparaisse : il revient au bouton de l'action.
				if (document.activeElement === annuler || document.activeElement === document.body) {
					const retour = cleBouton ? controleDe(cleBouton) : null;
					if (retour) retour.focus({ preventScroll: true });
					else annuler.blur();
				}
				if (partir) {
					bande.hidden = true;
					if (envoyer) envoyer();
				} else {
					bande.classList.add('annuler-fait');
					texteBande.replaceChildren(icone('arrow-uturn-left'), phrase);
					annuler.hidden = true;
					annoncer(phrase);
					setTimeout(() => {
						if (tour === tourAnnuler) bande.hidden = true;
					}, ANNULE_MONTRE);
				}
				resoudre(partir);
			},
		};
		enAttente = attente;
		const ecrire = () => texteBande.replaceChildren(icone('clock'), TEXTES.decompte(quoi, reste));
		bande.classList.remove('annuler-fait');
		annuler.hidden = false;
		ecrire();
		bande.hidden = false;
		faireApparaitre(bande);
		faireApparaitre($('annuler-barre'));
		annuler.focus({ preventScroll: true });
		annoncer(TEXTES.decompteLu(quoi, DECOMPTE));
		minuterie = setInterval(() => {
			reste -= 1;
			if (reste <= 0) attente.finir(true);
			else ecrire();
		}, 1000);
	});
}

function annulerAttente() {
	if (enAttente) enAttente.finir(false);
}

// Page cachée (autre application, téléphone en veille) ou quittée pendant un compte à rebours :
// l'action part tout de suite, en keepalive, pour aller au bout même si la page se ferme ensuite.
// Rend vrai si une action est partie.
function envoyerAttente() {
	if (!enAttente) return false;
	page.sortie = true;
	try {
		enAttente.finir(true);
	} finally {
		page.sortie = false;
	}
	return true;
}

async function reessayerVue() {
	const bouton = $('vue-reessayer');
	if (bouton.getAttribute('aria-busy') === 'true') return;
	occuper(bouton, true);
	try {
		await lireVue();
	} finally {
		occuper(bouton, false);
	}
	if (!$('vue-erreur').hidden) {
		faireApparaitre($('vue-erreur'));
		$('vue-erreur-texte').focus();
	} else if (document.activeElement === bouton || document.activeElement === document.body) {
		$('titre-page').focus();
	}
}

function fermerFinTravail() {
	suivi.finAffichee = false;
	suivi.fermee = suivi.fin;
	$('bande-travail').hidden = true;
	$('travail-message').hidden = true;
	focusEcran();
}

// --- Navigation entre les rubriques (adresse /gerer/#rubrique) ---

function changerRubrique() {
	if (!session.jeton || !page.vue) return;
	const avant = $('rubrique').dataset.rubrique;
	page.messages.clear();
	fermerFichier();
	dessinerGestion();
	if ($('rubrique').dataset.rubrique !== avant) faireApparaitre($('rubrique'));
	window.scrollTo(0, 0);
	if (page.ficheOuverte) return;
	if (page.aide) {
		montrerAide();
		return;
	}
	const lien = [...document.querySelectorAll('.rubrique-lien')].find((a) => a.dataset.rubrique === avant);
	if ($('rubrique').hidden && lien) lien.focus();
	else focusEcran();
}

// --- Mise en route ---

function demarrer() {
	$('pied').textContent = `HakOS · http://${location.host}`;
	$('mot-formulaire').addEventListener('submit', seConnecter);
	$('oubli-verifier').addEventListener('click', () => lireOubli(true));
	$('oubli-bouton').addEventListener('click', donnerNouveauMot);
	$('mot-afficher').addEventListener('change', () => {
		$('mot').type = $('mot-afficher').checked ? 'text' : 'password';
	});
	$('terminer').addEventListener('click', terminer);
	$('vue-reessayer').addEventListener('click', reessayerVue);
	$('annuler-bouton').addEventListener('click', annulerAttente);
	// Échap annule aussi le compte à rebours (sauf dans une fenêtre de confirmation, qu'il ferme).
	document.addEventListener('keydown', (evenement) => {
		if (evenement.key === 'Escape' && enAttente && !$('fenetre').open) annulerAttente();
	});
	$('fiche-imprimer').addEventListener('click', () => window.print());
	$('fiche-fermer').addEventListener('click', fermerFiche);
	$('fiche-gardee').addEventListener('change', () => $('fiche-erreur').replaceChildren());
	$('fichier-voir').addEventListener('click', () => montrerTexteFichier($('fichier-copie').hidden));
	$('fichier-copier').addEventListener('click', copierFichier);
	$('fichier-fermer').addEventListener('click', () => {
		fermerFichier();
		focusEcran();
	});
	$('travail-arreter').addEventListener('click', () => arreterTravail());
	$('travail-fermer').addEventListener('click', fermerFinTravail);
	$('fenetre-formulaire').addEventListener('submit', validerFenetre);
	$('fenetre-non').addEventListener('click', () => $('fenetre').close('non'));
	$('fenetre').addEventListener('close', () => {
		if (reponseFenetre) reponseFenetre($('fenetre').returnValue === 'oui');
	});
	window.addEventListener('hashchange', changerRubrique);
	grandEcran.addEventListener('change', () => dessinerGestion());
	// Au retour sur la page (téléphone sorti de veille, onglet rouvert) : tout est relu tout de suite.
	// Page cachée (téléphone en veille, autre application) pendant un compte à rebours : l'action part
	// tout de suite ; la personne lit sa réponse en revenant.
	document.addEventListener('visibilitychange', () => {
		programmerChangement();
		if (document.hidden) {
			envoyerAttente();
			return;
		}
		lireTravail();
		if (!session.jeton) return;
		if (sessionPerimee()) verifierSession();
		else lireVue();
	});
	// Une fiche pas encore gardée : le navigateur demande avant de quitter la page.
	window.addEventListener('beforeunload', (evenement) => {
		if (ficheAGarder()) evenement.preventDefault();
	});
	// Quitter la page envoie l'action qui attendait son compte à rebours (si la page cachée ne l'a pas
	// déjà fait), et ferme la session : le jeton disparaît avec la page de toute façon. Sauf sous une
	// demande partie et pas encore répondue, celle-là comprise : fermée la première, la session la
	// couperait en route ; elle finit seule (10 minutes sans geste).
	window.addEventListener('pagehide', () => {
		envoyerAttente();
		if (page.envois === 0) fermerSessionSurLaHako(true);
	});
	setInterval(verifierSession, VERIFICATION_SESSION);
	montrerEcrans();
	lireTravail();
	lireOubli(false);
}

demarrer();
