/**
 * Envoi par SMTP, prévu pour Gmail : connexion chiffrée dès le départ (port
 * 465), identifiant et mot de passe d'application rangés dans les secrets du
 * Worker. Le dialogue SMTP (encodage UTF-8 des en-têtes, point final,
 * lignes qui commencent par un point) est confié à la bibliothèque
 * worker-mailer (licence MIT), passée en paramètre par worker.ts : ce fichier
 * se charge aussi sous Node, pour les essais.
 */
import type { Mailer } from './mailer.ts';

export interface SmtpSettings {
  readonly host: string;
  readonly port: number;
  readonly user: string;
  readonly password: string;
  /** Nom affiché de l'expéditeur, par exemple « HAKO ». */
  readonly fromName: string;
  /** Nom annoncé au serveur (EHLO). */
  readonly clientName: string;
}

/** Ce que reçoit la fonction d'envoi (les noms sont ceux de worker-mailer). */
export interface SmtpConnection {
  host: string;
  port: number;
  secure: boolean;
  startTls: boolean;
  credentials: { username: string; password: string };
  authType: ('plain' | 'login')[];
  name: string;
  socketTimeoutMs: number;
  responseTimeoutMs: number;
}

export interface SmtpEmail {
  from: { name: string; email: string };
  to: string;
  subject: string;
  text: string;
  headers: Record<string, string>;
}

export type SmtpSend = (connection: SmtpConnection, email: SmtpEmail) => Promise<void>;

export const GMAIL = { host: 'smtp.gmail.com', port: 465 } as const;

export function smtpMailer(settings: SmtpSettings, send: SmtpSend): Mailer {
  return {
    async send(message) {
      for (const value of [message.to, message.subject, ...Object.values(message.headers ?? {})]) {
        if (/[\r\n]/.test(value)) throw new Error('Retour à la ligne refusé dans un en-tête');
      }
      await send(
        {
          host: settings.host,
          port: settings.port,
          secure: true,
          startTls: false,
          credentials: { username: settings.user, password: settings.password },
          authType: ['plain', 'login'],
          name: settings.clientName,
          socketTimeoutMs: 15_000,
          responseTimeoutMs: 15_000,
        },
        {
          from: { name: settings.fromName, email: settings.user },
          to: message.to,
          subject: message.subject,
          text: message.text,
          headers: { ...message.headers },
        },
      );
    },
  };
}
