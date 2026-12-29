/**
 * Textes de la page Offres (/offres/). Rien n'est encore en vente : les prix
 * sont ceux prévus au lancement, et les boutons mènent aux listes d'attente.
 *
 * Les prix ne s'écrivent jamais ici : ils viennent de src/data/tarifs.ts, le
 * seul fichier des tarifs. Une information manquante s'écrit
 * todo('ce qui manque', '[texte provisoire]') : elle s'affiche surlignée en
 * jaune et `npm run todos` la recense dans TODO.md.
 *
 * Une phrase qui contient une information manquante, un lien ou un prix
 * s'écrit comme une liste de morceaux : ['La box coûte ', prix, '.'].
 *
 * Typographie : apostrophe ’, espace insécable avant « : » « ? » « ! » « ; »
 * et à l'intérieur des guillemets « ».
 */
import { company } from '../data/entreprise.ts';
import {
  backupCopy,
  launch,
  missingPrice,
  moverOffers,
  noPayment,
  proMaintenance,
  remoteAccess,
  warranty,
} from '../data/faits.ts';
import { routes } from '../data/navigation.ts';
import { pricing, type OfferId } from '../data/tarifs.ts';
import { orMissing, price } from '../lib/texte/inline.ts';
import { findStorage } from '../lib/tarifs/pricing.ts';
import type { LinkValue, RichText } from '../lib/texte/types.ts';
import { formatList } from '../lib/format.ts';

const home = pricing.offers.home;

const pro = pricing.offers.pro;
const includedStorage = findStorage(pricing, pricing.includedStorage);
const extraStorage = pricing.storage.filter((option) => option.id !== pricing.includedStorage);
const extraStorageLabels = formatList(
  extraStorage.map((option) => option.label),
  'or',
);

/**
 * Ligne « déménageur » d'une carte, seulement si l'offre le comprend : les
 * offres concernées sont écrites dans src/data/faits.ts (les deux, aujourd'hui).
 */
const moverItem = (offer: OfferId): readonly RichText[] =>
  moverOffers.includes(offer)
    ? [
        [
          'Le déménageur : nous vous aidons à rapatrier vos photos et vos fichiers depuis Google Photos ou iCloud. Vous vous connectez vous-même à votre compte : nous ne voyons jamais vos identifiants.',
        ],
      ]
    : [];

export interface OfferCopy {
  /** À qui s'adresse l'offre, en une phrase. */
  readonly summary: string;
  /** Façon de payer, en une ligne. */
  readonly payment: string;
  /** Ce qui est compris, une ligne par élément. */
  readonly included: readonly RichText[];
  /** Phrase sous la liste (facultative). */
  readonly note?: RichText;
  /** Texte du bouton vers la liste d'attente de l'offre. */
  readonly cta: string;
}

export const offerCopy: Readonly<Record<OfferId, OfferCopy>> = {
  home: {
    summary: 'Pour garder les photos et les fichiers de toute la famille à la maison.',
    payment: 'Achat unique, sans abonnement.',
    included: [
      ['La box, assemblée et vérifiée à la main en Provence'],
      ['Dans notre zone, l’installation chez vous et une formation sur place'],
      ...moverItem('home'),
      [`${includedStorage.label} de stockage`],
      [
        'Les mises à jour de sécurité du système pendant ',
        orMissing(home.securityUpdates, missingPrice.securityUpdates(home)),
      ],
    ],
    note: [
      'Hors garantie, le service après-vente sera facturé ',
      price(home.afterSalesRateEur ?? null, missingPrice.afterSalesRate(home)),
      '\u00a0',
      orMissing(home.afterSalesTaxStatus, missingPrice.afterSalesTax(home)),
      ' par intervention.',
    ],
    cta: 'Rejoindre la liste Hako Home',
  },
  pro: {
    summary:
      'Pour partager les fichiers, l’agenda et les contacts de votre équipe, avec un bilan de santé de la box chaque mois.',
    payment: 'Achat de la box et abonnement d’assistance.',
    included: [
      ['La box et, dans notre zone, son installation et une formation sur place'],
      ...moverItem('pro'),
      [`${includedStorage.label} de stockage`],
      [
        'Des comptes pour toute l’équipe, avec des droits d’accès par dossier : chacun voit les dossiers qui le concernent',
      ],
      ['Un agenda et des contacts partagés'],
      ['Un bilan de santé de la box, chaque mois'],
      [
        'L’assistance prioritaire, avec une réponse garantie sous ',
        orMissing(pro.subscription?.responseTime, missingPrice.responseTime(pro)),
      ],
      ['Les mises à jour et la maintenance, gérées par nous'],
    ],
    note: [
      'Hors garantie, le service après-vente sera facturé ',
      price(pro.afterSalesRateEur ?? null, missingPrice.afterSalesRate(pro)),
      '\u00a0',
      orMissing(pro.afterSalesTaxStatus, missingPrice.afterSalesTax(pro)),
      ' par intervention.',
    ],
    cta: 'Rejoindre la liste Hako Pro',
  },
};

/** Ligne du tableau comparatif : texte, ou « oui » / « non » avec une icône. */
export type ComparisonCell = RichText | 'yes' | 'no';

export interface ComparisonRow {
  readonly label: string;
  readonly home: ComparisonCell;
  readonly pro: ComparisonCell;
}

const subscription = pro.subscription;

export const offresPage = {
  meta: {
    title: 'Nos offres : Hako Home et Hako Pro',
    description:
      'Hako Home pour la famille, sans abonnement ; Hako Pro pour les petites entreprises. Prix prévus, contenu, stockage : inscrivez-vous pour être prévenu.',
  },
  intro: {
    kicker: 'Nos offres',
    title: 'Pour la famille ou pour l’entreprise',
  },
  /** Bandeau au-dessus des deux offres : rien n'est en vente, la liste d'attente est ouverte. */
  notice: {
    title: 'Pas encore en vente.',
    text: 'Inscrivez-vous sur la liste d’attente\u00a0: les inscrits seront prévenus en premier, sans engagement et sans rien payer.',
    cta: { label: 'Rejoindre la liste', href: routes.waitlist },
  },
  /** Sous les deux offres. */
  offersLabel: 'Les deux offres',
  includedTitle: 'Ce qui est compris',
  priceLabel: 'Prix prévu',
  /** Sous le prix de chaque carte. */
  plannedPrice: launch.plannedPrice,
  monthlyPrefix: 'puis ',
  commitmentLabel: 'Engagement : ',

  storage: {
    title: 'Le stockage',
    text: [
      'Les deux offres comprennent ',
      includedStorage.label,
      ' de stockage. Un téraoctet (To) vaut 1 000 gigaoctets (Go), l’unité qu’affiche votre téléphone pour sa mémoire.',
    ] satisfies RichText,
    more: 'Vous avez beaucoup de photos et de vidéos ? Vous pourrez choisir plus grand à l’achat, pour Hako Home comme pour Hako Pro.',
    listLabel: 'Capacités proposées',
    included: 'Compris',
  },

  comparison: {
    title: 'Comparer les deux offres',
    caption: 'Hako Home et Hako Pro, point par point',
    featureHeader: 'Ce qui est comparé',
    yes: 'Oui',
    no: 'Non',
    rows: [
      {
        label: 'Prix d’achat prévu',
        home: [
          price(home.priceEur, missingPrice.offerPrice(home)),
          '\u00a0',
          orMissing(home.taxStatus, missingPrice.taxStatus(home)),
        ],
        pro: [
          price(pro.priceEur, missingPrice.offerPrice(pro)),
          '\u00a0',
          orMissing(pro.taxStatus, missingPrice.taxStatus(pro)),
        ],
      },
      {
        label: 'Abonnement',
        home: ['Aucun'],
        // Le statut de TVA suit le montant, avant « par mois » (« … € HT par mois »).
        pro: subscription
          ? [
              price(subscription.monthlyEur, missingPrice.subscriptionPrice(pro)),
              '\u00a0',
              orMissing(subscription.taxStatus, missingPrice.subscriptionTax(pro)),
              ' par mois',
            ]
          : ['Aucun'],
      },
      {
        label: 'Durée d’engagement',
        home: ['Aucune'],
        pro: [orMissing(subscription?.commitment, missingPrice.commitment(pro))],
      },
      {
        label: 'Installation chez vous et formation sur place, dans notre zone',
        home: 'yes',
        pro: 'yes',
      },
      {
        label: 'Le déménageur, pour rapatrier vos fichiers',
        home: moverOffers.includes('home') ? 'yes' : 'no',
        pro: moverOffers.includes('pro') ? 'yes' : 'no',
      },
      {
        label: 'Stockage compris',
        home: [includedStorage.label],
        pro: [includedStorage.label],
      },
      {
        label: 'Plus de stockage',
        home: [`${extraStorageLabels}, en supplément`],
        pro: [`${extraStorageLabels}, en supplément`],
      },
      {
        label: 'Mises à jour',
        home: [
          'Sécurité du système pendant ',
          orMissing(home.securityUpdates, missingPrice.securityUpdates(home)),
        ],
        pro: ['Comprises, gérées par nous'],
      },
      {
        label: 'Assistance',
        home: ['Sur demande'],
        pro: [
          'Prioritaire, réponse garantie sous ',
          orMissing(subscription?.responseTime, missingPrice.responseTime(pro)),
        ],
      },
      {
        label: 'Intervention hors garantie',
        home: [
          price(home.afterSalesRateEur ?? null, missingPrice.afterSalesRate(home)),
          '\u00a0',
          orMissing(home.afterSalesTaxStatus, missingPrice.afterSalesTax(home)),
        ],
        pro: [
          price(pro.afterSalesRateEur ?? null, missingPrice.afterSalesRate(pro)),
          '\u00a0',
          orMissing(pro.afterSalesTaxStatus, missingPrice.afterSalesTax(pro)),
        ],
      },
      { label: 'Comptes pour toute l’équipe, droits par dossier', home: 'no', pro: 'yes' },
      { label: 'Agenda et contacts partagés', home: 'no', pro: 'yes' },
      { label: 'Bilan de santé de la box, chaque mois', home: 'no', pro: 'yes' },
    ] satisfies readonly ComparisonRow[],
  },

  goodToKnow: {
    title: 'Bon à savoir',
    items: [
      {
        title: 'Depuis l’extérieur de la maison',
        text: [remoteAccess.reason, ' ', remoteAccess.consequence, ' ', remoteAccess.choice],
      },
      {
        title: 'La maintenance de Hako Pro',
        text: [proMaintenance],
      },
      {
        title: 'La copie de secours',
        text: [...backupCopy.sentence, ' ', backupCopy.advice],
      },
      {
        title: 'Notre zone d’intervention',
        text: [
          company.serviceArea.sentence,
          ' Hors de cette zone : ',
          company.serviceArea.outside,
          '.',
        ],
      },
      {
        title: 'Le paiement',
        text: [noPayment],
      },
      {
        title: 'La garantie',
        text: [warranty.sentence],
      },
    ] satisfies readonly { title: string; text: RichText }[],
  },

  ordering: {
    title: 'Comment ça se passera',
    steps: [
      {
        title: 'Vous vous inscrivez',
        text: [
          'Laissez vos coordonnées sur la liste d’attente de Hako Home ou de Hako Pro. C’est gratuit, et cela ne vous engage à rien.',
        ],
      },
      {
        title: 'Nous vous écrivons au lancement',
        text: [
          'Quand la box sera prête, nous préviendrons d’abord les inscrits, dans l’ordre des inscriptions.',
        ],
      },
      {
        title: 'Nous installons',
        text: [
          'Si vous choisissez de l’acheter, nous installerons la box chez vous, dans notre zone, puis nous vous montrerons comment vous en servir.',
        ],
      },
    ] satisfies readonly { title: string; text: RichText }[],
    cta: { label: 'S’inscrire sur la liste', href: routes.waitlist } satisfies LinkValue,
    secondary: { label: 'Nous poser une question', href: routes.contact } satisfies LinkValue,
  },
} as const;
