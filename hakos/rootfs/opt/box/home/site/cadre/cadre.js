/*
 * Cadre photo de la HAKO : http://hako-photos.local/cadre/#<clé>[&nuit=22-7|&nuit=non]
 *
 * La clé est celle d'un lien de partage d'Immich en lecture seule, fait par « Gérer ma HAKO »
 * (photos_cadre.py). Elle reste après « # » : le navigateur ne l'envoie jamais dans l'adresse, donc
 * elle n'est pas dans les journaux du nginx ; elle part seulement dans l'en-tête x-immich-share-key,
 * vers Immich, à la même adresse (même origine, aucun autre site).
 *
 * Ce que fait la page, sans bibliothèque :
 *   GET  /api/shared-links/me         l'album du lien ;
 *   POST /api/search/metadata         ses photos (filtre albumIds, 1 000 par page, sans exifInfo),
 *                                     forme « filter » de la v4, puis l'ancienne forme à plat si elle est
 *                                     refusée (briques-photos.md, partie 1.3) ;
 *   GET  /api/assets/<id>/thumbnail?size=preview   l'aperçu (1 440 px), lu en blob et montré par une
 *                                     adresse blob: (la clé ne va donc jamais dans une adresse d'image).
 * Une photo toutes les 30 secondes, dans un ordre mélangé ; date (localDateTime) en légende, pas de
 * ville : le lien est fait avec showMetadata faux, Immich ne rend ni lieu, ni appareil, ni nom de
 * fichier (photos_cadre.py) ; écran noir de 22 h à 7 h par défaut (« &nuit=23-6 », « &nuit=non ») ;
 * liste relue chaque heure ; Immich muet : nouvel essai dans une minute.
 *
 * Pour les vieilles tablettes et les télés : JavaScript ES5 seulement (var, function, XMLHttpRequest).
 * Évités : let et const, fonctions fléchées, gabarits `…`, async et await, Promise, fetch, classes,
 * modules, ?. et ??, décomposition, Array.prototype.includes, Object.assign, URLSearchParams,
 * padStart. Non vérifié : un vrai iPad ancien, une vraie télé (rien n'a été essayé sur eux).
 * Non vérifié non plus : les réponses exactes d'Immich v4.0.1 à une clé de lien (lues dans son code).
 */
(function () {
	'use strict';

	var INTERVALLE = 30 * 1000;
	var RELECTURE = 60 * 60 * 1000;
	var REESSAI = 60 * 1000;
	var REESSAI_COUPE = 10 * 60 * 1000;
	var PAGE = 1000;
	var MAXIMUM = 5000;
	var MOIS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre',
		'octobre', 'novembre', 'décembre'];
	var CLE = /^[A-Za-z0-9_-]{20,200}$/;
	var IDENTIFIANT = /^[0-9a-fA-F-]{36}$/;

	var ecran = document.getElementById('photo');
	var legende = document.getElementById('legende');
	var message = document.getElementById('message');
	var messageTexte = document.getElementById('message-texte');

	var cle = '';
	var debutNuit = 22;
	var finNuit = 7;
	var photos = [];
	var rang = -1;
	var minuteur = null;
	var minuteurListe = null;
	var adresseImage = null;
	var dansLaNuit = false;
	var album = null;

	function lireAdresse() {
		var morceaux = window.location.hash.replace(/^#/, '').split('&');
		var i, valeur, heures;
		cle = CLE.test(morceaux[0]) ? morceaux[0] : '';
		for (i = 1; i < morceaux.length; i++) {
			if (morceaux[i].indexOf('nuit=') === 0) {
				valeur = morceaux[i].slice(5);
				if (valeur === 'non') {
					debutNuit = 0;
					finNuit = 0;
				} else {
					heures = /^([0-9]{1,2})-([0-9]{1,2})$/.exec(valeur);
					if (heures && Number(heures[1]) < 24 && Number(heures[2]) < 24) {
						debutNuit = Number(heures[1]);
						finNuit = Number(heures[2]);
					}
				}
			}
		}
	}

	function estLaNuit(maintenant) {
		var heure = maintenant.getHours();
		if (debutNuit === finNuit) {
			return false;
		}
		if (debutNuit > finNuit) {
			return heure >= debutNuit || heure < finNuit;
		}
		return heure >= debutNuit && heure < finNuit;
	}

	function dire(texte) {
		messageTexte.textContent = texte;
		message.className = 'message';
	}

	function taire() {
		message.className = 'message cache';
	}

	function attendre(fonction, delai) {
		if (minuteur !== null) {
			window.clearTimeout(minuteur);
		}
		minuteur = window.setTimeout(function () {
			minuteur = null;
			fonction();
		}, delai);
	}

	// Une seule relecture de la liste prévue à la fois (relecture de l'heure, nouvel essai, clé refusée).
	function relireDans(delai) {
		if (minuteurListe !== null) {
			window.clearTimeout(minuteurListe);
		}
		minuteurListe = window.setTimeout(function () {
			minuteurListe = null;
			chargerListe();
		}, delai);
	}

	function lireJson(texte) {
		try {
			return JSON.parse(texte);
		} catch (erreur) {
			return null;
		}
	}

	// Une demande à Immich, avec la clé du lien dans l'en-tête ; suite(code, réponse), code 0 si rien.
	function demander(methode, chemin, corps, type, suite) {
		var xhr = new XMLHttpRequest();
		var finie = false;
		function finir(code, reponse) {
			if (!finie) {
				finie = true;
				suite(code, reponse);
			}
		}
		xhr.open(methode, chemin, true);
		xhr.setRequestHeader('x-immich-share-key', cle);
		xhr.setRequestHeader('Accept', type === 'blob' ? 'image/*' : 'application/json');
		if (corps !== null) {
			xhr.setRequestHeader('Content-Type', 'application/json');
		}
		if (type === 'blob') {
			xhr.responseType = 'blob';
		}
		xhr.timeout = 30000;
		xhr.onload = function () {
			finir(xhr.status, type === 'blob' ? xhr.response : lireJson(xhr.responseText));
		};
		xhr.onerror = function () {
			finir(0, null);
		};
		xhr.ontimeout = xhr.onerror;
		xhr.send(corps !== null ? JSON.stringify(corps) : null);
	}

	function melanger(liste) {
		var i, j, tampon;
		for (i = liste.length - 1; i > 0; i--) {
			j = Math.floor(Math.random() * (i + 1));
			tampon = liste[i];
			liste[i] = liste[j];
			liste[j] = tampon;
		}
		return liste;
	}

	// « 2026-01-03T15:42:10.000Z » : heure locale de la prise de vue, écrite comme si elle était en temps
	// universel (localDateTime d'Immich) ; on lit les chiffres tels quels, sans fuseau.
	function dateLisible(texte) {
		var morceaux = /^([0-9]{4})-([0-9]{2})-([0-9]{2})/.exec(texte || '');
		var jour;
		if (!morceaux || Number(morceaux[2]) < 1 || Number(morceaux[2]) > 12) {
			return '';
		}
		jour = Number(morceaux[3]);
		return (jour === 1 ? '1er' : String(jour)) + ' ' + MOIS[Number(morceaux[2]) - 1] + ' ' + morceaux[1];
	}

	function texteLegende(photo) {
		return dateLisible(photo.localDateTime);
	}

	function oublierImage() {
		if (adresseImage !== null && window.URL && window.URL.revokeObjectURL) {
			window.URL.revokeObjectURL(adresseImage);
		}
		adresseImage = null;
	}

	function poserImage(adresse, photo) {
		var precedente = adresseImage;
		adresseImage = adresse;
		ecran.style.backgroundImage = 'url("' + adresse + '")';
		ecran.className = 'photo';
		legende.textContent = texteLegende(photo);
		if (precedente !== null && window.URL && window.URL.revokeObjectURL) {
			window.URL.revokeObjectURL(precedente);
		}
	}

	function montrerSuivante(essais) {
		var photo;
		if (dansLaNuit || photos.length === 0) {
			return;
		}
		essais = essais || 0;
		rang = (rang + 1) % photos.length;
		photo = photos[rang];
		demander('GET', '/api/assets/' + photo.id + '/thumbnail?size=preview', null, 'blob', function (code, image) {
			var adresse, chargee;
			if (dansLaNuit) {
				return;
			}
			if (code === 401 || code === 403) {
				// Liste vidée : quand elle revient, listeFinie relance les photos (sinon le cadre resterait
				// figé sur la dernière si le lien est toujours bon).
				photos = [];
				relireDans(0);
				return;
			}
			if (code !== 200 || !image || !window.URL || !window.URL.createObjectURL) {
				// Photo pas lisible (vidéo sans aperçu, photo effacée…) : la suivante, sans boucler sans fin.
				attendre(function () {
					montrerSuivante(essais + 1);
				}, essais < photos.length && code !== 0 ? 2000 : REESSAI);
				return;
			}
			adresse = window.URL.createObjectURL(image);
			chargee = new Image();
			chargee.onload = function () {
				taire();
				poserImage(adresse, photo);
				attendre(montrerSuivante, INTERVALLE);
			};
			chargee.onerror = function () {
				window.URL.revokeObjectURL(adresse);
				attendre(function () {
					montrerSuivante(essais + 1);
				}, 2000);
			};
			chargee.src = adresse;
		});
	}

	function garderPhotos(trouvees) {
		var propres = [];
		var i;
		for (i = 0; i < trouvees.length; i++) {
			if (trouvees[i] && IDENTIFIANT.test(String(trouvees[i].id)) && trouvees[i].type !== 'VIDEO') {
				propres.push(trouvees[i]);
			}
		}
		return propres;
	}

	function listeFinie(trouvees) {
		var premiere = photos.length === 0;
		photos = melanger(garderPhotos(trouvees));
		rang = -1;
		if (photos.length === 0) {
			oublierImage();
			ecran.style.backgroundImage = 'none';
			legende.textContent = '';
			dire('Cet album n’a pas encore de photo. Le cadre regarde de nouveau dans une heure.');
		} else if (premiere && !dansLaNuit) {
			montrerSuivante();
		}
		relireDans(RELECTURE);
	}

	// Les photos de l'album, page après page. ancienne : forme à plat (dépréciée depuis la v3.2).
	function chercher(trouvees, suite, ancienne) {
		var corps;
		if (ancienne) {
			corps = {albumIds: [album], type: 'IMAGE', size: PAGE};
			if (suite) {
				corps.page = Number(suite);
			}
		} else {
			corps = {filter: {albumIds: {any: [album]}, type: {eq: 'IMAGE'}}, size: PAGE};
			if (suite) {
				corps.cursor = suite;
			}
		}
		demander('POST', '/api/search/metadata', corps, null, function (code, reponse) {
			var assets, prochaine;
			if (code === 400 && !ancienne && trouvees.length === 0) {
				chercher([], null, true);
				return;
			}
			if (code !== 200 || !reponse || !reponse.assets || !reponse.assets.items) {
				lienRefuse(code);
				return;
			}
			assets = reponse.assets;
			trouvees = trouvees.concat(assets.items);
			prochaine = ancienne ? assets.nextPage : assets.nextCursor;
			if (prochaine && trouvees.length < MAXIMUM) {
				chercher(trouvees, prochaine, ancienne);
			} else {
				listeFinie(trouvees);
			}
		});
	}

	function lienRefuse(code) {
		if (code === 401 || code === 403 || code === 404 || code === 400) {
			photos = [];
			oublierImage();
			ecran.style.backgroundImage = 'none';
			legende.textContent = '';
			dire('Ce cadre a été coupé. Pour le rallumer, la personne responsable peut en refaire un dans '
				+ '« Gérer ma HAKO ».');
			relireDans(REESSAI_COUPE);
		} else {
			if (photos.length === 0) {
				dire('La HAKO ne répond pas pour l’instant. Le cadre réessaie dans une minute.');
			}
			relireDans(REESSAI);
		}
	}

	function chargerListe() {
		demander('GET', '/api/shared-links/me', null, null, function (code, lien) {
			if (code === 200 && lien && lien.album && IDENTIFIANT.test(String(lien.album.id))) {
				album = lien.album.id;
				chercher([], null, false);
			} else {
				lienRefuse(code === 200 ? 404 : code);
			}
		});
	}

	// Chaque minute : entrée dans la nuit (écran noir, plus rien n'est demandé) et sortie.
	function regarderLHeure() {
		var nuit = estLaNuit(new Date());
		if (nuit && !dansLaNuit) {
			dansLaNuit = true;
			if (minuteur !== null) {
				window.clearTimeout(minuteur);
				minuteur = null;
			}
			oublierImage();
			ecran.style.backgroundImage = 'none';
			legende.textContent = '';
			document.body.className = 'nuit';
		} else if (!nuit && dansLaNuit) {
			dansLaNuit = false;
			document.body.className = '';
			montrerSuivante();
		}
	}

	function pleinEcran() {
		var page = document.documentElement;
		var demande = page.requestFullscreen || page.webkitRequestFullscreen || page.mozRequestFullScreen
			|| page.msRequestFullscreen;
		if (demande && !(document.fullscreenElement || document.webkitFullscreenElement)) {
			try {
				demande.call(page);
			} catch (erreur) {
				// Pas de plein écran sur cet appareil : la page reste telle quelle.
			}
		}
	}

	lireAdresse();
	document.addEventListener('click', pleinEcran, false);
	if (!cle) {
		dire('Cette adresse est incomplète. Recopiez-la depuis la fiche du cadre, dans « Gérer ma HAKO ».');
		return;
	}
	if (!window.XMLHttpRequest || !window.JSON) {
		dire('Ce navigateur est trop ancien pour le cadre photo.');
		return;
	}
	regarderLHeure();
	window.setInterval(regarderLHeure, 60 * 1000);
	chargerListe();
}());
