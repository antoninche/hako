/**
 * Point d'entrée Cloudflare : un seul Worker sert les pages du site
 * (site/dist, « static assets ») et le service (/api/*).
 *
 * Seules les adresses /api/* passent par ce code (run_worker_first dans
 * wrangler.toml) : si le quota du jour est dépassé, les pages restent servies.
 * Configuration : variables de wrangler.toml, secrets tapés avec
 * « npx wrangler secret put NOM ».
 */
import { LogLevel, WorkerMailer } from 'worker-mailer';
import pages from '../genere/pages.json';
import { handle, purge, type Config } from './app.ts';
import { withSecurityHeaders } from './entetes.ts';
import { journalMailer } from './envoi/journal.ts';
import type { Mailer } from './envoi/mailer.ts';
import { GMAIL, smtpMailer } from './envoi/smtp.ts';
import { d1Db } from './stockage/d1.ts';
import { createStore } from './stockage/store.ts';
import { SENDER_NAME } from './textes.ts';

interface Env {
  readonly ASSETS: Fetcher;
  readonly DB: D1Database;
  /** « oui » : e-mail de confirmation (double opt-in). « non » par défaut. */
  readonly CONFIRMATION?: string;
  /** « smtp » (Gmail) ou « journal » (rien ne part, e-mails écrits dans le terminal). */
  readonly ENVOI?: string;
  /** Adresse publique du site, sans « / » final. Vide : l'adresse de la requête. */
  readonly SITE_URL?: string;
  readonly ALERTE_A?: string;
  readonly VUES_PLAFOND?: string;
  readonly SMTP_UTILISATEUR?: string;
  // Secrets
  readonly SECRET_JETONS?: string;
  readonly CLE_OPPOSITIONS?: string;
  readonly SMTP_MOT_DE_PASSE?: string;
}

function required(env: Env, name: 'SECRET_JETONS' | 'CLE_OPPOSITIONS'): string {
  const value = env[name];
  if (!value || value.length < 16) throw new Error(`Secret manquant ou trop court : ${name}`);
  return value;
}

function configOf(env: Env): Config {
  return {
    confirmation: env.CONFIRMATION === 'oui',
    siteUrl: env.SITE_URL || null,
    tokenSecret: required(env, 'SECRET_JETONS'),
    oppositionKey: required(env, 'CLE_OPPOSITIONS'),
    alertTo: env.ALERTE_A || null,
    pages: new Set(pages),
    maxViewsPerDay: Number(env.VUES_PLAFOND) || 20_000,
  };
}

function mailerOf(env: Env, url: URL): Mailer {
  if (env.ENVOI !== 'smtp') {
    // En ligne, le journal écrirait les adresses dans les journaux du Worker.
    const local = url.hostname === 'localhost' || url.hostname === '127.0.0.1';
    if (env.CONFIRMATION === 'oui' && !local) {
      throw new Error('CONFIRMATION=oui demande ENVOI=smtp en ligne');
    }
    return journalMailer();
  }
  if (!env.SMTP_UTILISATEUR || !env.SMTP_MOT_DE_PASSE) {
    throw new Error('ENVOI=smtp demande SMTP_UTILISATEUR et le secret SMTP_MOT_DE_PASSE');
  }
  return smtpMailer(
    {
      ...GMAIL,
      user: env.SMTP_UTILISATEUR,
      password: env.SMTP_MOT_DE_PASSE,
      fromName: SENDER_NAME,
      clientName: url.hostname,
    },
    (connection, email) => WorkerMailer.send({ ...connection, logLevel: LogLevel.NONE }, email),
  );
}

export default {
  async fetch(request, env, ctx): Promise<Response> {
    const url = new URL(request.url);
    const https = url.protocol === 'https:';
    if (!url.pathname.startsWith('/api/')) {
      return withSecurityHeaders(await env.ASSETS.fetch(request), https);
    }
    let response: Response;
    try {
      response = await handle(request, {
        store: createStore(d1Db(env.DB)),
        mailer: mailerOf(env, url),
        config: configOf(env),
        waitUntil: (task) => ctx.waitUntil(task),
      });
    } catch (error) {
      console.error(error instanceof Error ? error.message : 'Configuration invalide');
      response = Response.json({ status: 'error' }, { status: 500 });
    }
    return withSecurityHeaders(response, https);
  },

  /** Chaque jour (wrangler.toml, [triggers]) : efface ce qui a passé sa durée de conservation. */
  async scheduled(_controller, env, ctx): Promise<void> {
    ctx.waitUntil(purge(createStore(d1Db(env.DB)), new Date()));
  },
} satisfies ExportedHandler<Env>;
