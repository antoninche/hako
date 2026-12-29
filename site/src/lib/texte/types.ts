/**
 * Types des textes du site : une phrase s'écrit comme une liste de morceaux
 * (texte, information manquante, lien ou montant).
 *
 * Ce fichier ne contient que des types : il ne produit aucun code dans le
 * navigateur.
 */
import type { TodoValue } from '../todo.ts';

/** Lien écrit dans un fichier de textes : jamais de HTML dans les chaînes. */
export interface LinkValue {
  readonly label: string;
  readonly href: string;
}

/** Montant à afficher dans une phrase ; null = prix pas encore fixé. */
export interface PriceValue {
  readonly amountEur: number | null;
  /** Ce qui s'affiche (en jaune) tant que le montant vaut null. */
  readonly missing: TodoValue;
  /** « month » : « 25 € par mois ». */
  readonly per?: 'month';
}

/**
 * Morceau de phrase : du texte, une information manquante (todo(…)), un lien
 * ou un montant. Une phrase qui contient une information manquante s'écrit
 * comme une liste de morceaux : ['Nous vous appelons sous ', délai, '.'].
 */
export type Inline = string | TodoValue | LinkValue | PriceValue;
export type RichText = readonly Inline[];
