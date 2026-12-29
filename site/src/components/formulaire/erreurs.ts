/**
 * Affichage des erreurs d'un formulaire, côté navigateur : message au-dessus
 * du champ, aria-invalid, aria-describedby (l'erreur d'abord, puis l'aide,
 * puis une note éventuelle), résumé des erreurs qui reçoit le focus avec un
 * lien vers chaque champ, et annonce polie pour les lecteurs d'écran.
 *
 * Ce module ne contient aucun texte affiché : les messages sont lus dans les
 * attributs data-msg-* des champs (src/components/formulaire/), le titre du
 * résumé dans ses attributs data-title-*.
 */
import type { ValidationCode } from '../../lib/liste/regles.ts';

export type Control = HTMLInputElement | HTMLSelectElement;

export interface ShownError {
  readonly field: string;
  readonly code: ValidationCode;
}

/** Attribut data-* qui porte le message de chaque raison de refus. */
const MESSAGE_KEYS: Readonly<Record<ValidationCode, string>> = {
  required: 'msgRequired',
  invalid: 'msgInvalid',
  tooLong: 'msgTooLong',
  unchecked: 'msgUnchecked',
};

function must<T>(value: T | null | undefined, what: string): T {
  if (value === null || value === undefined) {
    throw new Error(`Formulaire : élément introuvable (${what}).`);
  }
  return value;
}

export interface FieldErrors {
  /** Champs du formulaire, dans l'ordre de la page. */
  readonly controls: readonly Control[];
  control(field: string): Control | undefined;
  messageFor(input: Control, code: ValidationCode): string;
  /** Affiche ou efface l'erreur d'un champ (sans toucher au résumé). */
  set(field: string, code: ValidationCode | null): void;
  /** Affiche ces erreurs (et efface les autres), puis le résumé, qui reçoit le focus. */
  showAll(errors: readonly ShownError[]): void;
  /** Une erreur corrigée disparaît du champ et du résumé. */
  clear(field: string): void;
  /** Annonce un message sans déplacer le focus. */
  announce(message: string): void;
  /** Ajoute ou retire une note lue avec le champ (par exemple « hors zone »). */
  refresh(field: string): void;
}

export function initFieldErrors(form: HTMLFormElement): FieldErrors {
  const find = <T extends Element>(selector: string, scope: ParentNode = form): T =>
    must(scope.querySelector<T>(selector), selector);

  const summary = find<HTMLElement>('[data-error-summary]');
  const summaryTitle = find<HTMLElement>('[data-error-summary-title]', summary);
  const summaryList = find<HTMLUListElement>('[data-error-summary-list]', summary);
  const announcer = find<HTMLElement>('[data-announcer]');
  const controls = [...form.querySelectorAll<Control>('[data-field]')];
  let announceTimer = 0;

  const control = (field: string): Control | undefined =>
    controls.find((candidate) => candidate.dataset['field'] === field);

  function messageFor(input: Control, code: ValidationCode): string {
    return input.dataset[MESSAGE_KEYS[code]] ?? input.dataset['msgInvalid'] ?? '';
  }

  const errorElement = (input: Control): HTMLElement =>
    must(document.getElementById(`${input.id}-erreur`), `${input.id}-erreur`);

  function refresh(field: string): void {
    const input = control(field);
    if (!input) return;
    const ids = (input.dataset['describedby'] ?? '').split(/\s+/).filter(Boolean);
    const error = errorElement(input);
    if (!error.hidden) ids.unshift(error.id);
    const note = input.dataset['note'] ? document.getElementById(input.dataset['note']) : null;
    if (note && !note.hidden) ids.push(note.id);
    if (ids.length > 0) input.setAttribute('aria-describedby', ids.join(' '));
    else input.removeAttribute('aria-describedby');
  }

  function set(field: string, code: ValidationCode | null): void {
    const input = control(field);
    if (!input) return;
    const error = errorElement(input);
    const text = find<HTMLElement>('[data-error-text]', error);
    if (code) {
      text.textContent = messageFor(input, code);
      error.hidden = false;
      input.setAttribute('aria-invalid', 'true');
    } else {
      text.textContent = '';
      error.hidden = true;
      input.removeAttribute('aria-invalid');
    }
    refresh(field);
  }

  function updateSummaryTitle(count: number): void {
    const one = summary.dataset['titleOne'] ?? '';
    const many = summary.dataset['titleMany'] ?? '';
    summaryTitle.textContent = count === 1 ? one : many.replace('{n}', String(count));
  }

  function hideSummary(): void {
    summary.hidden = true;
    summaryList.replaceChildren();
  }

  function showAll(errors: readonly ShownError[]): void {
    const failed = new Map(errors.map((error) => [error.field, error.code]));
    for (const input of controls)
      set(input.dataset['field'] ?? '', failed.get(input.dataset['field'] ?? '') ?? null);
    const shown = errors.filter((error) => control(error.field));
    if (shown.length === 0) {
      hideSummary();
      return;
    }
    summaryList.replaceChildren(
      ...shown.map((error) => {
        const input = must(control(error.field), error.field);
        const item = document.createElement('li');
        item.dataset['errorItem'] = error.field;
        const link = document.createElement('a');
        link.href = `#${input.id}`;
        link.textContent = messageFor(input, error.code);
        item.append(link);
        return item;
      }),
    );
    updateSummaryTitle(shown.length);
    summary.hidden = false;
    summary.focus();
  }

  function clear(field: string): void {
    set(field, null);
    summaryList.querySelector(`[data-error-item="${field}"]`)?.remove();
    const remaining = summaryList.children.length;
    if (remaining === 0) hideSummary();
    else updateSummaryTitle(remaining);
  }

  function announce(message: string): void {
    announcer.textContent = '';
    window.clearTimeout(announceTimer);
    announceTimer = window.setTimeout(() => {
      announcer.textContent = message;
    }, 100);
  }

  /** Lien du résumé : l'intitulé du champ en vue, puis le focus dans le champ. */
  summaryList.addEventListener('click', (event) => {
    const link = (event.target as Element | null)?.closest('a');
    const id = link?.getAttribute('href')?.slice(1);
    const input = id ? document.getElementById(id) : null;
    if (!input) return;
    event.preventDefault();
    const label = form.querySelector(`label[for="${input.id}"]`) ?? input;
    label.scrollIntoView({ block: 'center' });
    input.focus({ preventScroll: true });
  });

  return { controls, control, messageFor, set, showAll, clear, announce, refresh };
}
