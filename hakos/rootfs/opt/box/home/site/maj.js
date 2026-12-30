/*
 * HakOS : bloc « Mises à jour » de http://hako.local (maquette validée, P13).
 *
 * Lit GET /api/maj (état public écrit par le service hakos-maj : versions, étape, interrupteurs ; ni
 * secret ni prénom), toutes les minutes, et toutes les 3 s pendant une installation.
 * « Installer maintenant » et l'interrupteur demandent le mot de passe de la personne responsable :
 * POST /api/gestion/session (vérifié par « Gérer ma HAKO », avec son frein), puis
 * POST /api/gestion/agir (carte mises_a_jour, action installer) ou /api/gestion/choix, puis
 * DELETE /api/gestion/session. Le jeton ne vit que le temps de ces appels, dans une variable.
 * Le service revérifie la version demandée contre l'index signé avant d'installer quoi que ce soit.
 */
'use strict';

(() => {
	const $ = (id) => document.getElementById(id);
	const ESPACE = '\u00a0';
	const CARTE = 'mises_a_jour';
	const RELECTURE = 60_000;
	const RELECTURE_INSTALLATION = 3000;
	const PANNEAUX = ['maj-lecture', 'maj-prete', 'maj-en-cours', 'maj-a-jour', 'maj-revenue'];
	const jour = new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'long' });
	const etat = { dernier: null, minuterie: 0, demande: null };

	function montrer(panneau) {
		for (const id of PANNEAUX) $(id).hidden = id !== panneau;
	}

	function texte(valeur) {
		return typeof valeur === 'string' ? valeur : '';
	}

	function taille(octets) {
		if (!Number.isFinite(octets) || octets <= 0) return '';
		if (octets >= 1e9) return `${(octets / 1e9).toFixed(1).replace('.', ',')}${ESPACE}Go`;
		return `${Math.max(1, Math.round(octets / 1e6))}${ESPACE}Mo`;
	}

	function date(iso) {
		const moment = Date.parse(texte(iso));
		return Number.isFinite(moment) ? jour.format(new Date(moment)) : '';
	}

	function afficher(lu) {
		etat.dernier = lu;
		const proposee = lu.proposee && typeof lu.proposee === 'object' ? lu.proposee : null;
		const derniere = lu.derniere && typeof lu.derniere === 'object' ? lu.derniere : null;
		const sorte = texte(lu.etat);
		$('maj-message').hidden = true;
		if (sorte === 'en_cours') {
			montrer('maj-en-cours');
			$('maj-en-cours-titre').textContent = lu.cible
				? `Installation de la version ${texte(lu.cible)} en cours.`
				: 'Installation en cours.';
			const etape = Number(lu.etape) || 1;
			[...$('maj-etapes').children].forEach((li, rang) => {
				li.className = rang + 1 < etape ? 'done' : rang + 1 === etape ? 'run' : '';
			});
		} else if (sorte === 'revenue' || sorte === 'erreur') {
			montrer('maj-revenue');
			if (sorte === 'revenue') {
				$('maj-revenue-titre').textContent = 'La mise à jour n’a pas pu aller au bout.';
				$('maj-revenue-texte').textContent = `La HAKO est revenue à la version ${texte(lu.revenue_a)}. `
					+ 'Rien n’est perdu, les photos et les fichiers s’ouvrent comme avant. Nous sommes '
					+ `prévenus seulement si vous nous écrivez${ESPACE}: la HAKO n’envoie rien.`;
			} else {
				$('maj-revenue-titre').textContent = 'La mise à jour a eu un problème.';
				$('maj-revenue-texte').textContent = texte(lu.message);
			}
			$('maj-reessayer').hidden = !proposee || sorte === 'erreur';
		} else if (proposee && (sorte === 'prete' || sorte === 'refusee')) {
			montrer('maj-prete');
			$('maj-prete-titre').textContent = `Version ${texte(proposee.version)}`;
			$('maj-prete-notes').textContent = texte(proposee.notes);
			const poids = taille(proposee.taille);
			$('maj-prete-detail').textContent = `${poids ? `${poids}. ` : ''}Pendant l’installation, environ `
				+ `10${ESPACE}minutes, les photos et les fichiers ne s’ouvrent pas. Une copie de sécurité est `
				+ `faite avant${ESPACE}: si quelque chose se passe mal, la HAKO revient seule à la version `
				+ 'd’avant, sans rien perdre.';
			if (sorte === 'refusee' && lu.message) {
				$('maj-message').textContent = texte(lu.message);
				$('maj-message').hidden = false;
			}
		} else {
			montrer('maj-a-jour');
			const quand = derniere ? date(derniere.le) : '';
			$('maj-a-jour-detail').textContent = lu.version
				? `Version ${texte(lu.version)}${derniere && derniere.version === lu.version && quand ? `, installée le ${quand}` : ''}.`
				: '';
		}
		const recherche = lu.recherche && typeof lu.recherche === 'object' ? lu.recherche : null;
		const message = recherche && recherche.resultat !== 'ok' ? texte(recherche.message) : '';
		$('maj-recherche').textContent = message;
		$('maj-recherche').hidden = !message || sorte === 'en_cours';
		$('maj-chaque-jour').checked = lu.chaque_jour !== false;
		$('maj-version').textContent = derniere && derniere.version
			? `Dernière mise à jour${ESPACE}: version ${texte(derniere.version)}${date(derniere.le) ? `, le ${date(derniere.le)}` : ''}.`
			: '';
		relireDans(sorte === 'en_cours' ? RELECTURE_INSTALLATION : RELECTURE);
	}

	function relireDans(ms) {
		clearTimeout(etat.minuterie);
		etat.minuterie = setTimeout(lire, ms);
	}

	async function lire() {
		try {
			const reponse = await fetch('/api/maj', { cache: 'no-store', headers: { Accept: 'application/json' } });
			if (reponse.status === 404) {
				afficher({ etat: 'a_jour' });
				$('maj-a-jour-detail').textContent = 'La HAKO n’a pas encore cherché de nouvelle version.';
				return;
			}
			if (!reponse.ok) throw new Error(String(reponse.status));
			afficher(await reponse.json());
		} catch {
			// La HAKO ne répond pas (redémarrage, nginx relancé pendant l'installation) : on réessaie.
			relireDans(etat.dernier && etat.dernier.etat === 'en_cours' ? RELECTURE_INSTALLATION : RELECTURE);
		}
	}

	// --- Mot de passe de la personne responsable ---

	async function appeler(methode, route, corps, jeton) {
		const entetes = { Accept: 'application/json', 'X-Requested-With': 'hako' };
		if (corps !== undefined) entetes['Content-Type'] = 'application/json';
		if (jeton) entetes['X-Hako-Session'] = jeton;
		const reponse = await fetch(`/api/gestion/${route}`, {
			method: methode, headers: entetes, cache: 'no-store', credentials: 'omit',
			body: corps === undefined ? undefined : JSON.stringify(corps),
		});
		let donnees = {};
		try {
			donnees = await reponse.json();
		} catch {
			donnees = {};
		}
		if (!reponse.ok) {
			const erreur = new Error(texte(donnees.message));
			erreur.statut = reponse.status;
			throw erreur;
		}
		return donnees;
	}

	function demander(demande) {
		etat.demande = demande;
		$('maj-mot-titre').textContent = demande.titre;
		$('maj-mot-quoi').textContent = demande.quoi;
		$('maj-mot-ok').textContent = demande.bouton;
		$('maj-mot-champ').value = '';
		$('maj-mot-erreur').textContent = '';
		$('maj-mot-ok').removeAttribute('aria-busy');
		$('maj-mot').showModal();
		$('maj-mot-champ').focus();
	}

	async function valider(evenement) {
		if (evenement.submitter && evenement.submitter.value === 'annuler') return;
		evenement.preventDefault();
		const mot = $('maj-mot-champ').value;
		if (!mot.trim()) {
			$('maj-mot-erreur').textContent = 'Tapez le mot de passe, tel qu’il est écrit sur votre fiche.';
			return;
		}
		const bouton = $('maj-mot-ok');
		if (bouton.getAttribute('aria-busy') === 'true') return;
		bouton.setAttribute('aria-busy', 'true');
		$('maj-mot-erreur').textContent = '';
		let jeton = '';
		try {
			jeton = texte((await appeler('POST', 'session', { mot_de_passe: mot })).jeton);
			$('maj-mot-champ').value = '';
			await etat.demande.faire(jeton);
			$('maj-mot').close();
			etat.demande.apres();
		} catch (erreur) {
			$('maj-mot-erreur').textContent = erreur.message
				|| (erreur.statut ? 'La HAKO n’a pas pu le faire. Réessayez dans un moment.'
					: 'La HAKO ne répond pas. Vérifiez que vous êtes à la maison, puis réessayez.');
		} finally {
			bouton.removeAttribute('aria-busy');
			if (jeton) appeler('DELETE', 'session', undefined, jeton).catch(() => {});
		}
	}

	function installer() {
		const proposee = etat.dernier && etat.dernier.proposee;
		demander({
			titre: proposee ? `Installer la version ${texte(proposee.version)}` : 'Installer la mise à jour',
			quoi: 'lancer une mise à jour',
			bouton: 'Installer',
			faire: (jeton) => appeler('POST', 'agir', { carte: CARTE, action: 'installer', element: null, champs: {} }, jeton),
			apres: () => afficher({ ...etat.dernier, etat: 'en_cours', etape: 1, cible: proposee && proposee.version }),
		});
	}

	function interrupteur() {
		const voulu = $('maj-chaque-jour').checked;
		$('maj-chaque-jour').checked = !voulu;    // rien ne change avant le mot de passe
		demander({
			titre: voulu ? 'Chercher les mises à jour chaque jour' : 'Ne plus chercher chaque jour',
			quoi: 'changer ce réglage',
			bouton: 'Valider',
			faire: (jeton) => appeler('POST', 'choix', { carte: CARTE, choix: 'chaque_jour', valeur: voulu }, jeton),
			apres: () => afficher({ ...etat.dernier, chaque_jour: voulu }),
		});
	}

	$('maj-installer').addEventListener('click', installer);
	$('maj-reessayer').addEventListener('click', installer);
	$('maj-plus-tard').addEventListener('click', () => {
		$('maj-plus-tard').textContent = 'Rappel demain';
	});
	$('maj-chaque-jour').addEventListener('change', interrupteur);
	$('maj-mot-formulaire').addEventListener('submit', valider);
	document.addEventListener('visibilitychange', () => {
		if (!document.hidden) lire();
	});
	lire();
})();
