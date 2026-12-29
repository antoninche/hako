/**
 * Envoi « journal » : rien ne part, chaque e-mail est écrit dans le terminal
 * et gardé dans `sent`. Pour les essais et « wrangler dev » seulement : en
 * ligne, les journaux du Worker contiendraient les adresses.
 */
import type { Mailer, Message } from './mailer.ts';

export interface JournalMailer extends Mailer {
  readonly sent: Message[];
}

export function journalMailer(write: (text: string) => void = console.log): JournalMailer {
  const sent: Message[] = [];
  return {
    sent,
    async send(message) {
      sent.push(message);
      write(`[e-mail] à ${message.to} : ${message.subject}\n${message.text}`);
    },
  };
}
