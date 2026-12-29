/**
 * Textes des listes d'attente HAKO (/bientot/) et Hako Pro (/bientot/pro/) :
 * champs, messages d'erreur, notice « Vos données », et pages qui suivent
 * l'inscription (merci, vérifier sa boîte, confirmer, se désinscrire).
 *
 * Les règles des champs (obligatoire, longueur, choix possibles) sont dans
 * src/lib/liste/regles.ts, partagé avec le service qui reçoit les
 * inscriptions. Ici, seulement ce qui s'affiche. Pour ajouter un champ : une
 * règle dans regles.ts, son texte dans `fields`, son nom dans un groupe de
 * `hako.groups` ou `pro.groups`.
 *
 * Les messages d'erreur disent quoi faire, en une phrase courte. Dans
 * « {max} », le formulaire écrit la longueur maximale du champ ; dans
 * « {n} », le nombre d'erreurs.
 *
 * Une information manquante s'écrit todo('ce qui manque', '[texte
 * provisoire]') : elle s'affiche surlignée en jaune et `npm run todos` la
 * recense dans TODO.md. Les espaces insécables sont posées par
 * withFrenchTypography (src/lib/typography.ts).
 */
import { company } from '../data/entreprise.ts';
import { routes } from '../data/navigation.ts';
import { emailLink } from '../lib/texte/inline.ts';
import type { FieldCopy } from '../components/formulaire/types.ts';
import type { LinkValue, RichText } from '../lib/texte/types.ts';
import { withFrenchTypography } from '../lib/typography.ts';
import {
  HOUSEHOLD_CHOICES,
  ORIGIN_CHOICES,
  WAITLIST_PAGES,
  type FieldName,
  type ListId,
} from '../lib/liste/regles.ts';

/** Tous les champs des deux listes. */
export type WaitlistField = FieldName<'hako'> | FieldName<'pro'>;

export interface FieldGroup {
  readonly legend: string;
  readonly hint?: string;
  readonly fields: readonly WaitlistField[];
}

export interface WaitlistCopy {
  readonly meta: { readonly title: string; readonly description: string };
  readonly intro: { readonly kicker: string; readonly title: string; readonly lead: string };
  /** Ce que l'inscription apporte, en trois points. */
  readonly promises: readonly string[];
  /** Champs du formulaire, dans l'ordre d'affichage. */
  readonly groups: readonly FieldGroup[];
  /** Texte propre à la liste, à la place du texte commun de `fields`. */
  readonly fieldOverrides?: Partial<Record<WaitlistField, Partial<FieldCopy>>>;
  /** Renvoi vers l'autre liste. */
  readonly other: { readonly text: string; readonly link: LinkValue };
  readonly thanks: {
    readonly meta: { readonly title: string; readonly description: string };
    readonly title: string;
    readonly text: RichText;
  };
}

const email = emailLink(company.email);

/** Retour vers le site, sous les pages qui suivent l'inscription. */
const backLinks: readonly LinkValue[] = [
  { label: 'Revenir à l’accueil', href: routes.home },
  { label: 'Voir les offres', href: routes.offers },
];

/** Durées du service (service/src/app.ts, LIMITS) : lien valable 7 jours, effacement après 30. */
const LINK_DAYS = 7;
const PENDING_DAYS = 30;

export const waitlistForm = withFrenchTypography({
  requiredNote: 'Les champs marqués « facultatif » peuvent rester vides.',
  optional: 'facultatif',
  tooLong: 'Ce texte est trop long : {max} caractères au maximum.',
  /** Première ligne d'une liste de choix : rien de choisi. */
  noChoice: 'Ne pas répondre',
  errors: {
    titleOne: 'Il y a 1 point à corriger',
    titleMany: 'Il y a {n} points à corriger',
    prefix: 'Erreur : ',
  },
  /** Champ piège, caché : seul un robot le remplit. */
  honeypot: 'Laissez ce champ vide',
  submit: 'M’inscrire',
  sending: 'Envoi en cours…',
  /** Envoi refusé pour une raison générale (le service répond « envoi.… »). */
  send: {
    network:
      'L’envoi n’a pas fonctionné. Ce que vous avez saisi est toujours là : réessayez dans un instant.',
    server:
      'Le service a eu un problème. Ce que vous avez saisi est toujours là : réessayez dans un instant.',
    tooFast: 'L’envoi a été trop rapide. Vérifiez vos réponses, puis envoyez de nouveau.',
    tooMany: 'Trop d’envois depuis votre connexion. Réessayez plus tard.',
  },
  /** À la place du formulaire, sur une version du site sans service d'inscription. */
  closed: [
    'Pour vous inscrire sur la liste d’attente, écrivez-nous à ',
    email,
    '.',
  ] satisfies RichText,
  /** Sans JavaScript, après un refus : le formulaire est vide de nouveau. */
  noScriptRetry: 'Votre inscription n’est pas partie. Remplissez de nouveau le formulaire.',
  goToField: 'Aller au champ',
  /** Code postal hors de la zone : l'inscription reste possible. */
  outsideArea: [
    'Ce code postal semble hors de notre zone d’intervention. Vous pouvez vous inscrire quand même : ',
    company.serviceArea.outside,
    '.',
  ] satisfies RichText,

  fields: {
    prenom: { label: 'Prénom', messages: { required: 'Indiquez votre prénom.' } },
    email: {
      label: 'Adresse e-mail',
      hint: 'Nous vous écrirons à cette adresse au lancement.',
      messages: {
        required: 'Indiquez votre adresse e-mail.',
        invalid: 'Vérifiez votre adresse e-mail : elle s’écrit sous la forme nom@domaine.fr.',
      },
    },
    telephone: {
      label: 'Téléphone',
      messages: {
        invalid: 'Vérifiez votre numéro : 10 chiffres, commençant par 0 (ou par +33).',
      },
    },
    entreprise: {
      label: 'Nom de l’entreprise',
      messages: { required: 'Indiquez le nom de votre entreprise.' },
    },
    metier: {
      label: 'Votre métier',
      hint: 'Par exemple : architecte, infirmière, expert-comptable.',
      messages: { required: 'Indiquez votre métier.' },
    },
    postes: {
      label: 'Nombre de postes',
      hint: 'Combien de personnes utiliseraient la box ?',
      messages: {
        required: 'Indiquez le nombre de postes.',
        invalid: 'Indiquez un nombre entier, 1 ou plus.',
      },
    },
    code_postal: {
      label: 'Code postal',
      hint: company.serviceArea.sentence,
      messages: { invalid: 'Le code postal compte 5 chiffres, par exemple 13100.' },
    },
    foyer: {
      label: 'Combien êtes-vous dans votre foyer ?',
      messages: { invalid: 'Choisissez une réponse dans la liste.' },
      options: {
        '1': '1 personne',
        '2': '2 personnes',
        '3-4': '3 ou 4 personnes',
        '5+': '5 personnes ou plus',
      } satisfies Record<(typeof HOUSEHOLD_CHOICES)[number], string>,
    },
    origine: {
      label: 'Comment nous avez-vous connus ?',
      messages: { invalid: 'Choisissez une réponse dans la liste.' },
      options: {
        'bouche-a-oreille': 'Par le bouche-à-oreille',
        reseaux: 'Sur les réseaux sociaux',
        recherche: 'Par une recherche sur internet',
        evenement: 'Lors d’un événement',
        autre: 'Autrement',
      } satisfies Record<(typeof ORIGIN_CHOICES)[number], string>,
    },
    /**
     * Texte du consentement : s'il change, changer aussi CONSENT_TEXT_VERSION
     * dans src/lib/liste/regles.ts (chaque inscription garde la version acceptée).
     */
    accord: {
      label: 'J’accepte que HAKO garde ces informations pour me prévenir du lancement.',
      messages: {
        unchecked:
          'Pour vous inscrire, cochez cette case : sans votre accord, nous ne gardons rien.',
      },
      link: { label: 'Lire « Vos données », plus bas sur cette page', href: '#vos-donnees' },
    },
    offres: {
      label: 'Recevoir aussi quelques nouvelles et offres de HAKO (2 à 3 par an au plus).',
      messages: {},
    },
  } satisfies Record<WaitlistField, FieldCopy>,

  privacy: {
    title: 'Vos données',
    intro: 'Ce que nous faisons des informations de ce formulaire.',
    items: [
      {
        term: 'À quoi elles servent',
        text: [
          'À vous écrire au lancement, en prévenant les inscrits d’abord, dans l’ordre des inscriptions. Les réponses facultatives nous aident à préparer le lancement. Les offres, seulement si vous cochez la case prévue.',
        ],
      },
      {
        term: 'Qui les reçoit',
        text: [
          'Nous seuls les utilisons. Elles sont rangées chez Cloudflare, dans l’Union européenne, et nos premiers e-mails partiront d’une adresse Gmail (Google). Nous ne les vendons pas.',
        ],
      },
      {
        term: 'Combien de temps',
        text: [
          '3 ans après votre inscription ou sa dernière confirmation. Ensuite, nous vous redemandons votre accord ; sans réponse, nous effaçons tout.',
        ],
      },
      {
        term: 'Vos droits',
        text: [
          'Chaque e-mail contient un lien pour vous désinscrire en un clic. Pour consulter, corriger ou effacer vos données, écrivez-nous à ',
          email,
          '.',
        ],
      },
    ] satisfies readonly { term: string; text: RichText }[],
    more: { label: 'Notre politique de confidentialité', href: routes.privacy } satisfies LinkValue,
  },
});

const promises = [
  'Un e-mail au lancement, aux inscrits d’abord.',
  'Gratuit et sans engagement : rien à payer avant le lancement.',
  'Un lien pour vous désinscrire dans chaque e-mail.',
] as const;

export const waitlists: Readonly<Record<ListId, WaitlistCopy>> = withFrenchTypography({
  hako: {
    meta: {
      title: 'Liste d’attente Hako Home',
      description:
        'HAKO n’est pas encore en vente. Laissez votre prénom et votre e-mail : nous vous écrirons au lancement, en prévenant les inscrits d’abord.',
    },
    intro: {
      kicker: 'Liste d’attente',
      title: 'Soyez parmi les premiers à avoir HAKO',
      lead: 'HAKO n’est pas encore en vente. Inscrivez-vous gratuitement : vous serez servi en premier.',
    },
    promises,
    groups: [
      { legend: 'Vous', fields: ['prenom', 'email'] },
      {
        legend: 'Pour préparer le lancement',
        hint: 'Ces trois questions sont facultatives.',
        fields: ['code_postal', 'foyer', 'origine'],
      },
      { legend: 'Avant d’envoyer', fields: ['accord', 'offres'] },
    ],
    other: {
      text: 'Vous êtes une entreprise ?',
      link: { label: 'Rejoindre la liste Hako Pro', href: WAITLIST_PAGES.pro.form },
    },
    thanks: {
      meta: {
        title: 'Inscription reçue',
        description: 'Votre inscription à la liste d’attente Hako Home est reçue.',
      },
      title: 'C’est noté, merci !',
      text: [
        'Nous vous écrirons au lancement de Hako Home, à l’adresse que vous avez donnée. Dans ce premier e-mail, nous vous demanderons de confirmer votre inscription, avant tout autre message.',
      ],
    },
  },
  pro: {
    meta: {
      title: 'Liste d’attente Hako Pro',
      description:
        'Hako Pro n’est pas encore en vente. Laissez vos coordonnées et quelques mots sur votre entreprise : nous vous écrirons à son ouverture.',
    },
    intro: {
      kicker: 'Liste d’attente',
      title: 'Soyez parmi les premiers sur Hako Pro',
      lead: 'Les fichiers, l’agenda et les contacts de votre équipe, sur une box qui reste dans vos locaux. Hako Pro ouvrira après Hako Home.',
    },
    promises: [
      'Un e-mail à l’ouverture de Hako Pro, aux inscrits d’abord.',
      'Gratuit et sans engagement : rien à payer avant l’ouverture.',
      promises[2],
    ],
    groups: [
      { legend: 'Vous', fields: ['prenom', 'email', 'telephone'] },
      { legend: 'Votre entreprise', fields: ['entreprise', 'metier', 'postes', 'code_postal'] },
      {
        legend: 'Pour préparer l’ouverture',
        hint: 'Cette question est facultative.',
        fields: ['origine'],
      },
      { legend: 'Avant d’envoyer', fields: ['accord', 'offres'] },
    ],
    fieldOverrides: {
      email: { hint: 'Nous vous écrirons à cette adresse à l’ouverture de Hako Pro.' },
      accord: {
        label:
          'J’accepte que HAKO garde ces informations pour me prévenir de l’ouverture de Hako Pro.',
      },
    },
    other: {
      text: 'C’est pour la maison ?',
      link: { label: 'Rejoindre la liste Hako Home', href: WAITLIST_PAGES.hako.form },
    },
    thanks: {
      meta: {
        title: 'Inscription reçue',
        description: 'Votre inscription à la liste d’attente Hako Pro est reçue.',
      },
      title: 'C’est noté, merci !',
      text: [
        'Nous vous écrirons à l’ouverture de Hako Pro, à l’adresse que vous avez donnée. Dans ce premier e-mail, nous vous demanderons de confirmer votre inscription, avant tout autre message.',
      ],
    },
  },
} satisfies Record<ListId, WaitlistCopy>);

/** Pages qui suivent l'inscription : jamais indexées, hors du plan du site. */
export const waitlistPages = withFrenchTypography({
  backLinks,
  /** Une question : écrire. */
  contact: ['Une question ? Écrivez-nous à ', email, '.'] satisfies RichText,
  checkInbox: {
    meta: {
      title: 'Vérifiez votre boîte e-mail',
      description: 'Un e-mail vient de partir : son lien confirme votre inscription.',
    },
    title: 'Vérifiez votre boîte e-mail',
    text: [
      `Nous venons de vous envoyer un e-mail. Ouvrez son lien, puis appuyez sur « Confirmer mon inscription », dans les ${LINK_DAYS} jours.`,
      `Rien reçu ? Regardez dans les courriers indésirables. Sans confirmation, votre inscription est effacée au bout de ${PENDING_DAYS} jours.`,
    ],
  },
  confirm: {
    meta: {
      title: 'Confirmer votre inscription',
      description: 'Confirmez votre inscription à la liste d’attente HAKO.',
    },
    kicker: 'Liste d’attente',
    title: 'Confirmer votre inscription',
    lead: 'Un clic, et votre inscription est confirmée.',
    button: 'Confirmer mon inscription',
    noToken:
      'Ouvrez cette page avec le lien reçu par e-mail : il contient le code qui confirme votre inscription.',
    noScript:
      'Cette page a besoin de JavaScript pour lire le code du lien reçu par e-mail. Activez-le, puis ouvrez de nouveau le lien.',
    states: {
      confirmed: {
        title: 'Inscription confirmée',
        text: 'Merci ! Vous serez prévenu parmi les premiers.',
      },
      expired: {
        title: 'Ce lien a expiré',
        text: `Il restait valable ${LINK_DAYS} jours. Inscrivez-vous de nouveau : vous recevrez un nouveau lien.`,
      },
      invalid: {
        title: 'Ce lien ne fonctionne pas',
        text: 'Vérifiez qu’il est complet, ou inscrivez-vous de nouveau.',
      },
    },
    again: [
      'S’inscrire de nouveau : ',
      { label: 'liste Hako Home', href: WAITLIST_PAGES.hako.form },
      ' ou ',
      { label: 'liste Hako Pro', href: WAITLIST_PAGES.pro.form },
      '.',
    ] satisfies RichText,
  },
  unsubscribe: {
    meta: {
      title: 'Vous désinscrire',
      description: 'Désinscription de la liste d’attente HAKO.',
    },
    kicker: 'Liste d’attente',
    title: 'Vous désinscrire',
    lead: 'Un clic, et nous effaçons votre inscription. Nous ne vous écrirons plus.',
    button: 'Me désinscrire',
    noToken:
      'Ouvrez cette page avec le lien reçu par e-mail : il contient le code de votre inscription.',
    noScript: [
      'Cette page a besoin de JavaScript pour lire le code du lien reçu par e-mail. Vous pouvez aussi nous écrire à ',
      email,
      ' : nous vous désinscrirons.',
    ] satisfies RichText,
    states: {
      unsubscribed: {
        title: 'Vous êtes désinscrit',
        text: 'Votre inscription est effacée. Nous ne vous écrirons plus.',
      },
      invalid: {
        title: 'Ce lien ne fonctionne pas',
        text: 'Vérifiez qu’il est complet. Vous pouvez aussi nous écrire : nous vous désinscrirons.',
      },
    },
  },
});

/** Texte d'un champ dans une liste : le texte commun, puis ce qui est propre à la liste. */
export function fieldCopy(list: ListId, field: WaitlistField): FieldCopy {
  return { ...waitlistForm.fields[field], ...waitlists[list].fieldOverrides?.[field] };
}
