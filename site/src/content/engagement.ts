/**
 * Textes de la page « Notre engagement » (/engagement/).
 *
 * Sept engagements, chacun avec un paragraphe court et honnête. Tout le texte
 * visible est ici : les composants de src/components/engagement/ ne font que
 * le mettre en forme.
 *
 * - Un paragraphe est une liste de morceaux mis bout à bout. Une information
 *   encore inconnue s'écrit todo('ce qui manque', '[texte provisoire]').
 * - Les prix viennent de src/data/tarifs.ts (seule source des tarifs) : une
 *   valeur encore à `null` y est déjà recensée comme TODO, elle s'affiche ici
 *   en jaune, avec le même texte que sur les autres pages (missingPrice,
 *   src/data/faits.ts), sans être recensée une seconde fois.
 * - Les faits communs à plusieurs pages (accès depuis l'extérieur, licence de
 *   la page d'accueil de la box, phrase qui explique le nom) viennent de
 *   src/data/faits.ts.
 * - Typographie : apostrophe ’, espaces insécables avant « : » et à
 *   l'intérieur des guillemets « ».
 */
import { company } from '../data/entreprise';
import { missingPrice, nameSentence, proMaintenance, remoteAccess } from '../data/faits';
import { routes } from '../data/navigation';
import { pricing } from '../data/tarifs';
import { orMissing } from '../lib/texte/inline';
import { formatEur } from '../lib/format';
import type { Maybe } from '../lib/todo';
import type { Link, Paragraph } from './la-box';

/** Nom des icônes, dans src/assets/illustrations/icones/engagement-<nom>.svg. */
export type PrincipleIcon =
  | 'donnees-chez-vous'
  | 'zero-acces'
  | 'logiciels-libres'
  | 'sans-abonnement'
  | 'humain-proche'
  | 'sans-pistage'
  | 'fait-main-provence';

export interface Principle {
  readonly icon: PrincipleIcon;
  readonly title: string;
  readonly text: readonly Paragraph[];
  /** Lien pour en savoir plus (facultatif). */
  readonly link?: Link;
}

/* ---------- Tarifs (src/data/tarifs.ts) ---------- */

const home = pricing.offers.home;
const pro = pricing.offers.pro;
const subscription = pro.subscription;

const homeUpdates: Maybe<string> = orMissing(
  home.securityUpdates,
  missingPrice.securityUpdates(home),
);

const homeAfterSalesRate: Maybe<string> =
  home.afterSalesRateEur == null
    ? missingPrice.afterSalesRate(home)
    : [formatEur(home.afterSalesRateEur), home.afterSalesTaxStatus].filter(Boolean).join('\u00a0');

// Le statut de TVA suit le montant, avant « par mois » (« … € HT par mois »).
const proSubscription: Paragraph = subscription
  ? [
      pro.name,
      ', pour les entreprises, ajoutera à l’achat un abonnement de ',
      formatEur(subscription.monthlyEur),
      '\u00a0',
      orMissing(subscription.taxStatus, missingPrice.subscriptionTax(pro)),
      ' par mois et par box : assistance prioritaire, mises à jour et maintenance gérées par nous, disque de secours fourni. Durée d’engagement : ',
      orMissing(subscription.commitment, missingPrice.commitment(pro)),
      '.',
    ]
  : [];

/* ---------- Page ---------- */

export const engagement = {
  meta: {
    title: 'Notre engagement : vos données restent chez vous',
    description:
      'Nos sept engagements : vos données restent chez vous, nous n’y avons pas accès sans votre demande, des logiciels libres, pas d’abonnement caché, un humain près de chez vous.',
  },

  intro: {
    title: 'Notre engagement',
    lead: 'Sept engagements guident ce que nous faisons. Les voici, avec ce qu’ils changent pour vous, et leurs limites quand il y en a.',
  },

  /** Titre (lu par les lecteurs d'écran) de la liste des engagements. */
  listLabel: 'Nos sept engagements',

  principles: [
    {
      icon: 'donnees-chez-vous',
      title: 'Vos données restent chez vous',
      // Mêmes phrases que sur l’accueil et les pages Offres et La box (src/data/faits.ts).
      text: [
        [
          'Vos photos, vos vidéos et vos fichiers sont rangés dans la box, chez vous. ',
          remoteAccess.reason,
        ],
        [remoteAccess.consequence, ' ', remoteAccess.choice],
      ],
    },
    {
      icon: 'zero-acces',
      title: 'Zéro accès',
      text: [
        [
          'Sans votre demande, nous n’avons pas accès à vos données. Chaque box crée ses propres codes secrets, uniques, à son premier démarrage. À l’installation, c’est elle qui crée les comptes et invente les mots de passe, chez vous.',
        ],
        [
          'Quand nous vous aidons à rapatrier vos photos et vos fichiers depuis Google, Apple, Microsoft ou Dropbox, c’est vous qui vous connectez à vos comptes : nous ne voyons jamais vos identifiants.',
        ],
        [proMaintenance],
      ],
    },
    {
      icon: 'logiciels-libres',
      title: 'Des logiciels libres',
      text: [
        [
          'Immich, qui garde vos photos, Nextcloud, qui garde vos fichiers, et Docker Engine, qui les fait tourner, sont des logiciels libres : leur code est public, et chacun peut le lire et le vérifier. Le système de la box, Raspberry Pi OS, est construit sur Debian, un système libre lui aussi.',
        ],
        [
          'Tout n’est pas libre pour autant : Raspberry Pi OS contient des micrologiciels fermés (de petits programmes intégrés aux composants), par exemple pour la puce Wi-Fi, et le programme de démarrage de la carte est fourni sans son code source. Nous détaillons tout, logiciel par logiciel.',
        ],
      ],
      link: { label: 'Voir ce qui tourne dans la box', href: `${routes.box}#logiciels` },
    },
    {
      icon: 'sans-abonnement',
      title: 'Pas d’abonnement caché',
      text: [
        [
          `${home.name} s’achètera une fois, sans abonnement. Les mises à jour de sécurité du système seront incluses pendant `,
          homeUpdates,
          `. Hors garantie, le service après-vente sera facturé `,
          homeAfterSalesRate,
          ' par intervention.',
        ],
        proSubscription,
      ],
      link: { label: 'Comparer les offres', href: routes.offers },
    },
    {
      icon: 'humain-proche',
      title: 'Un humain près de chez vous',
      text: [
        [
          'Nous installerons la box chez vous, puis nous vous montrerons comment vous en servir, sur place. Pour les personnes plus éloignées, nous aiderons aussi en appel vidéo.',
        ],
        [company.serviceArea.sentence, ' Hors de cette zone : ', company.serviceArea.outside, '.'],
      ],
      link: { label: 'Voir les tutoriels', href: routes.tutorials },
    },
    {
      icon: 'sans-pistage',
      title: 'Ce site ne vous piste pas',
      text: [
        [
          'Zéro cookie, zéro traceur. Ce site ne charge rien depuis d’autres sites : ni police d’écriture, ni vidéo, ni outil de statistiques. C’est pour cela qu’aucun bandeau de cookies ne s’affiche.',
        ],
        [
          'Pour savoir quelles pages sont lues, nous comptons nous-mêmes les visites : le nombre de pages vues chaque jour, sans cookie et sans votre adresse IP.',
        ],
        [
          'Des tests automatiques vérifient, sur chaque page du site, qu’aucune requête ne part vers un autre site.',
        ],
      ],
    },
    {
      icon: 'fait-main-provence',
      title: 'Assemblée à la main en Provence',
      text: [
        [
          'Chaque box sera assemblée et vérifiée à la main, en Provence, avant d’arriver chez vous. Son boîtier est imprimé en 3D.',
        ],
        [
          'Nous sommes trois, chacun avec son domaine : le logiciel et le système, le commerce et la relation avec vous, le design et la finance.',
        ],
      ],
      link: { label: 'Faire connaissance avec l’équipe', href: routes.contact },
    },
  ] satisfies readonly Principle[],

  /**
   * Phrase qui explique le nom, avec le kanji lu en japonais : la même que
   * sur l’accueil (company.nameMeaning, dans src/data/entreprise.ts).
   */
  name: nameSentence,

  next: {
    title: 'Pour aller plus loin',
    links: [
      { label: 'Ce qu’il y a dans la box', href: routes.box },
      { label: 'Questions fréquentes', href: routes.faq },
      { label: 'Nos offres', href: routes.offers },
    ] satisfies readonly Link[],
  },
} as const;
