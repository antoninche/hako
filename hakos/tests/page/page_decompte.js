// Fait tourner le compte à rebours de gerer.js (« Annuler » d'une grosse action) dans node, sans
// navigateur : un faux document, des minuteries menées à la main, fetch() remplacé (appeler() est le
// vrai : on voit ce qui part, et en keepalive ou non). demarrer() est lancé pour de vrai : ses
// écouteurs (page cachée, page quittée, Échap) sont ceux de la page.
//
// node page_decompte.js <gerer.js>
// Sortie : une ligne JSON, {nom du cas: ce qui s'est passé}, lue par test_page.py.
'use strict';

const fs = require('node:fs');
const vm = require('node:vm');

const [chemin] = process.argv.slice(2);

function faux(nom) {
	// Un élément de la page : textContent, hidden et dataset gardés, le reste ne fait rien.
	const valeurs = { id: nom, textContent: '', hidden: true, dataset: {}, style: {}, value: '', open: false };
	return new Proxy(valeurs, {
		get(cible, cle) {
			if (cle in cible) return cible[cle];
			if (cle === 'classList') return { toggle() {}, add() {}, remove() {}, contains: () => false };
			if (cle === 'querySelectorAll') return () => [];
			if (cle === 'querySelector' || cle === 'closest') return () => null;
			if (cle === 'form') return null;
			if (cle === 'isConnected') return true;
			if (cle === 'replaceChildren') {
				return (...enfants) => {
					cible.textContent = enfants.map((e) => (typeof e === 'string' ? e : '')).join('');
				};
			}
			if (cle === 'focus') return () => { document.activeElement = new Proxy(cible, {}); };
			return () => undefined;
		},
		set(cible, cle, valeur) {
			cible[cle] = valeur;
			return true;
		},
	});
}

const elements = new Map();
const ecouteurs = { document: new Map(), window: new Map() };
const ecouter = (ou) => (nom, fonction) => {
	if (!ecouteurs[ou].has(nom)) ecouteurs[ou].set(nom, []);
	ecouteurs[ou].get(nom).push(fonction);
};
const document = {
	hidden: false,
	activeElement: null,
	title: '',
	body: faux('body'),
	getElementById(nom) {
		if (!elements.has(nom)) elements.set(nom, faux(nom));
		return elements.get(nom);
	},
	createElement: (balise) => faux(balise),
	createElementNS: (_, balise) => faux(balise),
	querySelectorAll: () => [],
	addEventListener: ecouter('document'),
};
// Minuteries à la main : avancer(ms) fait passer le temps.
let maintenant = 0;
let numero = 0;
const minuteries = new Map();
function poser(fonction, delai, repete) {
	numero += 1;
	minuteries.set(numero, { fonction, quand: maintenant + delai, delai, repete });
	return numero;
}
function avancer(ms) {
	const fin = maintenant + ms;
	for (;;) {
		const prochaine = [...minuteries.entries()].filter(([, m]) => m.quand <= fin).sort((a, b) => a[1].quand - b[1].quand)[0];
		if (!prochaine) break;
		const [id, m] = prochaine;
		maintenant = m.quand;
		if (m.repete) m.quand += m.delai;
		else minuteries.delete(id);
		m.fonction();
	}
	maintenant = fin;
}
const envoyes = [];
const contexte = vm.createContext({
	document,
	window: { matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener: ecouter('window') },
	location: { host: 'hako.local', hash: '' },
	navigator: {},
	setTimeout: (f, d) => poser(f, d || 0, false),
	clearTimeout: (id) => minuteries.delete(id),
	setInterval: (f, d) => poser(f, d, true),
	clearInterval: (id) => minuteries.delete(id),
	AbortController,
	fetch: async (adresse, options) => {
		envoyes.push(`${options.method} ${adresse.split('/api/gestion/')[1]}${options.keepalive ? ' keepalive' : ''}`);
		return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({}) };
	},
	console,
});

const source = fs.readFileSync(chemin, 'utf-8').replace(/\ndemarrer\(\);\s*$/, '\n');
vm.runInContext(source, contexte, { filename: chemin });
vm.runInContext(`
	lireVue = async () => true;
	lireTravail = async () => undefined;
	lireOubli = async () => undefined;
	demarrer();
`, contexte);

const lancer = (nom, ...args) => {
	for (const f of ecouteurs.document.get(nom) || []) f(...args);
	for (const f of ecouteurs.window.get(nom) || []) f(...args);
};
const dans = (code) => vm.runInContext(code, contexte);
const bande = () => ({
	visible: !document.getElementById('annuler').hidden,
	texte: document.getElementById('annuler-texte').textContent,
	bouton: !document.getElementById('annuler-bouton').hidden,
});
const attendre = () => new Promise((r) => setImmediate(r));

async function cas() {
	const vus = {};
	const ouvrir = () => dans(`session.jeton = 'jeton-essai'; session.debut = Date.now(); session.derniere = Date.now(); page.envois = 0;`);
	const retirer = () => dans(`agir({ id: 'personnes' }, { id: 'p1' }, { id: 'retirer', annulable: 'Retrait de Tom' }, {},
		document.getElementById('bouton-essai'), true)`);
	const partis = () => envoyes.splice(0);

	// 1. « Annuler » : rien n'est envoyé.
	ouvrir();
	let promesse = retirer();
	await attendre();
	const pendant = bande();
	const focus = document.activeElement ? document.activeElement.id : '';
	avancer(2000);
	const apres2s = bande();
	dans('annulerAttente()');
	await promesse;
	vus.annuler = { pendant, apres2s, apres: bande(), envoyes: partis(), focus };
	avancer(10000);
	vus.annuler.bandeFinale = bande();

	// 2. Compte au bout : l'action part une fois, pas avant.
	promesse = retirer();
	await attendre();
	avancer(2900);
	const avant = partis();
	avancer(200);
	await promesse;
	vus.bout = { avant, envoyes: partis(), bande: bande() };

	// 3. Page cachée pendant le compte (autre application, téléphone en veille) : l'action part tout de
	// suite, en keepalive (la page peut être fermée ensuite sans prévenir).
	promesse = retirer();
	await attendre();
	document.hidden = true;
	lancer('visibilitychange');
	const tout = partis();
	await promesse;
	vus.cachee = { envoyes: tout, bande: bande() };
	document.hidden = false;
	avancer(10000);

	// 4. Page quittée pendant le compte : l'action part en keepalive, et la session n'est pas fermée
	// sous elle (elle finit seule).
	promesse = retirer();
	await attendre();
	lancer('pagehide');
	const quittee = partis();
	await promesse;
	vus.quittee = { envoyes: quittee, bande: bande() };
	avancer(10000);

	// 5. Page quittée sans rien en route : la session est fermée.
	lancer('pagehide');
	vus.quitteeVide = { envoyes: partis() };

	// 6. Page quittée sous une demande partie, sans réponse : la session n'est pas fermée sous elle.
	ouvrir();
	dans('page.envois = 1');
	lancer('pagehide');
	vus.quitteeEnRoute = { envoyes: partis() };
	dans('page.envois = 0');

	// 7. Une deuxième grosse action : la première part, la seconde attend son compte.
	const premiere = dans(`decompter('Retrait de Tom')`);
	const seconde = dans(`decompter('Retrait de Zoé')`);
	vus.deux = { premiere: await premiere, bande: bande() };
	dans('annulerAttente()');
	vus.deux.seconde = await seconde;
	avancer(10000);

	// 8. La session finit pendant le compte : rien ne peut partir, annulée avec sa phrase.
	ouvrir();
	promesse = dans(`decompter('Redémarrage de la HAKO')`);
	dans(`finirSession('expiree')`);
	vus.session = { part: await promesse, bande: bande() };
	avancer(10000);

	// 9. « Terminer » pendant le compte : l'action part, la session finit ensuite seule.
	ouvrir();
	promesse = retirer();
	await attendre();
	const fin = dans('terminer()');
	const terminee = partis();
	await promesse;
	await fin;
	vus.terminer = { envoyes: terminee, session: dans('session.jeton') };
	avancer(10000);

	// 10. Échap annule (sauf une fenêtre ouverte, qui se ferme d'abord).
	ouvrir();
	promesse = dans(`decompter('Retrait de Tom')`);
	lancer('keydown', { key: 'Escape' });
	vus.echap = { part: await promesse };

	// 11. « La HAKO termine d’abord un travail » : effacé quand ce travail finit, pas les autres messages.
	dans(`refuse('copie-branches', new Refus(409, 'occupe', 'La HAKO termine d’abord un travail.'), 'action')`);
	dans(`refuse('personnes', new Refus(400, 'invalide', 'Tapez le prénom de la personne.'), 'action')`);
	const avantFin = dans(`page.messages.has('copie-branches')`);
	dans(`dessinerFin({ resultat: 'interrompu', titre: 'Copie de secours', sorte: 'copie' })`);
	vus.occupee = { avant: avantFin, apres: dans(`page.messages.has('copie-branches')`),
		autre: dans(`page.messages.has('personnes')`) };
	return vus;
}

cas().then((vus) => process.stdout.write(`${JSON.stringify(vus)}\n`), (erreur) => {
	process.stderr.write(`${erreur.stack}\n`);
	process.exit(1);
});
