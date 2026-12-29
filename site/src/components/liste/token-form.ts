/**
 * Pages Confirmer et Se désinscrire (voir TokenAction.astro) : recopie le
 * code du lien (« #t=… ») dans le formulaire, l'efface de l'adresse affichée,
 * puis active le bouton. Sans code, une note dit d'ouvrir le lien de l'e-mail.
 *
 * L'envoi reste un formulaire HTML classique : le service répond par une
 * redirection vers la page, avec l'état dans l'adresse.
 *
 * Ce script ne contient aucun texte affiché : tout vient de la page.
 */
export function initTokenForm(form: HTMLFormElement): void {
  const input = form.querySelector<HTMLInputElement>('[data-token]');
  const button = form.querySelector<HTMLButtonElement>('[data-token-submit]');
  const missing = form.querySelector<HTMLElement>('[data-token-missing]');
  if (!input || !button || !missing) return;

  const hash = window.location.hash;
  if (hash.startsWith('#t=')) {
    input.value = decodeURIComponent(hash.slice(3));
    // Le code n'a plus à rester dans l'adresse (historique, copie du lien).
    window.history.replaceState(null, '', window.location.pathname);
  }
  if (input.value === '') {
    missing.hidden = false;
    return;
  }
  button.disabled = false;

  form.addEventListener('submit', () => {
    button.setAttribute('aria-disabled', 'true');
    button.textContent = button.dataset['sendingText'] ?? button.textContent;
  });
}
