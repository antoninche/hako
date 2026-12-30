// Fait tourner phraseRefus() et remedes() de gerer.js dans node, sans navigateur (test_page.py).
//
// node page_refus.js <gerer.js> <cas JSON>
// Cas : [[statut, code, phrase du service, sorte], …] ; sorte : action, choix ou lecture. Statut null :
// une erreur de la page elle-même (pas un refus de la HAKO).
// Sortie : une ligne JSON, [[phrase montrée, [boutons]], …] dans l'ordre des cas.
'use strict';

const fs = require('node:fs');
const vm = require('node:vm');

const [chemin, texteCas] = process.argv.slice(2);

const faux = () => new Proxy({}, { get: () => () => undefined });
const contexte = vm.createContext({
	document: { getElementById: faux, createElement: faux, querySelectorAll: () => [], addEventListener() {} },
	window: { matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener() {} },
	location: { host: 'hako.local', hash: '' },
	setTimeout,
	clearTimeout,
	setInterval: () => 0,
	console,
});
const source = fs.readFileSync(chemin, 'utf-8').replace(/\ndemarrer\(\);\s*$/, '\n');
vm.runInContext(source, contexte, { filename: chemin });
contexte.__cas = JSON.parse(texteCas);
const vus = vm.runInContext(`__cas.map(([statut, code, phrase, sorte]) => {
	const refus = statut === null ? new TypeError('erreur de la page') : new Refus(statut, code, phrase);
	return [phraseRefus(refus, sorte === 'action'), remedes(refus, sorte)];
})`, contexte);
process.stdout.write(`${JSON.stringify(vus)}\n`);
