/**
 * Textes des e-mails du service. Texte brut seulement : ni image, ni pixel,
 * ni lien de suivi. Les espaces insécables sont posées par frenchTypography,
 * comme sur le site.
 */
import type { ListId } from '../../site/src/lib/liste/regles.ts';
import { frenchTypography } from '../../site/src/lib/typography.ts';

export const LIST_NAMES: Readonly<Record<ListId, string>> = { hako: 'Hako Home', pro: 'Hako Pro' };

export const SENDER_NAME = 'HAKO';

export function confirmationEmail(input: {
  list: ListId;
  confirmLink: string;
  unsubscribeLink: string;
  validDays: number;
  pendingDays: number;
}): { subject: string; text: string } {
  const name = LIST_NAMES[input.list];
  return {
    subject: frenchTypography(`Confirmez votre inscription à la liste ${name}`),
    text: frenchTypography(
      [
        // Pas de prénom : ce texte part vers l'adresse saisie, qui n'est pas encore vérifiée.
        'Bonjour,',
        '',
        `Vous avez demandé à être prévenu du lancement de ${name}. Pour confirmer, ouvrez ce lien, puis appuyez sur « Confirmer mon inscription » :`,
        input.confirmLink,
        '',
        `Ce lien reste valable ${input.validDays} jours.`,
        '',
        `Vous n'avez rien demandé ? Ne faites rien : cette adresse sera effacée d'ici ${input.pendingDays} jours.`,
        '',
        'Pour effacer cette adresse tout de suite :',
        input.unsubscribeLink,
        '',
        SENDER_NAME,
      ].join('\n'),
    ),
  };
}

/** Alerte « Nouvelle inscription » : aucune donnée personnelle, seulement les nombres. */
export function newSubscriberAlert(
  list: ListId,
  counts: Readonly<Record<ListId, number>>,
): { subject: string; text: string } {
  const sentence = `Nouvelle inscription ${LIST_NAMES[list]}. Total : ${counts.hako} Home, ${counts.pro} Pro.`;
  return {
    subject: frenchTypography(`Nouvelle inscription ${LIST_NAMES[list]}`),
    text: frenchTypography(sentence),
  };
}

export function dailyCapAlert(cap: number): { subject: string; text: string } {
  return {
    subject: frenchTypography('Plafond du jour atteint'),
    text: frenchTypography(
      `Plus de ${cap} inscriptions aujourd'hui : les suivantes sont refusées jusqu'à minuit (heure UTC). Un robot est peut-être en cause.`,
    ),
  };
}

/** Réponse à la désinscription en un clic depuis une messagerie (RFC 8058). */
export const ONE_CLICK_DONE = frenchTypography('Désinscription faite.');
