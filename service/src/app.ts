/**
 * Le service des listes d'attente : handle(request, deps) => Response.
 *
 * Seulement l'API Web standard (Request, Response, URL, crypto.subtle) :
 * aucune bibliothèque de Cloudflare. worker.ts le branche sur Cloudflare ;
 * les essais (tests/) le branchent sur SQLite et l'envoi « journal ».
 *
 * Routes :
 *   POST /api/inscription    formulaire classique ou JSON
 *   POST /api/confirmer      jeton t (corps ou adresse)
 *   POST /api/desinscription jeton t (corps ou adresse ; en un clic, RFC 8058)
 *   POST /api/vue            compteur de visites : le chemin de la page, en texte
 *   GET  /api/sante          « ok »
 */
import {
  CONSENT_TEXT_VERSION,
  HONEYPOT_FIELD,
  LIST_FIELD,
  MIN_FILL_MS,
  PAGE_FIELD,
  TIMING_FIELD,
  WAITLIST_PAGES,
  checkSubmission,
  isListId,
  type FieldError,
  type ListId,
} from '../../site/src/lib/liste/regles.ts';
import type { Mailer, Message } from './envoi/mailer.ts';
import { hmac, randomToken, sameText, sha256 } from './jetons.ts';
import type { Store } from './stockage/store.ts';
import { confirmationEmail, dailyCapAlert, newSubscriberAlert, ONE_CLICK_DONE } from './textes.ts';

export interface Config {
  /** Vrai : double opt-in (e-mail de confirmation). Faux : rien n'est envoyé. */
  readonly confirmation: boolean;
  /** Adresse publique du site pour les liens des e-mails ; null : l'adresse de la requête. */
  readonly siteUrl: string | null;
  /** Clé des jetons de désinscription et du brouillage des IP. */
  readonly tokenSecret: string;
  /** Clé dédiée aux empreintes des personnes désinscrites. */
  readonly oppositionKey: string;
  /** Adresse qui reçoit l'alerte « nouvelle inscription » ; null : pas d'alerte. */
  readonly alertTo: string | null;
  /** Chemins des pages du site, seuls comptés par /api/vue (liste construite au build). */
  readonly pages: ReadonlySet<string>;
  /** Au-delà de ce nombre de visites dans la journée, /api/vue n'écrit plus rien. */
  readonly maxViewsPerDay: number;
}

export interface Deps {
  readonly store: Store;
  readonly mailer: Mailer;
  readonly config: Config;
  readonly now?: () => Date;
  /** Laisse finir une tâche (un envoi) après la réponse ; sinon, elle tourne seule. */
  readonly waitUntil?: (task: Promise<unknown>) => void;
}

export const LIMITS = Object.freeze({
  bodyBytes: 4096,
  tokenBodyBytes: 1024,
  viewBytes: 256,
  perIpPerHour: 5,
  perIpPerDay: 20,
  perDay: 300,
  tokenDays: 7,
  resendMinutes: 10,
  pendingDays: 30,
  viewMonths: 25,
  oppositionYears: 3,
});

type Mode = 'json' | 'form';

const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

export async function handle(request: Request, deps: Deps): Promise<Response> {
  const url = new URL(request.url);
  try {
    switch (url.pathname) {
      case '/api/inscription':
        return await subscribe(request, url, deps);
      case '/api/confirmer':
        return await confirm(request, url, deps);
      case '/api/desinscription':
        return await unsubscribe(request, url, deps);
      case '/api/vue':
        return await countView(request, url, deps);
      case '/api/sante':
        if (request.method !== 'GET' && request.method !== 'HEAD') return notAllowed('GET, HEAD');
        return new Response('ok', { headers: textHeaders() });
      default:
        return json(404, { status: 'notFound' });
    }
  } catch (error) {
    // Jamais le détail : il pourrait contenir une adresse.
    console.error(`Erreur du service (${url.pathname}) : ${errorName(error)}`);
    // Erreur avant de connaître la liste (lecture du corps) : le formulaire HAKO.
    if (url.pathname === '/api/inscription' && modeOf(request) === 'form') {
      return redirect(errorLocation(WAITLIST_PAGES.hako.form, 'envoi', 'server'));
    }
    return json(500, { status: 'error' });
  }
}

// ---------------------------------------------------------------------------
// Inscription

async function subscribe(request: Request, url: URL, deps: Deps): Promise<Response> {
  if (request.method !== 'POST') return notAllowed('POST');
  if (!isSameOrigin(request, url, deps.config)) return json(403, { status: 'forbidden' });

  const bytes = await readBody(request, LIMITS.bodyBytes);
  if (!bytes) return json(413, { status: 'tooLarge' });
  const parsed = await parseFields(request, bytes);
  if (parsed === 'unsupported') return json(415, { status: 'unsupported' });
  if (parsed === 'malformed') return json(400, { status: 'malformed' });
  const { mode, fields } = parsed;

  const list: ListId = isListId(fields[LIST_FIELD]) ? fields[LIST_FIELD] : 'hako';
  const reply = replies(mode, list, deps.config.confirmation);
  try {
    return await register(request, url, deps, list, fields, reply);
  } catch (error) {
    // Jamais le détail : il pourrait contenir une adresse.
    console.error(`Erreur du service (${url.pathname}) : ${errorName(error)}`);
    return reply.server();
  }
}

async function register(
  request: Request,
  url: URL,
  deps: Deps,
  list: ListId,
  fields: Record<string, unknown>,
  reply: ReturnType<typeof replies>,
): Promise<Response> {
  // Champ piège rempli : un robot. Même réponse qu'une inscription, rien n'est écrit.
  if (filled(fields[HONEYPOT_FIELD])) return reply.received();

  // Délai souple : absent (sans JavaScript), il est accepté.
  const elapsed = Number(fields[TIMING_FIELD]);
  if (filled(fields[TIMING_FIELD]) && Number.isFinite(elapsed) && elapsed < MIN_FILL_MS) {
    return reply.tooFast();
  }

  if (!isListId(fields[LIST_FIELD])) return reply.invalid([{ field: LIST_FIELD, code: 'invalid' }]);
  const { values, errors } = checkSubmission(list, fields);
  if (errors.length > 0) return reply.invalid(errors);

  // Seuls les envois valides comptent dans les limites : une erreur de saisie
  // ne coûte rien à la personne.
  const now = (deps.now ?? (() => new Date()))();
  if (await isRateLimited(request, deps, now)) return reply.tooMany();

  const email = String(values.email);
  const { store, config } = deps;
  const opposition = await oppositionHash(config, list, email);
  // Après une désinscription, seule une inscription confirmée par e-mail compte.
  if (!config.confirmation && (await store.hasOpposition(opposition))) return reply.received();

  const nowText = now.toISOString();
  const existing = await store.findByEmail(list, email);
  if (existing) {
    // Une adresse déjà inscrite n'est jamais modifiée par un nouvel envoi.
    // Encore à confirmer : nouvel e-mail de confirmation, au plus un toutes les 10 minutes.
    const last = existing.courriel_le ? Date.parse(existing.courriel_le) : 0;
    if (
      config.confirmation &&
      existing.statut === 'a_confirmer' &&
      now.getTime() - last >= LIMITS.resendMinutes * MINUTE
    ) {
      const token = randomToken();
      await store.setToken(existing.id, await sha256(token), expiry(now), nowText);
      await sendConfirmation(url, deps, existing, token);
    }
    return reply.received();
  }

  const id = crypto.randomUUID();
  const token = config.confirmation ? randomToken() : null;
  const inserted = await store.insert({
    id,
    list,
    values,
    textVersion: CONSENT_TEXT_VERSION,
    page: pageOf(fields[PAGE_FIELD]),
    now: nowText,
    tokenHash: token ? await sha256(token) : null,
    tokenExpiresAt: token ? expiry(now) : null,
  });
  if (inserted && token) {
    await sendConfirmation(url, deps, { id, liste: list, email }, token);
  }
  return reply.received();
}

/** Réponses de l'inscription : JSON pour le script de la page, redirection sans JavaScript. */
function replies(mode: Mode, list: ListId, confirmation: boolean) {
  const form = WAITLIST_PAGES[list].form;
  return {
    received: () =>
      mode === 'json'
        ? json(200, { status: 'received', confirmation })
        : redirect(confirmation ? WAITLIST_PAGES.checkInbox : WAITLIST_PAGES[list].thanks),
    invalid: (errors: readonly FieldError[]) => {
      if (mode === 'json') {
        return json(400, {
          status: 'invalid',
          errors: Object.fromEntries(errors.map((error) => [error.field, error.code])),
        });
      }
      const first = errors[0] ?? { field: 'envoi', code: 'invalid' };
      return redirect(errorLocation(form, first.field, first.code));
    },
    tooFast: () =>
      mode === 'json'
        ? json(400, { status: 'tooFast' })
        : redirect(errorLocation(form, 'envoi', 'tooFast')),
    tooMany: () =>
      mode === 'json'
        ? json(429, { status: 'tooMany' }, { 'Retry-After': '3600' })
        : redirect(errorLocation(form, 'envoi', 'tooMany')),
    server: () =>
      mode === 'json'
        ? json(500, { status: 'error' })
        : redirect(errorLocation(form, 'envoi', 'server')),
  };
}

/** « /bientot/?erreur=email.invalid#erreur-email-invalid » : aucune valeur saisie dans l'adresse. */
export function errorLocation(form: string, field: string, code: string): string {
  return `${form}?erreur=${field}.${code}#erreur-${field}-${code}`;
}

/** Limites par IP brouillée (heure et jour), puis plafond du jour pour tout le monde. */
async function isRateLimited(request: Request, deps: Deps, now: Date): Promise<boolean> {
  const { store, config } = deps;
  const day = now.toISOString().slice(0, 10);
  const hour = now.toISOString().slice(0, 13);
  const ip = ipBlock(request.headers.get('cf-connecting-ip') ?? 'inconnue');
  // L'IP n'est jamais écrite : seulement un HMAC qui change chaque jour.
  const key = (await hmac(config.tokenSecret, `ip:${day}:${ip}`)).slice(0, 22);
  // Un envoi refusé par la limite de l'heure ne compte pas dans celle du jour :
  // une rafale ne bloque pas une IP partagée (Wi-Fi, réseau d'entreprise) jusqu'au soir.
  if ((await store.bump(key, hour)) > LIMITS.perIpPerHour) return true;
  if ((await store.bump(key, day)) > LIMITS.perIpPerDay) return true;
  const total = await store.bump('tout', day);
  if (total === LIMITS.perDay + 1 && config.confirmation && config.alertTo) {
    sendLater(deps, { to: config.alertTo, ...dailyCapAlert(LIMITS.perDay) }, 'alerte plafond');
  }
  return total > LIMITS.perDay;
}

/**
 * IPv4 : l'adresse entière. IPv6 : son préfixe /64 (les 4 premiers groupes),
 * que reçoit d'ordinaire une seule connexion ; sinon, un robot changerait
 * d'adresse à chaque envoi.
 */
export function ipBlock(ip: string): string {
  // IPv4, ou IPv4 écrite en IPv6 (« ::ffff:203.0.113.7 ») : telle quelle.
  if (!ip.includes(':') || ip.includes('.')) return ip;
  const [head = '', tail = ''] = ip.toLowerCase().split('::');
  const left = head ? head.split(':') : [];
  const right = ip.includes('::') && tail ? tail.split(':') : [];
  const missing = Math.max(0, 8 - left.length - right.length);
  const groups = [...left, ...Array<string>(missing).fill('0'), ...right];
  return groups
    .slice(0, 4)
    .map((group) => group.replace(/^0+(?=.)/, ''))
    .join(':');
}

async function sendConfirmation(
  url: URL,
  deps: Deps,
  subscription: { id: string; liste: ListId; email: string },
  token: string,
): Promise<void> {
  const base = siteBase(url, deps.config);
  const unsubscribeToken = await unsubscribeTokenOf(deps.config, subscription.id);
  const message = confirmationEmail({
    list: subscription.liste,
    confirmLink: `${base}${WAITLIST_PAGES.confirm}#t=${token}`,
    unsubscribeLink: `${base}${WAITLIST_PAGES.unsubscribe}#t=${unsubscribeToken}`,
    validDays: LIMITS.tokenDays,
    pendingDays: LIMITS.pendingDays,
  });
  sendLater(
    deps,
    {
      to: subscription.email,
      ...message,
      headers: {
        'List-Unsubscribe': `<${base}/api/desinscription?t=${unsubscribeToken}>`,
        'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click',
      },
    },
    'confirmation',
  );
}

// ---------------------------------------------------------------------------
// Confirmation et désinscription

async function confirm(request: Request, url: URL, deps: Deps): Promise<Response> {
  if (request.method !== 'POST') return notAllowed('POST');
  const { token, mode } = await readToken(request, url);
  const answer = (state: 'confirmed' | 'expired' | 'invalid'): Response => {
    if (mode === 'form') return redirect(`${WAITLIST_PAGES.confirm}?etat=${state}#etat-${state}`);
    const status = state === 'confirmed' ? 200 : state === 'expired' ? 410 : 400;
    return json(status, { status: state });
  };
  if (!token) return answer('invalid');

  const { store, config } = deps;
  const subscription = await store.findByTokenHash(await sha256(token));
  if (!subscription) return answer('invalid');
  // Un second clic sur le même lien : déjà fait.
  if (subscription.statut === 'confirme') return answer('confirmed');
  const now = (deps.now ?? (() => new Date()))();
  if (!subscription.jeton_expire_le || Date.parse(subscription.jeton_expire_le) < now.getTime()) {
    return answer('expired');
  }

  await store.confirm(subscription.id, now.toISOString());
  await store.removeOpposition(
    await oppositionHash(config, subscription.liste, subscription.email),
  );
  if (config.alertTo) {
    const counts = await store.confirmedCounts();
    sendLater(
      deps,
      { to: config.alertTo, ...newSubscriberAlert(subscription.liste, counts) },
      'alerte',
    );
  }
  return answer('confirmed');
}

async function unsubscribe(request: Request, url: URL, deps: Deps): Promise<Response> {
  // Lien de l'en-tête List-Unsubscribe ouvert dans un navigateur : la page et
  // son bouton, sans rien effacer (un GET ne doit rien changer).
  if (request.method === 'GET' || request.method === 'HEAD') {
    const token = url.searchParams.get('t') ?? '';
    const hash = /^[\w.-]{1,200}$/.test(token) ? `#t=${token}` : '';
    return redirect(`${WAITLIST_PAGES.unsubscribe}${hash}`);
  }
  if (request.method !== 'POST') return notAllowed('GET, HEAD, POST');
  const { token, mode, oneClick } = await readToken(request, url);
  const answer = (state: 'unsubscribed' | 'invalid'): Response => {
    if (oneClick && state === 'unsubscribed') {
      return new Response(ONE_CLICK_DONE, { headers: textHeaders() });
    }
    if (mode === 'form' && !oneClick) {
      return redirect(`${WAITLIST_PAGES.unsubscribe}?etat=${state}#etat-${state}`);
    }
    return json(state === 'unsubscribed' ? 200 : 400, { status: state });
  };

  const [id = '', signature = ''] = (token ?? '').split('.');
  const { store, config } = deps;
  if (!id || !signature || !sameText(token ?? '', await unsubscribeTokenOf(config, id))) {
    return answer('invalid');
  }
  const subscription = await store.findById(id);
  if (subscription) {
    await store.remove(subscription.id);
    const now = (deps.now ?? (() => new Date()))();
    await store.addOpposition(
      await oppositionHash(config, subscription.liste, subscription.email),
      now.toISOString(),
    );
  }
  // Déjà désinscrit : même réponse.
  return answer('unsubscribed');
}

/** Jeton de désinscription : « id.HMAC(id) », recalculé à chaque e-mail, rien à stocker. */
export async function unsubscribeTokenOf(config: Config, id: string): Promise<string> {
  return `${id}.${await hmac(config.tokenSecret, `desinscription:${id}`)}`;
}

export function oppositionHash(config: Config, list: ListId, email: string): Promise<string> {
  return hmac(config.oppositionKey, `${list}:${email}`);
}

/** Jeton pris dans l'adresse (?t=…), sinon dans le corps (JSON ou formulaire, champ t). */
async function readToken(
  request: Request,
  url: URL,
): Promise<{ token: string | null; mode: Mode; oneClick: boolean }> {
  const bytes = await readBody(request, LIMITS.tokenBodyBytes);
  const parsed = bytes && bytes.length > 0 ? await parseFields(request, bytes) : null;
  const fields = parsed && typeof parsed === 'object' ? parsed.fields : {};
  const mode: Mode = parsed && typeof parsed === 'object' ? parsed.mode : 'json';
  const raw = url.searchParams.get('t') ?? fields.t;
  const token = typeof raw === 'string' && raw.length > 0 && raw.length <= 200 ? raw : null;
  return { token, mode, oneClick: fields['List-Unsubscribe'] === 'One-Click' };
}

// ---------------------------------------------------------------------------
// Compteur de visites

async function countView(request: Request, url: URL, deps: Deps): Promise<Response> {
  if (request.method !== 'POST') return notAllowed('POST');
  if (!isSameOrigin(request, url, deps.config)) return json(403, { status: 'forbidden' });
  const bytes = await readBody(request, LIMITS.viewBytes);
  const path = bytes ? new TextDecoder().decode(bytes).trim() : '';
  // Seulement les pages du site : la table ne peut pas se remplir de n'importe quoi.
  if (deps.config.pages.has(path)) {
    const day = (deps.now ?? (() => new Date()))().toISOString().slice(0, 10);
    if ((await deps.store.viewsOfDay(day)) < deps.config.maxViewsPerDay) {
      await deps.store.addView(day, path);
    }
  }
  return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } });
}

// ---------------------------------------------------------------------------
// Purge quotidienne (Cron Trigger)

export async function purge(store: Store, now: Date): Promise<void> {
  const daysAgo = (days: number) => new Date(now.getTime() - days * DAY).toISOString();
  const viewsBefore = new Date(now);
  viewsBefore.setUTCMonth(viewsBefore.getUTCMonth() - LIMITS.viewMonths);
  const oppositionsBefore = new Date(now);
  oppositionsBefore.setUTCFullYear(oppositionsBefore.getUTCFullYear() - LIMITS.oppositionYears);
  await store.purge({
    // Seulement les inscriptions qui ont reçu le lien de confirmation, 30 jours
    // après le dernier e-mail : celles d'avant la confirmation (CONFIRMATION =
    // « non ») restent, puisqu'on ne leur a encore rien demandé.
    pendingBefore: daysAgo(LIMITS.pendingDays),
    limitsBefore: now.toISOString().slice(0, 10),
    viewsBefore: viewsBefore.toISOString().slice(0, 10),
    oppositionsBefore: oppositionsBefore.toISOString(),
  });
}

// ---------------------------------------------------------------------------
// Outils

function sendLater(deps: Deps, message: Message, what: string): void {
  const task = deps.mailer.send(message).catch((error: unknown) => {
    console.error(`Échec de l'envoi (${what}) : ${errorName(error)}`);
  });
  deps.waitUntil?.(task);
}

function siteBase(url: URL, config: Config): string {
  return (config.siteUrl ?? url.origin).replace(/\/+$/, '');
}

/** L'en-tête Origin doit être celui du site (le navigateur l'envoie avec chaque POST). */
function isSameOrigin(request: Request, url: URL, config: Config): boolean {
  const origin = request.headers.get('origin');
  if (!origin) return false;
  if (origin === url.origin) return true;
  return config.siteUrl !== null && origin === new URL(config.siteUrl).origin;
}

function expiry(now: Date): string {
  return new Date(now.getTime() + LIMITS.tokenDays * DAY).toISOString();
}

function filled(value: unknown): boolean {
  return (typeof value === 'string' && value.trim() !== '') || typeof value === 'number';
}

/** Adresse de la page du formulaire, si elle a la forme d'un chemin du site. */
function pageOf(value: unknown): string | null {
  return typeof value === 'string' && /^\/[a-z0-9/-]{0,100}$/.test(value) ? value : null;
}

function errorName(error: unknown): string {
  return error instanceof Error ? error.name : 'inconnue';
}

function modeOf(request: Request): Mode {
  return (request.headers.get('content-type') ?? '').toLowerCase().includes('json')
    ? 'json'
    : 'form';
}

/** Lit le corps sans dépasser max octets ; null s'il est plus gros. */
async function readBody(request: Request, max: number): Promise<Uint8Array | null> {
  const declared = Number(request.headers.get('content-length') ?? '0');
  if (declared > max) return null;
  if (!request.body) return new Uint8Array();
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > max) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

/** Champs d'un formulaire classique (urlencoded ou multipart) ou d'un objet JSON. */
async function parseFields(
  request: Request,
  bytes: Uint8Array,
): Promise<{ mode: Mode; fields: Record<string, unknown> } | 'unsupported' | 'malformed'> {
  const type = (request.headers.get('content-type') ?? '').toLowerCase();
  const text = new TextDecoder().decode(bytes);
  if (type.startsWith('application/json')) {
    try {
      const value: unknown = JSON.parse(text);
      if (value === null || typeof value !== 'object' || Array.isArray(value)) return 'malformed';
      return { mode: 'json', fields: value as Record<string, unknown> };
    } catch {
      return 'malformed';
    }
  }
  if (type.startsWith('application/x-www-form-urlencoded')) {
    return { mode: 'form', fields: firstValues(new URLSearchParams(text)) };
  }
  if (type.startsWith('multipart/form-data')) {
    try {
      const form = await new Response(bytes, { headers: { 'content-type': type } }).formData();
      return { mode: 'form', fields: firstValues(form) };
    } catch {
      return 'malformed';
    }
  }
  return 'unsupported';
}

/** Première valeur texte de chaque nom (un fichier joint est ignoré). */
function firstValues(entries: Iterable<[string, unknown]>): Record<string, string> {
  const fields: Record<string, string> = {};
  for (const [name, value] of entries) {
    if (typeof value === 'string' && !(name in fields)) fields[name] = value;
  }
  return fields;
}

function textHeaders(): HeadersInit {
  return { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' };
}

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      ...headers,
    },
  });
}

/** 303 : le navigateur ouvre la page indiquée avec un GET. */
function redirect(location: string): Response {
  return new Response(null, {
    status: 303,
    headers: { Location: location, 'Cache-Control': 'no-store' },
  });
}

function notAllowed(allow: string): Response {
  return json(405, { status: 'notAllowed' }, { Allow: allow });
}
