/**
 * Compteur de visites du site, fait par nous : chaque page envoie seulement
 * son adresse (« /offres/ ») au site lui-même, sans cookie, sans identifiant,
 * et rien n'est gardé dans le navigateur. Le service (service/src/app.ts)
 * compte les vues de chaque page, jour par jour, et ne garde pas l'adresse IP.
 *
 * Activé par PUBLIC_COMPTEUR_VISITES=true au moment de la construction
 * (astro.config.mjs), pour la version servie par le Worker seulement.
 */

/** Adresse du compteur, sur le site lui-même. */
export const VIEW_ENDPOINT = '/api/vue';

/**
 * Envoie l'adresse de la page, sans attendre de réponse. Renvoie false si le
 * navigateur ne sait pas le faire (rien n'est alors envoyé).
 */
export function countVisit(
  browser: { sendBeacon?: Navigator['sendBeacon'] },
  path: string,
): boolean {
  if (typeof browser.sendBeacon !== 'function') return false;
  return browser.sendBeacon(VIEW_ENDPOINT, path);
}
