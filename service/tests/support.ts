/**
 * Outils des essais : le service branché sur SQLite en mémoire, l'envoi
 * « journal » et une horloge réglable.
 */
import { handle, type Config } from '../src/app.ts';
import { journalMailer } from '../src/envoi/journal.ts';
import { sqliteDb } from '../src/stockage/sqlite.ts';
import { createStore } from '../src/stockage/store.ts';

export const ORIGIN = 'https://hako.example';

export function setup(overrides: Partial<Config> = {}) {
  const { db, database } = sqliteDb();
  const store = createStore(db);
  const mailer = journalMailer(() => {});
  const tasks: Promise<unknown>[] = [];
  const clock = { now: new Date('2027-01-05T10:00:00.000Z') };
  const config: Config = {
    confirmation: false,
    siteUrl: null,
    tokenSecret: 'secret-des-essais-0123456789',
    oppositionKey: 'cle-des-oppositions-0123456789',
    alertTo: null,
    pages: new Set(['/', '/bientot/', '/offres/']),
    maxViewsPerDay: 1000,
    ...overrides,
  };
  const deps = {
    store,
    mailer,
    config,
    now: () => clock.now,
    waitUntil: (task: Promise<unknown>) => void tasks.push(task),
  };
  async function call(request: Request): Promise<Response> {
    const response = await handle(request, deps);
    await Promise.all(tasks.splice(0));
    return response;
  }
  return {
    call,
    store,
    database,
    mailer,
    clock,
    advance(ms: number) {
      clock.now = new Date(clock.now.getTime() + ms);
    },
    rows(sql: string, ...params: (string | number | null)[]) {
      return database.prepare(sql).all(...params) as Record<string, unknown>[];
    },
  };
}

export const HAKO = {
  liste: 'hako',
  prenom: 'Camille',
  email: 'Camille@Exemple.fr',
  code_postal: '13 100',
  foyer: '3-4',
  origine: 'reseaux',
  accord: 'on',
};

export const PRO = {
  liste: 'pro',
  prenom: 'Sam',
  email: 'sam@cabinet.example',
  entreprise: 'Cabinet Exemple',
  metier: 'Kinésithérapeute',
  postes: '4',
  accord: 'on',
};

interface Options {
  origin?: string | null;
  ip?: string;
}

function headers(type: string, { origin = ORIGIN, ip = '203.0.113.7' }: Options): Headers {
  const result = new Headers({ 'content-type': type, 'cf-connecting-ip': ip });
  if (origin) result.set('origin', origin);
  return result;
}

export function postJson(path: string, body: unknown, options: Options = {}): Request {
  return new Request(`${ORIGIN}${path}`, {
    method: 'POST',
    headers: headers('application/json', options),
    body: JSON.stringify(body),
  });
}

export function postForm(path: string, fields: Record<string, string>, options: Options = {}) {
  return new Request(`${ORIGIN}${path}`, {
    method: 'POST',
    headers: headers('application/x-www-form-urlencoded', options),
    body: new URLSearchParams(fields).toString(),
  });
}

/** Jeton du lien de confirmation, pris dans le dernier e-mail. */
export function tokenFrom(text: string, page = '/bientot/confirmer/'): string {
  const match = text.match(new RegExp(`${page}#t=([A-Za-z0-9_.-]+)`));
  if (!match?.[1]) throw new Error('Lien introuvable dans l’e-mail');
  return match[1];
}
