/**
 * Comportement du formulaire de liste d'attente (voir WaitlistForm.astro).
 *
 * Sans ce script, le formulaire s'envoie tel quel (POST /api/inscription) :
 * le navigateur vérifie les champs obligatoires, et le service renvoie vers
 * la page de remerciement ou vers le formulaire avec l'erreur.
 *
 * Avec ce script :
 * - vérification des champs avec les règles partagées (src/lib/liste/regles.ts),
 *   en quittant un champ et à l'envoi : message, résumé des erreurs, annonce ;
 * - note « hors zone » d'après le code postal, sans jamais bloquer l'envoi ;
 * - envoi en JSON, puis la page de remerciement (ou « Vérifiez votre boîte ») ;
 *   un refus du service s'affiche sur le champ concerné, une panne dans un
 *   message, et ce qui a été saisi reste en place.
 *
 * Ce script ne contient aucun texte affiché : tout vient de la page.
 */
import { initFieldErrors, type Control, type ShownError } from '../formulaire/erreurs.ts';
import { isOutsideServiceArea } from '../../lib/liste/service-area.ts';
import {
  FIELD_RULES,
  HONEYPOT_FIELD,
  LIST_FIELD,
  PAGE_FIELD,
  TIMING_FIELD,
  WAITLIST_PAGES,
  isListId,
  validateField,
  type FieldRule,
  type ListId,
  type ValidationCode,
} from '../../lib/liste/regles.ts';

/** Raisons générales d'un refus, avec l'attribut data-msg-* de leur message. */
type SendProblem = 'network' | 'server' | 'tooFast' | 'tooMany';

/** Réponse du service (service/src/app.ts). */
interface ServiceAnswer {
  readonly status?: string;
  readonly confirmation?: boolean;
  readonly errors?: Readonly<Record<string, string>>;
}

const CODES: readonly ValidationCode[] = ['required', 'invalid', 'tooLong', 'unchecked'];
const isCode = (value: unknown): value is ValidationCode => CODES.includes(value as ValidationCode);

function must<T>(value: T | null | undefined, what: string): T {
  if (value === null || value === undefined) {
    throw new Error(`Liste d'attente : élément introuvable (${what}).`);
  }
  return value;
}

/** Valeur envoyée pour un champ : le texte, ou true / false pour une case. */
function valueOf(input: Control): string | boolean {
  return input instanceof HTMLInputElement && input.type === 'checkbox'
    ? input.checked
    : input.value;
}

export function initWaitlistForm(form: HTMLFormElement): void {
  const list: ListId = must(
    isListId(form.dataset['list']) ? form.dataset['list'] : null,
    'data-list',
  );
  const rules: Readonly<Record<string, FieldRule>> = FIELD_RULES[list];
  const errors = initFieldErrors(form);
  const submitButton = must(form.querySelector<HTMLButtonElement>('[data-submit]'), 'envoi');
  const sendError = must(form.querySelector<HTMLElement>('[data-send-error]'), 'erreur d’envoi');
  const sendErrorText = must(
    sendError.querySelector<HTMLElement>('[data-send-error-text]'),
    'texte',
  );
  const areaNote = form.querySelector<HTMLElement>('[data-area-outside]');
  let sending = false;

  /** Champs soumis aux règles : ceux de la page qui ont une règle pour cette liste. */
  const fields = errors.controls.filter((input) => rules[input.dataset['field'] ?? '']);

  function check(input: Control): ShownError | null {
    const field = input.dataset['field'] ?? '';
    const rule = rules[field];
    const code = rule ? validateField(rule, valueOf(input)) : null;
    return code ? { field, code } : null;
  }

  function hidden(name: string): string {
    return form.querySelector<HTMLInputElement>(`input[name="${name}"]`)?.value ?? '';
  }

  function showProblem(problem: SendProblem): void {
    sendErrorText.textContent =
      sendError.dataset[`msg${problem[0]?.toUpperCase()}${problem.slice(1)}`] ?? '';
    sendError.hidden = false;
  }

  function updateServiceArea(): void {
    const postal = errors.control('code_postal');
    if (!areaNote || !postal) return;
    const outside = isOutsideServiceArea(postal.value);
    if (outside === !areaNote.hidden) return;
    areaNote.hidden = !outside;
    errors.refresh('code_postal');
  }

  async function send(): Promise<void> {
    const body: Record<string, string | boolean | number> = {};
    for (const input of fields) body[input.dataset['field'] ?? ''] = valueOf(input);
    body[LIST_FIELD] = list;
    body[PAGE_FIELD] = hidden(PAGE_FIELD);
    body[HONEYPOT_FIELD] = hidden(HONEYPOT_FIELD);
    body[TIMING_FIELD] = Math.round(performance.now());

    let response: Response;
    let answer: ServiceAnswer;
    try {
      response = await fetch(form.action, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(body),
      });
      answer = (await response.json().catch(() => ({}))) as ServiceAnswer;
    } catch {
      showProblem('network');
      return;
    }

    if (response.ok && answer.status === 'received') {
      window.location.assign(
        answer.confirmation ? WAITLIST_PAGES.checkInbox : WAITLIST_PAGES[list].thanks,
      );
      return;
    }
    if (answer.status === 'invalid' && answer.errors) {
      const refused = Object.entries(answer.errors)
        .filter((entry): entry is [string, ValidationCode] => isCode(entry[1]))
        .map(([field, code]) => ({ field, code }))
        .filter((error) => errors.control(error.field));
      if (refused.length > 0) {
        errors.showAll(refused);
        return;
      }
    }
    if (answer.status === 'tooFast' || answer.status === 'tooMany') showProblem(answer.status);
    else showProblem('server');
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (sending) return;
    sendError.hidden = true;
    const found = fields.map(check).filter((error): error is ShownError => error !== null);
    errors.showAll(found);
    if (found.length > 0) return;

    sending = true;
    const label = submitButton.textContent;
    submitButton.setAttribute('aria-disabled', 'true');
    submitButton.textContent = submitButton.dataset['sendingText'] ?? label;
    void send().finally(() => {
      sending = false;
      submitButton.removeAttribute('aria-disabled');
      submitButton.textContent = label;
    });
  });

  // Case cochée : son erreur disparaît.
  form.addEventListener('change', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement || target instanceof HTMLSelectElement)) return;
    const field = target.dataset['field'];
    if (field && !check(target)) errors.clear(field);
  });

  // Pendant la saisie : la note « hors zone » suit le code postal, et une
  // erreur disparaît dès que le champ est correct (jamais de nouvelle erreur).
  form.addEventListener('input', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement) || target.type === 'checkbox') return;
    const field = target.dataset['field'];
    if (!field) return;
    if (field === 'code_postal') updateServiceArea();
    if (target.getAttribute('aria-invalid') === 'true' && !check(target)) errors.clear(field);
  });

  // En quittant un champ rempli : vérification, et annonce de l'erreur éventuelle.
  form.addEventListener('focusout', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement) || target.type === 'checkbox') return;
    const field = target.dataset['field'];
    if (!field || !rules[field]) return;
    const wasInvalid = target.getAttribute('aria-invalid') === 'true';
    if (target.value.trim() === '' && !wasInvalid) return;
    const error = check(target);
    if (error) {
      errors.set(field, error.code);
      errors.announce(errors.messageFor(target, error.code));
    } else errors.clear(field);
  });

  // Le navigateur ne vérifie plus les champs lui-même : ce script s'en charge.
  form.noValidate = true;
  updateServiceArea();
  form.dataset['ready'] = 'true';
}
