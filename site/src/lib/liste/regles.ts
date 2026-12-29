/**
 * Règles des champs des deux listes d'attente : HAKO et HAKO Pro.
 *
 * Une seule source pour le site (attributs des champs, erreurs affichées avant
 * l'envoi) et pour le service (../../../../service/), qui vérifie de nouveau
 * tout ce qu'il reçoit. Ce fichier n'importe rien : le service le charge tel
 * quel, sans Astro.
 *
 * Ajouter un champ :
 * 1. une ligne dans FIELD_RULES (la clé est l'attribut name du champ et le nom
 *    de la colonne en base) ;
 * 2. son texte dans src/content/ ;
 * 3. une colonne du même nom dans une nouvelle migration de
 *    service/migrations/ (le service enregistre chaque champ dans sa colonne).
 */

/** Les deux listes. */
export const LISTS = ['hako', 'pro'] as const;
export type ListId = (typeof LISTS)[number];

/** Raison du refus d'un champ (les messages sont écrits dans src/content/). */
export type ValidationCode = 'required' | 'invalid' | 'tooLong' | 'unchecked';

/** Taille du foyer. */
export const HOUSEHOLD_CHOICES = ['1', '2', '3-4', '5+'] as const;

/** « Comment nous avez-vous connus ? » : liste fermée, sans texte libre. */
export const ORIGIN_CHOICES = [
  'bouche-a-oreille',
  'reseaux',
  'recherche',
  'evenement',
  'autre',
] as const;

export type TextFormat = 'email' | 'phone' | 'postalCode' | 'count';

export type FieldRule =
  | {
      readonly kind: 'text';
      readonly required: boolean;
      /** Longueur maximale, reprise dans l'attribut maxlength du champ. */
      readonly maxLength: number;
      readonly format?: TextFormat;
    }
  | { readonly kind: 'choice'; readonly required: boolean; readonly choices: readonly string[] }
  | { readonly kind: 'check'; readonly required: boolean };

const prenom = { kind: 'text', required: true, maxLength: 100 } as const;
const email = { kind: 'text', required: true, format: 'email', maxLength: 254 } as const;
const codePostal = { kind: 'text', required: false, format: 'postalCode', maxLength: 10 } as const;
const origine = { kind: 'choice', required: false, choices: ORIGIN_CHOICES } as const;
/** Case facultative et décochée : quelques nouvelles et offres, 2 à 3 par an au plus. */
const offres = { kind: 'check', required: false } as const;
/**
 * Case obligatoire : accord pour être gardé sur la liste et prévenu du
 * lancement. Elle n'a pas de colonne : la preuve est la date d'inscription et
 * la version du texte accepté (CONSENT_TEXT_VERSION).
 */
export const CONSENT_FIELD = 'accord';
const accord = { kind: 'check', required: true } as const;

/** Un champ = une ligne. L'ordre est celui des erreurs renvoyées. */
export const FIELD_RULES = {
  hako: {
    prenom,
    email,
    code_postal: codePostal,
    foyer: { kind: 'choice', required: false, choices: HOUSEHOLD_CHOICES },
    origine,
    offres,
    accord,
  },
  pro: {
    prenom,
    email,
    entreprise: { kind: 'text', required: true, maxLength: 150 },
    metier: { kind: 'text', required: true, maxLength: 100 },
    postes: { kind: 'text', required: true, format: 'count', maxLength: 6 },
    telephone: { kind: 'text', required: false, format: 'phone', maxLength: 30 },
    code_postal: codePostal,
    origine,
    offres,
    accord,
  },
} as const satisfies Record<ListId, Readonly<Record<string, FieldRule>>>;

export type FieldName<L extends ListId = ListId> = keyof (typeof FIELD_RULES)[L] & string;

/** Champs techniques, hors règles. */
export const LIST_FIELD = 'liste';
/** Champ piège, caché aux personnes : rempli, l'envoi est ignoré sans le dire. */
export const HONEYPOT_FIELD = 'site_web';
/**
 * Millisecondes passées sur la page avant l'envoi, mesurées par le script de
 * la page (Math.round(performance.now()) au moment de l'envoi). Absent sans
 * JavaScript : accepté. Présent et sous MIN_FILL_MS : refusé (« tooFast »).
 */
export const TIMING_FIELD = 't0';
export const MIN_FILL_MS = 3000;
/** Adresse de la page du formulaire (par exemple « /bientot/ »), gardée avec l'inscription. */
export const PAGE_FIELD = 'page';

/**
 * Version du texte de consentement affiché à côté des cases. À changer le jour
 * où ce texte change : chaque inscription garde la version acceptée.
 */
export const CONSENT_TEXT_VERSION = '2026-12-29';

/** Pages vers lesquelles le service renvoie après un envoi sans JavaScript. */
export const WAITLIST_PAGES = {
  hako: { form: '/bientot/', thanks: '/bientot/merci/' },
  pro: { form: '/bientot/pro/', thanks: '/bientot/pro/merci/' },
  /** Après l'inscription, quand l'e-mail de confirmation est envoyé : « Vérifiez votre boîte ». */
  checkInbox: '/bientot/verifier/',
  confirm: '/bientot/confirmer/',
  unsubscribe: '/bientot/desinscription/',
} as const;

/** Adresse e-mail : un @, puis un nom de domaine avec au moins un point. */
export function isEmail(value: string): boolean {
  return /^[^\s@]+@[^\s@.]+(\.[^\s@.]+)+$/.test(value.trim());
}

/**
 * Téléphone : numéro français à 10 chiffres, forme internationale « +33… » ou
 * « 0033… », ou autre numéro international. Espaces, points, tirets et
 * parenthèses sont acceptés.
 */
export function isPhone(value: string): boolean {
  const compact = value.trim().replace(/[\s.()-]/g, '');
  return (
    /^0[1-9]\d{8}$/.test(compact) ||
    /^(\+|00)330?[1-9]\d{8}$/.test(compact) ||
    /^(\+|00)(?!33)[1-9]\d{6,14}$/.test(compact)
  );
}

/** Nombre entier, 1 ou plus. */
export function isCount(value: string): boolean {
  const trimmed = value.trim();
  return /^\d+$/.test(trimmed) && Number(trimmed) >= 1;
}

/** Code postal français : exactement 5 chiffres (les espaces sont retirées). */
export function isPostalCode(value: string): boolean {
  return /^\d{5}$/.test(value.replace(/\s+/g, ''));
}

const FORMATS: Readonly<Record<TextFormat, (value: string) => boolean>> = {
  email: isEmail,
  phone: isPhone,
  postalCode: isPostalCode,
  count: isCount,
};

/** Caractère de contrôle (retour à la ligne compris) : jamais accepté dans un texte. */
function hasControlCharacter(text: string): boolean {
  for (const character of text) {
    const code = character.codePointAt(0) ?? 0;
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

/** Case cochée : true, ou toute valeur envoyée par une case HTML (« on » par défaut). */
export function isChecked(value: unknown): boolean {
  if (typeof value === 'boolean') return value;
  if (typeof value !== 'string') return false;
  const trimmed = value.trim().toLowerCase();
  return trimmed !== '' && trimmed !== 'false' && trimmed !== '0';
}

/** Vérifie un champ ; renvoie null s'il est accepté. */
export function validateField(rule: FieldRule, value: unknown): ValidationCode | null {
  if (rule.kind === 'check') return rule.required && !isChecked(value) ? 'unchecked' : null;
  if (value === undefined || value === null) return rule.required ? 'required' : null;
  if (typeof value !== 'string' && typeof value !== 'number') return 'invalid';
  const trimmed = String(value).trim();
  if (trimmed === '') return rule.required ? 'required' : null;
  if (rule.kind === 'choice') return rule.choices.includes(trimmed) ? null : 'invalid';
  if (trimmed.length > rule.maxLength) return 'tooLong';
  if (hasControlCharacter(trimmed)) return 'invalid';
  if (rule.format && !FORMATS[rule.format](trimmed)) return 'invalid';
  return null;
}

/** Valeur gardée en base, une fois le champ accepté. */
function normalize(rule: FieldRule, value: unknown): string | number | null {
  if (rule.kind === 'check') return isChecked(value) ? 1 : 0;
  if (value === undefined || value === null) return null;
  const trimmed = String(value).trim();
  if (trimmed === '') return null;
  if (rule.kind === 'text') {
    if (rule.format === 'email') return trimmed.toLowerCase();
    if (rule.format === 'postalCode') return trimmed.replace(/\s+/g, '');
    if (rule.format === 'count') return Number(trimmed);
  }
  return trimmed;
}

export interface FieldError {
  readonly field: string;
  readonly code: ValidationCode;
}

export interface CheckedSubmission {
  /** Valeurs nettoyées, une par champ de la liste (null si vide, 0 ou 1 pour une case). */
  readonly values: Readonly<Record<string, string | number | null>>;
  /** Erreurs, dans l'ordre de FIELD_RULES ; vide si tout est accepté. */
  readonly errors: readonly FieldError[];
}

export function isListId(value: unknown): value is ListId {
  return typeof value === 'string' && (LISTS as readonly string[]).includes(value);
}

/** Vérifie et nettoie tous les champs d'une liste. Les champs inconnus sont ignorés. */
export function checkSubmission(
  list: ListId,
  input: Readonly<Record<string, unknown>>,
): CheckedSubmission {
  const values: Record<string, string | number | null> = {};
  const errors: FieldError[] = [];
  for (const [field, rule] of Object.entries(FIELD_RULES[list]) as [string, FieldRule][]) {
    const code = validateField(rule, input[field]);
    if (code) errors.push({ field, code });
    else values[field] = normalize(rule, input[field]);
  }
  return { values, errors };
}
