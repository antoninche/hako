// Fait tourner lireTravail() de gerer.js dans node, sans navigateur : un faux document minimal, et
// appeler() remplacé par les réponses de GET /travail données par l'essai (test_page.py).
//
// node page_travail.js <gerer.js> <scénario JSON>
// Scénario : {"suivi": {champs de suivi posés avant}, "heure": ms (page.heureBox),
//             "reponses": [réponses de GET /travail, lues l'une après l'autre]}.
// Sortie : une ligne JSON, après chaque lecture : ce que montre la bande du travail.
'use strict';

const fs = require('node:fs');
const vm = require('node:vm');

const [chemin, texteScenario] = process.argv.slice(2);
const scenario = JSON.parse(texteScenario);

function faux(nom) {
	// Un élément de la page : textContent et hidden gardés, le reste ne fait rien.
	const valeurs = { id: nom, textContent: '', hidden: true, dataset: {}, style: {}, value: '' };
	return new Proxy(valeurs, {
		get(cible, cle) {
			if (cle in cible) return cible[cle];
			if (cle === 'classList') return { toggle() {}, add() {}, remove() {}, contains: () => false };
			if (cle === 'contains') return () => false;
			return () => undefined;
		},
		set(cible, cle, valeur) {
			cible[cle] = valeur;
			return true;
		},
	});
}

const elements = new Map();
const document = {
	hidden: false,
	activeElement: null,
	getElementById(nom) {
		if (!elements.has(nom)) elements.set(nom, faux(nom));
		return elements.get(nom);
	},
	createElement: (balise) => faux(balise),
	querySelectorAll: () => [],
	addEventListener() {},
};
const contexte = vm.createContext({
	document,
	window: { matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener() {} },
	location: { host: 'hako.local', hash: '' },
	setTimeout,
	clearTimeout,
	setInterval: () => 0,
	console,
});

const source = fs.readFileSync(chemin, 'utf-8').replace(/\ndemarrer\(\);\s*$/, '\n');
vm.runInContext(source, contexte, { filename: chemin });
vm.runInContext(`
	globalThis.__reponses = [];
	appeler = async () => globalThis.__reponses.shift();
`, contexte);
contexte.__scenario = scenario;
vm.runInContext(`
	Object.assign(suivi, __scenario.suivi || {});
	if (__scenario.heure) page.heureBox = __scenario.heure;
	globalThis.__reponses.push(...__scenario.reponses);
`, contexte);

(async () => {
	const vus = [];
	for (let rang = 0; rang < scenario.reponses.length; rang += 1) {
		await vm.runInContext('lireTravail()', contexte);
		vus.push(vm.runInContext(`({
			bande: !$('bande-travail').hidden,
			titre: $('travail-titre').textContent,
			etat: $('travail-etat').textContent,
			debrancher: $('travail-debrancher').textContent,
			fin: suivi.fin,
			affichee: suivi.finAffichee,
		})`, contexte));
	}
	process.stdout.write(`${JSON.stringify(vus)}\n`);
})();
