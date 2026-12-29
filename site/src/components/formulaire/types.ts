/**
 * Types et petits outils des composants de formulaire
 * (src/components/formulaire/). Les textes viennent de src/content/ ; les
 * règles de src/lib/liste/regles.ts.
 */
import type { LinkValue } from '../../lib/texte/types.ts';
import type { ValidationCode } from '../../lib/liste/regles.ts';

export interface FieldCopy {
  readonly label: string;
  /** Aide sous l'intitulé (facultative). */
  readonly hint?: string;
  /** Message affiché pour chaque raison de refus possible. */
  readonly messages: Partial<Record<ValidationCode, string>>;
  /** Liste de choix : texte de chaque valeur possible. */
  readonly options?: Readonly<Record<string, string>>;
  /** Case à cocher : lien pour en savoir plus, sous l'intitulé. */
  readonly link?: LinkValue;
}

/** Textes communs à tous les champs d'un formulaire. */
export interface FormLabels {
  /** « facultatif », écrit après l'intitulé. */
  readonly optional: string;
  /** Préfixe caché des messages d'erreur, lu par les lecteurs d'écran : « Erreur : ». */
  readonly errorPrefix: string;
  /** « {max} » : longueur maximale du champ. */
  readonly tooLong: string;
  /** Première ligne d'une liste de choix : rien de choisi. */
  readonly noChoice: string;
}

/** Attributs data-msg-* : un message par raison de refus, lus par le script du formulaire. */
export function messageAttributes(
  messages: Partial<Record<ValidationCode, string>>,
): Record<string, string | undefined> {
  return {
    'data-msg-required': messages.required,
    'data-msg-invalid': messages.invalid,
    'data-msg-too-long': messages.tooLong,
    'data-msg-unchecked': messages.unchecked,
  };
}
