/**
 * En-têtes de sécurité du site : la source unique.
 *
 * Servent à trois endroits :
 * - le fichier public/_headers, que Cloudflare applique aux pages et aux
 *   fichiers du site (`node scripts/securite/entetes.mjs` l'écrit) ;
 * - le Worker du service (service/src/worker.ts), qui les ajoute à ses propres
 *   réponses : Cloudflare n'applique pas _headers aux réponses d'un Worker ;
 * - le serveur local scripts/serve-prod.mjs.
 * docs/exemples/htaccess doit contenir les mêmes valeurs ; docs/hebergement.md
 * explique le rôle de chaque en-tête.
 *
 * Aucune dépendance : ce module est chargé par Node et par le Worker.
 *
 * Utilisation :
 *   node scripts/securite/entetes.mjs [fichier]   (par défaut : public/_headers)
 */

/**
 * Politique de sécurité du contenu (CSP) : le navigateur ne charge et
 * n'exécute que ce qui vient du site lui-même. docs/exemples/htaccess contient
 * exactement la même liste (tests/csp.spec.ts vérifie qu'elles restent égales).
 */
export const CSP_DIRECTIVES = Object.freeze([
  // Par défaut, toute ressource doit venir du site lui-même.
  "default-src 'self'",
  // Scripts : seulement les fichiers du site (/_astro/…), jamais de code écrit
  // dans la page ni de code fabriqué à partir de texte (eval). Un modèle 3D
  // optimisé avec --meshopt demanderait ici 'wasm-unsafe-eval' (et aux autres
  // endroits indiqués dans docs/hebergement.md, « La scène 3D »).
  "script-src 'self'",
  // Styles : seulement les feuilles du site, ni balise <style> ni attribut style="…".
  "style-src 'self'",
  "img-src 'self'",
  "font-src 'self'",
  // Requêtes envoyées par les scripts (fetch, sendBeacon) : le modèle 3D, la
  // liste d'attente et le compteur de visites, tous sur le site lui-même.
  "connect-src 'self'",
  "manifest-src 'self'",
  "media-src 'self'",
  // Aucun module externe (<object>, <embed>).
  "object-src 'none'",
  // Une balise <base> ne peut pas détourner les adresses relatives.
  "base-uri 'self'",
  // Un formulaire ne peut envoyer ses données qu'au site lui-même (/api/…).
  "form-action 'self'",
  // Aucun site ne peut afficher le nôtre dans un cadre (<iframe>).
  "frame-ancestors 'none'",
]);

/**
 * Renvoie la politique de sécurité du contenu, prête à mettre dans l'en-tête.
 * Sur HTTPS, `upgrade-insecure-requests` demande au navigateur de passer en
 * HTTPS toute adresse écrite en http:// ; en HTTP (sur ce poste), cette
 * directive casserait le chargement, d'où l'option.
 *
 * @param {{ https?: boolean }} [options]
 * @returns {string}
 */
export function contentSecurityPolicy({ https: secure = false } = {}) {
  const directives = [...CSP_DIRECTIVES];
  if (secure) directives.push('upgrade-insecure-requests');
  return directives.join('; ');
}

/**
 * Fonctions du navigateur que le site n'utilise jamais : capteurs, caméra,
 * micro, position, paiement, périphériques, identifiants, centres d'intérêt
 * publicitaires (browsing-topics)… Elles sont coupées pour la page et pour
 * tout cadre qu'elle pourrait contenir. Chaque nom a été vérifié dans
 * Chrome 157 et Chromium 158 : un nom inconnu du navigateur produit un
 * avertissement dans la console. Absents pour cette raison : ambient-light-sensor,
 * battery et document-domain (inconnus des deux), web-share (inconnu de
 * Chromium) ; interest-cohort, abandonné par Chrome, ne sert plus à rien.
 */
export const DISABLED_BROWSER_FEATURES = Object.freeze([
  'accelerometer',
  'autoplay',
  'bluetooth',
  'browsing-topics',
  'camera',
  'clipboard-read',
  'compute-pressure',
  'display-capture',
  'encrypted-media',
  'gamepad',
  'geolocation',
  'gyroscope',
  'hid',
  'identity-credentials-get',
  'idle-detection',
  'local-fonts',
  'magnetometer',
  'microphone',
  'midi',
  'otp-credentials',
  'payment',
  'publickey-credentials-create',
  'publickey-credentials-get',
  'screen-wake-lock',
  'serial',
  'storage-access',
  'usb',
  'window-management',
  'xr-spatial-tracking',
]);

export const PERMISSIONS_POLICY = DISABLED_BROWSER_FEATURES.map((feature) => `${feature}=()`).join(
  ', ',
);

/**
 * En-têtes de sécurité envoyés avec chaque réponse (pages, fichiers, API, erreurs).
 * docs/hebergement.md explique le rôle de chacun.
 *
 * @param {{ https?: boolean }} [options]
 * @returns {Record<string, string>}
 */
export function securityHeaders({ https: secure = false } = {}) {
  return {
    'Content-Security-Policy': contentSecurityPolicy({ https: secure }),
    'Permissions-Policy': PERMISSIONS_POLICY,
    // Les autres sites ne reçoivent pas l'adresse de la page d'où vient le visiteur.
    'Referrer-Policy': 'same-origin',
    // Le navigateur respecte le type annoncé (pas de « devinette » du contenu).
    'X-Content-Type-Options': 'nosniff',
    // Équivalent de frame-ancestors 'none' pour les navigateurs anciens.
    'X-Frame-Options': 'DENY',
    // Une page ouverte depuis le site (ou qui l'ouvre) ne peut pas la piloter.
    'Cross-Origin-Opener-Policy': 'same-origin',
    // Les fichiers du site ne peuvent pas être chargés par un autre site.
    'Cross-Origin-Resource-Policy': 'same-origin',
  };
}

/** Fichiers dont le nom change à chaque modification : gardés un an. */
export const IMMUTABLE_PATHS = Object.freeze(['/_astro/*', '/fonts/*']);
export const CACHE_IMMUTABLE = 'public, max-age=31536000, immutable';

/**
 * Contenu du fichier _headers (format Cloudflare) : les en-têtes de sécurité
 * pour toutes les adresses, en HTTPS, et le cache long des fichiers versionnés.
 *
 * @returns {string}
 */
export function headersFile() {
  const lines = [
    '# Fichier écrit par scripts/securite/entetes.mjs : ne pas le modifier à la main.',
    '/*',
  ];
  for (const [name, value] of Object.entries(securityHeaders({ https: true }))) {
    lines.push(`  ${name}: ${value}`);
  }
  for (const pattern of IMMUTABLE_PATHS) {
    lines.push(pattern, `  Cache-Control: ${CACHE_IMMUTABLE}`);
  }
  return `${lines.join('\n')}\n`;
}

/**
 * Écrit le fichier _headers.
 *
 * @param {string} [target] chemin du fichier (par défaut : public/_headers du site)
 */
export async function writeHeadersFile(target) {
  const { writeFile } = await import('node:fs/promises');
  const { fileURLToPath } = await import('node:url');
  const file = target ?? fileURLToPath(new URL('../../public/_headers', import.meta.url));
  await writeFile(file, headersFile());
  console.log(`En-têtes écrits dans ${file}`);
}

// Lancé en ligne de commande (et non importé, par exemple par le Worker).
const script = typeof process === 'undefined' ? undefined : process.argv?.[1];
if (script && decodeURIComponent(new URL(import.meta.url).pathname) === script) {
  writeHeadersFile(process.argv[2]).catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}
