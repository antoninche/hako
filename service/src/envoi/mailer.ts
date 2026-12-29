/**
 * Envoi des e-mails : une interface, plusieurs façons d'envoyer.
 * - journal.ts : écrit les e-mails dans le terminal (essais, wrangler dev) ;
 * - smtp.ts : Gmail en SMTP, port 465.
 * Un autre service d'envoi (par exemple depuis le nom de domaine) n'aura qu'à
 * fournir un nouveau Mailer.
 */
export interface Message {
  readonly to: string;
  readonly subject: string;
  /** Texte brut seulement : ni HTML, ni image, ni pixel de suivi. */
  readonly text: string;
  readonly headers?: Readonly<Record<string, string>>;
}

export interface Mailer {
  send(message: Message): Promise<void>;
}
