/*
 * Page d'état de la HAKO (http://hako.local) : liens des applications par leur nom, et état de la
 * box lu chaque minute dans /api/etat (JSON écrit par le service hakos-etat, sans aucun secret).
 * En haut, le travail en cours et les cartes « À faire », lus dans /api/gestion/resume (service
 * hakos-gestion, sans session : ni prénom ni nom de fichier) ; le travail est relu toutes les
 * 2 s tant qu'il dure. Si cette route ne répond pas, rien ne change sur la page.
 * Ne parle qu'à la box (politique de contenu : connect-src 'self').
 */
'use strict';

const $ = (id) => document.getElementById(id);
const nombre = new Intl.NumberFormat('fr-FR');
const ESPACE = ' ';
const A_FAIRE_MAX = 3;
const RELECTURE_TRAVAIL = 2000;        // ms, pendant un travail
const RELECTURE_APRES_ECHEC = 5000;    // ms, si la HAKO n'a pas répondu pendant un travail
const GARDE_FIN = 60_000;              // ms pendant lesquelles la fin d'un travail reste affichée
const POINTS = { ok: 'dot', attention: 'dot warn', probleme: 'dot bad', attente: 'dot attente' };
const RANGS = { probleme: 3, attention: 2, attente: 1, ok: 0 };
const FINS_TRAVAIL = {
	fini: ['dot', 'Terminé.'],
	rate: ['dot bad', 'N’a pas pu aller au bout.'],
	interrompu: ['dot warn', 'Arrêté avant la fin.'],
};
const dateCopie = new Intl.DateTimeFormat('fr-FR', {
	day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit',
});
// Le travail suivi : sa sorte et son titre servent à dire la fin (GET /travail ne rend alors que
// « dernier », sans titre).
const suivi = { minuterie: 0, enCours: false, sorte: '', titre: '', signe: '', finJusqua: 0 };

// hako.local → hako-photos.local ; hako-2.local → hako-2-photos.local. Ouverte par l'adresse IP,
// la page garde /photos et /fichiers, que nginx renvoie vers les ports de secours.
function liensDesApplications() {
	const trouve = /^(hako(?:-[0-9]+)?)(?:\.local)?$/.exec(location.hostname);
	if (trouve) {
		$('lien-photos').href = `http://${trouve[1]}-photos.local/`;
		$('lien-fichiers').href = `http://${trouve[1]}-fichiers.local/`;
	}
}

// Octets en Go ou To décimaux, comme sur l'emballage des disques.
function taille(octets) {
	if (octets >= 1e12) {
		const to = octets / 1e12;
		return `${nombre.format(Math.round(to * 10) / 10)}${ESPACE}To`;
	}
	return `${nombre.format(Math.round(octets / 1e9))}${ESPACE}Go`;
}

function duree(secondes) {
	const jours = Math.floor(secondes / 86400);
	if (jours >= 1) return `${nombre.format(jours)}${ESPACE}jour${jours > 1 ? 's' : ''}`;
	const heures = Math.floor(secondes / 3600);
	if (heures >= 1) return `${heures}${ESPACE}heure${heures > 1 ? 's' : ''}`;
	const minutes = Math.max(1, Math.floor(secondes / 60));
	return `${minutes}${ESPACE}minute${minutes > 1 ? 's' : ''}`;
}

function quand(age) {
	if (age < 90) return 'Vérifié à l’instant.';
	return `Vérifié il y a ${duree(age)}.`;
}

function montrer(id, visible) {
	$(id).hidden = !visible;
}

function etatGeneral(niveau, texte) {
	$('etat-point').className = `dot${niveau === 'ok' ? '' : niveau === 'bad' ? ' bad' : niveau === 'attente' ? ' attente' : ' warn'}`;
	$('etat-texte').textContent = texte;
}

function afficher(etat, age) {
	const problemes = [];

	const disque = etat.disque;
	let presquePlein = false;
	if (disque && disque.total > 0) {
		const part = disque.utilise / disque.total;
		presquePlein = part >= 0.9;
		$('disque').textContent = `${taille(disque.utilise)} sur ${taille(disque.total)}`;
		$('disque-barre').style.width = `${Math.min(100, Math.round(part * 100))}%`;
		$('disque-barre').className = presquePlein ? 'warn' : '';
	} else {
		$('disque').textContent = '—';
	}
	montrer('note-disque', presquePlein);
	if (presquePlein) problemes.push(['warn', 'Presque plus de place.']);

	$('photos').textContent = Number.isInteger(etat.photos) ? nombre.format(etat.photos) : '—';
	$('allumee').textContent = Number.isInteger(etat.allumee_depuis) ? duree(etat.allumee_depuis) : '—';

	const t = etat.temperature;
	const r = etat.ralentissement || {};
	if (typeof t === 'number') {
		$('temperature').textContent = t >= 80 || r.chaleur ? 'Trop chaude' : t >= 70 ? 'Chaude' : 'Normale';
		$('temperature-detail').textContent = `${nombre.format(Math.round(t))}${ESPACE}°C`;
	} else {
		$('temperature').textContent = '—';
		$('temperature-detail').textContent = 'Pas de mesure';
	}
	montrer('note-chaleur', Boolean(r.chaleur_depuis_demarrage));
	montrer('note-alimentation', Boolean(r.alimentation_depuis_demarrage));
	if (r.chaleur || t >= 80) problemes.push(['warn', 'La HAKO a trop chaud.']);
	if (r.alimentation) problemes.push(['warn', 'L’alimentation est trop faible.']);

	const apps = etat.applications || {};
	const enPanne = [];
	if (apps.photos === 'panne') enPanne.push('les photos');
	if (apps.fichiers === 'panne') enPanne.push('les fichiers');
	const demarrage = apps.photos === 'demarrage' || apps.fichiers === 'demarrage';
	if (enPanne.length) {
		const quoi = enPanne.join(' et ');
		const phrase = `${quoi[0].toUpperCase()}${quoi.slice(1)} ne répondent pas.`;
		// Jamais « débranchez-la » : débrancher une HAKO allumée peut abîmer ce qu'elle écrit. Sans les
		// photos, « Gérer ma HAKO » ne peut pas vérifier le mot de passe : pas de « Redémarrer » à proposer.
		const photos = enPanne.includes('les photos');
		$('note-applications-texte').textContent = photos
			? `${phrase} Attendez quelques minutes, puis rechargez cette page. Si cela continue, écrivez-nous${ESPACE}: `
				+ 'nous vous dirons comment la redémarrer sans rien abîmer.'
			: `${phrase} Redémarrez la HAKO${ESPACE}: dans «${ESPACE}Gérer ma HAKO${ESPACE}», Ma HAKO, `
				+ `«${ESPACE}Redémarrer${ESPACE}». Si cela continue, écrivez-nous.`;
		montrer('note-applications-redemarrer', !photos);
		problemes.unshift(['bad', phrase]);
	} else if (demarrage) {
		problemes.push(['warn', 'La HAKO démarre, encore un instant.']);
	}
	montrer('note-applications', enPanne.length > 0);

	if (age > 300) problemes.push(['warn', 'L’état n’a pas été vérifié récemment.']);

	if (problemes.length) etatGeneral(problemes[0][0], problemes[0][1]);
	else etatGeneral('ok', 'Tout va bien.');
	$('etat-quand').textContent = quand(Math.max(0, age));

	$('pied').textContent = `HakOS${etat.version ? ` ${etat.version}` : ''} · http://${location.host}`;
}

async function lire() {
	try {
		const reponse = await fetch('/api/etat', { cache: 'no-store', headers: { Accept: 'application/json' } });
		if (!reponse.ok) throw new Error(String(reponse.status));
		const etat = await reponse.json();
		// L'heure de la box (en-tête Date) plutôt que celle de l'appareil, qui peut être fausse.
		const maintenant = Date.parse(reponse.headers.get('Date') || '') || Date.now();
		afficher(etat, Math.round(maintenant / 1000 - etat.verifie));
		montrer('etat-reessayer', false);
	} catch {
		etatGeneral('warn', 'État illisible pour le moment.');
		$('etat-quand').textContent = 'La HAKO vient peut-être de démarrer. Nouvel essai dans une minute, ou tout de suite :';
		montrer('etat-reessayer', true);
	}
}

// « Réessayer » sous un état illisible : le bouton tourne pendant la lecture.
async function relire() {
	const bouton = $('etat-reessayer');
	if (bouton.getAttribute('aria-busy') === 'true') return;
	bouton.setAttribute('aria-busy', 'true');
	try {
		await lire();
	} finally {
		bouton.removeAttribute('aria-busy');
	}
}

// --- « Gérer ma HAKO » : travail en cours et « À faire » (GET /api/gestion/resume) ---

function texte(valeur) {
	if (typeof valeur === 'string') return valeur;
	if (typeof valeur === 'number' && Number.isFinite(valeur)) return nombre.format(valeur);
	return '';
}

function objet(valeur) {
	return valeur && typeof valeur === 'object' && !Array.isArray(valeur) ? valeur : null;
}

function annoncer(phrase) {
	$('annonce').textContent = '';
	setTimeout(() => { $('annonce').textContent = phrase; }, 50);
}

function phraseDebrancher(valeur) {
	if (valeur === true) return 'Ne débranchez pas la HAKO.';
	const quoi = texte(valeur).trim();
	if (!quoi) return '';
	return /^ne\s/i.test(quoi) ? quoi : `Ne débranchez pas ${quoi.replace(/\.$/, '')}.`;
}

// Le travail en cours : {sorte, titre, etape, fait, total, phrase, debrancher, arret_demande}.
function afficherTravail(travail) {
	const bande = $('bande-travail');
	suivi.enCours = true;
	suivi.finJusqua = 0;
	suivi.sorte = texte(travail.sorte);
	suivi.titre = texte(travail.titre) || 'Travail de la HAKO';
	bande.hidden = false;
	bande.classList.remove('travail-fini', 'travail-rate');
	$('travail-point').className = POINTS.attention;
	$('travail-titre').textContent = suivi.titre;
	$('travail-etat').textContent = travail.arret_demande === true ? 'Arrêt demandé.' : 'En cours.';
	const debrancher = phraseDebrancher(travail.debrancher);
	$('travail-debrancher').textContent = debrancher;
	const barre = $('travail-barre');
	const total = Number(travail.total);
	const fait = Number(travail.fait);
	barre.hidden = false;
	if (total > 0 && fait >= 0) {
		barre.max = total;
		barre.value = Math.min(fait, total);
	} else {
		barre.removeAttribute('value');
	}
	$('travail-phrase').textContent = texte(travail.phrase);
	$('travail-phrase').hidden = !texte(travail.phrase);
	$('travail-fermer-page').hidden = false;
	const signe = `${suivi.sorte}|${texte(travail.etape)}`;
	if (signe !== suivi.signe) {
		suivi.signe = signe;
		annoncer([`${suivi.titre}.`, $('travail-etat').textContent, debrancher].filter(Boolean).join(' '));
	}
}

// La fin du travail qu'on suivait, gardée une minute. Sans le mot de passe de la personne
// responsable, le service ne dit que le résultat (la phrase de fin peut citer un prénom).
function afficherFin(dernier) {
	const resultat = Object.hasOwn(FINS_TRAVAIL, dernier.resultat) ? dernier.resultat : 'fini';
	const bande = $('bande-travail');
	suivi.enCours = false;
	suivi.signe = '';
	suivi.finJusqua = Date.now() + GARDE_FIN;
	bande.hidden = false;
	bande.classList.toggle('travail-fini', resultat === 'fini');
	bande.classList.toggle('travail-rate', resultat === 'rate');
	$('travail-point').className = FINS_TRAVAIL[resultat][0];
	$('travail-titre').textContent = suivi.titre;
	$('travail-etat').textContent = FINS_TRAVAIL[resultat][1];
	$('travail-debrancher').textContent = '';
	$('travail-barre').hidden = true;
	// Sans la phrase de fin, au moins où regarder quand ça n'a pas marché.
	const conseil = resultat === 'rate'
		? `Ouvrez «${ESPACE}Gérer ma HAKO${ESPACE}» pour savoir quoi faire.`
		: '';
	$('travail-phrase').textContent = conseil;
	$('travail-phrase').hidden = !conseil;
	$('travail-fermer-page').hidden = true;
	annoncer([`${suivi.titre}.`, FINS_TRAVAIL[resultat][1], conseil].filter(Boolean).join(' '));
}

function sansTravail() {
	suivi.enCours = false;
	suivi.signe = '';
	if (Date.now() >= suivi.finJusqua) $('bande-travail').hidden = true;
}

function afficherAFaire(cartes) {
	const triees = (Array.isArray(cartes) ? cartes : [])
		.filter((c) => objet(c) && texte(c.titre))
		.sort((a, b) => (RANGS[b.niveau] || 0) - (RANGS[a.niveau] || 0));
	const montrees = triees.slice(0, A_FAIRE_MAX);
	$('a-faire').hidden = montrees.length === 0;
	$('a-faire-liste').replaceChildren(...montrees.map((carte, rang) => {
		const li = document.createElement('li');
		li.className = 'a-faire-carte';
		const ligne = document.createElement('p');
		ligne.className = 'status';
		const point = document.createElement('span');
		point.className = POINTS[carte.niveau] || POINTS.attention;
		point.setAttribute('aria-hidden', 'true');
		const titre = document.createElement('span');
		titre.id = `a-faire-${rang}`;
		titre.textContent = texte(carte.titre);
		ligne.append(point, titre);
		li.append(ligne);
		if (texte(carte.texte)) {
			const phrase = document.createElement('p');
			phrase.textContent = texte(carte.texte);
			li.append(phrase);
		}
		// Seulement une rubrique de « Gérer ma HAKO » : jamais un lien venu d'ailleurs.
		const lien = document.createElement('a');
		lien.className = 'btn ghost';
		lien.href = /^\/gerer\/(#[A-Za-z0-9_-]+)?$/.test(texte(carte.lien)) ? carte.lien : '/gerer/';
		lien.textContent = 'Voir dans Gérer ma HAKO';
		lien.setAttribute('aria-describedby', titre.id);
		li.append(lien);
		return li;
	}));
	const autres = triees.length - montrees.length;
	$('a-faire-plus').hidden = autres <= 0;
	$('a-faire-plus').textContent = autres === 1 ? '1 autre point à voir dans Gérer ma HAKO.'
		: `${nombre.format(autres)} autres points à voir dans Gérer ma HAKO.`;
}

// Dernière copie de secours allée au bout : date ISO (travaux.derniere_reussite du service) ; null :
// jamais faite ; absente : la HAKO n'a pas encore de copie de secours (la phrase d'avant reste).
// Une copie ratée depuis ne change pas cette date : les cartes « À faire » le disent.
function afficherCopie(resume) {
	if (!Object.hasOwn(resume, 'derniere_copie')) return;
	const note = $('sauvegarde');
	const copie = resume.derniere_copie;
	if (copie === null) {
		note.className = 'note';
		note.textContent = `Copie de secours${ESPACE}: pas encore faite. Ouvrez «${ESPACE}Gérer ma HAKO${ESPACE}» `
			+ 'pour en faire une.';
		return;
	}
	const quand = typeof copie === 'string' ? Date.parse(copie) : NaN;
	if (!Number.isFinite(quand)) return;
	note.className = 'note ok';
	note.textContent = `Copie de secours${ESPACE}: faite le ${dateCopie.format(new Date(quand))}, complète.`;
}

async function demander(route) {
	const reponse = await fetch(`/api/gestion/${route}`, {
		cache: 'no-store',
		credentials: 'omit',
		headers: { Accept: 'application/json' },
	});
	const json = (reponse.headers.get('Content-Type') || '').includes('json');
	if (!reponse.ok || !json) throw new Error(String(reponse.status));
	const donnees = objet(await reponse.json());
	if (!donnees) throw new Error('illisible');
	return donnees;
}

function suivreTravail(delai = RELECTURE_TRAVAIL) {
	clearTimeout(suivi.minuterie);
	suivi.minuterie = suivi.enCours && !document.hidden ? setTimeout(lireTravail, delai) : 0;
}

async function lireGestion() {
	let resume;
	try {
		resume = await demander('resume');
	} catch {
		return; // pas de service de gestion, ou il redémarre : la page reste comme elle est
	}
	const travail = objet(resume.travail);
	if (travail) afficherTravail(travail);
	else if (suivi.enCours) lireTravail(); // fini entre deux lectures : GET /travail dit comment
	else sansTravail();
	afficherAFaire(resume.a_faire);
	afficherCopie(resume);
	suivreTravail();
}

// GET /travail : {"travail": … ou null, "dernier": {sorte, fin, resultat} ou null}.
async function lireTravail() {
	clearTimeout(suivi.minuterie);
	suivi.minuterie = 0;
	const avant = suivi.enCours;
	let reponse;
	try {
		reponse = await demander('travail');
	} catch {
		// « Ne débranchez pas » reste affiché : un raté de lecture ne dit pas que le travail est fini.
		suivreTravail(RELECTURE_APRES_ECHEC);
		return;
	}
	const travail = objet(reponse.travail);
	if (travail) {
		afficherTravail(travail);
		suivreTravail();
		return;
	}
	const dernier = objet(reponse.dernier);
	if (avant && dernier && texte(dernier.sorte) === suivi.sorte) afficherFin(dernier);
	else sansTravail();
	// Fin du travail : les cartes « À faire » et la date de la copie ont pu changer.
	if (avant) lireGestion();
}

liensDesApplications();
$('etat-reessayer').addEventListener('click', relire);
$('pied').textContent = `HakOS · http://${location.host}`;
lire();
lireGestion();
setInterval(() => {
	lire();
	if (!suivi.enCours) lireGestion();
}, 60_000);
// Au retour sur la page (téléphone sorti de veille, onglet rouvert) : tout est relu tout de suite.
document.addEventListener('visibilitychange', () => {
	if (document.hidden) return;
	lire();
	lireGestion();
});
